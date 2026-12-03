"""一次性：以 TWSE T86 重寫上市個股的三大法人 4 欄（foreign_net / trust_net / dealer_net /
institutional_investors_net）。

背景：`prepare_twse_3insti` 原本用關鍵字「自營商買賣超」找欄，先抓到 T86 第 8 欄
「外資自營商買賣超股數」，dealer_net 實際存成外資自營商（多數為 0），合計跟著錯。parser
已修正，歷史資料用這支重寫。foreign_net / trust_net 一併以 T86 為準：逐檔回補
（MoneyDJ，四捨五入到張）寫過的列與 daily（T86，`// 1000`）差 1 張，統一回 daily 的來源與換算。

每個交易日 1 次 T86 請求（stock_daily_raw 有收盤價的日期）。只 UPDATE 已存在、且出現在 T86 的
(symbol, trade_date)；不在 T86 的個股（當日無法人交易）不動。張數換算與合計沿用 daily
（`run._to_lots` / `run._insti_total_lots`），新值 NULL 保留舊值。

T86 限流時回的字串與「沒資料」相同。DB 有列代表是交易日，所以「沒資料」一律當成限流：等待後
重試，仍失敗就記下日期，最後印出，用 `--dates` 重跑。

預設只模擬、不寫入；加 `--apply` 才寫（每天各自 commit，中斷後已寫的保留）。目標 DB 取環境
變數 `DATABASE_URL`（沒有才讀 .env），執行前先印出 host，確認 DEV／PROD 再加 `--apply`。

    python tools/backfill_twse_insti.py --start 2026-11-20 --end 2026-11-20
    python tools/backfill_twse_insti.py --start 2022-01-03 --end 2026-12-02 --apply
    python tools/backfill_twse_insti.py --dates 2024-03-01,2024-03-04 --apply
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import time
from pathlib import Path
from urllib.parse import urlparse

import psycopg
import requests
from dotenv import load_dotenv

from tw_stock_rawdata.prepare import prepare_twse_3insti
from tw_stock_rawdata.run import _insti_total_lots, _to_lots
from tw_stock_rawdata.sources import DataUnavailableError, build_session, fetch_twse_t86

INSTI_COLS = ("foreign_net", "trust_net", "dealer_net", "institutional_investors_net")
# 「沒資料」視為限流時的重試：等待秒數與次數（實測限流 150 秒仍未解封，等久一點）。
RATE_LIMIT_WAIT_SECONDS = 180
RATE_LIMIT_RETRIES = 3


def load_trade_dates(conn: psycopg.Connection, start: dt.date, end: dt.date) -> list[dt.date]:
    rows = conn.execute(
        "SELECT DISTINCT trade_date FROM stock_daily_raw"
        " WHERE trade_date BETWEEN %s AND %s AND close IS NOT NULL ORDER BY 1",
        (start, end),
    ).fetchall()
    return [r[0] for r in rows]


def load_insti(conn: psycopg.Connection, date: dt.date) -> dict[str, tuple]:
    rows = conn.execute(
        f"SELECT symbol, {', '.join(INSTI_COLS)} FROM stock_daily_raw WHERE trade_date = %s",
        (date,),
    ).fetchall()
    return {str(r[0]).strip(): tuple(r[1:]) for r in rows}


def t86_lots(raw) -> dict[str, tuple]:
    """T86 → {symbol: (foreign, trust, dealer, total)}（張，換算同 daily）。"""
    out: dict[str, tuple] = {}
    for _, row in prepare_twse_3insti(raw).iterrows():
        foreign, trust, dealer = (
            _to_lots(_none_if_nan(row[c])) for c in ("foreign_net", "trust_net", "dealer_net")
        )
        out[str(row["symbol"])] = (foreign, trust, dealer, _insti_total_lots(foreign, trust, dealer))
    return out


def _none_if_nan(value):
    if value is None:
        return None
    try:
        if value != value:  # NaN
            return None
    except TypeError:
        pass
    return int(value)


def diff_updates(
    on_db: dict[str, tuple], t86: dict[str, tuple]
) -> tuple[list[tuple], dict[str, int]]:
    """新舊不同的列 → (symbol, foreign, trust, dealer, total)；新值 None 視同保留舊值。"""
    updates: list[tuple] = []
    changed: dict[str, int] = {c: 0 for c in INSTI_COLS}
    for symbol, old in sorted(on_db.items()):
        new = t86.get(symbol)
        if new is None:
            continue
        merged = tuple(o if n is None else n for o, n in zip(old, new))
        if merged == old:
            continue
        for col, o, m in zip(INSTI_COLS, old, merged):
            if o != m:
                changed[col] += 1
        updates.append((symbol, *merged))
    return updates, changed


def apply_updates(conn: psycopg.Connection, date: dt.date, updates: list[tuple]) -> int:
    if not updates:
        return 0
    values = ", ".join(["(%s::varchar, %s::bigint, %s::bigint, %s::bigint, %s::bigint)"] * len(updates))
    sql = (
        "UPDATE stock_daily_raw AS t SET"
        + ", ".join(f" {c} = v.{c}" for c in INSTI_COLS)
        + f" FROM (VALUES {values}) AS v(symbol, {', '.join(INSTI_COLS)})"
        " WHERE t.symbol = v.symbol AND t.trade_date = %s"
    )
    with conn.transaction():
        cur = conn.execute(sql, [x for u in updates for x in u] + [date])
        return cur.rowcount


def fetch_t86_retrying(session: requests.Session, date: dt.date):
    for attempt in range(RATE_LIMIT_RETRIES + 1):
        try:
            return fetch_twse_t86(session, date)
        except DataUnavailableError as exc:
            if attempt == RATE_LIMIT_RETRIES:
                raise
            print(f"  {date} T86 無資料（{exc}），視為限流，{RATE_LIMIT_WAIT_SECONDS} 秒後重試")
            time.sleep(RATE_LIMIT_WAIT_SECONDS)
    raise AssertionError("unreachable")


def main() -> None:
    parser = argparse.ArgumentParser(description="一次性：以 TWSE T86 重寫上市個股三大法人 4 欄（只 UPDATE）")
    parser.add_argument("--start", type=dt.date.fromisoformat, default=None, help="起日 YYYY-MM-DD")
    parser.add_argument("--end", type=dt.date.fromisoformat, default=None, help="迄日 YYYY-MM-DD")
    parser.add_argument("--dates", type=str, default=None, help="只跑這些日期（逗號分隔，重跑失敗日用）")
    parser.add_argument("--apply", action="store_true", help="真的寫入（預設只模擬）")
    args = parser.parse_args()

    # 已 export 的 DATABASE_URL 優先（load_dotenv 預設不覆寫既有環境變數）。
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    database_url = os.environ.get("DATABASE_URL", "")
    if not database_url:
        raise SystemExit("沒有 DATABASE_URL")
    target = urlparse(database_url)
    print(f"目標 DB：{target.hostname}:{target.port}{target.path}（{'寫入' if args.apply else '模擬'}）")

    # autocommit：讀取不開隱式交易，`apply_updates` 的 `conn.transaction()` 才是每天一個真交易。
    # 非 autocommit 時第一個 SELECT 就開了交易，之後的 transaction() 只是 savepoint，
    # 全部更新要到連線關閉才一次 commit，中途失敗會整段回滾。
    with psycopg.connect(database_url, autocommit=True) as conn:
        if args.dates:
            wanted = {dt.date.fromisoformat(s.strip()) for s in args.dates.split(",") if s.strip()}
            on_db = set(load_trade_dates(conn, min(wanted), max(wanted)))
            dates = sorted(wanted & on_db)
            skipped = sorted(wanted - on_db)
            if skipped:
                print(f"DB 無收盤資料、略過：{'、'.join(map(str, skipped))}")
        else:
            if not args.start or not args.end:
                raise SystemExit("需指定 --start 與 --end，或 --dates")
            dates = load_trade_dates(conn, args.start, args.end)
        print(f"共 {len(dates)} 個交易日")

        session = build_session()
        totals: dict[str, int] = {c: 0 for c in INSTI_COLS}
        n_rows = 0
        failures: list[dt.date] = []
        for idx, date in enumerate(dates, start=1):
            try:
                t86 = t86_lots(fetch_t86_retrying(session, date))
            except (DataUnavailableError, requests.RequestException) as exc:
                print(f"  {idx}/{len(dates)} {date} ⚠ T86 取得失敗：{exc}")
                failures.append(date)
                continue
            on_db = load_insti(conn, date)
            updates, changed = diff_updates(on_db, t86)
            n_written = apply_updates(conn, date, updates) if args.apply else len(updates)
            n_rows += n_written
            for col in INSTI_COLS:
                totals[col] += changed[col]
            hit = len(on_db.keys() & t86.keys())
            print(
                f"  {idx}/{len(dates)} {date} T86 {len(t86)} 檔、DB {len(on_db)} 檔中 {hit} 檔命中；"
                f"{'更新' if args.apply else '將更新'} {n_written} 列"
                f"（foreign {changed['foreign_net']}、trust {changed['trust_net']}、"
                f"dealer {changed['dealer_net']}）"
            )

    print(
        f"完成：{'更新' if args.apply else '將更新'} {n_rows} 列（各欄變動：foreign {totals['foreign_net']}、"
        f"trust {totals['trust_net']}、dealer {totals['dealer_net']}、"
        f"合計 {totals['institutional_investors_net']}）"
    )
    if failures:
        print(f"⚠ T86 取得失敗 {len(failures)} 天，用 --dates 重跑：{','.join(map(str, failures))}")


if __name__ == "__main__":
    main()
