"use client"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { useRouter, useSearchParams } from "next/navigation"
import { fetchQuotes, fetchTranscript } from "@/lib/data"
import type { QuoteItem, QuotesFile, Transcript } from "@/lib/types"
import { fmtTime } from "@/lib/quoteSearch"
import QuotePlayerModal from "./QuotePlayerModal"

/**
 * 名言集。
 * - 載せる発言は scripts/meigen.json で人が選んだもの（自動抽出はしない）。
 *   テーマ別に引ける。数百件なので quotes.json を丸ごと読み、画面側で絞り込む
 * - テーマの選択は ?theme= と双方向同期（シェア用）。再生モーダルは ?v= / ?t=
 * - 言った秒数が特定できている発言はその場面から再生、できていないものは配信を開くだけにする
 */

type SortMode = "pick" | "newest"

/** 一度に描画する件数 */
const PAGE = 60

type TimedQuote = QuoteItem & { segmentId: number; start: number }
const isTimed = (q: QuoteItem): q is TimedQuote => q.start != null && q.segmentId != null

export default function QuoteGallery() {
  const router = useRouter()
  const params = useSearchParams()

  const [data, setData] = useState<QuotesFile | null>(null)
  const [loading, setLoading] = useState(true)
  const [theme, setTheme] = useState(params.get("theme") ?? "")
  const [sort, setSort] = useState<SortMode>("pick")
  const [limit, setLimit] = useState(PAGE)

  const [texts, setTexts] = useState<Record<string, Transcript>>({})
  const fetching = useRef<Set<string>>(new Set())
  const [modal, setModal] = useState<{ videoId: string; segId: number; start: number } | null>(null)

  useEffect(() => {
    let alive = true
    fetchQuotes().then((q) => {
      if (!alive) return
      setData(q)
      setLoading(false)
    })
    return () => {
      alive = false
    }
  }, [])

  const syncUrl = useCallback(
    (next: Record<string, string>) => {
      const sp = new URLSearchParams(Array.from(params.entries()))
      sp.set("tab", "meigen") // 名言集タブ（"quotes"にするとキーワード検索へ飛んでしまう）
      for (const [k, v] of Object.entries(next)) {
        if (v) sp.set(k, v)
        else sp.delete(k)
      }
      router.replace(`/calendar/?${sp.toString()}`, { scroll: false })
    },
    [params, router]
  )

  const selectTheme = (t: string) => {
    setTheme(t)
    setLimit(PAGE)
    syncUrl({ theme: t })
  }

  const counts = useMemo(() => {
    const c: Record<string, number> = {}
    for (const q of data?.items ?? []) c[q.theme] = (c[q.theme] ?? 0) + 1
    return c
  }, [data])

  // 共有URLのテーマが今は存在しない場合は「すべて」として扱う
  const active = counts[theme] ? theme : ""

  const shown = useMemo(() => {
    const list = (data?.items ?? []).filter((q) => !active || q.theme === active)
    return sort === "newest" ? [...list].sort((a, b) => b.date.localeCompare(a.date)) : list
  }, [data, active, sort])
  const visible = useMemo(() => shown.slice(0, limit), [shown, limit])

  // モーダル対象の本文を遅延取得（前後の発言表示のため）
  useEffect(() => {
    const v = modal?.videoId
    if (!v || texts[v] || fetching.current.has(v)) return
    fetching.current.add(v)
    fetchTranscript(v).then((doc) => {
      if (doc) setTexts((prev) => ({ ...prev, [v]: doc }))
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [modal?.videoId])

  const openModal = (videoId: string, segId: number, start: number) => {
    setModal({ videoId, segId, start })
    syncUrl({ v: videoId, t: String(Math.floor(start)) })
  }
  const closeModal = () => {
    setModal(null)
    syncUrl({ v: "", t: "" })
  }

  // モーダルの「前/次」用に、表示中の並びをそのまま渡す
  const flatHits = useMemo(
    () =>
      visible
        .filter(isTimed)
        .map((q) => ({ videoId: q.videoId, segId: q.segmentId, start: q.start })),
    [visible]
  )

  if (loading) return <Skeleton />

  if (!data?.items.length) {
    return (
      <p className="rounded-2xl border border-dashed border-base-700 p-6 text-center text-sm text-ink-dim">
        名言を読み込めませんでした。時間をおいて開き直してください。
      </p>
    )
  }

  return (
    <div className="space-y-5">
      <ul className="flex flex-wrap gap-2" aria-label="テーマで絞り込む">
        {["", ...data.themes].map((t) => (
          <li key={t || "all"}>
            <button
              onClick={() => selectTheme(t)}
              aria-pressed={active === t}
              className={`rounded-full border px-4 py-2 text-sm font-bold transition-colors ${
                active === t
                  ? "border-accent bg-base-700 text-accent"
                  : "border-base-700 bg-base-800 text-ink hover:border-accent"
              }`}
            >
              {t || "すべて"}
              <span className="ml-1.5 text-[10px] font-normal opacity-60">
                {t ? counts[t] ?? 0 : data.items.length}
              </span>
            </button>
          </li>
        ))}
      </ul>

      <select
        value={sort}
        onChange={(e) => {
          setSort(e.target.value as SortMode)
          setLimit(PAGE)
        }}
        aria-label="並び順"
        className="rounded-full border border-base-700 bg-base-800 px-3 py-1.5 text-xs text-ink-dim focus:border-accent"
      >
        <option value="pick">おすすめ順</option>
        <option value="newest">新しい順</option>
      </select>

      <ul className="grid gap-3 sm:grid-cols-2">
        {visible.map((q) => {
          const card =
            "flex h-full w-full flex-col justify-between gap-3 rounded-2xl border border-base-700 bg-base-800 p-4 text-left transition-colors hover:border-accent"
          const body = (
            <>
              <span className="text-base font-bold leading-relaxed">{q.text}</span>
              <span className="flex min-w-0 items-center gap-2 text-[11px] text-ink-dim">
                <span className="shrink-0 rounded border border-base-700 px-1.5 py-0.5 text-accent">
                  {isTimed(q) ? `▶ ${fmtTime(q.start)}` : "配信を開く ↗"}
                </span>
                <span className="min-w-0 truncate">{q.title}</span>
                <span className="shrink-0">{q.date.replace(/-/g, "/")}</span>
              </span>
            </>
          )
          return (
            <li key={q.id} className="min-w-0">
              {isTimed(q) ? (
                <button onClick={() => openModal(q.videoId, q.segmentId, q.start)} className={card}>
                  {body}
                </button>
              ) : (
                <a
                  href={`https://www.youtube.com/watch?v=${q.videoId}`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className={card}
                >
                  {body}
                </a>
              )}
            </li>
          )
        })}
      </ul>

      {visible.length < shown.length && (
        <div className="text-center">
          <button
            onClick={() => setLimit((n) => n + PAGE)}
            className="rounded-full border border-base-700 bg-base-800 px-6 py-2.5 text-sm font-bold text-ink-dim hover:border-accent hover:text-accent"
          >
            もっと見る（残り {shown.length - visible.length} 件）
          </button>
        </div>
      )}

      {modal && (
        <QuotePlayerModal
          videoId={modal.videoId}
          segId={modal.segId}
          startSec={modal.start}
          transcript={texts[modal.videoId]}
          parts={[]}
          flatHits={flatHits}
          onClose={closeModal}
          onJump={openModal}
        />
      )}
    </div>
  )
}

function Skeleton() {
  return (
    <div className="space-y-5" aria-busy="true" aria-label="名言を読み込み中">
      <div className="flex flex-wrap gap-2">
        {Array.from({ length: 7 }).map((_, i) => (
          <div key={i} className="h-10 w-24 animate-pulse rounded-full bg-base-800" />
        ))}
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        {Array.from({ length: 6 }).map((_, i) => (
          <div key={i} className="h-24 animate-pulse rounded-2xl bg-base-800" />
        ))}
      </div>
    </div>
  )
}
