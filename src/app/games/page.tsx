import type { Metadata } from "next"
import GameShelf from "@/components/GameShelf"

export const metadata: Metadata = {
  title: "ゲーム",
  description:
    "おトイレ先生のゲームシリーズ紹介。「俺しか出ないガチャ」「ピコハンで家に帰ろう」「おトイレサーキット（仮）」をまとめています（非公式ファンサイト）。",
  alternates: { canonical: "/games/" },
}

export default function GamesPage() {
  return <GameShelf />
}
