"""Russell 1000 から次の2つのリストを作り、data/stocks.json に書き出す。
  1年  : 1年リターン上位 × GMMA長期線パーフェクトオーダー
  1ヶ月: 1ヶ月リターン上位（パーフェクトオーダーは問わない）
GitHub Actions から毎朝実行される。

条件を変えたいときは、下の「設定」だけ触ればよい。
"""
import csv
import io
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import yfinance as yf

# ---- 設定 ----------------------------------------------------------------
TOP_N = 10                              # 表示する銘柄数
GMMA_LONG = [30, 35, 40, 45, 50, 60]    # GMMA長期線（日足EMA）
MONTH_TOP_N = 15                        # 1ヶ月リストの銘柄数（連続日数もこの順位以内で数える）
MONTH_MIN_PRICE = 5                     # 1ヶ月リストに入れる最低株価（ドル）
MIN_UNIVERSE = 900                      # 銘柄リストがこれ未満なら前回のリストを使う
MIN_PRICED = 850                        # 株価がこれ未満しか取れなければ更新を中止する
# --------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent
UNIVERSE = ROOT / "data" / "universe.csv"
OUT = ROOT / "data" / "stocks.json"
WIKI = "https://en.wikipedia.org/wiki/List_of_Russell_1000_companies"
TICKER = re.compile(r"[A-Z]{1,5}(\.[A-Z])?")
EXCHANGE = {"NMS": "NASDAQ", "NGM": "NASDAQ", "NCM": "NASDAQ",
            "NYQ": "NYSE", "ASE": "AMEX", "PCX": "AMEX", "BTS": "CBOE"}


def parse_universe(html):
    for table in pd.read_html(io.StringIO(html)):
        cols = {str(c).split("[")[0].strip().lower(): c for c in table.columns}
        name = cols.get("company")
        sym = cols.get("symbol") or cols.get("ticker")
        if name is None or sym is None or len(table) < MIN_UNIVERSE:
            continue
        sector = cols.get("gics sector")
        rows = {}
        for _, r in table.iterrows():
            t = str(r[sym]).strip().upper()
            if TICKER.fullmatch(t):
                s = r[sector] if sector is not None else ""
                rows[t] = {"ticker": t, "name": str(r[name]).strip(),
                           "sector": "" if pd.isna(s) else str(s).strip()}
        if len(rows) >= MIN_UNIVERSE:
            return list(rows.values())
    return []


def load_universe():
    try:
        r = requests.get(WIKI, timeout=30, headers={
            "User-Agent": "gmma-top10/1.0 (personal stock chart page)"})
        r.raise_for_status()
        rows = parse_universe(r.text)
        if rows:
            with UNIVERSE.open("w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, ["ticker", "name", "sector"])
                w.writeheader()
                w.writerows(rows)
            return rows
        print("銘柄リストの表が読めなかったため、前回のリストを使います")
    except Exception as e:
        print(f"銘柄リストを取得できなかったため、前回のリストを使います: {e}")
    with UNIVERSE.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def load_closes(symbols):
    """分割調整済み・配当調整なしの終値（TradingViewの標準表示と同じ）。"""
    got, todo = {}, list(symbols)
    for attempt in range(3):
        for i in range(0, len(todo), 100):
            df = yf.download(todo[i:i + 100], period="2y", interval="1d",
                             auto_adjust=False, progress=False, threads=4)
            if len(df):
                close = df["Close"]
                for s in close.columns:
                    c = close[s].dropna()
                    if len(c):
                        got[s] = c
            time.sleep(1)
        todo = [s for s in symbols if s not in got]
        if not todo or attempt == 2:
            break
        time.sleep(15)
    if todo:
        print("株価が取れなかった銘柄:", " ".join(todo))
    return got


def drop_open_session(closes, now):
    """取引時間中に動かしたとき、確定していない当日の足を除く。"""
    ny = now.astimezone(ZoneInfo("America/New_York"))
    if ny.hour * 60 + ny.minute >= 16 * 60 + 15:
        return closes
    today = pd.Timestamp(ny.date())
    return {s: c[c.index < today] for s, c in closes.items()}


def evaluate(close, last_day):
    """条件判定に使う数値を返す。1年分の株価がない銘柄・更新が止まった銘柄は None。"""
    if close.empty or close.index[-1] != last_day:
        return None
    past = close[close.index <= last_day - pd.DateOffset(years=1)]
    if past.empty or past.iloc[-1] <= 0:
        return None
    emas = [close.ewm(span=n, adjust=False).mean().iloc[-1] for n in GMMA_LONG]
    return {"price": float(close.iloc[-1]),
            "ret1y": float(close.iloc[-1] / past.iloc[-1] - 1),
            "po": all(a > b for a, b in zip(emas, emas[1:]))}


def select(universe, closes):
    last_day = pd.Series([c.index[-1] for c in closes.values() if len(c)]).mode().iloc[-1]
    rows = []
    for u in universe:
        c = closes.get(u["ticker"].replace(".", "-"))
        e = evaluate(c, last_day) if c is not None else None
        if e:
            rows.append({**u, **e})
    rows.sort(key=lambda r: r["ret1y"], reverse=True)
    for i, r in enumerate(rows, 1):
        r["rank_all"] = i               # 条件なしで並べたときの順位
    hits = [r for r in rows if r["po"]]
    return last_day, rows, hits


def select_month(rows, closes, last_day, lookback=120):
    """1ヶ月リターンの上位と、上位に続けて入っている営業日数を返す。

    順位は毎日、その日に株価が MONTH_MIN_PRICE 以上で、上場から1年以上たった銘柄の中でつける。
    """
    sym = {r["ticker"].replace(".", "-"): r for r in rows}
    px = pd.DataFrame({s: closes[s] for s in sym}).sort_index().loc[:last_day].ffill(limit=3)
    streak, ranking, going = {}, [], None
    for day in px.index[::-1][:lookback]:
        now = px.loc[day]
        month = px.loc[:day - pd.DateOffset(months=1)]
        year = px.loc[:day - pd.DateOffset(years=1)]
        if month.empty or year.empty:
            break
        ret = (now / month.iloc[-1] - 1)[(now >= MONTH_MIN_PRICE) & year.iloc[-1].notna()].dropna()
        top = ret.sort_values(ascending=False).head(MONTH_TOP_N)
        if going is None:
            ranking, going = list(top.items()), set(top.index)
        going &= set(top.index)
        if not going:
            break
        for s in going:
            streak[s] = streak.get(s, 0) + 1
    return [{**sym[s], "ret1m": float(r), "streak": streak[s]} for s, r in ranking]


def tv_symbol(ticker):
    try:
        t = yf.Ticker(ticker.replace(".", "-"))
        t.history(period="5d")
        ex = EXCHANGE.get(t.history_metadata.get("exchangeName"))
        return f"{ex}:{ticker}" if ex else ticker
    except Exception:
        return ticker


def main():
    now = datetime.now(timezone.utc)
    universe = load_universe()
    closes = load_closes([u["ticker"].replace(".", "-") for u in universe])
    closes = drop_open_session(closes, now)
    print(f"対象 {len(universe)} 銘柄 / 株価取得 {len(closes)} 銘柄")
    if len(closes) < MIN_PRICED:
        sys.exit("株価の取得数が足りないため、更新を中止しました（前回の結果を残します）")

    last_day, rows, hits = select(universe, closes)
    session = last_day.strftime("%Y-%m-%d")

    prev = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    if prev.get("session") == session:
        before = prev.get("before", [])             # 同じ日の再実行
    else:
        before = [s["ticker"] for s in prev.get("stocks", [])]

    stocks = [{"ticker": r["ticker"], "symbol": tv_symbol(r["ticker"]),
               "name": r["name"], "sector": r["sector"],
               "price": round(r["price"], 2), "ret1y": round(r["ret1y"] * 100, 1),
               "rank_all": r["rank_all"],
               "new": bool(before) and r["ticker"] not in before}
              for r in hits[:TOP_N]]
    symbols = {s["ticker"]: s["symbol"] for s in stocks}
    month = [{"ticker": r["ticker"],
              "symbol": symbols.get(r["ticker"]) or tv_symbol(r["ticker"]),
              "name": r["name"], "sector": r["sector"],
              "price": round(r["price"], 2), "ret1m": round(r["ret1m"] * 100, 1),
              "ret1y": round(r["ret1y"] * 100, 1), "streak": r["streak"],
              "in_year": r["ticker"] in symbols}
             for r in select_month(rows, closes, last_day)]
    OUT.write_text(json.dumps({
        "session": session,
        "updated": now.astimezone(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M"),
        "evaluated": len(rows), "matched": len(hits),
        "before": before, "stocks": stocks, "month": month,
    }, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"{session} 終値 / 判定 {len(rows)} 銘柄 / パーフェクトオーダー {len(hits)} 銘柄")
    for s in stocks:
        print(f'{s["symbol"]:<14}{s["ret1y"]:>8.1f}%  全体{s["rank_all"]}位  {s["name"]}')
    print("1ヶ月リスト")
    for s in month:
        print(f'{s["symbol"]:<14}{s["ret1m"]:>8.1f}%  {s["streak"]}日連続  {s["name"]}')


if __name__ == "__main__":
    main()
