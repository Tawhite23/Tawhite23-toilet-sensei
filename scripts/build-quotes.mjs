// quotes.json 生成（名言集）
//
// 以前は字幕から点数付けで4,000件を自動抽出していたが、自動字幕の誤認識や話の断片が
// 大半を占め、「名言」とは呼べないものが並んでいた。
// 載せる発言は scripts/meigen.json で人が選び、このスクリプトは
// 「配信のどこで言ったか」を文字起こしから探して秒数を付けるだけにしている。
//
// 自動字幕は表記が揺れるため、完全一致ではなく2文字単位の一致率で最も近い箇所を選ぶ。
// 自信が持てないときは秒数を付けない（間違った場所から再生させない）。
//
// 名言の追加: scripts/meigen.json の items に { theme, text, videoId } を足す。
// 秒数が見つからない・違うときは "start": 秒 を書けばそれを優先する。
//
// 実行: node scripts/build-quotes.mjs
import { readFile, writeFile } from "node:fs/promises"
import path from "node:path"

const ROOT = path.resolve(import.meta.dirname, "..")
const DATA = path.join(ROOT, "public", "data")
const TDIR = path.join(DATA, "transcripts")

/** この一致率以上なら「ここで言った」とみなす */
const MIN_MATCH = 0.75

const readJson = async (p, fallback = null) => {
  try {
    return JSON.parse(await readFile(p, "utf8"))
  } catch (e) {
    if (e.code === "ENOENT") return fallback
    throw e
  }
}

const { themes, items: picks } = JSON.parse(
  await readFile(path.join(ROOT, "scripts", "meigen.json"), "utf8")
)
const contents = (await readJson(path.join(DATA, "contents.json"), [])) ?? []
const meta = new Map(contents.map((c) => [c.videoId, c]))

const clean = (s) => s.normalize("NFKC").replace(/[\s、。，．,.!?！？…・「」]/g, "")
const bigrams = (s) => {
  const out = []
  for (let i = 0; i < s.length - 1; i++) out.push(s.slice(i, i + 2))
  return out
}

/** 文字起こしの中から text に最も近いセリフを探す */
function locate(segments, text) {
  const want = bigrams(clean(text))
  if (want.length < 2) return null
  let best = null
  for (let i = 0; i < segments.length; i++) {
    // 発言が2つのセリフにまたがることがあるので、次のセリフもつなげて比べる
    const own = clean(segments[i].text)
    const joined = own + clean(segments[i + 1]?.text ?? "").slice(0, text.length)
    const have = new Set(bigrams(joined))
    const score = want.filter((b) => have.has(b)).length / want.length
    if (!best || score > best.score) best = { seg: segments[i], score, i }
  }
  if (!best || best.score < MIN_MATCH) return null
  // つなげた相手側だけで成立しているなら、そちらが本来の位置
  const next = segments[best.i + 1]
  if (next) {
    const have = new Set(bigrams(clean(next.text)))
    if (want.filter((b) => have.has(b)).length / want.length >= best.score) return next
  }
  return best.seg
}

const docs = new Map()
const items = []
const unknownTheme = []
for (const [order, p] of picks.entries()) {
  if (!themes.includes(p.theme)) {
    unknownTheme.push(p.text)
    continue
  }
  if (!docs.has(p.videoId)) docs.set(p.videoId, await readJson(path.join(TDIR, `${p.videoId}.json`)))
  const doc = docs.get(p.videoId)
  const seg = p.start == null && doc?.segments ? locate(doc.segments, p.text) : null
  const info = meta.get(p.videoId)
  items.push({
    id: `${p.videoId}#${order}`,
    text: p.text,
    theme: p.theme,
    videoId: p.videoId,
    title: info?.title ?? doc?.title ?? "",
    date: (info?.date ?? doc?.date ?? "").slice(0, 10),
    segmentId: seg?.id ?? null,
    start: p.start ?? seg?.start ?? null,
  })
}
if (unknownTheme.length) {
  console.error(`themes に無いテーマが指定されています: ${unknownTheme.join(" / ")}`)
  process.exit(1)
}

await writeFile(
  path.join(DATA, "quotes.json"),
  JSON.stringify({ version: 2, generatedAt: new Date().toISOString(), themes, items }, null, 1) + "\n"
)
const timed = items.filter((x) => x.start != null).length
console.log(`quotes: ${items.length} 件（秒数あり ${timed} 件 / 配信 ${docs.size} 本）`)
