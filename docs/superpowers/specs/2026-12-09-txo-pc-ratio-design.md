# market_daily 新增臺指選擇權未平倉 Put/Call 比 — 設計

日期：2026-12-09
狀態：待使用者確認

## 目的

下游 `TWStockAnalysis` 要用臺指選擇權（TXO）的未平倉 Put/Call 比做大盤區間高低點分析
（同先前的台股頂底研究）。本 repo 負責每日抓取寫入 `market_daily`，並回補 DB 既有日期的歷史。

## 目標 / 非目標 / 反目標

目標：
- daily 每天寫入 D 日的未平倉 P/C 比；失敗只讓這一欄留 NULL 並印 log。
- 一次性 script 回補 `market_daily` 既有的所有日期（目前 DEV 2022-01-03 起，1195 列）。

非目標：
- 成交量 P/C 比、四個原始口數（賣權／買權成交量、未平倉量）—— 使用者只要未平倉比。
- 新增 CLI 回補指令（使用者選 script，見「做法」）。
- `market_daily` 最早日之前的歷史（不 INSERT 新列）。

反目標（技術上能動但算失敗）：
- P/C 來源失敗讓 `market_daily` 其他欄位寫不進去。
- 回補 INSERT 出只有 P/C 欄、沒有大盤行情的列（會被 `find_consensus_prev_trade_date`
  當成 D-1，打亂融資融券校正）。
- 把期交所的 alert 頁或只有表頭的 CSV 當成有效資料寫進去。
- 單位錯：期交所給 `52.61`（%），存成小數時差 100 倍。

## 資料來源（2026-12-09 實測）

`POST https://www.taifex.com.tw/cht/3/pcRatioDown`，form：`queryStartDate=YYYY/MM/DD`、
`queryEndDate=YYYY/MM/DD`（另有 `down_type` 空值，網頁表單會帶，可照帶）。

- 回 cp950 CSV（content-type 標 text/html），表頭：
  `日期,賣權成交量,買權成交量,買賣權成交量比率%,賣權未平倉量,買權未平倉量,買賣權未平倉量比率%`
- 每列比表頭多一個尾逗號（同 `futDataDown`）→ 讀檔要 `index_col=False`。
- 日期格式 `2026/12/09`；比率欄是百分比、兩位小數（`52.61`）。依日期新到舊排列。
- **區間上限一個月**：`2026/11/02～2026/12/02` 可、`2026/11/01～2026/12/02` 回
  `alert("日期時間錯誤 DateTime error")`（HTTP 200 + HTML）。
- **休市日回只有表頭的 CSV**，不是 alert（12/06 週六、12/10 未來日實測皆是）。
- **歷史完整**：2001-12（TXO 上市）起都查得到，不像 VIX（近 4 個月）、期貨法人（近三年）有保留期限。
- 當日 17:47 已有當日資料，22:00 的 daily 抓得到。

## 做法（Approaches）

daily 只有一種合理做法：併入 `_fetch_and_upsert_market_daily`，跟台指 VIX 一樣獨立
try/except 並印 log。一般回補（`--backfill-start/--backfill-end`）也走這個函式，自動帶到。

歷史回補考慮過兩種：

1. CLI 指令 `--backfill-pc-ratio`：同 `--backfill-vix`，日後補洞只要一行指令；代價是
   `run.py`（3505 行）再長一個指令。
2. **一次性 script `tools/backfill_pc_ratio.py [--apply]`（採用）**：同
   `tools/backfill_mini_futures_oi.py`，預設只模擬、加 `--apply` 才寫，不動 CLI。

使用者選 2。

## 設計

### 新欄位（`market_daily`）

| 欄位 | 型別 | 說明 |
|---|---|---|
| `txo_pc_oi_ratio` | NUMERIC(6,4) | 臺指選擇權未平倉 P/C 比，存小數（52.61% → 0.5261） |

- 存期交所公布值（÷100），不自己用未平倉口數重算：跟官方數字一致，下游比對網站不會差小數。
- 存小數同 `day_trade_*_pct` 的慣例。〔我的決定〕
- `db.py`：`CREATE TABLE` 加欄，並加 `ALTER TABLE market_daily ADD COLUMN IF NOT EXISTS`
  與註解（同 `tw_vix_close`）。

### sources.py

- `TAIFEX_PC_RATIO_DOWN_URL` 常數。
- `fetch_taifex_pc_ratio(session, start, end) -> pd.DataFrame`（`@_retry_on_transient`）：
  POST 後用既有 `_taifex_csv_text` 判斷 alert（range_hint：「該端點一次最多查一個月」），
  `pd.read_csv(..., dtype=str, index_col=False)`。休市回空 DataFrame。

### prepare.py

- `prepare_taifex_pc_ratio(df) -> dict[date, dict]`：回 `{date: {"txo_pc_oi_ratio": float}}`。
  - 缺「日期」或「買賣權未平倉量比率%」欄 → `DataUnavailableError`（表頭改版）。
  - 空 DataFrame → 空 dict。
  - 單列比率解析不出來（`-`、空白）→ 略過該日，不放進回傳值。

### run.py（daily）

`_fetch_and_upsert_market_daily` 在 VIX 之後加一段：抓 `(date, date)`，`date` 在回傳 map
就寫入，否則印「期交所沒有 {date}」；`DataUnavailableError`／`RequestException` 印 log。

### db_utils.py

- `upsert_market_daily` 的欄位清單加入新欄（COALESCE 語意不變）。
- `update_market_pc_ratio_batch(database_url, updates)`：走既有 `_update_market_columns_batch`，
  只 UPDATE 不 INSERT。

### tools/backfill_pc_ratio.py

骨架同 `backfill_mini_futures_oi.py`：
- 目標 DB 取 `DATABASE_URL`（已 export 的優先，否則讀 .env），先印 host。
- 先檢查欄位存在（沒有就叫使用者先跑一次新版 `tw-stock-rawdata` 讓 init_schema 建欄）。
- 預設範圍 = `market_daily` 最早～最晚日；`--start`／`--end` 可縮小範圍（補洞用）。
- 按日曆月切段，每段 1 次請求（2022-01 至今約 60 次）。某段失敗印出該段、繼續下一段，重跑可補。
- 只 UPDATE 已存在的列；印出「DB 有、期交所沒有」與「期交所有、DB 沒有」的日期。
- 非 NULL 直接覆寫（歷史值即最終值）。預設只模擬，`--apply` 才寫。

**重用**〔我的決定〕：`month_chunks` 與欄位存在檢查跟小台 script 是相同邏輯（同為期交所一個月
上限的日曆月切段），搬進 package 共用，兩支 script 都 import。這個搬移是獨立一個 commit、
行為不變（`test_backfill_mini_futures_oi.py` 全綠），在新功能之前做。放哪個模組由 plan 決定。

### 測試

- prepare：正常 CSV（含尾逗號）、只有表頭、表頭改版、比率為 `-`、單位 ÷100。
- sources：alert 頁 → `DataUnavailableError`（mock session）。
- daily：`_fetch_and_upsert_market_daily` 寫入新欄、來源失敗不影響其他欄（沿用
  `test_market_daily.py` 的寫法）。
- script：純函式（合併、只保留 DB 日期）。

### 文件

- `README.md`：`market_daily` 欄位說明、新 script 用法、來源說明。
- `CLAUDE.md`：Commands 加 script 一行；`market_daily` 欄位概述加 P/C 比。

## 上線

合併後先在 DEV 模擬 → `--apply`，確認再對 PROD（依 `.env` 切換規則，用 export 指定目標 DB）。
