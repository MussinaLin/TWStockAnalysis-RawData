"""一次性：從期交所回補 market_daily 的臺指選擇權未平倉 Put/Call 比（txo_pc_oi_ratio）。

daily 只寫當天；歷史用這支補。來源 `pcRatioDown` 一次最多查一個月，按日曆月切段、
每段 1 次請求（2022-01 至今約 60 次）。期交所 2001-12 起的歷史都有，所以範圍就是
market_daily 既有日期；日後 daily 失敗留下的 NULL 也用這支加 `--start`／`--end` 補。
某段失敗印出該段、繼續下一段；重跑即可補上。

**只 UPDATE 已存在的列、不 INSERT**（只有 P/C 欄的列會被 find_consensus_prev_trade_date 當成 D-1）。
新值 NULL 保留舊值；非 NULL 直接覆寫（歷史值是最終值，覆寫 daily 寫過的同值無害）。

預設只模擬、不寫入；加 `--apply` 才寫。目標 DB 取環境變數 `DATABASE_URL`（沒有才讀 .env），
執行前先印出 host，確認 DEV／PROD 再加 `--apply`。

    python tools/backfill_pc_ratio.py
    python tools/backfill_pc_ratio.py --apply
    python tools/backfill_pc_ratio.py --start 2026-12-01 --end 2026-12-09 --apply
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

from tw_stock_rawdata.db import close_pool
from tw_stock_rawdata.db_utils import (
    _PC_RATIO_COL_TYPES,
    load_market_dates_in_range,
    load_missing_market_columns,
    update_market_pc_ratio_batch,
)
from tw_stock_rawdata.prepare import prepare_taifex_pc_ratio
from tw_stock_rawdata.sources import (
    DataUnavailableError,
    build_session,
    fetch_taifex_pc_ratio,
    month_chunks,
)

TAIPEI_TZ = ZoneInfo("Asia/Taipei")
_EARLIEST = dt.date(1990, 1, 1)


def collect_updates(
    db_dates: list[dt.date], fetched: dict[dt.date, dict]
) -> tuple[list[tuple[dt.date, dict]], list[dt.date], list[dt.date]]:
    """只保留 db_dates 內的日期（不 INSERT）。

    Returns:
        (updates：依日期排序；missing：DB 有、期交所沒有；extra：期交所有、DB 沒有)
    """
    on_db = set(db_dates)
    updates = sorted((d, data) for d, data in fetched.items() if d in on_db)
    missing = sorted(d for d in on_db if d not in fetched)
    extra = sorted(d for d in fetched if d not in on_db)
    return updates, missing, extra


def _fmt(dates: list[dt.date], limit: int = 10) -> str:
    shown = "、".join(map(str, dates[:limit]))
    return shown + (f" …（共 {len(dates)} 天）" if len(dates) > limit else "")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="一次性：從期交所回補 market_daily 的臺指選擇權未平倉 P/C 比（只 UPDATE 已有列）"
    )
    parser.add_argument("--apply", action="store_true", help="真的寫入（預設只模擬）")
    parser.add_argument(
        "--start", type=dt.date.fromisoformat, default=None,
        help="起日（YYYY-MM-DD）；預設 market_daily 最早日",
    )
    parser.add_argument(
        "--end", type=dt.date.fromisoformat, default=None,
        help="迄日（YYYY-MM-DD）；預設 market_daily 最晚日",
    )
    args = parser.parse_args()

    # 已 export 的 DATABASE_URL 優先（load_dotenv 預設不覆寫既有環境變數）。
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    database_url = os.environ.get("DATABASE_URL", "")
    if not database_url:
        raise SystemExit("沒有 DATABASE_URL")
    target = urlparse(database_url)
    print(f"目標 DB：{target.hostname}:{target.port}{target.path}")

    # 欄位由 tw-stock-rawdata 的 init_schema 建立；這支不建欄。先檢查，免得模擬顯示可寫、
    # --apply 打完幾十次期交所請求後才因欄位不存在失敗。
    missing_cols = load_missing_market_columns(database_url, _PC_RATIO_COL_TYPES)
    if missing_cols:
        raise SystemExit(
            f"market_daily 缺少欄位 {'、'.join(missing_cols)}：先在這個 DB 跑一次新版 tw-stock-rawdata"
            "（啟動時的 init_schema 會建欄）再執行"
        )

    today = dt.datetime.now(TAIPEI_TZ).date()
    try:
        lo, hi = args.start or _EARLIEST, args.end or today
        db_dates = sorted(d for d in load_market_dates_in_range(database_url, lo, hi)
                          if lo <= d <= hi)
        if not db_dates:
            print(f"{lo} ~ {hi} market_daily 沒有任何列，略過")
            return
        start, end = db_dates[0], db_dates[-1]
        chunks = month_chunks(start, end)
        print(f"範圍 {start} ~ {end}（market_daily {len(db_dates)} 天；{len(chunks)} 次請求）")

        session = build_session()
        fetched: dict[dt.date, dict] = {}
        failures: list[str] = []
        for c_lo, c_hi in chunks:
            try:
                fetched.update(prepare_taifex_pc_ratio(fetch_taifex_pc_ratio(session, c_lo, c_hi)))
            except (DataUnavailableError, requests.RequestException) as exc:
                failures.append(f"{c_lo} ~ {c_hi}")
                print(f"  ⚠ {c_lo} ~ {c_hi} 取得失敗：{exc}")

        updates, missing, extra = collect_updates(db_dates, fetched)
        if missing:
            print(f"⚠ market_daily 有、期交所沒有：{_fmt(missing)}")
        if extra:
            print(f"ℹ 期交所有、market_daily 沒有，未寫入（不新增列）：{_fmt(extra)}")
        print(f"將更新 {len(updates)} 列；失敗 {len(failures)} 段"
              + (f"（{'、'.join(failures)}）" if failures else ""))
        if not args.apply:
            print("模擬結束，未寫入；確認目標 DB 後加 --apply")
            return
        n = update_market_pc_ratio_batch(database_url, updates)
        print(f"已更新 {n} 列")
    finally:
        close_pool()  # load_market_dates_in_range / update_* 走 db.get_pool 的連線池


if __name__ == "__main__":
    main()
