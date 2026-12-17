"""Database connection pool management and schema initialization (RawData side)."""

from __future__ import annotations

import datetime as dt

import psycopg
from psycopg_pool import ConnectionPool

_pool: ConnectionPool | None = None
_partition_years: set[int] = set()


def get_pool(database_url: str) -> ConnectionPool:
    """Return the singleton connection pool, creating it if needed."""
    global _pool
    if _pool is None:
        _pool = ConnectionPool(database_url, min_size=1, max_size=5)
        _pool.wait()
    return _pool


def close_pool() -> None:
    """Close the connection pool."""
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def ensure_partition(conn: psycopg.Connection, trade_date: dt.date) -> None:
    """Create yearly partition for stock_daily_raw if missing.

    RawData side only owns stock_daily_raw partitions.
    """
    year = trade_date.year
    if year in _partition_years:
        return

    start = f"{year}-01-01"
    end = f"{year + 1}-01-01"

    part_name = f"stock_daily_raw_{year}"
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {part_name} PARTITION OF stock_daily_raw"
        f" FOR VALUES FROM ('{start}') TO ('{end}')"
    )
    _partition_years.add(year)


_SCHEMA_SQL = """
-- Function: auto-update updated_time
-- 注意：此 function 在 TWStockAnalysis repo 也定義一份，必須兩邊字面一致。
CREATE OR REPLACE FUNCTION update_updated_time()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_time = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- stocks
CREATE TABLE IF NOT EXISTS stocks (
    symbol             VARCHAR(10)  PRIMARY KEY,
    name               VARCHAR(50)  NOT NULL DEFAULT '',
    industry_type      INTEGER      DEFAULT NULL,
    industry_desc      VARCHAR(100) NOT NULL DEFAULT '',
    volume_type        SMALLINT     NOT NULL DEFAULT 0,
    issued_shares      BIGINT       DEFAULT NULL,
    market_type        VARCHAR(4)   DEFAULT NULL,
    enabled            BOOLEAN      NOT NULL DEFAULT FALSE,
    alpha_pick_enabled BOOLEAN      NOT NULL DEFAULT TRUE,
    created_time       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_time       TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);
-- 既有資料庫的線上 migration：補上市場別欄（idempotent）。
-- 值為 'twse' / 'tpex'，由 TWStockAnalysis-RealtimeJob/scripts/backfill_market_type.py 填；本 repo 只讀不寫，
-- 用來讓上櫃股跳過 TWSE 逐檔月表 fallback（見 _fetch_ohlcv_with_fallback）。
ALTER TABLE stocks ADD COLUMN IF NOT EXISTS market_type VARCHAR(4);
CREATE INDEX IF NOT EXISTS idx_stocks_enabled ON stocks (enabled) WHERE enabled = TRUE;

-- stock_daily_raw (partitioned by year)
CREATE TABLE IF NOT EXISTS stock_daily_raw (
    symbol                      VARCHAR(10)  NOT NULL,
    trade_date                  DATE         NOT NULL,
    name                        VARCHAR(50),
    open                        NUMERIC(12,2),
    close                       NUMERIC(12,2),
    high                        NUMERIC(12,2),
    low                         NUMERIC(12,2),
    volume                      BIGINT,
    turnover_rate               NUMERIC(10,6),
    foreign_net                 BIGINT,
    trust_net                   BIGINT,
    dealer_net                  BIGINT,
    institutional_investors_net BIGINT,
    margin_buy                  BIGINT,
    margin_sell                 BIGINT,
    margin_balance              BIGINT,
    margin_change               BIGINT,
    short_sell                  BIGINT,
    short_buy                   BIGINT,
    short_balance               BIGINT,
    short_change                BIGINT,
    short_margin_ratio          NUMERIC(8,6),
    foreign_holding_pct         NUMERIC(8,4),
    insti_holding_pct           NUMERIC(8,4),
    trust_holding_pct           NUMERIC(8,4),
    limit_up                    NUMERIC(12,2),
    limit_down                  NUMERIC(12,2),
    is_disposition              BOOLEAN,
    disposition_match_minutes   SMALLINT,
    created_time                TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_time                TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (symbol, trade_date)
) PARTITION BY RANGE (trade_date);

CREATE INDEX IF NOT EXISTS idx_raw_trade_date ON stock_daily_raw (trade_date);
CREATE INDEX IF NOT EXISTS idx_raw_symbol ON stock_daily_raw (symbol);

-- market_daily (大盤每日交易行情)
CREATE TABLE IF NOT EXISTS market_daily (
    trade_date            DATE PRIMARY KEY,
    taiex_open            NUMERIC(12,2),
    taiex_high            NUMERIC(12,2),
    taiex_low             NUMERIC(12,2),
    taiex_close           NUMERIC(12,2),
    total_volume          BIGINT,         -- 成交金額（元，FMTQIK）；欄名沿用，下游在讀
    margin_balance        BIGINT,
    margin_balance_change BIGINT,
    foreign_net           BIGINT,
    txf_foreign_oi_net         BIGINT,
    txf_foreign_oi_net_amount  BIGINT,
    txf_trust_oi_net           BIGINT,
    txf_trust_oi_net_amount    BIGINT,
    txf_dealer_oi_net          BIGINT,
    txf_dealer_oi_net_amount   BIGINT,
    txf_total_oi_net           BIGINT,
    txf_total_oi_net_amount    BIGINT,
    tw_vix_close               NUMERIC(8,2),
    day_trade_shares           BIGINT,
    day_trade_shares_pct       NUMERIC(6,4),
    day_trade_buy_amount       BIGINT,
    day_trade_buy_amount_pct   NUMERIC(6,4),
    day_trade_sell_amount      BIGINT,
    day_trade_sell_amount_pct  NUMERIC(6,4),
    mtx_market_oi              BIGINT,
    mtx_inst_long_oi           BIGINT,
    mtx_inst_short_oi          BIGINT,
    tmf_market_oi              BIGINT,
    tmf_inst_long_oi           BIGINT,
    tmf_inst_short_oi          BIGINT,
    txo_pc_oi_ratio            NUMERIC(6,4),
    created_time          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_time          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
-- 既有資料庫的線上 migration：補上後加的台指期三大法人未平倉欄（idempotent）。
-- 來源：期交所「三大法人－區分各期貨契約」，只取臺股期貨（大台，TXF）。
-- txf_*_oi_net：多空未平倉口數淨額（口），正 = 淨多單、負 = 淨空單。
-- txf_*_oi_net_amount：多空未平倉契約金額淨額（元；期交所原始單位千元 × 1000）。
-- total = 外資及陸資 + 投信 + 自營商；任一身份別缺席時為 NULL（不把缺的當 0）。
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS txf_foreign_oi_net        BIGINT;
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS txf_foreign_oi_net_amount BIGINT;
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS txf_trust_oi_net          BIGINT;
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS txf_trust_oi_net_amount   BIGINT;
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS txf_dealer_oi_net         BIGINT;
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS txf_dealer_oi_net_amount  BIGINT;
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS txf_total_oi_net          BIGINT;
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS txf_total_oi_net_amount   BIGINT;
-- tw_vix_close：台指 VIX（臺指選擇權波動率指數，期交所編製）13:45 收盤值。
-- daily 取期交所當日檔；--backfill-vix 取月檔（期交所只保留近 4 個月）。
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS tw_vix_close NUMERIC(8,2);
-- day_trade_*：上市大盤當沖統計，照 TWSE TWTB4U「當日沖銷交易統計資訊」原樣存。
-- shares（股）、buy/sell_amount（元）；*_pct 為占市場比重，存小數（26.1% → 0.2610）。
-- T 日初版、T+2 為最終值；daily 以往前第 3 個交易日重抓校正（見 run._settle_market_day_trade）。
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS day_trade_shares          BIGINT;
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS day_trade_shares_pct      NUMERIC(6,4);
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS day_trade_buy_amount      BIGINT;
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS day_trade_buy_amount_pct  NUMERIC(6,4);
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS day_trade_sell_amount     BIGINT;
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS day_trade_sell_amount_pct NUMERIC(6,4);
-- mtx_*／tmf_*：小型臺指（小台）／微型臺指（微台）期貨的原始未平倉口數（口），給下游算散戶多空比。
-- *_market_oi：全市場未平倉量（期交所 futDataDown 一般盤各月份含週契約的未沖銷契約數加總，
--   不含價差與盤後列）。*_inst_long_oi／*_inst_short_oi：三大法人多方／空方未平倉口數合計
--   （futContractsDateDown，小台 commodityId=MXF、微台 TMF）；任一身份別缺席時為 NULL。
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS mtx_market_oi     BIGINT;
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS mtx_inst_long_oi  BIGINT;
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS mtx_inst_short_oi BIGINT;
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS tmf_market_oi     BIGINT;
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS tmf_inst_long_oi  BIGINT;
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS tmf_inst_short_oi BIGINT;
-- txo_pc_oi_ratio：臺指選擇權（TXO）未平倉 Put/Call 比（賣權 ÷ 買權未平倉量），期交所公布值，
-- 存小數（52.61% → 0.5261）。daily 取期交所 pcRatioDown；歷史用 tools/backfill_pc_ratio.py 回補。
ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS txo_pc_oi_ratio NUMERIC(6,4);

-- stock_holder_percent (大戶 / 散戶持股佔比)
-- 資料來源：TDCC 集保戶股權分散表，每週更新一次（trade_date 為週五結算日）。
-- major_ratio：超過 400 張（> 400,000 股）的級距占集保庫存數比例，如 0.7572。
-- retail_ratio：20 張以下（<= 20,000 股）的級距占集保庫存數比例，如 0.1520。
CREATE TABLE IF NOT EXISTS stock_holder_percent (
    symbol        VARCHAR(10) NOT NULL,
    trade_date    DATE        NOT NULL,
    name          VARCHAR(50),
    major_ratio   NUMERIC(8,6),
    retail_ratio  NUMERIC(8,6),
    created_time  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_time  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (symbol, trade_date)
);
-- 既有資料庫的線上 migration：補上後加的 retail_ratio 欄（idempotent）。
ALTER TABLE stock_holder_percent ADD COLUMN IF NOT EXISTS retail_ratio NUMERIC(8,6);
CREATE INDEX IF NOT EXISTS idx_holder_percent_trade_date
    ON stock_holder_percent (trade_date);

-- etfs：要追蹤規模與受益人數的 ETF 清單（手動維護，見 README「ETF 規模與受益人數」）。
CREATE TABLE IF NOT EXISTS etfs (
    symbol        VARCHAR(10) PRIMARY KEY,
    name          VARCHAR(50) NOT NULL DEFAULT '',
    enabled       BOOLEAN     NOT NULL DEFAULT TRUE,
    created_time  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_time  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- etf_daily：ETF 每日規模（daily，TWSE MIS all_etf.txt）與每週受益人數（--dahu，TDCC）。
-- 一列可能只有部分欄位：TDCC 週資料日只有 holders、月規模回補列只有 aum_100m。
CREATE TABLE IF NOT EXISTS etf_daily (
    symbol        VARCHAR(10)   NOT NULL,
    trade_date    DATE          NOT NULL,
    units         BIGINT,         -- 已發行受益權單位數（MIS c）
    nav           NUMERIC(12,4),  -- 前一營業日單位淨值（MIS h）
    aum_100m      NUMERIC(12,2),  -- 規模（億元）= units × nav ÷ 1e8；月底回補列取 e添富月規模
    holders       INTEGER,        -- 受益人數（TDCC 分散表合計人數；只有週資料日有值）
    created_time  TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
    updated_time  TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
    PRIMARY KEY (symbol, trade_date)
);

-- 既有資料庫的線上 migration：補上後加的漲跌停欄（idempotent）。
ALTER TABLE stock_daily_raw ADD COLUMN IF NOT EXISTS limit_up   NUMERIC(12,2);
ALTER TABLE stock_daily_raw ADD COLUMN IF NOT EXISTS limit_down NUMERIC(12,2);

-- 既有資料庫的線上 migration：補上後加的處置股欄（idempotent）。
-- is_disposition：TRUE = 該交易日落在處置期間內；FALSE = 該日已成功取得該市場處置
--   名單且此檔不在名單；NULL = 當日名單取得失敗或尚未回補（下游需容忍 NULL）。
-- disposition_match_minutes：處置期間的撮合間隔分鐘數（實測值域 2/5/10/20/25/45/60），
--   非處置日寫 0 而非 NULL —— upsert 的 COALESCE 不以 NULL 覆寫舊值，若非處置寫 NULL，
--   前一段處置留下的分鐘數會永遠清不掉，變成「非處置卻每 20 分鐘撮合」的矛盾列。
ALTER TABLE stock_daily_raw ADD COLUMN IF NOT EXISTS is_disposition            BOOLEAN;
ALTER TABLE stock_daily_raw ADD COLUMN IF NOT EXISTS disposition_match_minutes SMALLINT;

-- 既有資料庫的線上 migration：補上後加的投信持股比例欄（idempotent）。
-- trust_holding_pct：MoneyDJ 投信估計持股 ÷ 股本，分母由同頁的三大法人比例反推
--   （見 prepare_moneydj_holding_pct）。是 MoneyDJ 以累計買賣超推估的值，非官方數字。
ALTER TABLE stock_daily_raw ADD COLUMN IF NOT EXISTS trust_holding_pct NUMERIC(8,4);

-- Triggers for updated_time
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger WHERE tgname = 'trg_stocks_updated'
    ) THEN
        CREATE TRIGGER trg_stocks_updated BEFORE UPDATE ON stocks
            FOR EACH ROW EXECUTE FUNCTION update_updated_time();
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger WHERE tgname = 'trg_raw_updated'
    ) THEN
        CREATE TRIGGER trg_raw_updated BEFORE UPDATE ON stock_daily_raw
            FOR EACH ROW EXECUTE FUNCTION update_updated_time();
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger WHERE tgname = 'trg_market_daily_updated'
    ) THEN
        CREATE TRIGGER trg_market_daily_updated BEFORE UPDATE ON market_daily
            FOR EACH ROW EXECUTE FUNCTION update_updated_time();
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger WHERE tgname = 'trg_holder_percent_updated'
    ) THEN
        CREATE TRIGGER trg_holder_percent_updated BEFORE UPDATE ON stock_holder_percent
            FOR EACH ROW EXECUTE FUNCTION update_updated_time();
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger WHERE tgname = 'trg_etfs_updated'
    ) THEN
        CREATE TRIGGER trg_etfs_updated BEFORE UPDATE ON etfs
            FOR EACH ROW EXECUTE FUNCTION update_updated_time();
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger WHERE tgname = 'trg_etf_daily_updated'
    ) THEN
        CREATE TRIGGER trg_etf_daily_updated BEFORE UPDATE ON etf_daily
            FOR EACH ROW EXECUTE FUNCTION update_updated_time();
    END IF;
END $$;
"""


def init_schema(pool: ConnectionPool) -> None:
    """Execute DDL to create RawData side tables, indexes, triggers."""
    with pool.connection() as conn:
        conn.execute(_SCHEMA_SQL)
        conn.commit()
    print("RawData schema 初始化完成")
