/**
 * おトイレ先生のゲームシリーズ（/games/ に並ぶパッケージ）。
 * 並び順はこの配列の順。ゲームを足す・状態を変えるときはここだけ書き換える。
 * パッケージ画像は public/games/ に縦長（5:7、720x1008）で置く。
 */
export interface Game {
  id: string
  title: string
  /** 題名の下に小さく出す行（通称・英題など）。無ければ省略 */
  subtitle?: string
  cover: string
  genre: string
  /** パッケージの下と詳細に出す短い状態表示 */
  status: string
  lead: string
  description: string
  points: string[]
  /**
   * 遊べるURL。null なら「COMING SOON」になり、リンクは出ない。
   * ★このリポジトリは公開なので、未公開のゲームのURLはコメントにも書かないこと。
   */
  url: string | null
  /** お知らせ。until を過ぎると after の文に自動で切り替わる */
  notice?: { text: string; until: string; after: string }
}

export const games: Game[] = [
  {
    id: "gacha",
    title: "俺しか出ないガチャ",
    subtitle: "通称：おトイレ先生カードゲーム",
    cover: "/games/gacha.webp",
    genre: "ガチャ・カードバトル",
    status: "公開中",
    lead: "700回まわしても出なかった男が、今度は必ず出ます。",
    description:
      "流すと、おトイレ先生が出ます。おトイレ先生しか出ません。集めたカードでデッキを組んで、ほかの人のデッキやレイドボスに挑めます。",
    points: ["1回・10回・100回から選んで流す", "同じカードが出るとレベルアップ", "デッキを組んでバトル・レイドに参加"],
    url: "https://otoire-summon.web.app/",
    notice: {
      text: "シーズン0は12月31日まで。このあとシーズン1が控えています。",
      until: "2027-01-01T00:00:00+09:00",
      after: "シーズン0は終了しました。シーズン1へ。",
    },
  },
  {
    id: "pico-hammer",
    title: "ピコハンで家に帰ろう",
    subtitle: "PICO HAMMER HOME",
    cover: "/games/pico-hammer.webp",
    genre: "アクション",
    status: "先行公開中",
    lead: "トイレに流された先生が、ピコハン1本で家に帰るゲーム。",
    description:
      "歩けません。ピコハンを引っかけて、体を持ち上げて進みます。水に落ちると流されます。配信より先に公開した、期待の試作です。",
    points: [
      "マウスか、スマホの画面を指でなぞって操作",
      "便器・あひるのおまる・配信のいすから入れ物を選ぶ",
      "同じ時間に遊んでいる人が半透明で見える",
    ],
    url: "https://pico-hammer-home.pages.dev/",
  },
  {
    id: "circuit",
    title: "おトイレサーキット（仮）",
    subtitle: "通称：おトイレカート8デラックス",
    cover: "/games/circuit.webp",
    genre: "レース",
    status: "COMING SOON",
    lead: "便器で走る、おトイレ先生のレースゲーム。",
    description: "ただいま開発中です。公開まで、もうしばらくお待ちください。",
    points: [],
    url: null,
  },
]
