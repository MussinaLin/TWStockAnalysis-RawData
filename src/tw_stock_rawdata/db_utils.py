"""DB utility functions for RawData side."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from contextlib import contextmanager
import math
from decimal import Decimal
from typing import NamedTuple

import pandas as pd
import psycopg

from .db import ensure_partition, get_pool


# ---------------------------------------------------------------------------
# DataFrame column lists — must match stock_daily_raw schema column order
# ---------------------------------------------------------------------------

# Columns in stock_daily_raw (excluding created_time/updated_time)
_RAW_COLUMNS = [
    "symbol", "trade_date", "name", "open", "close", "high", "low", "volume",
    "turnover_rate", "foreign_net", "trust_net", "dealer_net",
    "institutional_investors_net", "margin_buy", "margin_sell",
    "margin_balance", "margin_change", "short_sell", "short_buy",
    "short_balance", "short_change", "short_margin_ratio",
    "foreign_holding_pct", "insti_holding_pct", "trust_holding_pct",
    "limit_up", "limit_down",
    "is_disposition", "disposition_match_minutes",
]

# Mapping from DataFrame column names to raw DB columns
_RAW_DF_COLS = [
    "symbol", "name", "open", "close", "high", "low", "volume",
    "turnover_rate", "foreign_net", "trust_net", "dealer_net",
    "institutional_investors_net", "margin_buy", "margin_sell",
    "margin_balance", "margin_change", "short_sell", "short_buy",
    "short_balance", "short_change", "short_margin_ratio",
    "foreign_holding_pct", "insti_holding_pct", "trust_holding_pct",
    "limit_up", "limit_down",
    "is_disposition", "disposition_match_minutes",
]


def _safe(val):
    """Convert pandas NA / NaN / numpy types to Python native or None."""
    if val is None:
        return None
    if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
        return None
    if pd.isna(val):
        return None
    # Convert numpy types to native Python types
    if hasattr(val, "item"):
        return val.item()
    return val


# ---------------------------------------------------------------------------
# stocks
# ---------------------------------------------------------------------------


@contextmanager
def _connect(database_url: str):
    """開一條連線。取代各函式重複的 `pool = get_pool(url)` + `with pool.connection()`。

    本 helper **不負責 commit**，交由呼叫端自己決定：各寫入函式的 commit 時機
    不一致（有的在 cursor 區塊結束後、有的緊接 execute 之後），在此統一 commit
    會改變交易邊界，那就不是行為保持的重構了。
    """
    pool = get_pool(database_url)
    with pool.connection() as conn:
        yield conn


def _fetch_all(database_url: str, sql: str, params: tuple | None = None) -> list:
    """唯讀查詢，回傳所有列。"""
    with _connect(database_url) as conn:
        return conn.execute(sql, params).fetchall() if params else conn.execute(sql).fetchall()


def _fetch_one(database_url: str, sql: str, params: tuple | None = None):
    """唯讀查詢，回傳第一列（無列時 None）。"""
    with _connect(database_url) as conn:
        return conn.execute(sql, params).fetchone() if params else conn.execute(sql).fetchone()


def upsert_stock_shares(
    database_url: str,
    df: pd.DataFrame,
) -> None:
    """Upsert issued shares data into stocks table.

    Expected columns: symbol, name, issued_shares.
    """
    if df.empty:
        return

    total = len(df)
    with _connect(database_url) as conn:
        with conn.cursor() as cur:
            params = []
            for _, row in df.iterrows():
                symbol = str(row.get("symbol", "")).strip()
                if not symbol:
                    continue
                name = str(row.get("name", "")).strip()
                if name.lower() == "nan":
                    name = ""
                issued = _safe(row.get("issued_shares"))
                params.append((symbol, name, issued))
            cur.executemany(
                """
                INSERT INTO stocks (symbol, name, issued_shares)
                VALUES (%s, %s, %s)
                ON CONFLICT (symbol) DO UPDATE SET
                    name = CASE WHEN EXCLUDED.name != '' THEN EXCLUDED.name
                                ELSE stocks.name END,
                    issued_shares = EXCLUDED.issued_shares
                """,
                params,
            )
            print(f"  DB upsert {len(params)}/{total} 筆完成", flush=True)
        conn.commit()


def get_config_value(database_url: str, key: str) -> str | None:
    """讀取 config 表（由 TWStockAnalysis-RealtimeJob 建立，本 repo 只讀）中指定 key 的 value。

    查無該 key 時回傳 None。表不存在等 DB 錯誤由呼叫端處理。
    """
    row = _fetch_one(database_url, "SELECT value FROM config WHERE key = %s", (key,))
    return row[0] if row else None


def load_stock_names(database_url: str) -> dict[str, str]:
    """Load stock name mapping from stocks table."""
    rows = _fetch_all(database_url, "SELECT symbol, name FROM stocks WHERE name != ''")
    return {r[0]: r[1] for r in rows}


def load_stock_shares(database_url: str) -> dict[str, int]:
    """Load issued shares from DB.

    Returns dict mapping symbol to issued shares count.
    """
    rows = _fetch_all(
        database_url,
        "SELECT symbol, issued_shares FROM stocks WHERE issued_shares IS NOT NULL",
    )
    return {r[0]: int(r[1]) for r in rows}


def get_enabled_stocks(
    database_url: str,
) -> list[tuple[str, str, int | None, str, str | None]]:
    """Return (symbol, name, industry_type, industry_desc, market_type) for enabled stocks.

    market_type 為 'twse' / 'tpex'（未填則 None），用來決定該檔能不能走 TWSE 的
    逐檔月表 fallback，見 `_fetch_ohlcv_with_fallback`。
    """
    rows = _fetch_all(
        database_url,
        "SELECT symbol, name, industry_type, industry_desc, market_type"
        " FROM stocks WHERE enabled = TRUE ORDER BY symbol",
    )
    return [(r[0], r[1], r[2], r[3], _norm_market_type(r[4])) for r in rows]


def _norm_market_type(value: object) -> str | None:
    """把 DB 的 market_type 正規化成 'twse' / 'tpex' / None。"""
    if value is None:
        return None
    text = str(value).strip().lower()
    return text or None


def load_market_types(database_url: str) -> dict[str, str]:
    """Load symbol -> market_type ('twse'/'tpex') mapping from stocks table.

    給 `--backfill-stocks` 用：那條路徑的個股清單直接來自 CLI 參數，沒有市場別，
    少了它上櫃股每檔每日都會白打一次 TWSE 月表。
    """
    rows = _fetch_all(
        database_url,
        "SELECT symbol, market_type FROM stocks WHERE market_type IS NOT NULL",
    )
    return {r[0]: mt for r in rows if (mt := _norm_market_type(r[1])) is not None}


# ---------------------------------------------------------------------------
# stock_daily_raw
# ---------------------------------------------------------------------------


def _build_raw_rows(
    trade_date: dt.date,
    df: pd.DataFrame,
) -> list[list]:
    """Build parameter rows for stock_daily_raw from a DataFrame."""
    rows = []
    for _, row in df.iterrows():
        symbol = str(row.get("symbol", "")).strip()
        if not symbol:
            continue
        values = [symbol, trade_date]
        for col in _RAW_DF_COLS:
            if col == "symbol":
                continue
            values.append(_safe(row.get(col)))
        rows.append(values)
    return rows


def upsert_daily_raw(
    database_url: str,
    trade_date: dt.date,
    df: pd.DataFrame,
) -> None:
    """Upsert daily raw trading data from a DataFrame.

    ON CONFLICT 採 COALESCE(EXCLUDED.col, stock_daily_raw.col)：新值有資料才覆寫，
    新值為 NULL 時保留 DB 既有值。避免某子來源（法人 / 融資融券 / TPEX）當日暫時性
    fetch 失敗、整欄變 None 時，把先前抓好的資料蓋成 NULL。非 NULL 的修正照常生效。

    注意：此語意下 --force 回補也無法把欄位清成 NULL（這是刻意的，避免破壞好資料）。
    需要刻意覆寫 NULL 的情境（如 MoneyDJ 權威修正）走 update_prev_day_margin_batch。
    """
    if df.empty:
        return

    rows = _build_raw_rows(trade_date, df)
    if not rows:
        return

    update_cols = [c for c in _RAW_COLUMNS if c not in ("symbol", "trade_date")]
    set_clause = ", ".join(
        f"{c} = COALESCE(EXCLUDED.{c}, stock_daily_raw.{c})" for c in update_cols
    )
    placeholders = ", ".join(["%s"] * len(_RAW_COLUMNS))
    insert_cols = ", ".join(_RAW_COLUMNS)
    sql = (
        f"INSERT INTO stock_daily_raw ({insert_cols})"
        f" VALUES ({placeholders})"
        f" ON CONFLICT (symbol, trade_date) DO UPDATE SET {set_clause}"
    )

    with _connect(database_url) as conn:
        ensure_partition(conn, trade_date)
        with conn.cursor() as cur:
            cur.executemany(sql, rows)
        conn.commit()


_PREV_MARGIN_COLS = [
    "margin_buy", "margin_sell", "margin_balance", "margin_change",
    "short_sell", "short_buy", "short_balance", "short_change",
    "short_margin_ratio",
]


def find_consensus_prev_trade_date(
    database_url: str, current_date: dt.date
) -> dt.date | None:
    """找 stock_daily_raw 與 market_daily 兩邊都同意的 D-1。

    若兩邊 MAX(trade_date) < current_date 不一致（任一邊缺日），回傳 None。
    呼叫端在 None 時應跳過修正，避免 gap 情境下把資料寫到錯誤的歷史 row。
    """
    with _connect(database_url) as conn, conn.cursor() as cur:
        return _consensus_prev_trade_date(cur, current_date)


def update_prev_day_margin_batch(
    database_url: str,
    updates: list[tuple[str, dt.date, dict]],
) -> int:
    """批次覆寫 stock_daily_raw 的 margin/short 欄位。

    Args:
        database_url: PostgreSQL connection string.
        updates: list of (symbol, trade_date, data_dict)。
                 data_dict 鍵：margin_buy / margin_sell / margin_balance / margin_change
                 / short_sell / short_buy / short_balance / short_change /
                 short_margin_ratio。MoneyDJ 為權威來源，None 直接覆寫 NULL。

    逐列 execute（一列一次網路往返）；daily 每天約 270 列，量不大。

    Returns:
        實際 UPDATE 成功的 row 數合計（不存在的 (symbol, trade_date) 不算）。
    """
    if not updates:
        return 0

    set_clause = ", ".join(f"{c} = %s" for c in _PREV_MARGIN_COLS)
    sql = (
        f"UPDATE stock_daily_raw SET {set_clause}"
        f" WHERE symbol = %s AND trade_date = %s"
    )

    n_updated = 0
    with _connect(database_url) as conn:
        with conn.cursor() as cur:
            for symbol, trade_date, data in updates:
                params = [_safe(data.get(c)) for c in _PREV_MARGIN_COLS]
                params.extend([symbol, trade_date])
                cur.execute(sql, params)
                n_updated += cur.rowcount
        conn.commit()
    return n_updated


# 批次 UPDATE ... FROM (VALUES ...) 的每批列數（漲跌停與處置股共用，兩者都是每列
# 4 個參數）；PostgreSQL 單一語句參數上限 65535，取 1000 列留足餘裕。
_BATCH_UPDATE_CHUNK = 1000


def update_price_limits_batch(
    database_url: str,
    updates: list[tuple[str, dt.date, Decimal, Decimal]],
) -> int:
    """批次覆寫 stock_daily_raw 的 limit_up / limit_down。

    只 UPDATE 已存在的 row，不 INSERT：回補只有這兩欄有值，若走 upsert 會 INSERT 出
    一批其餘欄位全 NULL 的半套 row（見 CLAUDE.md「逐檔跳過半套資料」）。

    以單一 UPDATE ... FROM (VALUES ...) 分批（每批 `_BATCH_UPDATE_CHUNK` 列）一次搞定，
    而非逐列 execute：後者是一列一次網路往返（實測遠端 DB 96.7ms/次），單日 6763 筆要 11 分鐘。

    Args:
        database_url: PostgreSQL connection string.
        updates: list of (symbol, trade_date, limit_up, limit_down)。

    Returns:
        實際 UPDATE 成功的 row 數合計（不存在的 (symbol, trade_date) 不算）。
    """
    if not updates:
        return 0

    n_updated = 0
    with _connect(database_url) as conn:
        with conn.cursor() as cur:
            for start in range(0, len(updates), _BATCH_UPDATE_CHUNK):
                chunk = updates[start:start + _BATCH_UPDATE_CHUNK]
                values = ", ".join(
                    ["(%s::varchar, %s::date, %s::numeric, %s::numeric)"] * len(chunk)
                )
                sql = (
                    "UPDATE stock_daily_raw AS t"
                    " SET limit_up = v.limit_up, limit_down = v.limit_down"
                    f" FROM (VALUES {values})"
                    " AS v(symbol, trade_date, limit_up, limit_down)"
                    " WHERE t.symbol = v.symbol AND t.trade_date = v.trade_date"
                )
                cur.execute(sql, [x for row in chunk for x in row])
                n_updated += cur.rowcount
        conn.commit()
    return n_updated


def update_disposition_batch(
    database_url: str,
    updates: list[tuple[str, dt.date, bool, int]],
) -> int:
    """批次覆寫 stock_daily_raw 的 is_disposition / disposition_match_minutes。

    只 UPDATE 已存在的 row，不 INSERT：理由同 update_price_limits_batch —— 回補只有
    這兩欄有值，走 upsert 會 INSERT 出一批其餘欄位全 NULL 的半套 row。

    Args:
        database_url: PostgreSQL connection string.
        updates: list of (symbol, trade_date, is_disposition, match_minutes)。
                 非處置日傳 (False, 0)，不傳 NULL（見 db.py 的欄位註解）。

    Returns:
        實際 UPDATE 成功的 row 數合計（不存在的 (symbol, trade_date) 不算）。
    """
    if not updates:
        return 0

    n_updated = 0
    with _connect(database_url) as conn:
        with conn.cursor() as cur:
            for start in range(0, len(updates), _BATCH_UPDATE_CHUNK):
                chunk = updates[start:start + _BATCH_UPDATE_CHUNK]
                values = ", ".join(
                    ["(%s::varchar, %s::date, %s::boolean, %s::smallint)"] * len(chunk)
                )
                sql = (
                    "UPDATE stock_daily_raw AS t"
                    " SET is_disposition = v.is_disposition,"
                    "     disposition_match_minutes = v.match_minutes"
                    f" FROM (VALUES {values})"
                    " AS v(symbol, trade_date, is_disposition, match_minutes)"
                    " WHERE t.symbol = v.symbol AND t.trade_date = v.trade_date"
                )
                cur.execute(sql, [x for row in chunk for x in row])
                n_updated += cur.rowcount
        conn.commit()
    return n_updated


_HOLDING_PCT_COLS = ("foreign_holding_pct", "insti_holding_pct", "trust_holding_pct")


def update_holding_pct_batch(
    database_url: str,
    updates: list[tuple[str, dt.date, float | None, float | None, float | None]],
) -> int:
    """批次覆寫 stock_daily_raw 的外資／法人／投信持股比例三欄。

    只 UPDATE 已存在的 row，不 INSERT：理由同 update_price_limits_batch —— 回補只有
    這三欄有值，走 upsert 會 INSERT 出一批其餘欄位全 NULL 的半套 row。

    逐欄 `COALESCE(新值, 既有值)`：算得出來就覆寫（既有值可能是錯的），值為 None
    （算不出來）時保留既有值，不寫 NULL。三欄都沒變的列不 UPDATE（冪等重跑不送
    no-op）；比對前先把新值轉成欄位精度 NUMERIC(8,4)——prepare 給到小數 6 位，不轉
    的話同一個值每次都會被當成有變。

    Args:
        database_url: PostgreSQL connection string.
        updates: list of (symbol, trade_date, foreign_holding_pct, insti_holding_pct,
                 trust_holding_pct)。三欄都是 None 的列由呼叫端濾掉。

    Returns:
        實際 UPDATE 的 row 數合計（不存在的 (symbol, trade_date) 與值沒變的列不算）。
    """
    if not updates:
        return 0

    set_clause = ", ".join(f"{c} = COALESCE(v.{c}, t.{c})" for c in _HOLDING_PCT_COLS)
    changed = " OR ".join(
        f"t.{c} IS DISTINCT FROM COALESCE(v.{c}, t.{c})" for c in _HOLDING_PCT_COLS
    )
    n_updated = 0
    with _connect(database_url) as conn:
        with conn.cursor() as cur:
            for start in range(0, len(updates), _BATCH_UPDATE_CHUNK):
                chunk = updates[start:start + _BATCH_UPDATE_CHUNK]
                values = ", ".join(
                    [
                        "(%s::varchar, %s::date,"
                        " %s::numeric(8,4), %s::numeric(8,4), %s::numeric(8,4))"
                    ] * len(chunk)
                )
                sql = (
                    "UPDATE stock_daily_raw AS t"
                    f" SET {set_clause}"
                    f" FROM (VALUES {values})"
                    f" AS v(symbol, trade_date, {', '.join(_HOLDING_PCT_COLS)})"
                    " WHERE t.symbol = v.symbol AND t.trade_date = v.trade_date"
                    f" AND ({changed})"
                )
                cur.execute(sql, [x for row in chunk for x in row])
                n_updated += cur.rowcount
        conn.commit()
    return n_updated


def update_margin_batch(
    database_url: str,
    updates: list[tuple[str, dt.date, dict]],
) -> int:
    """批次覆寫 stock_daily_raw 的 9 個融資融券欄位（--backfill-margin 用）。

    只 UPDATE 已存在的 row，不 INSERT：理由同 update_holding_pct_batch —— 回補只有
    這幾欄有值，走 upsert 會 INSERT 出一批其餘欄位全 NULL 的半套 row。
    新值為 NULL 的欄位保留舊值（COALESCE），與 upsert_daily_raw 的不變量一致：
    來源某欄解析失敗不可把已寫好的資料蓋成 NULL。

    Args:
        database_url: PostgreSQL connection string.
        updates: list of (symbol, trade_date, data_dict)，data_dict 的鍵同
                 `_PREV_MARGIN_COLS`（缺鍵視為 NULL）。

    Returns:
        實際 UPDATE 成功的 row 數合計（不存在的 (symbol, trade_date) 不算）。
    """
    if not updates:
        return 0

    casts = ", ".join(
        "%s::numeric" if c == "short_margin_ratio" else "%s::bigint"
        for c in _PREV_MARGIN_COLS
    )
    set_clause = ", ".join(f"{c} = COALESCE(v.{c}, t.{c})" for c in _PREV_MARGIN_COLS)
    n_updated = 0
    with _connect(database_url) as conn:
        with conn.cursor() as cur:
            for start in range(0, len(updates), _BATCH_UPDATE_CHUNK):
                chunk = updates[start:start + _BATCH_UPDATE_CHUNK]
                values = ", ".join([f"(%s::varchar, %s::date, {casts})"] * len(chunk))
                sql = (
                    f"UPDATE stock_daily_raw AS t SET {set_clause}"
                    f" FROM (VALUES {values})"
                    f" AS v(symbol, trade_date, {', '.join(_PREV_MARGIN_COLS)})"
                    " WHERE t.symbol = v.symbol AND t.trade_date = v.trade_date"
                )
                params: list = []
                for symbol, trade_date, data in chunk:
                    params.extend([symbol, trade_date])
                    params.extend(_safe(data.get(c)) for c in _PREV_MARGIN_COLS)
                cur.execute(sql, params)
                n_updated += cur.rowcount
        conn.commit()
    return n_updated


def load_symbols_for_date(database_url: str, trade_date: dt.date) -> set[str]:
    """回傳該交易日在 stock_daily_raw 已存在的 symbol 集合。

    給 --backfill-limits 先過濾用：交易所公布的是全市場標的（含權證等，單日約
    6700 筆），本 repo 只存 enabled 個股的兩百多列，其餘送上去只會命中 0 列。
    """
    with _connect(database_url) as conn:
        rows = conn.execute(
            "SELECT symbol FROM stock_daily_raw WHERE trade_date = %s", (trade_date,)
        ).fetchall()
    return {r[0] for r in rows}


def load_symbols_in_range(
    database_url: str, start: dt.date, end: dt.date
) -> list[str]:
    """回傳區間內在 stock_daily_raw 出現過的 symbol（去重、排序）。

    給 --backfill-holding-pct 決定要回補哪些檔：用 DB 既有列而非 stocks.enabled，
    才涵蓋區間內有資料、但現在已停用的個股。
    """
    with _connect(database_url) as conn:
        rows = conn.execute(
            "SELECT DISTINCT symbol FROM stock_daily_raw"
            " WHERE trade_date BETWEEN %s AND %s",
            (start, end),
        ).fetchall()
    return sorted({r[0] for r in rows})


class HoldingBase(NamedTuple):
    """daily 累加投信／法人持股的起點：起點那天的三欄，加上起點之後到 D 之前的買賣超合計。

    買賣超單位與 stock_daily_raw 相同（張）。起點就是前一個交易日時兩個合計為 0。
    """

    base_date: dt.date
    foreign_holding_pct: float
    insti_holding_pct: float
    trust_holding_pct: float
    trust_net_since: int
    dealer_net_since: int


_HOLDING_BASE_LOOKBACK_DAYS = 30

_HOLDING_BASE_SQL = """
WITH base AS (
    SELECT DISTINCT ON (symbol)
           symbol, trade_date AS base_date,
           foreign_holding_pct, insti_holding_pct, trust_holding_pct
    FROM stock_daily_raw
    WHERE trade_date < %(date)s AND trade_date >= %(since)s
      AND foreign_holding_pct IS NOT NULL
      AND insti_holding_pct IS NOT NULL
      AND trust_holding_pct IS NOT NULL
    ORDER BY symbol, trade_date DESC
)
SELECT b.symbol, b.base_date,
       b.foreign_holding_pct, b.insti_holding_pct, b.trust_holding_pct,
       COALESCE(SUM(r.trust_net), 0), COALESCE(SUM(r.dealer_net), 0)
FROM base b
LEFT JOIN stock_daily_raw r
       ON r.symbol = b.symbol
      AND r.trade_date > b.base_date AND r.trade_date < %(date)s
      AND r.trade_date >= %(since)s
GROUP BY b.symbol, b.base_date,
         b.foreign_holding_pct, b.insti_holding_pct, b.trust_holding_pct
HAVING COUNT(r.trade_date) = COUNT(r.trust_net)
   AND COUNT(r.trade_date) = COUNT(r.dealer_net)
"""


def load_holding_pct_base(
    database_url: str,
    date: dt.date,
    lookback_days: int = _HOLDING_BASE_LOOKBACK_DAYS,
) -> dict[str, HoldingBase]:
    """每檔在 D 之前最近一筆三欄持股比例都有值的列，作為 daily 累加的起點。

    起點不一定是前一個交易日：前幾天被限流或官方表抓失敗而寫 NULL 時，回溯到最近有值
    的那天，並把中間那幾天的投信／自營買賣超加總回傳，daily 就能自己接上。中間任一天
    買賣超是 NULL 就加不出來，該檔不回傳（寫 NULL，等輪流校正）。超過 lookback_days
    的起點不用：累加越久，跟 MoneyDJ 的校正差越多。

    已知缺口：HAVING 只擋得住「有列但買賣超是 NULL」；中間某天整列不存在（那天 daily
    沒跑、或該檔整檔被跳過）不會被發現，等於把那天的買賣超當成 0 加總，要等輪流校正
    修回來。要擋得對照交易日數，目前沒做。
    """
    params = {"date": date, "since": date - dt.timedelta(days=lookback_days)}
    rows = _fetch_all(database_url, _HOLDING_BASE_SQL, params)
    return {
        symbol: HoldingBase(
            base_date, float(foreign), float(insti), float(trust),
            int(trust_net), int(dealer_net),
        )
        for symbol, base_date, foreign, insti, trust, trust_net, dealer_net in rows
    }


# ---------------------------------------------------------------------------
# market_daily
# ---------------------------------------------------------------------------


# 期交所臺股期貨（大台）三大法人未平倉淨額：口數與金額（元）各 4 欄（3 法人＋合計）。
_FUTURES_OI_COLS = [
    f"txf_{who}_oi_net{suffix}"
    for who in ("foreign", "trust", "dealer", "total")
    for suffix in ("", "_amount")
]

# 台指 VIX 收盤值（欄名 → PG 型別，給 _update_market_columns_batch 的 cast 用）。
_VIX_COL_TYPES: dict[str, str] = {"tw_vix_close": "numeric"}
# 臺指選擇權未平倉 P/C 比（小數）。
_PC_RATIO_COL_TYPES: dict[str, str] = {"txo_pc_oi_ratio": "numeric"}

# 上市大盤當沖統計 6 欄（順序同 sources._DAY_TRADE_FIELDS）：股數／金額 bigint、占比 numeric。
_DAY_TRADE_COL_TYPES: dict[str, str] = {
    "day_trade_shares": "bigint",
    "day_trade_shares_pct": "numeric",
    "day_trade_buy_amount": "bigint",
    "day_trade_buy_amount_pct": "numeric",
    "day_trade_sell_amount": "bigint",
    "day_trade_sell_amount_pct": "numeric",
}

# 小台（mtx）／微台（tmf）原始未平倉口數：全市場、三大法人多方合計、空方合計。散戶多空比由下游算。
_MINI_FUTURES_OI_COLS = [
    f"{prefix}_{kind}"
    for prefix in ("mtx", "tmf")
    for kind in ("market_oi", "inst_long_oi", "inst_short_oi")
]


def upsert_market_daily(database_url: str, trade_date: dt.date, data: dict) -> None:
    """Upsert a single row into market_daily table.

    Args:
        database_url: PostgreSQL connection string.
        trade_date: The trading date.
        data: dict with keys: taiex_open, taiex_high, taiex_low, taiex_close,
              total_volume, margin_balance, margin_balance_change, foreign_net,
              以及 `_FUTURES_OI_COLS` 的台指期未平倉欄、`_VIX_COL_TYPES` 的台指 VIX 欄、
              `_DAY_TRADE_COL_TYPES` 的當沖統計欄、`_MINI_FUTURES_OI_COLS` 的小台／微台未平倉欄、
              `_PC_RATIO_COL_TYPES` 的臺指選擇權 P/C 比欄。
    """
    row = {"trade_date": trade_date, **data}
    cols = [
        "trade_date", "taiex_open", "taiex_high", "taiex_low", "taiex_close",
        "total_volume", "margin_balance", "margin_balance_change", "foreign_net",
        *_FUTURES_OI_COLS,
        *_VIX_COL_TYPES,
        *_DAY_TRADE_COL_TYPES,
        *_MINI_FUTURES_OI_COLS,
        *_PC_RATIO_COL_TYPES,
    ]
    # 帶入全部欄位，data 沒有的填 None（ON CONFLICT 的 COALESCE 會保留舊值）
    row = {c: row.get(c) for c in cols}
    placeholders = ", ".join(f"%({c})s" for c in cols)
    updates = ", ".join(
        f"{c} = COALESCE(EXCLUDED.{c}, market_daily.{c})"
        for c in cols if c != "trade_date"
    )
    sql = (
        f"INSERT INTO market_daily ({', '.join(cols)}) VALUES ({placeholders}) "
        f"ON CONFLICT (trade_date) DO UPDATE SET {updates}"
    )
    with _connect(database_url) as conn:
        conn.execute(sql, row)
        conn.commit()


def update_market_futures_oi_batch(
    database_url: str,
    updates: list[tuple[dt.date, dict]],
) -> int:
    """批次覆寫 market_daily 的台指期三大法人未平倉欄（--backfill-futures-oi 用）。

    只 UPDATE 已存在的 row，不 INSERT：只有期貨欄的列沒有大盤行情，卻會被
    `find_consensus_prev_trade_date` 當成 market_daily 的 D-1，打亂融資融券校正。
    新值為 NULL 的欄位保留舊值（COALESCE），與 upsert_market_daily 一致。

    Args:
        database_url: PostgreSQL connection string.
        updates: list of (trade_date, data_dict)，data_dict 的鍵同 `_FUTURES_OI_COLS`
                 （缺鍵視為 NULL）。

    Returns:
        實際 UPDATE 成功的 row 數合計（不存在的 trade_date 不算）。
    """
    return _update_market_columns_batch(
        database_url, {c: "bigint" for c in _FUTURES_OI_COLS}, updates
    )



def update_market_mini_futures_oi_batch(
    database_url: str,
    updates: list[tuple[dt.date, dict]],
) -> int:
    """批次覆寫 market_daily 的小台／微台未平倉 6 欄（tools/backfill_mini_futures_oi.py 用）。

    只 UPDATE 已存在的 row、不 INSERT，理由同 `update_market_futures_oi_batch`。
    新值為 NULL 的欄位保留舊值。

    Args:
        database_url: PostgreSQL connection string.
        updates: list of (trade_date, data_dict)，data_dict 的鍵同 `_MINI_FUTURES_OI_COLS`
                 （缺鍵視為 NULL）。

    Returns:
        實際 UPDATE 成功的 row 數合計。
    """
    return _update_market_columns_batch(
        database_url, {c: "bigint" for c in _MINI_FUTURES_OI_COLS}, updates
    )


def update_market_vix_batch(
    database_url: str,
    updates: list[tuple[dt.date, dict]],
) -> int:
    """批次覆寫 market_daily 的台指 VIX 收盤值（--backfill-vix 用）。

    只 UPDATE 已存在的 row、不 INSERT，理由同 `update_market_futures_oi_batch`。
    updates 的 data_dict 鍵為 `tw_vix_close`。
    """
    return _update_market_columns_batch(database_url, _VIX_COL_TYPES, updates)


def update_market_pc_ratio_batch(
    database_url: str,
    updates: list[tuple[dt.date, dict]],
) -> int:
    """批次覆寫 market_daily 的臺指選擇權未平倉 P/C 比（tools/backfill_pc_ratio.py 用）。

    只 UPDATE 已存在的 row、不 INSERT，理由同 `update_market_futures_oi_batch`。
    updates 的 data_dict 鍵為 `txo_pc_oi_ratio`。
    """
    return _update_market_columns_batch(database_url, _PC_RATIO_COL_TYPES, updates)


def update_market_day_trade_batch(
    database_url: str,
    updates: list[tuple[dt.date, dict]],
) -> int:
    """批次覆寫 market_daily 的上市當沖統計 6 欄（daily 的往前第 3 個交易日校正用）。

    只 UPDATE 已存在的 row、不 INSERT，理由同 `update_market_futures_oi_batch`。
    updates 的 data_dict 鍵同 `_DAY_TRADE_COL_TYPES`。
    """
    return _update_market_columns_batch(database_url, _DAY_TRADE_COL_TYPES, updates)


def _update_market_columns_batch(
    database_url: str,
    col_types: dict[str, str],
    updates: list[tuple[dt.date, dict]],
) -> int:
    """批次覆寫 market_daily 指定欄位：只 UPDATE 已存在的 row、新值 NULL 保留舊值。

    大台期貨未平倉回補、小台／微台未平倉、VIX 回補、P/C 比、當沖校正共用。不 INSERT 的理由見
    `update_market_futures_oi_batch`。

    Args:
        database_url: PostgreSQL connection string.
        col_types: 欄名 → PG 型別（VALUES 的 cast 用，如 "bigint"、"numeric"）；
                   依插入順序決定 VALUES 的欄序。
        updates: list of (trade_date, data_dict)，data_dict 缺鍵視為 NULL。

    Returns:
        實際 UPDATE 成功的 row 數合計（不存在的 trade_date 不算）。
    """
    if not updates:
        return 0

    cols = list(col_types)
    casts = ", ".join(f"%s::{col_types[c]}" for c in cols)
    set_clause = ", ".join(f"{c} = COALESCE(v.{c}, t.{c})" for c in cols)
    n_updated = 0
    with _connect(database_url) as conn:
        with conn.cursor() as cur:
            for start in range(0, len(updates), _BATCH_UPDATE_CHUNK):
                chunk = updates[start:start + _BATCH_UPDATE_CHUNK]
                values = ", ".join([f"(%s::date, {casts})"] * len(chunk))
                sql = (
                    f"UPDATE market_daily AS t SET {set_clause}"
                    f" FROM (VALUES {values})"
                    f" AS v(trade_date, {', '.join(cols)})"
                    " WHERE t.trade_date = v.trade_date"
                )
                params: list = []
                for trade_date, data in chunk:
                    params.append(trade_date)
                    params.extend(_safe(data.get(c)) for c in cols)
                cur.execute(sql, params)
                n_updated += cur.rowcount
        conn.commit()
    return n_updated


def load_market_dates_in_range(
    database_url: str, start: dt.date, end: dt.date
) -> set[dt.date]:
    """回傳 [start, end] 內 market_daily 已存在的 trade_date（--backfill-futures-oi 用）。"""
    with _connect(database_url) as conn:
        rows = conn.execute(
            "SELECT trade_date FROM market_daily WHERE trade_date BETWEEN %s AND %s",
            (start, end),
        ).fetchall()
    return {r[0] for r in rows}


def load_missing_market_columns(database_url: str, cols: Iterable[str]) -> list[str]:
    """cols 裡 market_daily 還沒有的欄位（依 cols 順序）。

    一次性回補 script 用：欄位由 tw-stock-rawdata 的 init_schema 建立，script 不建欄，
    先檢查才不會模擬顯示可寫、--apply 打完期交所請求後才因欄位不存在失敗。
    """
    with psycopg.connect(database_url) as conn:
        conn.read_only = True
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = current_schema() AND table_name = 'market_daily'"
        ).fetchall()
    existing = {r[0] for r in rows}
    return [c for c in cols if c not in existing]


def find_prev_market_trade_date(
    database_url: str, date: dt.date, n: int
) -> dt.date | None:
    """回傳 market_daily 中早於 date 的第 n 個 trade_date（n=1 為前一個）；不足則 None。

    當沖統計校正用：daily 重抓往前第 3 個交易日（T+2 更新後的最終值）。
    """
    with _connect(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date FROM market_daily WHERE trade_date < %s"
            " ORDER BY trade_date DESC OFFSET %s LIMIT 1",
            (date, n - 1),
        )
        row = cur.fetchone()
    return row[0] if row else None


def find_next_market_trade_date(database_url: str, date: dt.date) -> dt.date | None:
    """回傳 market_daily 在 date 之後的第一個 trade_date；沒有則 None。

    重寫歷史日後的大盤融資收尾校正用：D 的餘額要以 D 下一交易日公布的前日餘額為準。
    """
    with _connect(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT MIN(trade_date) FROM market_daily WHERE trade_date > %s", (date,)
        )
        row = cur.fetchone()
    return row[0] if row else None


# ---------------------------------------------------------------------------
# stock_holder_percent (大戶 / 散戶持股佔比)
# ---------------------------------------------------------------------------


def upsert_holder_percent(
    database_url: str,
    trade_date: dt.date,
    rows: list[tuple[str, str | None, float | None, float | None]],
) -> int:
    """Upsert 大戶 / 散戶持股佔比 rows into stock_holder_percent.

    Args:
        database_url: PostgreSQL connection string.
        trade_date: TDCC 資料日期（週五結算日）。
        rows: list of (symbol, name, major_ratio, retail_ratio)。
            major_ratio / retail_ratio 為小數（如 0.7572 / 0.1520），可為 None。

    Returns:
        實際 upsert 的 row 數。
    """
    if not rows:
        return 0

    params = []
    for symbol, name, ratio, retail in rows:
        symbol = str(symbol).strip()
        if not symbol:
            continue
        clean_name = None if name is None else str(name).strip() or None
        params.append((symbol, trade_date, clean_name, _safe(ratio), _safe(retail)))
    if not params:
        return 0

    # retail_ratio 用 COALESCE 不覆寫：偶發解析失敗（None）時不可把歷史散戶蓋成 NULL。
    sql = (
        "INSERT INTO stock_holder_percent"
        " (symbol, trade_date, name, major_ratio, retail_ratio)"
        " VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (symbol, trade_date) DO UPDATE SET"
        "     name = COALESCE(EXCLUDED.name, stock_holder_percent.name),"
        "     major_ratio = EXCLUDED.major_ratio,"
        "     retail_ratio = COALESCE(EXCLUDED.retail_ratio, stock_holder_percent.retail_ratio)"
    )

    with _connect(database_url) as conn:
        with conn.cursor() as cur:
            cur.executemany(sql, params)
        conn.commit()
    return len(params)


# ---------------------------------------------------------------------------
# etfs / etf_daily（熱門 ETF 規模與受益人數）
# ---------------------------------------------------------------------------

_ETF_DAILY_VALUE_COLS = ("units", "nav", "aum_100m", "holders")


def get_enabled_etfs(database_url: str) -> list[tuple[str, str]]:
    """回傳 etfs 清單中啟用的 (symbol, name)，依代號排序。"""
    rows = _fetch_all(
        database_url,
        "SELECT symbol, name FROM etfs WHERE enabled = TRUE ORDER BY symbol",
    )
    return [(r[0], r[1]) for r in rows]


def upsert_etf_daily(database_url: str, rows: list[dict]) -> int:
    """Upsert etf_daily：每個值欄都 COALESCE，缺鍵視為 NULL、不覆寫既有值。

    一列由多個來源各寫一部分：daily 寫 units / nav / aum_100m（MIS）、--dahu 寫
    holders（TDCC）、月規模回補只寫 aum_100m，彼此不可互相蓋成 NULL。

    Args:
        database_url: PostgreSQL connection string.
        rows: dict 的鍵為 symbol、trade_date，加上 units / nav / aum_100m / holders 的任意子集。

    Returns:
        實際送出的 row 數（symbol 為空的列不算）。
    """
    params = []
    for row in rows:
        symbol = str(row.get("symbol") or "").strip()
        if not symbol:
            continue
        params.append(
            (symbol, row["trade_date"], *(_safe(row.get(c)) for c in _ETF_DAILY_VALUE_COLS))
        )
    if not params:
        return 0

    cols = ", ".join(_ETF_DAILY_VALUE_COLS)
    updates = ", ".join(f"{c} = COALESCE(EXCLUDED.{c}, etf_daily.{c})" for c in _ETF_DAILY_VALUE_COLS)
    sql = (
        f"INSERT INTO etf_daily (symbol, trade_date, {cols})"
        f" VALUES (%s, %s, {', '.join(['%s'] * len(_ETF_DAILY_VALUE_COLS))})"
        f" ON CONFLICT (symbol, trade_date) DO UPDATE SET {updates}"
    )
    with _connect(database_url) as conn:
        with conn.cursor() as cur:
            cur.executemany(sql, params)
        conn.commit()
    return len(params)


def _consensus_prev_trade_date(cur, before_date: dt.date) -> dt.date | None:
    """找 stock_daily_raw 與 market_daily 都同意的前一個交易日。

    任一邊缺日（兩邊 MAX(trade_date) < before_date 不一致）就回傳 None，
    避免在 gap 情境下把資料寫到錯誤的歷史 row。
    """
    cur.execute(
        "SELECT MAX(trade_date) FROM stock_daily_raw WHERE trade_date < %s",
        (before_date,),
    )
    row = cur.fetchone()
    sd_prev = row[0] if row else None
    cur.execute(
        "SELECT MAX(trade_date) FROM market_daily WHERE trade_date < %s",
        (before_date,),
    )
    row = cur.fetchone()
    md_prev = row[0] if row else None
    if sd_prev is None or md_prev is None or sd_prev != md_prev:
        return None
    return sd_prev


def correct_prev_margin_balance(
    database_url: str, current_date: dt.date, api_prev_balance: int
) -> tuple[dt.date, int | None, int, int | None, int | None] | None:
    """Reconcile DB 上 D-1 的 margin_balance / margin_balance_change 與 D 日 API
    回報的「前日餘額」。

    流程：
    1. 找真正的 D-1：stock_daily_raw 與 market_daily 兩邊獨立查 MAX(trade_date),
       必須一致；任一邊缺日就放棄修正（避免在 gap 情境下寫到錯的歷史 row）。
    2. 算出新的 (balance, change)：
       - new_balance = api_prev_balance
       - new_change = api_prev_balance − D-2.margin_balance；D-2 同樣須兩邊共識，
         若 D-2 不存在共識或 D-2.margin_balance 為 NULL → new_change = NULL
         （誠實表達 delta 未知）。
    3. 若新值與現值任一欄位不同（含 NULL），就一併 UPDATE。即使 balance 已一致、
       但 change 仍 stale（例如先前 D-2 缺料時 change 存成 NULL，現在 D-2 已補齊）
       也會被修復。

    Args:
        database_url: PostgreSQL connection string.
        current_date: D 日（剛 fetch 的這天）。
        api_prev_balance: D 日 API row[4] × 1000（TWSE 當下回報的前日餘額，元）。

    Returns:
        (prev_trade_date, old_balance, new_balance, old_change, new_change) 若有更新；
        None 若找不到 D-1 共識日、market_daily 缺該日、或新舊值完全一致。
    """
    with _connect(database_url) as conn:
        with conn.cursor() as cur:
            prev_trade_date = _consensus_prev_trade_date(cur, current_date)
            if prev_trade_date is None:
                return None

            cur.execute(
                "SELECT margin_balance, margin_balance_change FROM market_daily "
                "WHERE trade_date = %s",
                (prev_trade_date,),
            )
            row = cur.fetchone()
            if row is None:
                # _consensus_prev_trade_date 已確認 market_daily 有此日，這裡是防禦性檢查。
                return None
            prev_balance, prev_change = row

            prev_prev_date = _consensus_prev_trade_date(cur, prev_trade_date)
            prev_prev_balance: int | None = None
            if prev_prev_date is not None:
                cur.execute(
                    "SELECT margin_balance FROM market_daily WHERE trade_date = %s",
                    (prev_prev_date,),
                )
                row = cur.fetchone()
                if row is not None:
                    prev_prev_balance = row[0]
            new_change = (
                api_prev_balance - prev_prev_balance
                if prev_prev_balance is not None
                else None
            )

            if prev_balance == api_prev_balance and prev_change == new_change:
                return None

            cur.execute(
                "UPDATE market_daily SET margin_balance = %s, margin_balance_change = %s "
                "WHERE trade_date = %s",
                (api_prev_balance, new_change, prev_trade_date),
            )
            conn.commit()
            return (prev_trade_date, prev_balance, api_prev_balance, prev_change, new_change)
