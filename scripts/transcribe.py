#!/usr/bin/env python3
"""
配信アーカイブのセリフ文字起こし CLI（YouTube Data API は一切呼ばない = 追加クォータ 0u）

処理の流れ:
  1) 対象videoIdを決める
     - バッチ: public/data/contents.json の type="live" かつ status!="upcoming" のうち
               manifest.json 未登録・exclude.txt 未記載のものを新しい順に --max 本
     - 単体:   --video-id で指定（--force で再処理）
  2) yt-dlp で字幕(timedtext/json3)を取得できればそれを使う（高速・時刻付き）
  3) 字幕が無ければ yt-dlp で音声のみDL → faster-whisper(日本語・語単位タイムスタンプ)
  4) 語(word)列 → セリフ(segment)へ整形（1〜2文。40文字超 or 8秒超のときのみ句読点/無音で分割）
  5) public/data/transcripts/<videoId>.json と manifest.json を更新
  6) 音声ファイルは一時ディレクトリに置き、処理後に必ず破棄する

YouTubeのボット判定について:
  GitHub Actions のIPは "Sign in to confirm you're not a bot" で弾かれることがある。
  対策として (a) ボット判定を受けにくい player_client を順に試行、
  (b) 環境変数 YT_COOKIES_FILE / YT_COOKIES_BROWSER で Cookie を渡せる、
  (c) 連続失敗した動画は failures.json に記録して毎日の無駄な再試行を避ける。
  それでもCIで取得できない場合は、手元PCで実行して生成物をコミットするのが確実。

ローカル実行例:
  python scripts/transcribe.py --max 2
  python scripts/transcribe.py --video-id XXXXXXXXXXX --force
  python scripts/transcribe.py --video-id XXXXXXXXXXX --whisper-model medium
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = Path(__file__).resolve().parent
DATA = ROOT / "public" / "data"
TRANSCRIPT_DIR = DATA / "transcripts"
MANIFEST = TRANSCRIPT_DIR / "manifest.json"
SKIPPED = TRANSCRIPT_DIR / "skipped.json"
FAILURES = TRANSCRIPT_DIR / "failures.json"
NEEDS_WHISPER = TRANSCRIPT_DIR / "needs-whisper.json"
CONTENTS = DATA / "contents.json"
EXCLUDE = SCRIPTS / "exclude.txt"

# この本数だけボット判定で拒否されたら、同じIPで続けても無駄なので打ち切る
MAX_BLOCKED = 3

# セリフ整形のしきい値（指示: 40文字超 or 8秒超のときのみ分割）
MAX_CHARS = 40
MAX_SEC = 8.0
GAP_SEC = 0.7          # これ以上の語間ギャップは無音として分割候補にする
SENT_END = "。．！？!?"  # 文末記号
SOFT_BREAK = "、，,"     # 文中の分割候補


# ---------------------------------------------------------------- utilities
def log(msg: str) -> None:
    print(f"[transcribe] {msg}", flush=True)


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_id_list(path: Path) -> set:
    """1行1videoId のテキスト（# 以降はコメント）を読む。"""
    if not path.exists():
        return set()
    ids = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#")[0].strip()
        if line:
            ids.add(line)
    return ids


def run(cmd: list, retries: int = 3, timeout: int = 5400) -> subprocess.CompletedProcess:
    """コマンドをリトライ付きで実行する。"""
    for attempt in range(1, retries + 1):
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            if proc.returncode == 0:
                return proc
            log(f"command failed (attempt {attempt}/{retries}): {proc.stderr.strip()[:400]}")
        except subprocess.TimeoutExpired:
            log(f"command timeout (attempt {attempt}/{retries})")
        if attempt < retries:
            time.sleep(random.uniform(5, 15) * attempt)
    raise RuntimeError(f"command failed after {retries} attempts: {' '.join(cmd[:5])}")


# ---------------------------------------------------------------- yt-dlp 実行
# GitHub Actions のデータセンターIPからのアクセスは YouTube のボット判定
# （"Sign in to confirm you're not a bot"）で弾かれることがある。
# 対策として、ボット判定を受けにくい player_client を順に試す。
# 環境変数 YTDLP_PLAYER_CLIENTS で順序を上書きできる（例: "tv,android_vr,default"）。
DEFAULT_CLIENTS = ["default", "visionos", "android_vr", "tv", "mweb", "web_safari"]
BOT_HINTS = ("not a bot", "sign in to confirm", "confirm you", "cookies")


def player_clients() -> list:
    raw = os.environ.get("YTDLP_PLAYER_CLIENTS", "").strip()
    if raw:
        return [c.strip() for c in raw.split(",") if c.strip()]
    return DEFAULT_CLIENTS


def cookie_args() -> list:
    """
    Cookie の指定（任意）。
      YT_COOKIES_FILE   : Netscape形式 cookies.txt のパス（CI: Secretから生成）
      YT_COOKIES_BROWSER: ローカル実行時のブラウザ名（chrome/firefox/edge等）
    どちらも未設定なら Cookie なしで動作する。
    """
    f = os.environ.get("YT_COOKIES_FILE", "").strip()
    if f and Path(f).exists():
        return ["--cookies", f]
    b = os.environ.get("YT_COOKIES_BROWSER", "").strip()
    if b:
        return ["--cookies-from-browser", b]
    return []


_help_cache = None


def ytdlp_supports(option: str) -> bool:
    """インストールされている yt-dlp が指定オプションに対応しているか（--help を1回だけ確認）。"""
    global _help_cache
    if _help_cache is None:
        try:
            proc = subprocess.run([sys.executable, "-m", "yt_dlp", "--help"],
                                  capture_output=True, text=True, timeout=120)
            _help_cache = proc.stdout + proc.stderr
        except Exception:
            _help_cache = ""
    return option in _help_cache


def ytdlp_base(client: str = "", ignore_no_formats: bool = False,
               use_cookies: bool = True) -> list:
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--no-warnings", "--no-playlist",
        "--retries", "5", "--fragment-retries", "5",
        "--socket-timeout", "30",
        "--sleep-requests", "1",
    ]
    # 【重要】YouTubeのJSチャレンジ(EJS)対策。
    # yt-dlp は署名/n-challenge を解くために外部JSランタイムを必要とする。
    # 解けないと「利用可能な形式が無い」状態になり
    # "Requested format is not available" で失敗する。
    # CI/ローカルともNode 20+が入っているため node ランタイムを使う。
    # 環境変数 YTDLP_JS_RUNTIME で上書き可（例: "deno"）。
    if ytdlp_supports("--js-runtimes"):
        cmd += ["--js-runtimes", os.environ.get("YTDLP_JS_RUNTIME", "node")]
    # 字幕/メタデータだけ取りたい場合は、動画形式が取得できなくてもエラーにしない
    # （字幕は形式の有無と無関係。JSチャレンジが解けない環境でも字幕は取れる）。
    #
    # 【重要】音声ダウンロードでは絶対に付けないこと。
    # このフラグはyt-dlpが本来出す失敗理由（例: "Sign in to confirm you're not a bot"）を
    # 握り潰し、代わりに一般的な "No video formats found!" だけを表示させてしまう。
    # 実際これが原因で、ボット判定によるLOGIN_REQUIREDを
    # 「PO Token不足で形式が取れない」と長期間誤診していた。
    if ignore_no_formats and ytdlp_supports("--ignore-no-formats-error"):
        cmd += ["--ignore-no-formats-error"]
    if client and client != "default":
        cmd += ["--extractor-args", f"youtube:player_client={client}"]
    if use_cookies:
        cmd += cookie_args()
    return cmd


def run_ytdlp(extra: list, timeout: int = 5400, retries_per_client: int = 2,
              check: Path = None,
              ignore_no_formats: bool = False) -> subprocess.CompletedProcess:
    """
    player_client を順に切り替えながら yt-dlp を実行する。
    check にパスを渡すと「そのglobにファイルが出来たか」も成功条件に含める。
    """
    last_err = ""
    for client in player_clients():
        cmd = ytdlp_base(client, ignore_no_formats=ignore_no_formats) + extra
        for attempt in range(1, retries_per_client + 1):
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
                if proc.returncode == 0:
                    if client != "default":
                        log(f"yt-dlp ok (player_client={client})")
                    return proc
                last_err = proc.stderr.strip()[:300]
                bot = any(h in last_err.lower() for h in BOT_HINTS)
                log(f"yt-dlp failed [client={client} {attempt}/{retries_per_client}]"
                    f"{' (bot-check)' if bot else ''}: {last_err}")
                if bot:
                    break  # このクライアントでは無理なので次のクライアントへ
            except subprocess.TimeoutExpired:
                last_err = "timeout"
                log(f"yt-dlp timeout [client={client} {attempt}/{retries_per_client}]")
            if attempt < retries_per_client:
                time.sleep(random.uniform(4, 10) * attempt)
    raise YtDlpBlocked(last_err or "unknown error")


class YtDlpBlocked(Exception):
    """
    yt-dlp が全 player_client で失敗した。
    .kind で原因の見当を持つ:
      "bot"    = "Sign in to confirm you're not a bot" 等（ボット判定）
      "format" = "No video formats found" 等（PO Token不足など、形式が取得できない）
      "other"  = 上記以外
    """
    def __init__(self, message: str):
        super().__init__(message)
        low = message.lower()
        if any(h in low for h in BOT_HINTS):
            self.kind = "bot"
        elif "no video formats" in low or "requested format is not available" in low:
            self.kind = "format"
        else:
            self.kind = "other"


# ---------------------------------------------------------------- 字幕(timedtext)
# 字幕の有無を正しく答えるクライアントだけを使う。
# mweb / web_safari は字幕がある動画でも PO Token 無しでは「字幕なし」と返すため入れない。
SUBTITLE_CLIENTS = ["android_vr", "visionos", "tv_samsung", "tv", "web_embedded"]


class SubtitleBlocked(Exception):
    """
    YouTubeに拒否されて字幕の有無を確認できなかった。「字幕なし」とは別物。

    以前は yt-dlp の終了コードだけを見ていた。--ignore-no-formats-error を付けると
    ボット判定でも正常終了になるため、CIでは158回・延べ1,488本を「字幕なし」と誤記録し、
    ジョブも成功扱いのままだった。必ず動画情報の中身で区別すること。
    """


def fetch_subtitle_words(video_id: str, workdir: Path) -> tuple:
    """
    yt-dlp で日本語字幕(json3)を取得し、語(または字幕イベント)列を返す。
    戻り値: (words, source) / 動画は見えるが字幕が無ければ (None, None)
    確認自体ができなければ SubtitleBlocked
      words = [{"start": float, "end": float, "text": str}, ...]
      source = "subtitle" | "auto-subtitle"
    """
    reasons = []
    for client in SUBTITLE_CLIENTS:
        out_dir = workdir / f"subs-{client}"
        out_dir.mkdir(parents=True, exist_ok=True)
        # Cookie は渡さない。有効なCookieがあると android_vr / visionos は
        # yt-dlp に黙って除外され、何も取れずに終わる
        cmd = ytdlp_base(client, ignore_no_formats=True, use_cookies=False)
        cmd.remove("--no-warnings")  # 拒否された理由は警告にしか出ない
        cmd += [
            "--skip-download", "--write-info-json",
            "--write-subs", "--write-auto-subs",
            "--sub-langs", "ja-orig,ja,ja-JP", "--sub-format", "json3",
            "-o", str(out_dir / "%(id)s.%(ext)s"),
            f"https://www.youtube.com/watch?v={video_id}",
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=300)
        except subprocess.TimeoutExpired:
            reasons.append(f"{client}: timeout")
            continue

        info = load_json(out_dir / f"{video_id}.info.json", {})
        manual = [k for k in (info.get("subtitles") or {}) if k.startswith("ja")]
        auto = [k for k in (info.get("automatic_captions") or {}) if k.startswith("ja")]
        if manual or auto:
            files = sorted(out_dir.glob("*.json3"))  # ja-orig が ja より先に並ぶ
            words = parse_json3(files[0]) if files else []
            if words:
                source = "subtitle" if manual else "auto-subtitle"
                log(f"{source}: {len(words)} tokens (player_client={client})")
                return words, source
            reasons.append(f"{client}: 字幕はあるがダウンロードできない")
            continue
        # 再生情報(formats。最低でもシークバー画像が入る)が返っていれば、
        # 動画は正常に見えていて字幕だけが無い、と言い切れる
        if info.get("formats"):
            log(f"字幕なしを確認 (player_client={client})")
            return None, None
        lines = proc.stderr.splitlines()
        bot = [l for l in lines if any(h in l.lower() for h in BOT_HINTS)]
        about = bot or [l for l in lines if video_id in l] or lines
        reasons.append(f"{client}: {about[-1][:160] if about else '応答が空'}")
    raise SubtitleBlocked(" / ".join(reasons))


def parse_json3(path: Path) -> list:
    """YouTube json3 字幕を語列に変換する。"""
    data = load_json(path, None)
    if not data or "events" not in data:
        return []
    words = []
    for ev in data["events"]:
        segs = ev.get("segs")
        if not segs:
            continue
        base = (ev.get("tStartMs") or 0) / 1000.0
        dur = (ev.get("dDurationMs") or 0) / 1000.0
        for seg in segs:
            text = (seg.get("utf8") or "").replace("​", "")
            if not text.strip():
                continue
            start = base + (seg.get("tOffsetMs") or 0) / 1000.0
            words.append({"start": start, "end": start + max(dur, 0.4), "text": text.strip()})
    # 自動字幕はローリング表示で重複しやすいので、同一開始時刻+同一テキストの重複を除去
    words.sort(key=lambda w: (w["start"], w["text"]))
    dedup = []
    seen = set()
    for w in words:
        key = (round(w["start"], 2), w["text"])
        if key in seen:
            continue
        seen.add(key)
        dedup.append(w)
    # 次の語の開始で end を補正
    for i in range(len(dedup) - 1):
        dedup[i]["end"] = min(dedup[i]["end"], max(dedup[i + 1]["start"], dedup[i]["start"] + 0.2))
    return dedup


# ---------------------------------------------------------------- Whisper
# 長い配信は数時間かかるため、PIECE_SEC ごとに結果を保存し、中断しても続きから再開する
WHISPER_CACHE = Path(tempfile.gettempdir()) / "otoile-whisper"
PIECE_SEC = 1800
# 口調の見本。これを渡すと句読点が付き、セリフの切れ目が安定する
WHISPER_PROMPT = "はい、どうもこんにちは。お前ら、準備はいいか？よし、行くぞ！"
# 無音や雑音に対して Whisper が勝手に作る決まり文句
WHISPER_PHANTOMS = ("ご視聴ありがとうございました", "はい、どうもこんにちは。お前ら、準備はいいか")


def download_audio(video_id: str) -> Path:
    WHISPER_CACHE.mkdir(parents=True, exist_ok=True)
    def found():
        return [p for p in WHISPER_CACHE.glob(f"{video_id}.*") if p.suffix not in (".json", ".part", ".ytdl")]
    if not found():
        # faster-whisper はどの音声形式も直接読めるので変換しない（ffmpeg も不要）
        run_ytdlp(["-f", "bestaudio/best", "-o", str(WHISPER_CACHE / "%(id)s.%(ext)s"),
                   f"https://www.youtube.com/watch?v={video_id}"], timeout=5400)
    if not found():
        raise RuntimeError("音声形式を取得できませんでした（yt-dlp を最新にし、Node 20+ がPATHにあるか確認）")
    return found()[0]


def tidy_whisper(text: str) -> str:
    """叫び声などで同じ文字や短い語が延々と続く部分を縮め、文末に句点を補う。"""
    text = re.sub(r"(.)\1{5,}", r"\1\1\1\1", text.strip())
    text = re.sub(r"(.{2,8}?)\1{4,}", r"\1\1\1", text)
    if not text or any(text.startswith(p) for p in WHISPER_PHANTOMS):
        return ""
    # 聞き取れない箇所では「※※′※※」「１１１＋１１１」のような羅列を出すことがある
    body = re.sub(r"[\s、。,.!?！？…ー〜]", "", text)
    letters = re.findall(r"[ぁ-んァ-ヶ一-龠々a-zA-Z]", body)
    if "※" in text or "\ufffd" in text or len(letters) < len(body) * 0.6:
        return ""
    return text if text[-1] in SENT_END else text + "。"


def whisper_words(video_id: str, model_size: str, compute_type: str) -> tuple:
    """faster-whisper で文字起こしする。戻り値の各要素は1文ぶん（build_segments にそのまま渡せる）。"""
    cache = WHISPER_CACHE / f"{video_id}.{model_size}.json"
    state = load_json(cache, {"next": 0, "done": False, "words": []})
    if not state["done"]:
        from faster_whisper import BatchedInferencePipeline, WhisperModel, decode_audio  # 遅延import

        rate = 16000
        audio = decode_audio(str(download_audio(video_id)), sampling_rate=rate)
        total = len(audio) / rate
        model = BatchedInferencePipeline(WhisperModel(model_size, device="cpu", compute_type=compute_type))
        while state["next"] < total:
            base, began = state["next"], time.time()
            piece = audio[int(base * rate):int((base + PIECE_SEC) * rate)]
            segments, _info = model.transcribe(
                piece, language="ja", batch_size=8, beam_size=1,
                without_timestamps=False, condition_on_previous_text=False,
                initial_prompt=WHISPER_PROMPT,
                no_repeat_ngram_size=12,  # 長いループだけ止める。強い抑制は普通の言葉まで壊す
                vad_filter=True,
            )
            for seg in segments:
                text = tidy_whisper(seg.text or "")
                if text:
                    state["words"].append({"start": base + float(seg.start),
                                           "end": base + float(seg.end), "text": text})
            state["next"] = base + PIECE_SEC
            save_json(cache, state)
            log(f"whisper {min(state['next'], total) / 60:.0f}/{total / 60:.0f}分"
                f"（{len(piece) / rate / (time.time() - began):.1f}倍速）")
        state["done"] = True
        save_json(cache, state)
    return state["words"], "whisper"


# ---------------------------------------------------------------- セリフ整形
def build_segments(words: list) -> list:
    """
    語列 → セリフ列。
    基本は1〜2文をひとまとまりにし、40文字超 or 8秒超になった場合のみ
    句読点/無音(語間ギャップ)で分割する。
    """
    segments = []
    buf = []          # [{start,end,text}]
    sentences_in_buf = 0

    def flush():
        nonlocal buf, sentences_in_buf
        if not buf:
            return
        text = normalize("".join(w["text"] for w in buf))
        if text:
            segments.append({
                "start": round(buf[0]["start"], 2),
                "end": round(buf[-1]["end"], 2),
                "text": text,
            })
        buf = []
        sentences_in_buf = 0

    for i, w in enumerate(words):
        buf.append(w)
        cur_text = "".join(x["text"] for x in buf)
        cur_len = len(cur_text)
        cur_dur = buf[-1]["end"] - buf[0]["start"]
        ends_sentence = bool(w["text"]) and w["text"][-1] in SENT_END
        if ends_sentence:
            sentences_in_buf += 1
        gap_next = (words[i + 1]["start"] - w["end"]) if i + 1 < len(words) else 999.0

        too_long = cur_len > MAX_CHARS or cur_dur > MAX_SEC
        if ends_sentence and sentences_in_buf >= 2:
            flush()
        elif ends_sentence and too_long:
            flush()
        elif too_long and (w["text"][-1:] in SOFT_BREAK or gap_next >= GAP_SEC):
            flush()
        elif cur_len > MAX_CHARS * 2 or cur_dur > MAX_SEC * 2:
            # 句読点も無音も来ない長話は強制的に切る
            flush()
    flush()
    return segments


def normalize(text: str) -> str:
    text = text.replace("\n", " ").replace("　", " ")
    text = re.sub(r"\[.*?\]|\(.*?\)|（.*?）", "", text)   # [音楽] 等のラベルを除去
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def add_yomi(segments: list) -> None:
    """pykakasi があればひらがな読みを付与する（無ければ何もしない）。"""
    try:
        import pykakasi
    except Exception:
        log("pykakasi not installed: skip yomi")
        return
    kks = pykakasi.kakasi()
    for seg in segments:
        try:
            seg["yomi"] = "".join(item["hira"] for item in kks.convert(seg["text"]))
        except Exception:
            pass


# ---------------------------------------------------------------- メタ情報
def contents_index() -> dict:
    items = load_json(CONTENTS, [])
    return {it["videoId"]: it for it in items if isinstance(it, dict) and it.get("videoId")}


def ytdlp_meta(video_id: str) -> dict:
    """contents.json に無い動画のメタ情報を yt-dlp から取る（API不使用）。"""
    # メタ情報だけが目的なので、形式が取れなくてもエラーにしない
    proc = run_ytdlp(["--skip-download", "--dump-single-json",
                      f"https://www.youtube.com/watch?v={video_id}"], timeout=300,
                     ignore_no_formats=True)
    info = json.loads(proc.stdout)
    upload = info.get("upload_date")
    date = f"{upload[0:4]}-{upload[4:6]}-{upload[6:8]}T00:00:00Z" if upload else ""
    return {
        "videoId": video_id,
        "title": info.get("title") or video_id,
        "date": date,
        "durationSec": int(info.get("duration") or 0),
        "thumbnail": info.get("thumbnail"),
    }


class SkipVideo(Exception):
    """恒久的に処理しない（毎日リトライしないよう skipped.json に記録する）。"""


class NoSubtitle(Exception):
    """
    字幕が無いので Whisper が必要 = CI(--subs-only)では処理できない。
    needs-whisper.json に記録して次の候補へ進み、手元PC実行に委ねる。
    """


# ---------------------------------------------------------------- 1本処理
def process_one(video_id: str, meta: dict, args) -> dict:
    out_path = TRANSCRIPT_DIR / f"{video_id}.json"
    workdir = Path(tempfile.mkdtemp(prefix=f"tr-{video_id}-"))
    try:
        words, source = fetch_subtitle_words(video_id, workdir)
        if not words and args.subs_only:
            # CIは音声DLがブロックされるため、字幕が無い時点で見送って次の候補へ進む。
            # （こうしないと「字幕なしの新しい配信」で毎回枠が埋まり、
            #   字幕がある配信がいつまでも処理されない）
            raise NoSubtitle("no subtitle (needs local whisper)")
        if not words:
            hours = (meta.get("durationSec") or 0) / 3600.0
            if args.max_audio_hours > 0 and hours > args.max_audio_hours:
                raise SkipVideo(f"too long for whisper on CI ({hours:.1f}h > {args.max_audio_hours}h)")
            log(f"no subtitle: fall back to whisper ({hours:.1f}h)")
            words, source = whisper_words(video_id, args.whisper_model, args.compute_type)
        if not words:
            raise SkipVideo("no words extracted")

        raw = build_segments(words)
        if args.yomi:
            add_yomi(raw)
        segments = []
        for i, s in enumerate(raw):
            seg = {"id": i, "start": s["start"], "end": s["end"], "text": s["text"]}
            if "yomi" in s:
                seg["yomi"] = s["yomi"]
            segments.append(seg)

        doc = {
            "videoId": video_id,
            "title": meta.get("title") or video_id,
            "date": meta.get("date") or "",
            "durationSec": int(meta.get("durationSec") or 0),
            "source": source,
            "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "segments": segments,
        }
        save_json(out_path, doc)
        log(f"wrote {out_path.relative_to(ROOT)} segments={len(segments)} source={source}")
        return {
            "videoId": video_id,
            "title": doc["title"],
            "date": doc["date"],
            "thumbnail": meta.get("thumbnail"),
            "durationSec": doc["durationSec"],
            "segmentCount": len(segments),
            "source": source,
        }
    finally:
        shutil.rmtree(workdir, ignore_errors=True)  # 音声ファイルはコミットせず破棄


# ---------------------------------------------------------------- main
def main() -> int:
    p = argparse.ArgumentParser(description="配信アーカイブのセリフ文字起こし")
    p.add_argument("--video-id", default="", help="1本だけ処理する videoId")
    p.add_argument("--force", action="store_true", help="既に処理済みでも再処理する")
    p.add_argument("--max", type=int, default=2, help="バッチ1実行あたりの最大本数(既定2)")
    p.add_argument("--whisper-model", default="medium",
                   help="faster-whisper モデル(tiny/base/small/medium)。small は速いが誤認識が目立つ")
    p.add_argument("--compute-type", default="int8", help="faster-whisper compute_type")
    p.add_argument("--max-audio-hours", type=float, default=4.0,
                   help="Whisper実行を諦める長さ(時間)。0で無制限")
    p.add_argument("--max-failures", type=int, default=3,
                   help="この回数連続で失敗した動画はバッチ対象から一旦外す(既定3)")
    p.add_argument("--retry-failed", action="store_true",
                   help="失敗回数の上限を無視して再挑戦する")
    p.add_argument("--subs-only", action="store_true",
                   help="字幕がある配信のみ処理する(CI用)。字幕なしは needs-whisper.json に記録して次へ進む")
    p.add_argument("--recheck-days", type=float, default=0.5,
                   help="needs-whisper 入りの配信を再確認するまでの基準日数(既定0.5)。確認回数に応じて倍々に伸び、上限30日。0で再確認しない")
    p.add_argument("--strict", dest="tolerate_format_errors", action="store_false",
                   help="「字幕が無く音声も取得できない」ケースも失敗(exit 1)として扱う")
    p.set_defaults(tolerate_format_errors=True)
    p.add_argument("--no-yomi", dest="yomi", action="store_false", help="ひらがな読みを付与しない")
    p.set_defaults(yomi=True)
    args = p.parse_args()

    TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
    manifest = load_json(MANIFEST, [])
    if not isinstance(manifest, list):
        manifest = []
    skipped = load_json(SKIPPED, [])
    if not isinstance(skipped, list):
        skipped = []
    failures = load_json(FAILURES, [])
    if not isinstance(failures, list):
        failures = []
    needs = load_json(NEEDS_WHISPER, [])
    if not isinstance(needs, list):
        needs = []
    # 【重要】needs-whisper 入りでも「一定期間が過ぎたものは字幕を再確認する」。
    #
    # YouTubeの自動字幕は配信直後には無く、後から生成されることがある。
    # needs-whisper.json は「記録した時点では字幕が無かった」という履歴でしかないのに、
    # 以前は一度入ったら CI(--subs-only) が二度と見に行かない作りだった。
    # そのため後から字幕が付いても永久に拾われず、189本(533時間)が
    # 「手元PCでWhisperを回すしかない」状態のまま滞留していた。
    # （実測では滞留分の35本を抜き取り調査して35本すべてに字幕が付いていた）
    #
    # 再確認しても字幕が無ければ at が現在時刻で更新されるので、
    # 次の再確認はさらに --recheck-days 後になる（毎回全部を舐め直しはしない）。
    def _recheck_wait_days(checks: int) -> float:
        """
        再確認までの待ち時間。確認した回数が増えるほど間隔を倍にしていく。
        （--recheck-days を基準に 1倍, 2倍, 4倍, 8倍… / 上限30日）

        配信直後はYouTubeの自動字幕がまだ生成されておらず必ず空振りする。
        一方で数時間〜1日ほどで付くことが多い。固定の待ち時間にすると
          短くする → 望みの薄い古い配信を毎晩調べ続けて枠を食う
          長くする → 新しい配信が延々と取り込まれない（実際にこうなっていた。
                     直近15本すべてが「配信当日に1度調べたきり」で滞留していた）
        ため、回数に応じて伸ばす。新しいものは頻繁に、諦めの近いものは稀に。
        """
        return min(args.recheck_days * (2 ** max(0, checks - 1)), 30.0)

    def _needs_is_fresh(n: dict) -> bool:
        if args.recheck_days <= 0:
            return True  # 0以下なら従来どおり「一度入ったら再確認しない」
        at = n.get("at") or ""
        try:
            rec = time.mktime(time.strptime(at, "%Y-%m-%dT%H:%M:%SZ"))
        except Exception:
            return False  # 日時が壊れている＝再確認する
        wait = _recheck_wait_days(int(n.get("checks") or 1))
        return (time.time() - rec) < wait * 86400

    needs_ids = {
        n["videoId"] for n in needs
        if isinstance(n, dict) and n.get("videoId") and _needs_is_fresh(n)
    }
    n_recheck = len(needs) - len(needs_ids)
    if n_recheck and args.subs_only:
        log(f"needs-whisper のうち{n_recheck}本が再確認の時期 → 字幕を調べ直します")
    fail_count = {f["videoId"]: int(f.get("count") or 0)
                  for f in failures if isinstance(f, dict) and f.get("videoId")}

    excluded = read_id_list(EXCLUDE)
    done = {m["videoId"] for m in manifest if isinstance(m, dict) and m.get("videoId")}
    skipped_ids = {s["videoId"] for s in skipped if isinstance(s, dict) and s.get("videoId")}
    cindex = contents_index()

    # 削除依頼(exclude.txt)は処理も掲載もしない → 既存の出力も取り下げる
    removed = 0
    for vid in list(excluded):
        f = TRANSCRIPT_DIR / f"{vid}.json"
        if f.exists():
            f.unlink()
            removed += 1
    before = len(manifest)
    manifest = [m for m in manifest if m.get("videoId") not in excluded]
    if removed or before != len(manifest):
        log(f"excluded: removed {removed} file(s), {before - len(manifest)} manifest entry(ies)")

    # 対象決定
    targets = []
    if args.video_id:
        if args.video_id in excluded:
            log(f"{args.video_id} is in scripts/exclude.txt: refuse to process")
            save_json(MANIFEST, manifest)
            return 0
        if args.video_id in done and not args.force:
            log(f"{args.video_id} already processed (use --force to redo)")
            save_json(MANIFEST, manifest)
            return 0
        targets = [args.video_id]
    else:
        for it in load_json(CONTENTS, []):
            if len(targets) >= max(args.max, 0):
                break
            if not isinstance(it, dict) or it.get("type") != "live":
                continue
            if it.get("status") == "upcoming":
                continue
            vid = it.get("videoId")
            if not vid or vid in done or vid in excluded or vid in skipped_ids:
                continue
            # 連続失敗が上限に達した動画は一旦飛ばし、他の配信を先に処理する
            # （--retry-failed で再挑戦できる）
            if not args.retry_failed and fail_count.get(vid, 0) >= args.max_failures:
                continue
            # CI(--subs-only)では「字幕が無いと判明済み」の配信は飛ばして次へ。
            # 手元PC実行（--subs-onlyなし）ではこれらが処理対象になる。
            if args.subs_only and vid in needs_ids:
                continue
            targets.append(vid)
        log(f"batch targets: {targets or 'none (up to date or all deferred)'}")

    attempted = 0
    succeeded = 0
    deferred = 0      # 字幕なしで手元PC実行に回した本数（失敗ではない）
    bot_blocked = 0   # うちボット判定によるもの
    blocked = 0       # YouTubeに拒否されて確認できなかった本数（記録は変えない）
    fail_kinds: list = []  # 全滅時にどの種類の失敗だったか集計する（bot / format / other）

    for vid in targets:
        attempted += 1
        meta = cindex.get(vid)
        if not meta:
            try:
                meta = ytdlp_meta(vid)
            except YtDlpBlocked as e:
                fail_kinds.append(e.kind)
                log(f"{vid}: metadata fetch failed ({e.kind}): {e}")
                continue
            except Exception as e:
                log(f"{vid}: metadata fetch failed: {e}")
                continue
        try:
            entry = process_one(vid, meta, args)
        except SubtitleBlocked as e:
            # 字幕の有無は不明のまま。needs-whisper にも failures にも書かず次回また調べる
            blocked += 1
            log(f"{vid}: YouTubeに拒否され確認できず: {e}")
            # 非公開の動画なども「確認できない」になるため、打ち切りはボット判定だけで数える
            bot_blocked += any(h in str(e).lower() for h in BOT_HINTS)
            if bot_blocked >= MAX_BLOCKED:
                log("このIPからは取得できないと判断し、残りは次回に回します")
                break
            continue
        except NoSubtitle as e:
            deferred += 1
            log(f"{vid}: 字幕なし → 手元PCでのWhisper処理に回します（{e}）")
            prev_checks = next(
                (int(n.get("checks") or 1) for n in needs if n.get("videoId") == vid), 0
            )
            needs = [n for n in needs if n.get("videoId") != vid]
            needs.append({
                "videoId": vid,
                "title": meta.get("title") or vid,
                "date": meta.get("date") or "",
                "durationSec": int(meta.get("durationSec") or 0),
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                # 何回空振りしたか。次の再確認までの待ち時間を決めるのに使う
                "checks": prev_checks + 1,
            })
            continue
        except SkipVideo as e:
            log(f"{vid}: skipped ({e})")
            skipped = [s for s in skipped if s.get("videoId") != vid]
            skipped.append({"videoId": vid, "reason": str(e),
                            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
            continue
        except YtDlpBlocked as e:
            fail_kinds.append(e.kind)
            n = fail_count.get(vid, 0) + 1
            fail_count[vid] = n
            log(f"{vid}: yt-dlp failed [{e.kind}] ({n}/{args.max_failures}回目): {e}")
            failures = [f for f in failures if f.get("videoId") != vid]
            failures.append({"videoId": vid, "count": n, "kind": e.kind, "reason": str(e)[:200],
                             "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
            continue
        except Exception as e:
            n = fail_count.get(vid, 0) + 1
            fail_count[vid] = n
            log(f"{vid}: FAILED ({type(e).__name__}: {e})")
            failures = [f for f in failures if f.get("videoId") != vid]
            failures.append({"videoId": vid, "count": n,
                             "reason": f"{type(e).__name__}: {e}"[:200],
                             "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
            continue
        succeeded += 1
        manifest = [m for m in manifest if m.get("videoId") != vid]
        needs = [n for n in needs if n.get("videoId") != vid]
        manifest.append(entry)
        skipped = [s for s in skipped if s.get("videoId") != vid]
        failures = [f for f in failures if f.get("videoId") != vid]

    manifest.sort(key=lambda m: (m.get("date") or ""), reverse=True)
    save_json(MANIFEST, manifest)
    save_json(SKIPPED, skipped)
    save_json(FAILURES, failures)
    save_json(NEEDS_WHISPER, needs)
    log(f"manifest={len(manifest)} videos, skipped={len(skipped)}, "
        f"failures={len(failures)}, needs-whisper={len(needs)}")
    if succeeded:
        log(f"OK: {succeeded}本を新規に文字起こししました")
    if needs and args.subs_only:
        log(f"NOTE: 字幕が無い{len(needs)}本は手元PCでの実行が必要です"
            " → python scripts/transcribe.py --max 3")

    # 【重要】対象があったのに1本も成功しなかった場合は exit 0 にしない。
    # CIがボット判定で毎回全滅していても静かに「正常終了」していたのが本来の問題だったため、
    # ここでジョブを失敗させ、GitHub Actionsの失敗通知(赤いX・既定でメール通知)で気づけるようにする。
    # 「字幕なしで見送った」だけの回は失敗ではない（CIの正常な動作）
    if blocked:
        # CIのIPが拒否されるのは直しようがなく、取得は手元PCの自動実行
        # (scripts/auto-transcribe.mjs)が担う。毎晩失敗メールを出しても対処できないので、
        # 実行結果の画面に警告を出すだけにする。
        msg = f"YouTubeに拒否され {blocked}本の字幕を確認できませんでした（字幕なしとは記録していません）"
        log(f"WARNING: {msg}")
        if os.environ.get("GITHUB_ACTIONS"):
            print(f"::warning title=字幕を取得できません::{msg}", flush=True)
    real_attempts = attempted - deferred - blocked
    if real_attempts <= 0:
        return 0
    if real_attempts > 0 and succeeded == 0:
        bot_n = fail_kinds.count("bot")
        fmt_n = fail_kinds.count("format")
        # 【想定内の失敗】"format"(No video formats found) は
        # 「字幕が無く、CIのデータセンターIPからは音声を取得できない」ケース。
        # これはYouTube側の制約で解消できないと分かっているため、
        # 毎日赤いXを出しても意味がない → 警告ログのみ出して正常終了する。
        # （この場合は手元PCで `python scripts/transcribe.py --max 3` を実行する運用）
        if fmt_n == real_attempts and args.tolerate_format_errors:
            log(f"NOTE: {real_attempts}本すべて取得できませんでした（字幕が無く、CIからは音声を"
                "ダウンロードできないため）。これは想定内なので正常終了します。"
                "この配信を文字起こししたい場合は手元PCで実行してください。")
            return 0
        # 【本当の異常】ボット判定・コード不具合・環境不備などは失敗として通知する。
        if bot_n and bot_n >= fmt_n:
            reason = "YouTubeのボット判定(Sign in to confirm you're not a bot)。Secret YT_COOKIES を設定/更新してください"
        elif fmt_n:
            reason = "動画/音声の形式を取得できない(PO Token不足の可能性)"
        else:
            reason = "取得エラー"
        log(f"ALERT: {real_attempts}本すべて失敗しました（{reason}）。"
            "このワークフローは失敗として終了します。")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
