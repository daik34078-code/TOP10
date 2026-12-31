# 強い順10銘柄

Russell 1000のうち、日足GMMAの長期線（EMA 30・35・40・45・50・60）がパーフェクトオーダーの銘柄を、1年リターンの高い順に10個表示するページです。

## 最初の設定（1回だけ）

1. このフォルダの中身を、公開（Public）リポジトリの `main` ブランチに入れる
2. Settings → Pages → Source を「GitHub Actions」にする
3. Actions →「銘柄を更新して公開」→ Run workflow を押す

以後は火〜土の朝7:37（日本時間）に自動で更新されます。GitHub側の混雑で遅れることがあります。

## 条件を変えるとき

`scripts/update.py` の「設定」を書き換えます。`TOP_N` が表示数、`GMMA_LONG` が長期線の期間です。

## データ

- 銘柄リスト: Wikipedia「List of Russell 1000 companies」。取得できない日は前回のリストを使います
- 選定用の株価: Yahoo Finance（配当は含まない、分割調整済みの終値）
- 上場から1年たっていない銘柄は対象外です
- チャート: TradingViewの埋め込み（15分遅れ）
