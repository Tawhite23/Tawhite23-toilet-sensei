"use client"
import { useEffect, useRef, useState } from "react"
import { games, type Game } from "@/lib/games"

/** お知らせの文。期限で切り替わるので、静的書き出し時ではなく開いた時点の時刻で決める */
function noticeText(g: Game): string | null {
  if (!g.notice) return null
  return Date.now() < Date.parse(g.notice.until) ? g.notice.text : g.notice.after
}

/**
 * ゲームシリーズの棚。パッケージを並べ、押すと詳細を開く。
 * 詳細は <dialog>。フォーカスの閉じ込め・Escで閉じる・背面の操作不可はブラウザに任せる。
 */
export default function GameShelf() {
  const [selected, setSelected] = useState<Game | null>(null)
  const dialogRef = useRef<HTMLDialogElement>(null)

  // 開いている間の背面スクロール止めは globals.css の html:has(dialog[open])
  useEffect(() => {
    if (selected) dialogRef.current?.showModal()
  }, [selected])

  const close = () => dialogRef.current?.close()
  const notice = selected && noticeText(selected)

  return (
    <div className="mx-auto max-w-5xl px-4 pb-28 pt-8 md:pt-24">
      <h1 className="text-2xl font-black sm:text-3xl">ゲーム</h1>
      <p className="mt-2 text-sm text-ink-dim">
        おトイレ先生のゲームシリーズ。パッケージを押すと詳細が開きます。
      </p>

      <ul className="mt-8 grid grid-cols-2 gap-x-4 gap-y-8 sm:grid-cols-3 sm:gap-x-8">
        {games.map((g) => (
          <li key={g.id}>
            <button
              type="button"
              onClick={() => setSelected(g)}
              aria-haspopup="dialog"
              className="group block w-full text-left"
            >
              <span className="relative block aspect-[5/7] overflow-hidden rounded-lg border border-base-700 shadow-[0_14px_34px_-14px_var(--c-paper-shadow)] transition-transform duration-300 group-hover:-translate-y-1.5 motion-reduce:transition-none motion-reduce:group-hover:translate-y-0">
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img
                  src={g.cover}
                  alt=""
                  width={720}
                  height={1008}
                  className={`h-full w-full object-cover ${g.url ? "" : "brightness-50 grayscale-[35%]"}`}
                />
                {!g.url && (
                  <span className="absolute inset-x-0 top-[38%] bg-black/70 py-2 text-center text-sm font-black tracking-[0.2em] text-white sm:text-base">
                    COMING SOON
                  </span>
                )}
              </span>
              <span className="mt-3 block text-sm font-bold leading-snug group-hover:text-accent sm:text-base">
                {g.title}
              </span>
              <span className="mt-1 block text-xs text-ink-dim">
                {g.url ? `${g.genre}・${g.status}` : `${g.genre}・開発中`}
              </span>
            </button>
          </li>
        ))}
      </ul>

      <dialog
        ref={dialogRef}
        // close イベントは遅れて届くことがある。すぐ別のゲームを開き直していたら中身を消さない
        onClose={() => {
          if (!dialogRef.current?.open) setSelected(null)
        }}
        // 枠の外（::backdrop）を押したときの target は dialog 自身になる
        onClick={(e) => e.target === e.currentTarget && close()}
        aria-labelledby="game-title"
        className="m-auto max-h-[88dvh] w-[min(92vw,820px)] overflow-y-auto overscroll-contain rounded-2xl border border-base-700 bg-base-800 p-0 text-ink backdrop:bg-black/70"
      >
        {selected && (
          <div className="relative grid gap-5 p-5 sm:grid-cols-[minmax(0,2fr)_minmax(0,3fr)] sm:gap-8 sm:p-8">
            <button
              type="button"
              onClick={close}
              aria-label="閉じる"
              className="absolute right-3 top-3 z-10 flex h-11 w-11 items-center justify-center rounded-full border border-base-700 bg-base-900 text-lg text-ink-dim hover:text-ink"
            >
              ✕
            </button>
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={selected.cover}
              alt={`${selected.title}のパッケージ`}
              width={720}
              height={1008}
              className="mx-auto w-40 self-start rounded-lg sm:w-full"
            />
            <div className="min-w-0">
              <p className="text-xs font-bold text-accent sm:pr-12">
                {selected.genre}・{selected.status}
              </p>
              <h2 id="game-title" className="mt-2 text-xl font-black leading-snug sm:pr-10 sm:text-2xl">
                {selected.title}
              </h2>
              {selected.subtitle && (
                <p className="mt-1 text-xs text-ink-dim">{selected.subtitle}</p>
              )}
              <p className="mt-4 font-bold leading-relaxed">{selected.lead}</p>
              <p className="mt-2 text-sm leading-relaxed text-ink-dim">{selected.description}</p>
              {selected.points.length > 0 && (
                <ul className="mt-4 list-disc space-y-1 pl-5 text-sm leading-relaxed">
                  {selected.points.map((p) => (
                    <li key={p}>{p}</li>
                  ))}
                </ul>
              )}
              {notice && (
                <p className="mt-4 rounded-lg bg-base-900 px-3 py-2 text-sm leading-relaxed">{notice}</p>
              )}
              {selected.url && (
                <a
                  href={selected.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="mt-6 inline-flex min-h-12 items-center rounded-full bg-accent px-7 font-bold text-base-900 transition-opacity hover:opacity-85"
                >
                  遊ぶ
                  <span className="sr-only">（新しいタブで開きます）</span>
                </a>
              )}
            </div>
          </div>
        )}
      </dialog>
    </div>
  )
}
