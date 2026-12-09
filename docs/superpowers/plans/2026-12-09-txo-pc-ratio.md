# 臺指選擇權未平倉 Put/Call 比 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `market_daily` 新增 `txo_pc_oi_ratio`，daily 每天寫入，並以一次性 script 回補 DEV／PROD 既有日期。

**Architecture:** 期交所 `pcRatioDown` → `sources.fetch_taifex_pc_ratio`（原始字串表）→
`prepare.prepare_taifex_pc_ratio`（{date: {"txo_pc_oi_ratio": 小數}}）。daily 併入
`run._fetch_and_upsert_market_daily`；回補由 `tools/backfill_pc_ratio.py` 按日曆月切段、
只 UPDATE（`db_utils.update_market_pc_ratio_batch`）。

**Tech Stack:** Python 3.13、requests、pandas、psycopg、pytest

**Spec:** `docs/superpowers/specs/2026-12-09-txo-pc-ratio-design.md`

## Global Constraints

- 欄位：`txo_pc_oi_ratio NUMERIC(6,4)`，存小數：期交所 `52.61` → `0.5261`（`round(v / 100, 4)`）。
- 來源欄名：`日期`、`買賣權未平倉量比率%`；日期格式 `2026/12/09`。
- 端點 `POST https://www.taifex.com.tw/cht/3/pcRatioDown`，form `down_type=""`、
  `queryStartDate=YYYY/MM/DD`、`queryEndDate=YYYY/MM/DD`；一次最多一個月。
- 回補只 UPDATE 不 INSERT；daily 的 upsert 維持 COALESCE。
- P/C 來源失敗只讓這欄缺，不影響 `market_daily` 其他欄。
- 每個 commit 前 `pytest tests/unit/` 全綠。commit message 繁中、不加 `Co-Authored-By`。
- 同步更新 `README.md`、`CLAUDE.md`。

## Review Focus

- 尾逗號：每列比表頭多一個逗號，沒設 `index_col=False` 會整列錯位、把成交量比當成未平倉比 → Task 2 測試用實抓 fixture 驗欄位對齊。
- 休市／未來日只有表頭 → daily 印「期交所沒有 {date}」、不寫欄位 → Task 3 測試。
- 一個月上限 alert（「日期時間錯誤」）→ 錯誤訊息要講「一次最多查一個月」→ Task 2 測試。
- 回補時 DB 還沒建欄（PROD 部署前）→ 不能先打 60 次期交所才失敗 → Task 4 測試。
- 比率欄是 `-`／空白 → 略過該日，不寫 0 → Task 2 測試。

---

### Task 1: 共用 `month_chunks` 與欄位存在檢查（refactor，行為不變）

**Files:**
- Modify: `src/tw_stock_rawdata/sources.py`（TAIFEX 區段加 `month_chunks`）
- Modify: `src/tw_stock_rawdata/db_utils.py`（加 `load_missing_market_columns`）
- Modify: `tools/backfill_mini_futures_oi.py`（刪本地版、改 import）
- Test: `tests/unit/test_backfill_mini_futures_oi.py`（monkeypatch 改新名）

**Interfaces:**
- Produces: `sources.month_chunks(start: dt.date, end: dt.date) -> list[tuple[dt.date, dt.date]]`（原樣搬移）；
  `db_utils.load_missing_market_columns(database_url: str, cols: Iterable[str]) -> list[str]`
  （原 `load_missing_mini_columns` 的 SQL，比對對象改為參數 `cols`，回傳順序同 `cols`）。

- [ ] **Step 1:** 搬移兩個函式；mini script 改為 `from tw_stock_rawdata.sources import month_chunks`、
  `load_missing_market_columns(database_url, _MINI_FUTURES_OI_COLS)`；mini 測試的
  `monkeypatch.setattr(script, "load_missing_mini_columns", ...)` 改為
  `"load_missing_market_columns", lambda url, cols: [...]`。`script.month_chunks` 測試不改（import 後仍是模組屬性）。
- [ ] **Step 2:** `pytest tests/unit/` → 全綠。
- [ ] **Step 3:** commit `refactor(tools): month_chunks 與欄位存在檢查搬進 package 共用`

### Task 2: 抓取與解析（sources + prepare）

**Files:**
- Create: `tests/fixtures/taifex_pcratio_20261109_20261209.csv`（2026-12-09 實抓原檔，cp950，23 個交易日）
- Create: `tests/unit/test_taifex_pc_ratio.py`
- Modify: `src/tw_stock_rawdata/sources.py`、`src/tw_stock_rawdata/prepare.py`

**Interfaces:**
- Produces: `sources.TAIFEX_PC_RATIO_DOWN_URL`；
  `sources.fetch_taifex_pc_ratio(session, start: dt.date, end: dt.date) -> pd.DataFrame`（`@_retry_on_transient`）；
  `prepare.prepare_taifex_pc_ratio(df: pd.DataFrame) -> dict[dt.date, dict[str, float]]`。

- [ ] **Step 1: 寫失敗測試**（`_PostSession`／`_alert_page` 照 `test_taifex_mini_futures.py` 的寫法）
  - `test_fetch_posts_form`：`session.calls == [(TAIFEX_PC_RATIO_DOWN_URL, {"down_type": "", "queryStartDate": "2026/11/09", "queryEndDate": "2026/12/09"})]`
  - `test_fetch_columns_not_shifted_by_trailing_comma`：fixture → `len(df) == 23`、`df["日期"].iloc[0] == "2026/12/09"`、`df["買賣權未平倉量比率%"].iloc[0] == "52.61"`、`df["買賣權成交量比率%"].iloc[0] == "90.92"`
  - `test_fetch_range_alert_explains_one_month_limit`：alert「日期時間錯誤 DateTime error」→ `DataUnavailableError` match `"一個月"`
  - `test_fetch_header_only_returns_empty`：只有表頭 → `df.empty`
  - `test_prepare_fixture`：`out[date(2026,12,9)] == {"txo_pc_oi_ratio": 0.5261}`、`out[date(2026,12,8)] == {"txo_pc_oi_ratio": 0.5057}`、`len(out) == 23`
  - `test_prepare_empty_df_is_empty_dict`
  - `test_prepare_missing_column_raises`：缺「買賣權未平倉量比率%」→ `DataUnavailableError`
  - `test_prepare_unparseable_ratio_skips_day`：比率 `-` 的那天不在回傳值
  - `test_prepare_unparseable_date_raises`：日期 `abc` → `DataUnavailableError`
- [ ] **Step 2:** `pytest tests/unit/test_taifex_pc_ratio.py -v` → FAIL（ImportError）
- [ ] **Step 3: 實作**
  - fetch：POST → `_taifex_csv_text(content, start, end, f"該端點一次最多查一個月（{start} ~ {end}）")` → `pd.read_csv(..., dtype=str, index_col=False)`。docstring 記尾逗號、休市只有表頭、歷史從 2001-12 起。
  - prepare：欄名 strip；缺欄丟錯；逐列 `_clean_number(比率)` 為 None 則略過；`_parse_date_any` 失敗丟錯；值 `round(v / 100, 4)`。
- [ ] **Step 4:** 該檔 PASS、`pytest tests/unit/` 全綠。
- [ ] **Step 5:** commit `feat(sources): 抓取臺指選擇權 Put/Call 比`

### Task 3: 欄位、DB 寫入與 daily 串接

**Files:**
- Modify: `src/tw_stock_rawdata/db.py`（CREATE TABLE 在 `tmf_inst_short_oi` 後加欄；ALTER 加在小台／微台 migration 之後，附註解：來源、單位、回補 script）
- Modify: `src/tw_stock_rawdata/db_utils.py`（`_PC_RATIO_COL_TYPES = {"txo_pc_oi_ratio": "numeric"}`；加進 `upsert_market_daily` 的 cols 與 docstring；`update_market_pc_ratio_batch`）
- Modify: `src/tw_stock_rawdata/run.py`（`_fetch_and_upsert_market_daily` VIX 之後；docstring 加「臺指選擇權 P/C 比」）
- Test: `tests/unit/test_db_schema.py`、`tests/unit/test_db_utils_queries.py`、`tests/unit/test_market_daily.py`

**Interfaces:**
- Consumes: Task 2 的 `fetch_taifex_pc_ratio`、`prepare_taifex_pc_ratio`。
- Produces: `db_utils._PC_RATIO_COL_TYPES`；`db_utils.update_market_pc_ratio_batch(database_url: str, updates: list[tuple[dt.date, dict]]) -> int`。

- [ ] **Step 1: 寫失敗測試**
  - schema：`txo_pc_oi_ratio\s+NUMERIC\(6,4\),` 在 CREATE TABLE；`ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS txo_pc_oi_ratio\s+NUMERIC\(6,4\);` 存在。
  - upsert：`{"txo_pc_oi_ratio": 0.5261}` → `params["txo_pc_oi_ratio"] == 0.5261`、SQL 含 `txo_pc_oi_ratio = COALESCE(EXCLUDED.txo_pc_oi_ratio, market_daily.txo_pc_oi_ratio)`。
  - batch：SQL 含 `(%s::date, %s::numeric)`、不含 `INSERT`、`params == [date(2026,12,9), 0.5261]`、committed。
  - daily（wiring fixture 加 `fetch_taifex_pc_ratio` 假函式，記錄 `(start, end)`，回 `{DATE 對應字串: "52.61"}` 的 DataFrame）：
    - `test_pc_ratio_merged_into_same_upsert`：`_written(wiring)["txo_pc_oi_ratio"] == 0.5261`，且查詢區間 `== [(DATE, DATE)]`
    - `test_pc_ratio_failure_is_logged_and_keeps_others`：丟 `DataUnavailableError("x")` → 欄位不在、`taiex_close` 在、輸出含 `臺指選擇權 P/C 比取得失敗：x`
    - `test_pc_ratio_without_target_date_is_logged`：回空 DataFrame → 欄位不在、輸出含 `期交所沒有 {DATE}`
    - `test_all_sources_fail_writes_nothing` 的清單加 `fetch_taifex_pc_ratio`
- [ ] **Step 2:** 新測試 FAIL。
- [ ] **Step 3:** 實作。daily 區塊比照小台：`date in map` 才 update，否則印 `  臺指選擇權 P/C 比取得失敗：期交所沒有 {date}`；例外印 `  臺指選擇權 P/C 比取得失敗：{exc}`。
- [ ] **Step 4:** `pytest tests/unit/` 全綠。
- [ ] **Step 5:** commit `feat(market_daily): daily 寫入臺指選擇權未平倉 P/C 比`

### Task 4: 一次性回補 script 與文件

**Files:**
- Create: `tools/backfill_pc_ratio.py`
- Create: `tests/unit/test_backfill_pc_ratio.py`
- Modify: `tools/backfill_market_nulls.py`（`_UNHANDLED_HINT` 加 `"txo_pc_oi_ratio": "用 tools/backfill_pc_ratio.py"`）
- Modify: `README.md`（新節「臺指選擇權未平倉 P/C 比（market_daily.txo_pc_oi_ratio）」放在 VIX 節後；回補 script 用法）、`CLAUDE.md`（Commands 加一行；資料表 `market_daily` 概述加 P/C 比）

**Interfaces:**
- Consumes: Task 1 的 `month_chunks`、`load_missing_market_columns`；Task 2/3 的 fetch／prepare／`update_market_pc_ratio_batch`、`_PC_RATIO_COL_TYPES`；`load_market_dates_in_range`。
- Produces: CLI `python tools/backfill_pc_ratio.py [--start YYYY-MM-DD] [--end YYYY-MM-DD] [--apply]`；
  純函式 `collect_updates(db_dates: list[dt.date], fetched: dict[dt.date, dict]) -> tuple[list[tuple[dt.date, dict]], list[dt.date], list[dt.date]]`（updates 依日期排序、DB 有期交所沒有、期交所有 DB 沒有）。

- [ ] **Step 1: 寫失敗測試**（importlib 載入 script，同 mini 測試）
  - `test_collect_updates_only_db_dates`：`db=[d1,d2]`、`fetched={d1:..., d3:...}` → `updates == [(d1, ...)]`、`missing == [d2]`、`extra == [d3]`
  - `test_main_stops_before_fetching_when_column_missing`：`load_missing_market_columns` 回 `["txo_pc_oi_ratio"]` → `SystemExit` match `"txo_pc_oi_ratio.*tw-stock-rawdata"`，`load_market_dates_in_range`／`build_session` 不被呼叫
  - `test_main_dry_run_does_not_write`：假 DB 日期 2 天、假 fetch → `update_market_pc_ratio_batch` 未被呼叫、輸出含「模擬結束」
  - `test_main_chunk_failure_continues`：第一段丟 `DataUnavailableError` → 第二段仍抓、輸出列出失敗段
- [ ] **Step 2:** FAIL。
- [ ] **Step 3:** 實作，骨架同 `backfill_mini_futures_oi.py`（DATABASE_URL 取法、印 host、`close_pool`、`_fmt` 本地版沿用既有 tools 慣例）。範圍 = `max(--start, DB 最早日)` ～ `min(--end, DB 最晚日)`；無 DB 列則印訊息結束。
- [ ] **Step 4:** `pytest tests/unit/` 全綠。
- [ ] **Step 5:** 更新 README／CLAUDE.md／nulls hint。
- [ ] **Step 6:** commit `feat(tools): 一次性回補臺指選擇權未平倉 P/C 比`

### Task 5: 回補 DEV、PROD

- [ ] **Step 1:** 遮罩印出 `.env`，依 host 取 DEV URL 並 `export DATABASE_URL=...`。
- [ ] **Step 2:** DEV 建欄：`python -c "from tw_stock_rawdata.db import get_pool, init_schema, close_pool; import os; init_schema(get_pool(os.environ['DATABASE_URL'])); close_pool()"`。
- [ ] **Step 3:** `python tools/backfill_pc_ratio.py` 模擬 → 檢查天數與缺漏 → `--apply`。
- [ ] **Step 4:** 驗證：`SELECT count(*), count(txo_pc_oi_ratio), min(txo_pc_oi_ratio), max(txo_pc_oi_ratio) FROM market_daily`；抽查 2026-12-08 = 0.5057、2023-11-30 = 1.1506、2020 以前無列。
- [ ] **Step 5:** PROD 重複 Step 1–4（export PROD URL）。
- [ ] **Step 6:** 回報兩邊結果；PROD daily 要等新程式部署後才會每天寫入，之前的空窗可用 `--start` 重跑補上。
