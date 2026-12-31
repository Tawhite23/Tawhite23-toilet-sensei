# おトイレ先生.JP

YouTuber「おトイレ先生」の非公式ファンサイト。Next.js の静的サイトとして構築し、Firebase Hosting で配信しています。

## サイトの特徴

- **ホーム** — チャンネルアイコンを常時表示。配信中は自動でリングエフェクトと「LIVE」バッジが付き、そのままYouTubeの配信ページへ遷移できます。
- **カレンダー** — 過去の配信/動画投稿履歴と、今後の配信予定を月表示で確認できます。
- **ゲーム** — おトイレ先生のゲームシリーズ紹介。パッケージを押すと詳細が開きます（内容は `src/lib/games.ts`、画像は `public/games/`）。
- **プロフィール** — チャンネルの紹介、開設からの歩み、活動レポート（配信回数・配信時間・登録者数・総再生数の推移）、モデレーター/サポーターの紹介。旧 `/report/` はここへ転送します。
- **セリフ全文検索** — カレンダーページの「セリフから探す」タブで、配信アーカイブの発言を全文検索し、その秒から再生できます（完全クライアントサイド検索）。
- **Discordゲート** — Googleログイン後のみDiscordサーバーの招待リンクを表示（Firebase Auth + Firestore）。

## 技術構成

- [Next.js 14](https://nextjs.org/)（`output: export` による完全静的サイト）/ TypeScript
- Tailwind CSS / Framer Motion / Recharts
- Firebase Authentication（Googleログイン）+ Firestore（招待URLの保護読み取り）
- Firebase Hosting（デプロイ先）
- YouTube Data API v3（配信/動画データの取得）

## データの更新の仕組み

`public/data/*.json` を GitHub Actions が定期実行で更新し、リポジトリに自動コミットしています。サイトは `raw.githubusercontent.com` から直接これらのJSONを読みに行くため、**再デプロイなしで最新データが反映**されます。

| ファイル | 更新頻度 | 内容 | ワークフロー |
| --- | --- | --- | --- |
| `live.json` | 15分毎 | 配信中かどうか、登録者数/再生数(当月分) | `.github/workflows/data-live.yml` |
| `contents.json` | 6時間毎 | 動画/配信の一覧（サムネ・種別・日時など） | `.github/workflows/data-contents.yml` |
| `report.json` | 日次 | 月別の配信回数・動画本数・配信時間・登録者数・再生数の集計 | `.github/workflows/data-report.yml` |
| `wiki.json` | 日次 | WIKI「これまでの歩み」年表（登録者・再生数の桁上がりを自動追記） | `.github/workflows/data-report.yml` |
| `transcripts/*.json`, `search-index.json`, `popular.json`, `quotes.json` | 日次 | 発言の文字起こし・検索インデックス・頻出キーワード・名言集 | `.github/workflows/data-transcripts.yml` |
| `search-index.json`, `popular.json`, `quotes.json` | `transcripts/**` のpush時 | 手元PCで文字起こしをpushした直後の再集計（手動実行不要） | `.github/workflows/data-search-index.yml` |

いずれも YouTube Data API v3 のクォータ消費を抑えた低コストな実装になっています（詳細は各スクリプト冒頭のコメント参照）。文字起こしワークフローは YouTube Data API を**一切呼びません**（追加クォータ 0u）。

### リアルタイム化（`worker/`）

上の表のうち鮮度が重要なのは `live.json`（いま配信中か）と `contents.json`
（動画/配信一覧＝カレンダー）の2つです。前者は15分毎、後者は6時間毎では
追いつきません。しかも GitHub の scheduled workflow は遅延・スキップが常態なので、
`live.json` の実際の反映は**最悪35〜40分遅れ**ていました
（ブラウザ側を60秒ポーリングにしても、読む先が古いので無意味）。

日次の集計（`report.json`）や文字起こしは対象外にしています。分単位で更新する
意味が薄いか、配信後にしか作れないデータのためです。

そこでこの2つだけを Cloudflare Worker（`worker/`）に分離しています。

```
ブラウザ ──(数十秒〜数分ごと)──▶ Worker /api/live, /api/contents ──(TTLごとに1回)──▶ YouTube Data API
                                       │
                                  Cache API に載せた1本のスナップショットを全閲覧者で共有
```

**閲覧者が何人いても上流を叩く回数は変わりません。** これが「APIをリアルタイム性の
ボトルネックにしない」ための肝で、閲覧者数と API 消費が連動しない構造にしています。

| | 従来（cron） | Worker |
| --- | --- | --- |
| 配信状態の更新間隔 | 15分（実際は35〜40分遅延） | 60秒 |
| 動画/配信一覧の更新間隔 | 6時間 | 5分（直近分のみ） |
| 同時接続数 | 取得なし | 取得する |
| API消費 | 約375u/日（固定） | 約800〜1400u/日（アクセスが無ければ0u） |

`/api/contents` は数百本ある動画を毎回全件取り直すのではなく、6時間毎ワークフローが
生成する完全な一覧を「ベース」に、直近30件だけをYouTube APIで上書き・先頭追加する
**差分パッチ**方式です。新着動画・配信開始/終了はここに必ず含まれます。

- サイト側の入口は `src/lib/site.config.ts` の `liveApiBaseUrl`。
  **空文字の間は従来どおり `live.json` / `contents.json` に自動フォールバック**するので、
  未デプロイでも壊れません。
- 配信状態のポーリング制御は `src/lib/liveClient.ts` に一本化（ページ内で1本に集約 /
  localStorage 短期キャッシュ / 非表示タブでは停止 / 12時間で自動停止）。
- ポーリング間隔と緊急停止は Worker の `/api/config` がサーバ側から配ります。
  クォータが逼迫したら **サイトを再デプロイせずに** ダッシュボードの環境変数だけで絞れます。
- デプロイ手順・運用のつまみ・クォータ試算は [`worker/README.md`](worker/README.md) を参照。

`live.json` / `contents.json` の既存ワークフローはフォールバック兼 `report.json` の当月スナップショット源として
そのまま残しています（止める必要はありません）。

### 過去実績の補完（`scripts/report-backfill.json`）

公開APIの `channels.list` は「**現在の**累計登録者数/再生数」しか返さないため、日次スナップショットを
取り始める前（2026年6月以前）の月別データは本来すべて欠損になります。そこを埋めるため、
チャンネル公式のアナリティクス実績（全期間・月別）から取り込んだ値を
`scripts/report-backfill.json` に置き、`build-report.mjs` が取り込みます。

- `subscriberCount` … その月末時点の累計登録者数（月別の純増を積み上げて算出）
- `cumulativeViews` … その月末時点の累計視聴回数（月別の視聴回数を積み上げて算出）

登録者数はAPIの実測値とほぼ一致するため（2026-07末で 算出349 対 実測350）、
既存スナップショットを優先し、無い月だけ backfill で埋めます＝そのまま1本の系列として繋がります。

> ⚠️ 総再生数は**アナリティクス基準を正**とし、APIの値では上書きしません。
> アナリティクスの累計は非公開・削除済み動画の再生数も含むため、現存する公開動画のみを数える
> APIの `viewCount` とは一致しません（2026-07末時点で 138,874 対 111,260）。
> 両者が混ざる境目で見かけ上の減少が起きないよう、`build-report.mjs` が**単調増加ガード**を掛け、
> 直前の月を下回る値はその月を欠損として扱います（グラフに右肩下がりを描かせない）。
>
> このため総再生数の系列は backfill を書いた月までしか伸びません。
> **月に一度、Studioの同じ画面（アナリティクス > 詳細モード > 全期間 / 内訳=日付 / 月別）から
> 最新月の累計を `cumulativeViews` に追記**すれば系列が伸びます。登録者数は追記不要です。

WIKI「これまでの歩み」もこの補完データを入力にしているため、過去の
「登録者100人/200人/300人 達成」「総再生数1万/10万回 達成」といったマイルストーンが
自動で年表に載ります（到達日が特定できないものは `approx` 付き＝おおよその日付として表示）。

## WIKI「これまでの歩み」の自動更新

プロフィールページのWIKIセクションは `public/data/wiki.json` を読んで描画します。
このファイルは `scripts/build-wiki.mjs` が **日次で自動生成**します（YouTube Data API は呼ばないので追加クォータ 0u）。

**自動で追記されるもの**

| 種類 | 内容 | 判定方法 |
| --- | --- | --- |
| マイルストーン | 「チャンネル登録者 400人 達成」「総再生数 20万回 達成」など | 最上位桁が繰り上がった時点。刻み幅は `10^floor(log10(n))`（339人なら100刻み、11万回なら10万刻み） |
| 現存最古の記録 | 「現存する最も古い配信」「現存する最も古い参加型マイクラ配信」「現存する最も古い動画投稿」 | `contents.json` の最古エントリ。タイトルの `#N` から「#1〜#(N-1)は非公開または削除済み」と注記 |
| 現在 | 年表の最下部に常駐。いまの登録者数と総再生数 | `report.json` の最新スナップショット |

**手で書く確定イベント**は `scripts/wiki-fixed.json` に追記します（チャンネル開設日など、データから導けないもの）。

```jsonc
[
  { "id": "channel-open", "date": "2014-12-20", "event": "チャンネル開設", "detail": "..." }
]
```

一度記録したマイルストーンは日付・文面ごと保持されるため、後から履歴が書き換わることはありません。
初回実行時に「すでに達成済み」だったぶんは到達日が不明なため、`2026年7月ごろ` のようにおおよその表記になります。

```bash
npm run build:wiki      # 手元で生成/確認する場合
```

なお `src/lib/site.config.ts` の `wikiHistory` は `wiki.json` が読めなかった場合のフォールバックです。

## リスナー名鑑

> **表示は廃止しました（2026-12-26）。** 名鑑・ランキング・日報・どこリス？の画面はサイトから外し、
> `listeners.json` と `overlap.json` も削除しました。
> Worker の `/api/listeners/profiles`、D1 の `listener_ids`、`npm run sync-listeners` も撤去済みです。
> 以下は、残してある集計スクリプトの記録です（撤去した部分の説明も当時のまま残しています）。

レポートページ（`/report/`）の「名鑑 / ランキング / 日報」タブです。配信アーカイブの公開チャット
（チャットリプレイ）を集計した `public/data/listeners.json` を読んで表示します。

| タブ | URL | 内容 |
| --- | --- | --- |
| 名鑑 | `/report/?tab=listeners` | リスナーごとの、この1年の出席カレンダー（1日1マス。GitHubの草と同じ並びで、コメントが多い日ほど濃い）。左下の称号を押すとアイコン付きの説明が開く。名前検索と並べ替え |
| ランキング | `/report/?tab=ranking` | シーズン（春3〜5月・夏6〜8月・秋9〜11月・冬12〜2月）ごと・全期間の上位10人 |
| 日報 | `/report/?tab=daily` | 配信ごとに、どんな回だったか（一言の説明・タグ・先生のひとこと）、誰のコメントが多かったか、初めて来た人、来た人の一覧 |

- 「出席」＝その配信で1回以上コメントした、という意味です（見ているだけの人は数えられません）。
- 名前を押すとその人の記録が開き、`?l=<キー>` 付きのURLで共有できます。
  「自分の記録に登録」を押すと、その端末のブラウザ（localStorage）に覚えて名鑑タブの一番上に出します。
- 日報の「先生のひとこと」は名言集（`quotes.json`）から、その回の点数の高い発言を集計時に拾っています。
  文字起こしがまだの回には出ません（文字起こしが進んだあとに集計し直すと入ります）。
- シーズン別の順位・称号・配信のタグ・「よく同じ配信にいる人」はブラウザ側（`src/lib/listeners.ts`）で計算します。
  見せ方を変えるだけなら集計し直す必要はありません。

### どこリス？（リスナーかぶり。`/report/?tab=overlap`）

配信でコメントした人が、ほかのどの配信者のところにいるかを**人数だけ**で出すタブです
（`public/data/overlap.json`）。誰がどこにいたかはデータに入れていません。
`MIN_PEOPLE`（既定3人）未満のチャンネルは載せません（「常連だけ」に絞ったときも同じ下限）。

| 切り替え | 数えているもの | 調べられる範囲 |
| --- | --- | --- |
| コメントした配信者 | この7日間に、ほかの配信者のライブ配信でもコメントしていた人数 | 候補にした配信者だけ（下記）。コメントの多い配信は45秒で打ち切るので最初のほうだけ |
| 登録チャンネル | そのチャンネルも登録している人数 | YouTubeで登録チャンネルを公開している人だけ（全体の1〜2割） |

YouTube には「この人がどこでコメントしたか」を人から引く方法が無いので、こちらで配信者の候補を決めて
チャットを見に行きます。候補は次の3つです（`scripts/crawl-comment-overlap.py`）。

1. リスナー本人のチャンネル（コメントした全員ぶん）
2. YouTube検索で見つかった、今週の配信といま配信中のチャンネル（`SEARCHES` の検索語ごとに100件）
3. リスナーの登録先で人数の多いチャンネル（補助）

候補に入っていない配信者は出てきません。検索語が「参加型」「マイクラ」など近いジャンル中心なので、
同じジャンルの配信者が出やすい点に注意してください。足したい配信者は `--add <チャンネルID>` で入れられます。

更新は手元PCで行います（全部で3〜4時間。週1回が目安）。

```powershell
python scripts/crawl-comment-overlap.py
```

終わったら、チャンネル名・アイコンと登録先を調べる道具を起動して集計します。YouTube API のキーを
手元に置かないよう、Worker に登録済みのキーを `wrangler dev --remote` 経由で使います
（`worker/tools/subs.ts`。本番にはデプロイしない道具です）。

```powershell
cd worker
npx.cmd wrangler dev tools/subs.ts --remote --port 8799 --ip 127.0.0.1
```

別のターミナルで:

```powershell
python scripts/build-overlap.py
```

見て回った結果（誰がどこにいたかを含む）はチャットの置き場所に `_comment_overlap.json` / `_subs.json`
として残ります。公開するのは `public/data/overlap.json` だけです。

### 配信の一言（`scripts/stream-summaries.json`）

日報の各配信に出す「どんな回だったか」の一言です。`{ "動画ID": "一言" }` の形で人が書きます
（最初の約500本は、タイトルと文字起こしをもとにまとめて書いたものです。違っていたら直してください）。
`npm run build:listeners` を実行すると、一言がまだ無い配信の一覧が最後に出るので、
そこに足してもう一度実行します。無い回は一言なしで表示されるだけで、エラーにはなりません。

### 名前とアイコンを最新に保つ（Cloudflare Worker）

`listeners.json` の名前とアイコンは集計したときのものです。リスナーが変えても追いつけるよう、
Worker の `/api/listeners/profiles` が YouTube から最新の値を取り、ページ側で上書きします
（配信状態の `/api/live` と同じ考え方。全閲覧者で1本のキャッシュを共有し、既定6時間に1回・1回4u程度）。

- チャンネルIDは公開しないため、「キー → チャンネルID」の対応は D1 の `listener_ids` テーブルにだけ置きます。
  Worker はキー・名前・アイコンだけを返します（`worker/src/listeners.ts`）。
- 対応表は `npm run build:listeners` が `out/listeners/listener-ids.sql`（gitignore済み）に書き出します。
  名鑑に載る人が増えたら、次で D1 に反映します（`wrangler login` 済みのPCで）。

  ```bash
  npm run sync-listeners
  ```

- 初回だけ Worker の再デプロイが必要です（`cd worker && npm run deploy`）。
- Worker が未デプロイ・停止中でも、ページは `listeners.json` の値でそのまま表示されます。

### データの更新（手元PCで実行）

```bash
pip install -r scripts/requirements.txt   # yt-dlp
npm run build:listeners                   # 未取得の配信のチャットを取得 → 集計 → public/data/listeners.json
```

`contents.json` に載っている配信アーカイブのうち、まだチャットを持っていないものだけを yt-dlp で取得します
（動画本体は落としません）。生成された `public/data/listeners.json` **だけ**をコミットして push すれば、
ほかのデータと同じく再デプロイなしでサイトに反映されます（pre-commit フックを入れている場合は
`npm run unprotect-data` → コミット → `npm run protect-data`）。

CI（GitHub Actions）では動かしていません。チャットの生データ（合計数百MB）と非表示リストを
公開リポジトリに置かないためです。

### 公開する範囲と、手元にだけ置くもの

| 項目 | 扱い |
| --- | --- |
| チャンネルID | **出力しない**。URL用のキーはソルト付きハッシュ（キーからチャンネルIDを逆引きできない） |
| 表示名・アイコン | 最後にコメントしたときの名前とYouTubeのアイコンを載せる（アイコンは YouTube の画像を直接読み込む。変更・削除されたら頭文字の表示になる） |
| コメントの本文 | 載せない |
| 出席が少ない人 | `MIN_ATTEND`（既定3回）未満の人は名鑑・ランキングに載せない（配信ごとの人数には数える） |
| 載せない配信 | `scripts/exclude.txt` の配信 |

手元専用の設定は `scripts/listeners.local.json`（gitignore済み・初回実行時に自動作成）に置きます。

```jsonc
{
  "chatDir": ".listener-chat",                          // チャットの生データの置き場所
  "hiddenFile": "scripts/listeners-hidden.local.txt",   // 非表示にする人（1行に1人。チャンネルID か 表示名）
  "salt": "…"                                           // キーのソルト
}
```

- **非表示の申請があったら**: `hiddenFile` にその人の表示名（例: `@name-x1y`）を1行足して
  `npm run build:listeners` を実行し、`listeners.json` をコミットします。
  申請の窓口の案内文は `src/lib/site.config.ts` の `listenerOptOut` です。
- **`salt` は消さない・変えない**: 変わると全員のキーが変わり、共有済みのURLと「自分の記録」の登録が外れます。
  PCを移すときは `scripts/listeners.local.json` ごと持っていってください。

## セリフ全文検索

配信アーカイブの発言を検索し、該当の秒から再生できる機能です。サーバーは使わず、ブラウザ上で [MiniSearch](https://github.com/lucaong/minisearch) による全文検索を行います（月額コストゼロを維持）。

### データの流れ

```
data-transcripts.yml（1日1回 / 手動実行）
  1. scripts/transcribe.py        contents.json の未処理アーカイブを最大2本
                                  → yt-dlpで字幕取得（無ければWhisper）→ セリフへ整形
                                  → public/data/transcripts/<videoId>.json, manifest.json
  2. scripts/build-search-index.mjs  全セリフ → MiniSearch書き出し（本文は含めない）
                                  → public/data/search-index.json
  3. scripts/build-popular.mjs    scripts/catchphrases.json の言葉を数える
                                  → public/data/popular.json
  4. public/data/** のみコミット（deploy.yml は起動しない = 再デプロイ不要）
```

フロントは「セリフから探す」タブを開いたときに初めて `manifest.json` と `search-index.json` を取得します。検索結果の本文は、ヒットした配信の `transcripts/<videoId>.json` を遅延取得して表示します（インデックスの肥大化を防ぐため、インデックスには本文を入れていません）。

### 生成されるファイル

| ファイル | 内容 |
| --- | --- |
| `public/data/transcripts/<videoId>.json` | `{ videoId, title, date, durationSec, source, generatedAt, segments: [{ id, start, end, text, yomi? }] }` |
| `public/data/transcripts/manifest.json` | 文字起こし済み配信の一覧（`videoId` / `title` / `date` / `thumbnail` / `durationSec` / `segmentCount` / `source`） |
| `public/data/transcripts/skipped.json` | 長すぎる等の理由で処理を諦めた動画（毎日リトライしないための記録） |
| `public/data/transcripts/failures.json` | 取得に失敗した動画と連続失敗回数（3回でバッチ対象から一旦外れます） |
| `public/data/transcripts/needs-whisper.json` | 字幕が無くCIでは処理できない動画（手元PCでの実行待ちリスト） |
| `public/data/search-index.json` | MiniSearchの書き出しインデックス。セグメント総数が12万を超えると `search-index-<年>.json` に自動分割 |
| `public/data/popular.json` | キーワード検索のチップ。載せる言葉は `scripts/catchphrases.json` で決める（頻度の自動集計はしない） |
| `public/data/quotes.json` | 名言集。載せる発言は `scripts/meigen.json` で選び、配信内の秒数だけ文字起こしから自動で付ける |

### ローカルでの実行方法

```bash
# 依存（Python 3.11+ / ffmpeg / Node 20+ が必要）
pip install -r scripts/requirements.txt   # yt-dlp[default] = EJSスクリプト同梱
sudo apt-get install -y ffmpeg      # macOS: brew install ffmpeg / Windows: winget install Gyan.FFmpeg
npm ci

# 未処理アーカイブを2本まで文字起こし（字幕優先 → 無ければWhisper）
python scripts/transcribe.py --max 2

# 1本だけ処理 / 再処理
python scripts/transcribe.py --video-id XXXXXXXXXXX
python scripts/transcribe.py --video-id XXXXXXXXXXX --force

# Whisperのモデル・長さ上限を変える（既定: medium / 4時間超はスキップ。30分ごとに途中保存され、中断しても続きから再開）
python scripts/transcribe.py --video-id XXXXXXXXXXX --whisper-model small --max-audio-hours 0
```

**コミットするのは `public/data/transcripts` フォルダだけにする。**

```bash
git add public/data/transcripts
git commit -m "chore(data): add transcripts (local whisper)"
git pull --rebase
git push
```

`popular.json` / `search-index.json` / `quotes.json`（集計ファイル）は**手元では生成もコミットもしない**。
push すると `update-search-index` ワークフロー（`.github/workflows/data-search-index.yml`）が
**自動で起動**し、最新の `transcripts/` から集計ファイルを作り直してコミットしてくれる。
手動実行は不要（`git push` したら数分待つだけ）。

> `transcripts/**` への push だけをトリガーにしている。集計ファイルをコミットするのはCI自身だが、
> GITHUB_TOKEN による push はワークフローを起動しない仕様なので無限ループしない。
> `deploy.yml` は `paths-ignore: public/data/**` なので再デプロイも走らない。

こうする理由: 以前は手元PCでも `npm run build:search` を実行してこの3ファイルをコミットしていたため、
CIも同じファイルを別タイミングで再生成・コミットしてしまい、`git pull` のたびに毎回コンフリクトが起きていた。
集計ファイルの書き込みをCI側だけに一本化することで、このコンフリクトはもう起きなくなる。

（手元でプレビューだけしたい場合は `npm run build:search` を実行してもよいが、その場合も
`git add public/data/transcripts` だけをステージし、集計ファイル側の変更は `git checkout -- public/data/popular.json public/data/search-index*.json public/data/quotes.json` で元に戻してからコミットすること。）

### GitHub Actions からの手動実行

`Actions` → `update-transcripts` → `Run workflow` で以下を指定できます。

| 入力 | 説明 |
| --- | --- |
| `videoId` | この1本だけ処理する（空ならcronと同じバッチ処理） |
| `force` | 既に処理済みでも再処理する |
| `whisperModel` | 字幕が無い場合のWhisperモデル（`tiny`/`base`/`small`/`medium`） |
| `retryFailed` | 連続失敗で後回しにした動画も再挑戦する |

### "Requested format is not available" が出る場合（JSチャレンジ / EJS）

yt-dlp は YouTube の JavaScript チャレンジ（署名・n challenge）を解くために、**外部のJSランタイムと解決スクリプト**を必要とします。これが揃っていないと「利用可能な形式がない」状態になり、`Requested format is not available` で失敗します。必要なものは2つです。

1. **解決スクリプト（yt-dlp-ejs）**: `pip install -U "yt-dlp[default]"` のように `[default]` を付けてインストールすると同梱されます（`scripts/requirements.txt` は対応済み）。
2. **JSランタイム**: Node 20+ または Deno が PATH にあること。スクリプトは自動で `--js-runtimes node` を付けます（`YTDLP_JS_RUNTIME=deno` で変更可）。Node はこのプロジェクトの開発にもともと必要なので、通常は追加作業は不要です。

なお字幕だけを取る場合は形式の有無と無関係なため、`--ignore-no-formats-error` を付けて字幕取得は成功するようにしています（Whisperにフォールバックする=音声DLが必要な場合のみJSランタイムが必須）。

参考: [yt-dlp Wiki: EJS](https://github.com/yt-dlp/yt-dlp/wiki/EJS)

### 運用の実態（重要）

**字幕の取得は手元PCの自動実行が担います。** GitHub Actions のIPはYouTubeにほぼ常に拒否されるためです（2026年7〜12月の158回・延べ1,488本の確認で、取れたのは2本）。

| 役割 | 動く場所 |
| --- | --- |
| 字幕の取得 → push | 手元PC（毎日9時。PCが切れていれば次に使えるとき） |
| キーワード・名言集の再集計 | GitHub Actions（字幕のpushで自動起動） |
| 検索DB(D1)への反映 | GitHub Actions（毎晩） |
| 字幕が無い配信のWhisper処理 | 手元PCで手動（下記） |

```bash
node scripts/auto-transcribe.mjs --install     # 自動実行を登録
node scripts/auto-transcribe.mjs               # いますぐ1回実行
node scripts/auto-transcribe.mjs --uninstall   # 解除
```

作業は専用のコピー（`~/yt-wiki/auto-transcribe`）の中だけで行うので、開発中の変更には影響しません。記録は同フォルダの `.git/auto-transcribe.log` に残ります。

毎晩のCIも `--subs-only` で取得を試しますが、拒否されたら実行結果に警告を出すだけで、失敗メールは出しません。**「字幕が無い」と「拒否されて確認できない」は区別しており**、`needs-whisper.json` に入るのは前者だけです。

`needs-whisper.json` に溜まった配信を文字起こししたいときは、手元PCで以下を実行してコミットします（`--subs-only` を付けないので、字幕なしはWhisperで処理されます）。

```bat
python scripts/transcribe.py --max 3
npm run build:search
```

なお、手元とCIの両方が `public/data` の生成物をコミットするため、手元で作業する際は**先に `git pull` してから**実行するとコンフリクトを避けられます。もしコンフリクトしたら、生成物（`search-index.json` / `popular.json` / `quotes.json`）は手で直さず、どちらかを選んでマージを完了させたあと `npm run build:search` で作り直すのが確実です。

### "No video formats found!" が出る場合（PO Token）

字幕が無い配信はWhisperのために音声そのものをダウンロードする必要があり、これはEJS対応だけでは足りず、YouTubeが要求する**PO Token**（正規のアクセスであることを証明するトークン）が必要になることがあります。特に字幕が無い配信でよく発生します（字幕がある配信はこの問題の影響を受けません）。

対策として [bgutil-ytdlp-pot-provider](https://github.com/Brainicism/bgutil-ytdlp-pot-provider) を導入しています。`scripts/requirements.txt` でPythonプラグイン本体を、`scripts/setup-pot.sh`（Windowsは `scripts/setup-pot.ps1`）でトークン生成用のNode.jsスクリプトをセットアップします。ワークフローでは自動実行されるため、通常は何もしなくて大丈夫です。

ローカルで字幕なし配信を処理したい場合は、初回のみ以下を実行してください（Node.js 20+ が必要）。

```bat
pip install -r scripts\requirements.txt
powershell -ExecutionPolicy Bypass -File scripts\setup-pot.ps1
```

**注意点**: このプロバイダはYouTube側の内部実装を利用してトークンを生成する仕組みのため、YouTubeの仕様変更によって将来また動かなくなる可能性があります。その場合もこのプロジェクトの設計上、失敗時はワークフローが失敗として通知されるので気づけます。気づいたら `pip install -U bgutil-ytdlp-pot-provider` と `scripts/setup-pot.sh`（or `.ps1`）の再実行、または本Wikiの更新を確認してください。

参考: [yt-dlp Wiki: PO Token Guide](https://github.com/yt-dlp/yt-dlp/wiki/PO-Token-Guide)

### YouTubeのボット判定（"Sign in to confirm you're not a bot"）への対処

GitHub Actions のIPアドレスはデータセンター帯のため、YouTubeからボットとみなされて
字幕取得・音声ダウンロードがどちらも拒否されることがあります。スクリプトは次の順で回避を試みます。

1. **player_client の切替**（自動・設定不要）: `android_vr` → `tv` → `mweb` → `web_safari` → `default` の順に試行。環境変数 `YTDLP_PLAYER_CLIENTS` で順序を上書きできます（例: `YTDLP_PLAYER_CLIENTS=tv,default`）。
2. **yt-dlp の自動更新**: 回避策は頻繁に更新されるため、ワークフローは毎回 `pip install -U yt-dlp` を実行します。
3. **Cookie を渡す**（任意・CIの成功率を上げたい場合）: GitHub の Secret `YT_COOKIES` に Netscape形式 `cookies.txt` の中身を貼っておくと、Cookie付きで取得を試みます。手順は下記「Cookieの設定手順」を参照してください。
4. **それでも通らない場合は手元PCで実行**（最も確実）: 家庭用回線からは通常ブロックされません。

### Cookieの設定手順（YT_COOKIES）

**必ずサブ垢（普段使いではない捨ててもいいGoogleアカウント）を新規に作って使ってください。** データセンターのIP(GitHub Actions)からアクセスするとYouTube側にアカウント制限をかけられるリスクがあるためです。メインアカウントは使わないでください。

1. **サブ垢を作る**: [https://accounts.google.com/signup](https://accounts.google.com/signup) から新規にGoogleアカウントを作成します。
2. **そのアカウントでブラウザにログインする**: ChromeやEdgeで一度ログアウトし、作成したサブ垢でログインし直します（もしくはブラウザのプロファイル機能で別プロファイルとしてログイン）。[https://www.youtube.com](https://www.youtube.com) を開いて、ログインできていることを確認してください。
3. **手元PCで cookies.txt を書き出す**: `scripts/requirements.txt` の yt-dlp が入った状態で、CMDから以下を実行します（`chrome` の部分は使っているブラウザに合わせて `edge` / `firefox` などに変更可）。ブラウザは一旦閉じてから実行してください（開いたままだとCookieファイルがロックされ失敗することがあります）。

   ```bat
   cd C:\Users\user\yt-wiki\Tawhite23-toilet-sensei
   python -m yt_dlp --cookies-from-browser chrome --cookies cookies.txt --skip-download "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
   ```

   成功すると、フォルダ内に `cookies.txt` というファイルができます。
4. **GitHubにSecretとして登録する**:
   - ブラウザで `https://github.com/Tawhite23/Tawhite23-toilet-sensei/settings/secrets/actions` を開く
   - 「New repository secret」をクリック
   - Name: `YT_COOKIES`
   - Secret: `cookies.txt` の中身をテキストエディタで開き、**全文をそのままコピペ**
   - 「Add secret」で保存
5. **ローカルの cookies.txt を削除する**: ログイン情報を含むファイルなので、Secretに登録したら手元のファイルは削除し、絶対にコミットしないでください（`.gitignore` には含まれていますが念のため）。

   ```bat
   del cookies.txt
   ```

6. **動作確認**: GitHubの `Actions` タブ → `update-transcripts` → `Run workflow` を手動実行し、成功するか確認します。

**Cookieはいずれ期限切れになります。** その時はまた `update-transcripts` が失敗（今回の修正で赤い✕が出るようになっています）するので、気づいたら1〜5の手順をやり直してSecretを更新してください。

```bash
python scripts/transcribe.py --max 3          # 未処理を3本処理
npm run build:search                          # インデックス再生成
git add public/data && git commit -m "chore(data): add transcripts" && git push
```

連続3回失敗した動画は `failures.json` に記録され、いったんバッチ対象から外れて他の配信の処理が進みます。再挑戦させたい場合は手動実行で `retryFailed` にチェックを入れてください。

### 運用メモ

- **掲載を止めたい配信**: `scripts/exclude.txt` に `videoId` を1行追記して `update-transcripts` を手動実行すると、`transcripts/<id>.json` と `manifest.json` のエントリが削除され、検索インデックスからも消えます（以後、処理対象にもなりません）。
- **キーワードの調整**: `scripts/catchphrases.json` を編集してpushすると自動で反映されます。
- **名言の追加・削除**: `scripts/meigen.json` の `items` に `{ "theme", "text", "videoId" }` を足す（消す）だけです。秒数は自動で付き、違うときは `"start": 秒` で上書きできます。
- **処理時間**: 字幕が取得できる配信は数十秒で完了します。字幕が無くWhisperにフォールバックする場合はCPU実行のため長時間かかるため、1実行あたり最大2本、4時間を超える配信は自動スキップ（`skipped.json` に記録）としています。長尺を処理したい場合は手元PCで `--max-audio-hours 0` を付けて実行し、生成された `public/data/transcripts/` をコミットするのが確実です。
- **音声ファイル**はワークフロー内の一時ディレクトリに置き、処理後に必ず破棄します（リポジトリにはコミットされません）。

## ローカル開発

```bash
npm ci
npm run dev       # http://localhost:3000
```

データ取得スクリプトを手元で動かす場合は環境変数が必要です。

```bash
export YT_API_KEY=xxxxx        # YouTube Data API v3 のAPIキー
export YT_CHANNEL_ID=xxxxx     # 対象チャンネルID

npm run fetch:live       # public/data/live.json を更新
npm run fetch:contents   # public/data/contents.json を更新
npm run build:report     # public/data/report.json を更新
```

セリフ文字起こし（`npm run transcribe` / `npm run build:search`）はAPIキー不要です。詳細は後述の「セリフ全文検索」を参照してください。

本番ビルド（静的書き出し）にはFirebaseの公開設定値（秘匿情報ではありません）も必要です。

```bash
export NEXT_PUBLIC_FB_API_KEY=xxxxx
export NEXT_PUBLIC_FB_AUTH_DOMAIN=xxxxx
export NEXT_PUBLIC_FB_PROJECT_ID=xxxxx
export NEXT_PUBLIC_FB_APP_ID=xxxxx

npm run build   # out/ に静的サイトを出力
```

### GitHub Desktopで public/data を誤って上書きコミットしないために

`public/data/**/*.json`（live.json / contents.json / report.json / wiki.json /
search-index*.json / popular.json / quotes.json / transcripts/*）は、GitHub Actions の
bot が定期的に取得・生成して直接 `main` にコミットしています。本番サイトも
`raw.githubusercontent.com/.../main/public/data/...` を直接読みに行くため
（`site.config.ts` の `dataBaseUrl`）、これらのファイルは「常に bot が持っている最新版が正」です。

手元で `fetch:live` / `fetch:contents` / `build:report` / `build:search` などを試したり、
単に bot の最新コミットを pull し忘れていたりすると、ローカルの `public/data` が
古い/ズレた状態になります。この状態で GitHub Desktop の「変更をすべて選択してコミット」を
使うと、無関係な変更のついでにこの古いデータもコミット＆pushしてしまい、
本番データが古い内容で上書きされることがあります。

これを防ぐため、git の pre-commit フック（`scripts/hooks/pre-commit`）を使います。
`public/data` 配下のファイルが含まれた状態でコミットしようとすると、**コミット自体が
理由付きで失敗**します（GitHub Desktopでは赤いエラーダイアログとしてそのメッセージが
表示されます）。含めたくない場合は、GitHub Desktopの変更一覧でそのファイルの
チェックを外してから、もう一度コミットしてください。
（以前はコミットから静かに除外する方式でしたが、GUIだと「コミットしてもファイルが
消えない」と分かりにくかったため、明示的に失敗して理由を表示する方式に変更しました。）

クローン後、開発者本人のローカル環境で一度だけ次を実行してください
（`.git/hooks` はクローンごとのローカル設定で git 管理外のため、手動でのインストールが必要です）。

```bash
npm run protect-data
```

> ⚠️ **`npm install`/`npm ci` に自動連動させてはいけません。** GitHub Actions の
> ワークフローも `npm ci` を実行するため、そこでこのフックまで入ってしまうと、
> bot 自身が `public/data` を更新するコミットまでこのフックが誤ってステージから
> 外してしまい、bot のコミットが空になって以降の `pull --rebase` が
> 「unstaged changes」で失敗し続ける、という障害が実際に一度発生しました。
> （フック自身にも `CI`/`GITHUB_ACTIONS` 環境変数を見て CI では即 no-op にする
> 保険を入れてありますが、そもそも CI では走らせない構成にしています。）
>
> 以前は `git update-index --skip-worktree` で保護していましたが、それだと
> **bot の新しいコミットを pull するたびに「ローカルの変更が上書きされます」と
> pull 自体がブロックされる**副作用がありました。今の pre-commit フック方式は
> commit 時にだけ効くため、pull は普段どおり通ります。もし過去に
> `skip-worktree` を設定していて pull がブロックされる場合は、次を実行してから
> 改めて pull してください。
>
> ```bash
> git update-index --no-skip-worktree $(git ls-files public/data)
> ```

`public/data` を手元で意図的に更新してコミットしたいときだけ、フックを一時的に外せます。

```bash
npm run unprotect-data   # フックを外す
# ...編集・コミット...
npm run protect-data     # フックを入れ直す
```

## GitHub Actions に設定が必要な値

| 種別 | 名前 | 用途 |
| --- | --- | --- |
| Secret | `YT_API_KEY` | YouTube Data API v3 キー |
| Variable | `YT_CHANNEL_ID` | 対象チャンネルID |
| Variable | `NEXT_PUBLIC_FB_API_KEY` / `NEXT_PUBLIC_FB_AUTH_DOMAIN` / `NEXT_PUBLIC_FB_PROJECT_ID` / `NEXT_PUBLIC_FB_APP_ID` | Firebase Web設定（ビルド時に埋め込み） |
| Secret | `FIREBASE_SERVICE_ACCOUNT` / `FIREBASE_SERVICE_ACCOUNT_OTOIRESENSEI_PJ` | Firebase Hosting へのデプロイ用サービスアカウント |

## デプロイ

`main` ブランチへのpush（`public/data/**` の更新は除く）で `deploy.yml` が自動的にビルド・Firebase Hostingへデプロイします。データJSONの15分毎の更新だけでは再デプロイは走らず、サイト側が直接GitHubの生データを参照して最新表示に更新されます。
