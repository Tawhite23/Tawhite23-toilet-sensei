// popular.json 生成（キーワード検索のチップ「先生のキーワード」）
//
// 以前は全セリフの頻度上位を機械的に並べていたが、「マジで」「やって」のような
// 誰でも使う言葉と、字幕に混ざったゲーム音声（「シールドを」「敵がいる」等）ばかりになった。
// 出現回数は「先生らしさ」を表さないので、載せる言葉は scripts/catchphrases.json で人が決め、
// このスクリプトは回数を数えて、一度も出てこない言葉を外すだけにしている。
//
// variants: 数えるときの表記ゆれ。 query: 押したときの検索語（既定は text）。
// 検索は2文字単位の索引なので、1文字の言葉は query を2文字以上にしないとヒットしない。
//
// 実行: node scripts/build-popular.mjs
import { readFile, writeFile, readdir } from "node:fs/promises"
import path from "node:path"

const ROOT = path.resolve(import.meta.dirname, "..")
const DATA = path.join(ROOT, "public", "data")
const TDIR = path.join(DATA, "transcripts")
const NOT_TRANSCRIPTS = ["manifest.json", "skipped.json", "failures.json", "needs-whisper.json"]

const { groups } = JSON.parse(
  await readFile(path.join(ROOT, "scripts", "catchphrases.json"), "utf8")
)
const excluded = new Set(
  (await readFile(path.join(ROOT, "scripts", "exclude.txt"), "utf8").catch(() => ""))
    .split("\n")
    .map((l) => l.split("#")[0].trim())
    .filter(Boolean)
)

const entries = groups.flatMap((g) =>
  g.items.map((it) => ({
    text: it.text,
    query: it.query ?? it.text,
    group: g.label,
    patterns: it.variants ?? [it.text],
    count: 0,
    videos: new Set(),
    sample: null,
  }))
)

const files = (await readdir(TDIR)).filter(
  (f) => f.endsWith(".json") && !NOT_TRANSCRIPTS.includes(f)
)

let segmentCount = 0
for (const file of files) {
  const videoId = file.replace(/\.json$/, "")
  if (excluded.has(videoId)) continue
  const doc = JSON.parse(await readFile(path.join(TDIR, file), "utf8"))
  for (const seg of doc.segments ?? []) {
    segmentCount++
    for (const e of entries) {
      if (!e.patterns.some((p) => seg.text.includes(p))) continue
      e.count++
      e.videos.add(videoId)
      e.sample ??= { videoId, start: seg.start }
    }
  }
}

const items = entries
  .filter((e) => e.count > 0)
  .map(({ text, query, group, count, videos, sample }) => ({
    text,
    query,
    group,
    count,
    videoCount: videos.size,
    sample,
  }))

await writeFile(
  path.join(DATA, "popular.json"),
  JSON.stringify(
    { version: 2, generatedAt: new Date().toISOString(), segmentCount, items },
    null,
    2
  ) + "\n"
)
console.log(`popular: ${items.length}/${entries.length} words from ${segmentCount} segments`)
for (const e of entries) if (!e.count) console.log(`  発言が見つからず非掲載: ${e.text}`)
