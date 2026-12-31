// 新しい配信の字幕を、このPCから毎日自動で取り込む。
//
// ■ なぜPCで動かすのか
//   YouTube は GitHub Actions のIPをほぼ常に拒否する（158回・延べ1,488本を確認して成功2本）。
//   同じ処理でも家庭用の回線からは普通に取れるため、取得だけをこのPCで行う。
//   push 後の集計(popular/quotes)と検索DBへの反映は、これまでどおり GitHub Actions が行う。
//
// ■ 作業フォルダには触らない
//   専用のコピー(CLONE)を作り、git 操作はすべてその中だけで行う。
//   開発中の変更を巻き込んだり消したりしないため。
//
// 使い方:
//   node scripts/auto-transcribe.mjs --install     専用コピーを作り、毎日の自動実行を登録
//   node scripts/auto-transcribe.mjs --uninstall   自動実行を解除（専用コピーは残る）
//   node scripts/auto-transcribe.mjs               いますぐ1回実行
//   node scripts/auto-transcribe.mjs --no-push     取得だけ試す（pushしない）
import { spawnSync } from "node:child_process"
import { appendFileSync, existsSync } from "node:fs"
import os from "node:os"
import path from "node:path"

const REPO =
  process.env.AUTO_TRANSCRIBE_REPO ?? "https://github.com/Tawhite23/Tawhite23-toilet-sensei.git"
const CLONE =
  process.env.AUTO_TRANSCRIBE_DIR ?? path.join(os.homedir(), "yt-wiki", "auto-transcribe")
const LOG = path.join(CLONE, ".git", "auto-transcribe.log")
const PY = path.join(CLONE, ".venv", "Scripts", "python.exe")
const TASK = "otoile-auto-transcribe"
const DAILY_AT = "09:00"
const MAX_PER_RUN = 20

const has = (f) => process.argv.includes(f)

function log(msg) {
  const line = `${new Date().toLocaleString("ja-JP")} ${msg}`
  console.log(line)
  if (existsSync(path.dirname(LOG))) appendFileSync(LOG, line + "\n")
}

function run(cmd, args, { cwd = CLONE, allowFail = false, timeoutMin = 10 } = {}) {
  const r = spawnSync(cmd, args, {
    cwd,
    encoding: "utf8",
    timeout: timeoutMin * 60_000,
    windowsHide: true,
    env: { ...process.env, PYTHONIOENCODING: "utf-8", GIT_TERMINAL_PROMPT: "0" },
  })
  if (r.status !== 0 && !allowFail) {
    const detail = (r.error?.message ?? r.stderr ?? "").trim().slice(-600)
    throw new Error(`${path.basename(cmd)} ${args.slice(0, 3).join(" ")} が失敗: ${detail}`)
  }
  return r
}
const git = (...args) => run("git", args)

function prepare() {
  if (!existsSync(path.join(CLONE, ".git"))) {
    console.log(`専用コピーを作成しています: ${CLONE}`)
    run("git", ["clone", "--depth", "1", REPO, CLONE], { cwd: os.homedir(), timeoutMin: 20 })
  }
  if (!existsSync(PY)) {
    run("python", ["-m", "venv", path.join(CLONE, ".venv")])
  }
}

function sync() {
  prepare()
  // 専用コピーなので、前回の途中経過は捨てて常に最新から始めてよい
  git("fetch", "--depth", "1", "origin", "main")
  git("reset", "--hard", "origin/main")
  // YouTube側の変更に追従するため yt-dlp は毎回最新にする。更新に失敗しても手元の版で続ける
  const up = run(PY, ["-m", "pip", "install", "-q", "-U", "yt-dlp[default]", "pykakasi"], {
    allowFail: true,
  })
  if (up.status !== 0) log("yt-dlp の更新に失敗したため、入っている版で続けます")

  const t = run(
    PY,
    ["scripts/transcribe.py", "--subs-only", "--max", String(MAX_PER_RUN)],
    { allowFail: true, timeoutMin: 60 }
  )
  for (const l of (t.stdout ?? "").split("\n")) if (l.trim()) log(l.trim())
  // 一部が失敗しても、取れたぶんは反映する
  if (t.status !== 0) log(`transcribe.py 終了コード ${t.status}: ${(t.stderr ?? "").trim().slice(-400)}`)

  git("add", "public/data/transcripts")
  const added = git("diff", "--cached", "--name-only", "--diff-filter=A").stdout.trim()
  if (!added) {
    // 記録ファイルだけの変化は、毎日コミットするほどの意味が無いので捨てる
    log("新しい字幕はありませんでした")
    return
  }
  const n = added.split("\n").length
  if (has("--no-push")) {
    log(`${n}本を取得（--no-push のため送信しません）`)
    return
  }
  git("commit", "-q", "-m", `chore(data): 配信${n}本の字幕を追加`)
  // 取得中に別の更新が入っていたら取り込む。重なったら次回の実行に任せる
  if (run("git", ["push", "-q", "origin", "HEAD:main"], { allowFail: true }).status !== 0) {
    git("fetch", "--depth", "50", "origin", "main")
    git("rebase", "origin/main")
    git("push", "-q", "origin", "HEAD:main")
  }
  log(`${n}本を追加して送信しました`)
}

function powershell(script) {
  return run("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", script], {
    cwd: os.homedir(),
  })
}

if (has("--install")) {
  prepare()
  // conhost --headless: 実行のたびに黒い画面が出ないようにする
  // StartWhenAvailable: 時刻にPCが切れていたら、次に使えるときに実行する
  const target = path.join(CLONE, "scripts", "auto-transcribe.mjs")
  powershell(`
    $ErrorActionPreference = 'Stop'
    $a = New-ScheduledTaskAction -Execute 'conhost.exe' -Argument '--headless "${process.execPath}" "${target}"'
    $t = New-ScheduledTaskTrigger -Daily -At '${DAILY_AT}'
    $s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RunOnlyIfNetworkAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 2)
    Register-ScheduledTask -TaskName '${TASK}' -Action $a -Trigger $t -Settings $s -Force | Out-Null
  `)
  console.log(`登録しました: 毎日 ${DAILY_AT}（記録: ${LOG}）`)
} else if (has("--uninstall")) {
  powershell(`Unregister-ScheduledTask -TaskName '${TASK}' -Confirm:$false`)
  console.log("自動実行を解除しました")
} else {
  try {
    sync()
  } catch (e) {
    log(`失敗: ${e.message}`)
    process.exit(1)
  }
}
