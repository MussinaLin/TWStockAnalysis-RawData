# TWStockAnalysis-RawData

每日抓取台股 raw data（OHLCV、三大法人、融資融券、外資/法人/投信持股比例、發行股數、處置股註記、大盤行情、台指期三大法人未平倉、小台／微台未平倉、台指 VIX、上市大盤當沖統計），寫入 PostgreSQL，供下游 [`TWStockAnalysis`](https://github.com/MussinaLin/TWStockAnalysis) 分析使用。

## 職責邊界

本 repo 只負責：

- 從 TWSE / TPEX / MoneyDJ / TDCC / TAIFEX（期交所）抓 raw data
- 建立 6 張表的 schema（`stocks`、`stock_daily_raw`、`market_daily`、`stock_holder_percent`、`etfs`、`etf_daily`，
  每次啟動由 `init_schema` 建表並跑線上 migration），寫入其中 5 張；`etfs` 手動維護，本 repo 只讀
- 另唯讀 `config` 表的 `is_trading_day`（見「休市開關」）

不負責：技術指標、選股、賣出警示、Telegram 通知（由下游 TWStockAnalysis 負責）。

## 安裝

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

## 設定

複製 `.env.example` 為 `.env`，填入 `DATABASE_URL`：

```bash
cp .env.example .env
# 編輯 .env，填入 PostgreSQL 連線字串
```

必填環境變數（`.env` 或直接 export；已 export 的優先）：

- `DATABASE_URL`：PostgreSQL 連線字串。
- `USE_DB=true`：**必填**。沒設或不是 `true` 時程式只印「錯誤：需設定 USE_DB=true 和 DATABASE_URL」
  就結束，而且 exit code 是 0——在 Railway 這類只設環境變數的地方漏設，排程看不出失敗。

可選環境變數：

- `TWSE_MIN_INTERVAL`（秒，預設 `1.0`）：對 `www.twse.com.tw` 的請求最小間隔。
  該站對同 IP 高頻請求會限流，回 HTTP 200 + `{"stat":"很抱歉，沒有符合條件的資料!"}`
  的空殼（與真休市同字串），導致被誤判成沒資料而跳過。加最小間隔可從源頭避免觸發；
  若仍偶發，可調大（例如 `1.5`）。僅影響 `www.twse.com.tw`，openapi / TPEX 不受影響。
  真正的關鍵是**壓低請求總數**，見「OHLCV 來源順序」。

## CLI 指令

```bash
# 抓今天的 raw data（預設）
tw-stock-rawdata

# 指定日期
tw-stock-rawdata --date 2025-10-15

# 回補區間（區間內每一天都重抓重寫，不跳過 DB 已有的日期；新值是 NULL 時保留舊值）
tw-stock-rawdata --backfill-start 2025-08-01 --backfill-end 2025-10-15

# 回補指定股票
tw-stock-rawdata --backfill-stocks 2330,2317 --backfill-start 2025-08-01 --backfill-end 2025-10-15

# 只回補 limit_up / limit_down（不重打法人、融資融券、持股，比全量回補快很多）
tw-stock-rawdata --backfill-limits --backfill-start 2025-01-01 --backfill-end 2026-08-12

# 只回補處置股註記（is_disposition / disposition_match_minutes）
tw-stock-rawdata --backfill-disposition --backfill-start 2025-01-01 --backfill-end 2026-08-12

# 只回補處置股註記，且限定特定股票
tw-stock-rawdata --backfill-disposition --backfill-stocks 2330,2317 \
    --backfill-start 2025-01-01 --backfill-end 2026-08-12

# 只回補外資／法人／投信持股比例（foreign / insti / trust_holding_pct），覆寫既有值，
# 可選 --backfill-stocks 限定股票
tw-stock-rawdata --backfill-holding-pct --backfill-start 2026-12-14 --backfill-end 2026-12-16

# 只回補 9 個融資融券欄位（來源：交易所逐日整批），可選 --backfill-stocks 限定股票
tw-stock-rawdata --backfill-margin --backfill-start 2026-04-07 --backfill-end 2026-05-28

# 只回補 market_daily 的台指期三大法人未平倉 8 欄（期交所整段 1 次請求，只提供近三年）
tw-stock-rawdata --backfill-futures-oi --backfill-start 2025-01-01 --backfill-end 2026-11-16

# 只回補 market_daily 的台指 VIX 收盤值（期交所只提供近 4 個月，每月 1 次請求）
tw-stock-rawdata --backfill-vix --backfill-start 2026-08-01 --backfill-end 2026-11-20

# 只刷新發行股數（daily 每次也會先刷新，見「發行股數與週轉率」）
tw-stock-rawdata --update-shares

# 更新大戶/散戶持股佔比與 ETF 受益人數（TDCC 集保戶股權分散表，每週一次；只更新此資料，其他不動）
# 預設只抓最新一筆週資料；對象 = 啟用個股 + etfs 清單的 ETF
tw-stock-rawdata --dahu

# 只更新特定代號（個股或 etfs 清單的 ETF 皆可）
tw-stock-rawdata --dahu --stocks 2330,2303

# 更新區間內所有週資料日（資料每週一次，會對應到區間內的週五結算日）
tw-stock-rawdata --dahu --from 2026-05-01 --to 2026-05-31
```

> 大戶持股佔比 = 持股超過 400 張（> 400,000 股）的級距占集保庫存數比例，存於 `stock_holder_percent.major_ratio`（小數，如 0.7572）。
>
> 散戶持股佔比 = 持股 20 張以下（<= 20,000 股）的級距占集保庫存數比例，存於 `stock_holder_percent.retail_ratio`（小數，如 0.1520）。兩者皆以 TDCC 分級下界判定，故以「整個級距」分類。
>
> ETF 受益人數 = 同一張分散表「合計」列的人數，存於 `etf_daily.holders`（見「ETF 規模與受益人數」一節）。

### 漲跌停價（limit_up / limit_down）

`stock_daily_raw` 的 `limit_up` / `limit_down` 記錄該檔該日的漲停價與跌停價，
下游可直接以 `close = limit_up` 判定收盤漲停、`high = limit_up` 判定盤中曾觸及。

- 計算方式：`參考價 = 收盤價 − 漲跌價差`；漲停 = 參考價 × 1.1 無條件捨去到升降單位，
  跌停 = 參考價 × 0.9 無條件進位到升降單位。
- 升降單位分兩套：普通股為六級（10 / 50 / 100 / 500 / 1000 元分界）；**ETF（代號 `00`
  開頭，如 00981A）** 只有兩級，未滿 50 元 0.01、50 元以上 0.05。
- **`NULL` 表該日推不出參考價**（除權息日交易所不提供漲跌價差，或該檔無成交），
  下游應跳過該檔該日的漲跌停判定，**不要**自行用前一交易日收盤價推算 —— 除權息日
  的正確基準是除權息參考價，用前日收盤會算出看不出來的錯值。
- 算出的區間若與當日實際成交價矛盾（`high` 高於漲停價或 `low` 低於跌停價），
  代表該日這檔沒有漲跌幅限制，區間是假的，一律改寫 `NULL`。

> **已知限制：新上市櫃前五日**。這些個股無漲跌幅限制（櫃買以「次日漲停價 9995 /
> 跌停價 0.01」表示），但交易所仍提供漲跌價差，照 ±10% 會算出不適用的區間。
> 上面的自我否證只擋得掉成交價真的衝出區間的情形；若當日波動剛好落在假區間內，
> 仍會留下看不出來的假值（實測 2025 年 6 檔新掛牌、15 筆首五日資料中擋下 4 筆）。
> 下游若在意，可自行排除個股上市櫃後的前五個交易日。
>
> **已知限制：含海外股票的 ETF**。只有國內成分 ETF 是 ±10%，含海外股票的 ETF 無漲跌幅
> 限制，但這裡不分辨、一律照 ±10% 算，同樣只有成交價衝出區間的日子會被清成 `NULL`。
> 目前標的池只有國內成分 ETF；加入含海外股票的 ETF 前要先處理。

歷史資料可用 `--backfill-limits` 回補：每個交易日只打 `MI_INDEX`（上市）與 TPEX
`dailyQuotes`（上櫃）兩個批量行情 API，不重打三大法人 / 融資融券 / 持股。
它只 `UPDATE` 已存在的 row，不會新增 row；推不出參考價的個股整檔跳過，
不會把既有值蓋成 `NULL`。結果冪等，可重複執行。
不支援 `--backfill-stocks`（同時傳入會被忽略，並印警告）。

> 注意：重跑只能修正「修正後仍算得出數值」的錯值。若要把既有非 `NULL` 的值改回
> `NULL`（例如日後排除新上市櫃前五日），因 upsert 採 `COALESCE`、回補對算出
> `None` 的個股直接跳過，兩條寫入路徑都無法把已寫入的值清成 `NULL`，需手動
> `UPDATE stock_daily_raw SET limit_up = NULL, limit_down = NULL WHERE ...`。

### 處置股（is_disposition / disposition_match_minutes）

`stock_daily_raw` 的 `is_disposition` 記錄該檔該日是否落在交易所公告的處置期間內，
`disposition_match_minutes` 記錄處置期間的撮合間隔分鐘數。處置期間改以人工管制撮合
（不再逐筆連續撮合），會明顯壓抑成交量，下游做量能判斷時應納入。

| `is_disposition` | `disposition_match_minutes` | 意義 |
|---|---|---|
| `TRUE`  | `2` / `5` / `10` / `20` / `25` / `45` / `60` | 該日在處置期間內，約每 N 分鐘撮合一次 |
| `TRUE`  | `0` | 在處置期間內，但公告未載明撮合頻率（實測極罕見） |
| `FALSE` | `0` | 該日已成功取得該市場處置名單，此檔不在名單內 |
| `NULL`  | `NULL` | 該日名單取得失敗或尚未回補，**下游需容忍** |

- 資料來源：TWSE「公布處置有價證券資訊」（`rwd/zh/announcement/punish`）與
  TPEX「上櫃處置有價證券」（`www/zh-tw/bulletin/disposal`）。兩支都吃日期區間，
  daily 模式每天各打 1 次。
- TPEX 回傳的表格以標題關鍵字定位。標題 2026-08 底由「上櫃處置有價證券資訊」改成
  「上櫃處置有價證券」，舊關鍵字比對不到，導致 2026-08-28 起上櫃股處置欄全寫 `NULL`；
  現行關鍵字取兩者共同子字串，新舊標題都吃。受影響區間需用 `--backfill-disposition` 回補。
- 查詢窗口會自動往前推 45 個日曆日：處置期間最長 10 個營業日、公告日又早於期間起日，
  只查當日會漏掉「正處在處置期間中段」的個股。
- **查詢窗口超過約 6 個月時會自動切段**（每段 ≤ 183 個日曆日，兩市場各自切、結果合併）。
  只驗證過 6 個月內不會被端點截斷，更長的窗口沒驗過；而截斷的後果不是「缺 NULL」而是
  **寫錯**——漏掉的公告會讓該檔該日被判定成「已確認非處置」`FALSE/0`，用 `COALESCE`
  蓋掉原本正確的註記。切段後某一段失敗時，該市場整段都不算取得成功（該市場的個股寫
  `NULL`），已取得的段落仍會標出處置日。回補 3 年 = 每市場 7 段、兩市場共 14 次請求。
- 撮合頻率的分級不固定（同樣是「第一次處置」，2026 上半年為每 5 分鐘、8 月起為每 2
  分鐘），故一律從公告內文解析實際數字，不從「第一次／第二次處置」推導。
- 非處置日寫 `0` 而不是 `NULL`：upsert 採 `COALESCE`（NULL 不覆寫舊值），
  若寫 `NULL`，前一段處置留下的分鐘數會永遠清不掉。
- 兩市場獨立降級：只有 TPEX 抓到時，上市個股該日寫 `NULL`（不寫 `FALSE`）——
  「沒查到」不等於「已確認非處置」。處置名單不納入逐檔跳過判定，抓不到不會讓個股整檔不寫。
- 任一市場失敗時，summary 除了成功那一邊，還會另印一行明講失敗的市場與後果，例如
  `處置股名單：⚠ tpex 取得失敗，上櫃股處置欄本次不寫入（保留 DB 既有值，新列為 NULL）`。

> **已知限制：處置期間邊界**。公告給的是「預定」區間，遇停止買賣、全日暫停交易會順延，
> 遇有價證券最後交易日則提前結束；交易所沒有提供「當日處置中清單」這種 API，
> 故邊界日可能有誤差。區間中段一律正確。

歷史資料可用 `--backfill-disposition` 回補，整段公告一次查完（長區間自動切段），逐日只 `UPDATE`
已存在的 row（不新增 row）。與 `--backfill-limits` 不同，它**支援** `--backfill-stocks`
限定股票。兩市場名單皆取得失敗時直接放棄、不寫入。結果冪等，可重複執行。

### 三大法人買賣超（foreign_net / trust_net / dealer_net）

單位為張；`institutional_investors_net` = 三者相加。daily 的來源是上市 TWSE `T86`、上櫃 TPEX
三大法人，股數以 `// 1000` 換算成張（負數往下取整）；`--backfill-stocks` 改用 MoneyDJ `zcl`
（已是張、四捨五入），兩者可能差 1 張。當日沒有法人交易的個股不在來源表內，寫 NULL。

- 上市 `foreign_net` 取「外陸資買賣超股數(不含外資自營商)」；`dealer_net` 取「自營商買賣超股數」
  （自行買賣＋避險）。**T86 的 dealer 欄要完全比對欄名**：排在它前面的「外資自營商買賣超股數」
  字面上也含「自營商買賣超」，用關鍵字比對會抓錯欄（多數個股為 0）。
- 2026-12 以前的 parser 就是抓錯了這一欄，上市個股的 `dealer_net` 與合計在歷史資料裡都錯。
  已改為完全比對，歷史用一次性的 `tools/backfill_twse_insti.py` 重寫：

```bash
# 預設只模擬：印目標 DB host、每天 T86 命中幾檔、將更新幾列（各欄變動數）
python tools/backfill_twse_insti.py --start 2026-11-20 --end 2026-11-20
# 確認目標 DB 後才寫（每個交易日 1 次 T86 請求，每天各自 commit）
python tools/backfill_twse_insti.py --start 2022-01-03 --end 2026-12-02 --apply
# 重跑取得失敗的日期
python tools/backfill_twse_insti.py --dates 2024-03-01,2024-03-04 --apply
```

  只 UPDATE 已存在、且出現在 T86 的列（不在 T86 的不動），四欄一律以 T86 為準（`--backfill-stocks`
  寫過的列也改回 T86 的換算）；T86 算出某欄為 NULL 時保留舊值。DB 有列代表是交易日，T86 回「沒有符合條件的資料」一律當成限流：
  等 180 秒重試 3 次，仍失敗就列在最後，用 `--dates` 重跑。

### 持股比例（foreign / insti / trust_holding_pct）

`stock_daily_raw` 的 `foreign_holding_pct` / `insti_holding_pct` / `trust_holding_pct`
分別是外資、三大法人合計、投信的持股比例（小數，如 `0.0238` = 2.38%）。來源依路徑不同：

| 路徑 | 外資 | 投信、法人 |
|---|---|---|
| daily | 官方整批表（上市 `MI_QFIIS`、上櫃 `insti/qfii`，各 1 個請求） | 由 DB 起點累加估算＋每天輪流用 MoneyDJ 校正一組（見下） |
| `--date` 重跑歷史日 | 官方整批表 | 不寫（保留既有值） |
| 一般區間回補、`--backfill-stocks`、`--backfill-holding-pct` | MoneyDJ 法人持股頁（`zcl`） | MoneyDJ 法人持股頁（`zcl`） |

MoneyDJ 的外資比例就是官方表的數字（2026-12-11 比對 271/271 相同），換來源不會造成斷層。

#### MoneyDJ 法人持股頁（`zcl`）

與三大法人買賣超是同一頁、同一次請求。

- 頁面只給外資與三大法人的持股比例，投信的要自己算：
  `trust_holding_pct = insti_holding_pct × 投信估計持股 ÷ 三大法人合計估計持股`。
  分母由同一天頁面上的比例反推，就是 MoneyDJ 當天用的股本。
  例：2330 / 2025-07-31 為 76.79% × 618,021 ÷ 19,916,237 = `0.0238`，
  與拿股本 25,935,030,992 股直接算的結果相同。
- **不用 `stocks.issued_shares` 當分母**：那是目前的股本快照，回補歷史時遇到增資、
  減資、配股，舊日期的分母就是錯的。
- 精度與另外兩欄相同（`NUMERIC(8,4)`，到 0.01 個百分點）：`insti_holding_pct` 只有
  兩位小數，反推後誤差不超過 ±0.005 個百分點，多存位數是假精度。
- 合計估計持股 ≤ 0 卻有投信持股時反推不出分母，寫 `NULL`；投信估計持股為 0 時寫 `0`。
- `zcl` 靠欄位位置取值，表頭結構（含估計持股的第 5–8 欄）不符時整頁拒收，
  不會把錯位的數字寫進去。
- 一般區間回補（`--backfill-start/--backfill-end`）時某檔 MoneyDJ 取得失敗不 gating（該檔照寫，三欄為
  `NULL`），但一定印出 `{symbol} 法人持股取得失敗：{原因}`，不會靜默吞掉。其他路徑不同：
  `--backfill-stocks` 是同一頁同時供應三大法人買賣超，失敗時印 `{symbol} MoneyDJ 三大法人取得失敗：{原因}` 並整檔跳過
  （見「回補特定股票」）；`--backfill-holding-pct` 印 `{symbol} MoneyDJ 取得失敗：{原因}` 並列入收尾的失敗清單。
- **2026-12-14 起 MoneyDJ 持股頁（`zcl`）對同一 IP 約 150 個請求後回 HTTP 429**，封鎖至少 10 分鐘、回應沒有
  `Retry-After`；放慢請求（實測約 1 檔/秒）仍在相近的請求數被擋，行為像總量配額而非速率
  限制。同一 host 的融資融券頁（`zcn`，daily 的 D-1 修正每天約 272 次）是否計入同一配額未確認。
  `fetch_moneydj_holding_pct` 刻意不重試（封鎖期間重試只會讓 daily 晚十幾分鐘）。daily 原本逐檔打 272 檔，名單後段三欄被寫成 `NULL`、DEV／PROD 各自缺一段而不一致，
  所以 daily 改成下面的做法，**不可改回逐檔打 MoneyDJ**。一般區間回補仍逐檔預取，超過配額的
  股票該段寫 `NULL`（寫入時 `NULL` 不蓋既有值），需要時用 `--backfill-holding-pct` 分批補。

> **投信持股是估計值，不是官方數字**。交易所每天只公布外資持股；投信、自營商的
> 「持股」是 MoneyDJ 從歷來買賣超累加推估的（推估值為負時照存，不修正），另有不定期的
> 校正跳動（集中在每季結束後的 20 號與月初）。適合看趨勢，不適合當精確持股使用。

#### daily：官方外資＋累加估算

daily 一個 MoneyDJ 持股頁都不打（校正另計，見下一節）：

- **外資**：官方整批表當天的「全體外資及陸資持股比率」／「僑外資及陸資持股比率」，欄位以欄名
  定位；回應日期不是當天（尚未公布、休市回空表）一律視為沒資料，該市場外資寫 `NULL`，
  印 `YYYY-MM-DD {TWSE|TPEX} 外資持股取得失敗：{原因}`。
- **投信、法人**：用的是 MoneyDJ 的算法「前一天＋當天買賣超」：
  - 起點＝ D 之前 30 天內最近一筆三欄都有值的列（`load_holding_pct_base`）；前幾天被寫成
    `NULL` 時回溯到最近有值的那天，並把中間幾天的投信／自營買賣超一併加上，自己接回來。
    中間任一天買賣超是 `NULL` 就不估（寫 `NULL`，等校正）。
  - **已知缺口**：上面只擋得住「有列但買賣超是 `NULL`」。中間某天**整列不存在**（那天 daily 沒跑、
    或該檔整檔被跳過沒寫）不會被發現，那天的買賣超等於當成 0 加總，估出來的值會偏掉，要等一週內的
    輪流校正才修回來。要擋得改成對照交易日數，目前沒做。
  - 投信 = 起點投信 ＋ Σ投信買賣超 × 1000 ÷ 發行股數；自營 = 起點（法人 − 外資 − 投信）＋
    Σ自營買賣超 × 1000 ÷ 發行股數；法人 = 當天外資 ＋ 投信 ＋ 自營。
  - 分母是官方表當天的發行股數（MoneyDJ 用的同一套股本），表上沒有的退回 `stocks.issued_shares`。
  - 下限是依 DEV 歷史資料選出的經驗規則 `min(起點, 0)`：由正轉負截在 0、已經是負的（MoneyDJ
    校正出來的）照買超往上、賣超不再更負；投信從未為負，等同下限 0。法人不低於外資。自營**不可**
    一律截成 0：DEV 有 18 檔長期為負，截掉會高估法人。
  - 外資缺值時法人算不出來，投信照算；起點、當天買賣超、發行股數任一缺值時投信與法人寫 `NULL`。
  - 逐檔組列開始時印 `YYYY-MM-DD 持股比例有值：外資 N、法人 N、投信 N（共 N 檔）`。計數對象是全部啟用個股，
    含之後因無價格或法人來源失敗而跳過不寫的檔；`--date` 歷史日也會印（法人、投信為 0）。
- **準確度**（DEV 唯讀＋真實官方表，2026-12-15／16 單日估算對 MoneyDJ）：外資全部相同；投信
  最大差 0.02pp；法人最大差 0.06pp。用 DEV 2026-05～12 模擬「每週校正一次」：投信誤差中位數 0、
  p95 0.02pp，大誤差幾乎都來自 MoneyDJ 自己的季度校正跳動，最多 4 個交易日後由校正追上。
- **`--date` 重跑歷史日只寫外資**：投信、法人傳 `NULL`，既有的 MoneyDJ 值保留，不被估算值蓋掉。

#### daily 收尾：輪流校正

daily 寫完當天後（`target_date == today` 且有寫入），對 `crc32(代號) % 5 == 星期幾` 的那一組
啟用個股（約 55 檔）各打 1 次 MoneyDJ `zcl`，取 `[D − 21 天, D]` 覆寫三欄（邏輯同
`--backfill-holding-pct`，值沒變的列不寫）：

- 每檔每週校正一次，遠低於約 150 個請求的配額；21 天的區間讓漏掉一兩次（該星期幾放假、429、
  daily 失敗）也補得回來，daily 被切斷留下的 `NULL` 也會在一週內補齊。
- 分組只看代號本身，不看在清單裡的位置：DEV、PROD 啟用清單一時不同步時兩邊仍同一天校正。
- 遇到 429 印 `{symbol} MoneyDJ 限流（429），停止本輪校正` 後停止本輪（封鎖期間再打也全是 429，該檔算
  失敗、其餘算未執行）；其他錯誤印 `{symbol} 持股比例校正失敗：{原因}` 後換下一檔。收尾印
  `持股比例校正 {起} ~ {D}：成功 N 檔、更新 N 列、失敗 N 檔、未執行 N 檔`，有失敗時尾端再加
  `（失敗：代號,…）`。DB 錯誤等非抓取錯誤印 `{symbol} 持股比例校正失敗（非抓取錯誤，停止本輪）：{原因}`
  並比照 429 停止本輪。任何失敗都只印 log，不影響 daily 的結束狀態，也不擋後面的 ETF 規模。
- 若某邊校正被擋、另一邊沒有，DEV／PROD 的投信、法人會暫時不同，直到下一次校正。

#### 手動回補（--backfill-holding-pct）

歷史資料可用 `--backfill-holding-pct` 回補（原 `--backfill-trust-holding`，只回補投信
一欄；2026-12 擴充成三欄後改名，舊名已移除）：對區間內 DB 已有資料的個股（含現已停用者）
逐檔整段只打 1 次 MoneyDJ（請求數 = 檔數，與區間長短無關；實測 3 年一次查詢不截斷），
只 `UPDATE` 已存在的 row、只寫這三欄：

- 算得出來的欄**覆寫既有值**（既有值可能是錯的）。
- 算不出來的欄保留既有值、不寫 `NULL`；三欄都算不出來的日期整列跳過。
- 三欄都沒變的列不 `UPDATE`；比對以欄位精度 `NUMERIC(8,4)` 為準。收尾的「共更新 N 列」
  只算值真的有變的列。

支援 `--backfill-stocks` 限定股票；某檔 MoneyDJ 失敗時繼續下一檔，收尾列出失敗代號供
重跑。結果冪等，可重複執行。請求數 = 檔數，一次超過約 150 檔會被 429，
大範圍時用 `--backfill-stocks` 分批、隔一段時間再跑。daily 的缺漏一般不需要它（輪流校正
一週內會補齊），用在要立刻補、或要整段改寫成 MoneyDJ 值的時候。

### 發行股數與週轉率（stocks.issued_shares / turnover_rate）

`turnover_rate` = 當日成交股數 ÷ `stocks.issued_shares`（比例，不是 %）。分母是公司基本資料的
發行股數：上市取 TWSE OpenAPI `opendata/t187ap03_L` 的「已發行普通股數或TDR原股發行股數」（以關鍵字
「已發行普通股數」比對欄名），含未上市的私募股；上櫃取 TPEX OpenAPI `mopsfin_t187ap03_O` 的 `IssueShares`
（是否含私募未確認）。2026-12 比對過，玩股網、鉅亨、HiStock 的週轉率／發行股數都用
這個數（例：2408 南亞科 3,450,205,894 股，含私募 351,578,000 股）。

- **每次需要股數的執行都刷新**：daily、`--date`、一般區間回補、`--backfill-stocks` 在第一次需要股數時打上述
  兩支 API（共 2 次請求），寫回 `stocks`（`upsert_stock_shares`）後才算 `turnover_rate`。API 失敗或只成功一個
  市場時，取不到的股票沿用 DB 現有值。`--update-shares` 只做這一步；單一用途回補（`--backfill-limits` 等）與
  `--dahu` 不刷新。
- **寫回的範圍是 API 回傳的全部上市櫃公司**，不只啟用個股：既有列更新 `issued_shares`（名稱不是空字串時也
  更新 `name`），不存在的代號會 INSERT 一列（`enabled` 預設 `FALSE`、`market_type` 為 `NULL`）。
- **不要改回 `dts.twse.com.tw/opendata/t187ap03_L.csv`**：那份 CSV 的出表日期停在 2024-05-22，
  之後上市的股票（如 4585、7765）都不在裡面。加上舊邏輯是「DB 有資料就不打 API」，2026-12 時
  有 171 檔啟用股的股數停在 2024-05，4585／7765 一直是 NULL。
- **不要改用每日外資持股表的「發行股數」**（上市 `MI_QFIIS`、上櫃 `insti/qfii`，MoneyDJ 持股頁也是
  同一套）：那是交易所的上市股數，不含私募、更新時間也和公司登記不同（2026-12-02 上市 42/200 檔、
  上櫃 15/70 檔不一致，最大差 10–15%），算出來跟其他網站對不上。反過來，daily 估算投信／法人
  持股比例時**刻意**用這個股數當分母（見「持股比例」），因為 MoneyDJ 的持股比例用的就是它——
  兩處用途不同，不要互相統一。
- 回補歷史日期時用的是**目前**的股數；遇到增資、減資、私募，舊日期的週轉率會失準。
- **歷史資料的來源**（2026-12 一次性處理，不在程式裡）：玩股網涵蓋的期間（最近 490 個交易日，
  約 2024-11-28～2026-12-03）先用「玩股網成交量 ÷ 玩股網週轉率」反推它每天用的股數（當時的股數，
  增資、私募生效日才換），再用我們的成交量重算。不直接抄它的週轉率，因為玩股網的成交量不含鉅額
  交易，跟交易所的量不同。更早的日期維持原值（上市股是 2024-05-22 的股數快照）；5371 玩股網沒有
  資料，也維持原值。

### 只回補融資融券（--backfill-margin）

只更新 `stock_daily_raw` 已存在列的 9 個融資融券欄位（`margin_buy`／`margin_sell`／
`margin_balance`／`margin_change`／`short_sell`／`short_buy`／`short_balance`／
`short_change`／`short_margin_ratio`），其他欄位一律不動、不新增列。

- **來源是交易所逐日整批**：TWSE `MI_MARGN`（上市）與 TPEX 融資融券 V2（上櫃），每個交易日
  2 個請求；**不**走 MoneyDJ。2026-10 以一般區間回補（融資融券取自 MoneyDJ）重寫歷史後，
  上市股 2026-04-07～05-28 的融資融券錯開一個交易日（存成前一日的值），且同一份程式在
  DEV／PROD 跑出的結果不一致；交易所整批附資料日期，可逐日驗證。
- **資料日期必須等於請求日期**，否則該市場當日整批不寫（TWSE 尚未發布時會回前一日的
  資料）。回傳日期為空也不接受。
- **餘額以隔日公布的「前日餘額」為準**：交易所 D+1 的前日餘額有時不等於 D 的今日餘額
  （連假前後、事後調整；事後再查 D 仍回原本的今日餘額）。與大盤 `market_daily` 的 D-1
  校正、daily 的 D-1 融資融券修正同一慣例，D 的 `margin_balance`／`short_balance` 存 D+1
  公布的前日餘額，`margin_change`／`short_change` 存「D 餘額 − D-1 餘額」（與餘額差恆
  一致）；買進／賣出不動。所以 D 要等抓到下一個交易日才寫，區間最後一天會多抓 DB 的
  下一個交易日（只讀不寫，2 個請求）。下列情況保留交易所當日值，並在收尾列出：DB 沒有
  下一個交易日（回補到最新一天）、兩表共識的前一交易日不是 D（DB 缺日）、隔日該市場
  取得失敗、該檔隔日不在同一市場的表內（這種逐檔列出代號；隔日整個市場取得失敗的只列市場，不再逐檔重複）。
- 對象是該日 DB 已有列的個股（含現已停用者），可用 `--backfill-stocks` 限縮；不在交易所
  表內的個股（例如不開放信用交易）不動。來源某欄為 `NULL` 時保留舊值。
- 券資比用與 daily 相同的公式重算（`short_balance / margin_balance`）。
- DB 當日無列（週末、休市）不發請求。某日某市場失敗不中斷，收尾列出未回補的日期與市場。
  結果冪等，可重複執行。

### 大盤行情（market_daily 基本欄）

daily、`--date`、一般區間回補每天寫一列（`--backfill-stocks` 不寫）。基本欄都來自 TWSE：

| 欄位 | 意義 | 來源 |
|------|------|------|
| `taiex_open` / `taiex_high` / `taiex_low` / `taiex_close` | 加權指數開高低收 | `MI_5MINS_HIST`（月表） |
| `total_volume` | **成交金額（元）**——欄名叫 volume，存的其實是金額；下游在讀，欄名不改 | `FMTQIK`（月表） |
| `foreign_net` | 外資及陸資（不含外資自營商）買賣差額（元） | `BFI82U` |
| `margin_balance` / `margin_balance_change` | 大盤融資餘額與增減（元），見「大盤融資餘額 D-1 校正」 | `MI_MARGN` |

其餘欄位見以下各節。`market_daily` 這一列依附在個股寫入之後：個股全部跳過（休市、來源不足）時
`market_daily` 也不寫。

### 台指期三大法人未平倉（market_daily.txf_*）

`market_daily` 存臺股期貨（大台，TXF）的三大法人未平倉淨額，用來看外資等法人在期貨端的
避險／佈局方向。來源是期交所「三大法人－區分各期貨契約」CSV 下載
（`POST https://www.taifex.com.tw/cht/3/futContractsDateDown`，`commodityId=TXF`）。

| 欄位 | 意義 |
|------|------|
| `txf_foreign_oi_net` / `txf_trust_oi_net` / `txf_dealer_oi_net` | 外資及陸資／投信／自營商的多空未平倉**口數**淨額（口），正 = 淨多單、負 = 淨空單 |
| `txf_total_oi_net` | 三者相加（口） |
| `*_amount`（四欄對應） | 多空未平倉**契約金額**淨額（元；期交所原始單位千元 × 1000） |

- **只算大台**，不含小台（MXF）、微台（TMF）。這是一般看盤軟體「外資台指期淨未平倉」的口徑。
  小台／微台另存原始口數，見下一節。
- **合計欄**在任一身份別缺席時為 `NULL`，缺的不當 0 加（搭配 upsert 的 `COALESCE` 保留舊值）。
- **daily**：`market_daily` 的第 5 個子來源（前 4 個是 TWSE 的大盤 OHLC、成交金額、外資買賣超、融資餘額），
  抓當日單日。與 `market_daily` 其他子來源各自獨立失敗，失敗只是這 8 欄不寫。一般 `--backfill-start/--backfill-end` 同樣每天打 1 次單日查詢。
- **端點特性**（2026-11-16 實測）：
  - 吃日期區間，近三年整段一次回完（723 個交易日、約 1.6 秒）。
  - **只保留近三年**：起日太舊回「日期時間錯誤」。
  - 錯誤一律是 HTTP 200 + HTML alert 頁（休市回「查無資料」），程式從內容判斷，丟
    `DataUnavailableError`、不重試。
  - 回應是 cp950 編碼的 CSV（content-type 卻標 `text/html`）。
- **欄位一律按表頭名稱取**；表頭、商品名稱「臺股期貨」、身份別（外資及陸資／投信／自營商）
  或日期認不得就整批報錯，不默默少寫一欄。

#### 只回補台指期未平倉（--backfill-futures-oi）

- 範圍取區間內 `market_daily` **已有列**的最早～最晚日，整段只打 **1 次**請求（不逐日、不切窗口：
  端點只保留近三年，而近三年整段一次回得完）。
- **只 UPDATE 已存在的列、不 INSERT**：只有期貨欄的列沒有大盤行情，卻會被 D-1 共識判斷
  （`find_consensus_prev_trade_date`）當成 `market_daily` 的前一交易日，打亂融資融券校正。
- 只寫這 8 欄，來源 `NULL` 不覆寫。收尾列出兩邊對不上的日期：`market_daily` 有、期交所沒有
  （未回補）；期交所有、`market_daily` 沒有（未寫入，先跑一般回補再重跑這個）。
- `--backfill-stocks`、`--date` 會被忽略並印警告（大盤層級資料）。結果冪等，可重複執行。

### 小台／微台未平倉（market_daily.mtx_* / tmf_*）

`market_daily` 存小型臺指（小台）與微型臺指（微台）期貨的**原始未平倉口數**，給下游
`TWStockAnalysis` 算散戶多空比（本 repo 不算比例）。

| 欄位 | 意義（單位：口） |
|------|------|
| `mtx_market_oi` / `tmf_market_oi` | 全市場未平倉量 |
| `mtx_inst_long_oi` / `tmf_inst_long_oi` | 三大法人（外資及陸資＋投信＋自營商）多方未平倉口數合計 |
| `mtx_inst_short_oi` / `tmf_inst_short_oi` | 三大法人空方未平倉口數合計 |

下游的散戶多空比公式：

```
散戶多空比 = (三大法人空單 − 三大法人多單) ÷ 全市場未平倉
          （= (散戶多單 − 散戶空單) ÷ 全市場未平倉，散戶 = 全市場 − 三大法人）
```

2026-11-24：小台 (8,852 − 12,678) ÷ 33,055 = −11.57%；微台 (41,629 − 14,768) ÷ 75,681 = +35.49%。

- **法人合計**在任一身份別缺席（或該欄空白）時為 `NULL`，缺的不當 0 加。
- **全市場未平倉**是期交所每日行情中「一般」時段各到期月份（含小台週契約，如 `202611W4`）的
  未沖銷契約數加總；價差列（到期月份含 `/`）與盤後列沒有未平倉，不算。
- **daily**：`market_daily` 大台期貨之後的子來源。每個日期打 4 次期交所（小台／微台各一次法人、一次行情），
  4 個來源各自獨立失敗，失敗只是對應欄位不寫並印 log。`--date` 與一般 `--backfill-start/--backfill-end`
  同樣每天打這 4 次；`--backfill-stocks` 不動 `market_daily`。
- **來源**：
  - 法人：期交所「三大法人－區分各期貨契約」（`POST …/cht/3/futContractsDateDown`），與大台同一支；
    小台 `commodityId=MXF`（填 `MTX` 會回「查無資料」）、微台 `TMF`。只保留近三年。
  - 全市場：期交所「期貨每日交易行情」下載（`POST https://www.taifex.com.tw/cht/3/futDataDown`，
    `down_type=1`、`commodity_id=MTX`／`TMF`）。**區間上限約一個月**；**休市回只有表頭的 CSV**（不是 alert）；
    每列比表頭多一個尾逗號（程式以 `index_col=False` 讀，否則整列錯位）。當日 15:41 已有當日資料。

#### 一次性回補（tools/backfill_mini_futures_oi.py）

```bash
# 預設只模擬：印目標 DB host、各商品範圍、請求數、將寫入天數、對不上的日期、失敗段
python tools/backfill_mini_futures_oi.py
# 確認目標 DB 後才寫
python tools/backfill_mini_futures_oi.py --apply
# 小台法人回「日期時間錯誤」（近三年邊界比預期晚）時，指定較晚的起日重跑
python tools/backfill_mini_futures_oi.py --start 2023-12-01 --apply
```

- **範圍**：小台從今天往前 3 年起（法人端點只保留近三年），微台從上市日 2024-07-29 起；
  都不早於 `market_daily` 最早日、到 `market_daily` 最晚日為止。
- **請求數**：每個商品法人 1 次（整段）＋行情每個日曆月 1 次（行情端點一次最多一個月；三年約 36 次）。
- **只 UPDATE 已存在的列、不 INSERT**（理由同 `--backfill-futures-oi`）。來源 `NULL` 不覆寫；非 `NULL` 直接覆寫
  （歷史值是最終值）。法人失敗 → 該商品整個不補；某段行情失敗 → 印出該段、其餘照寫，重跑即可補上。
- 目標 DB 取 `DATABASE_URL`（已 export 的優先，沒有才讀 `.env`）。結果冪等，可重複執行。
- **先建欄再跑**：這支不建欄。目標 DB 要先跑過一次新版 `tw-stock-rawdata`（啟動時的 `init_schema` 會加這 6 欄）；
  欄位不在時，模擬與 `--apply` 都會在打期交所之前直接停下並列出缺的欄位。

### 台指 VIX 與大盤當沖（market_daily）

兩者都是「大盤見頂」的參考指標，併入 `market_daily` 的 daily 抓取，與其他子來源各自獨立失敗
（失敗只是這幾欄留 `NULL` 並印 log）。daily、`--date`、一般區間回補都會寫；`--backfill-stocks`
不寫 `market_daily`。

#### 台指 VIX（tw_vix_close）

- 臺指選擇權波動率指數（期交所編製）的 **13:45 收盤值**。期交所另有「收盤前 1 分鐘平均」，不存。
- **daily 用當日檔**（`GET https://www.taifex.com.tw/cht/7/getVixData?filesname=YYYYMMDD`，逐 15 秒
  tick），取 `13450000` 那一列；找不到就寫 `NULL`，**不**退而取最後一筆 tick（盤中抓到的不完整檔案，
  最後一筆不是收盤）。
- **不可改用月檔做 daily**：月檔在收盤後數小時內還沒有當日列（2026-11-23 15:29 實測）。
- 檔案是 cp950、tab 分隔、行尾 CRLF／LF 混用；錯誤頁是 HTML，丟 `DataUnavailableError`。
- **月檔只有近 4 個月**：更早的歷史用一次性的 `tools/backfill_vix_history.py` 從期交所指數專區補
  （見下）。
- **當日檔也只保留近期**：舊日期（2024-01-02、2026-07-03，2026-11-23 實測）直接回 HTTP 200 + HTML
  （不轉址），立即 `DataUnavailableError`、不重試。所以 `--date` 或一般區間回補舊日期時，每天只多
  1 次期交所請求、不會卡在重試，`tw_vix_close` 留 `NULL`。

#### 只回補台指 VIX（--backfill-vix）

- 來源是期交所月檔（`/file/taifex/Dailydownload/vix/log2data/YYYYMMnew.txt`），按區間內
  `market_daily` **已有列**涵蓋的月份，**每月 1 次**請求。
- 過期月份會 302 到 `404.htm`（最終仍是 HTTP 200 + HTML），印 `⚠ YYYY-MM 台指 VIX 月檔取得失敗`
  後繼續下一個月。
- **只 UPDATE 已存在的列、不 INSERT**（理由同 `--backfill-futures-oi`）；來源 `NULL` 不覆寫。
  收尾列出兩邊對不上的日期。`--backfill-stocks`、`--date` 會被忽略並印警告。結果冪等。

#### 歷史 VIX 一次性回補（tools/backfill_vix_history.py）

月檔涵蓋不到的歷史，從期交所「指數專區」圖表背後的端點補
（`POST https://www.taifex.com.tw/indes/index.aspx/GetStockDayPrices`，`syid=TAIWANVIX`），
整段 1 次請求。

```bash
# 預設只模擬：印目標 DB host、將寫入天數、對不上的日期
python tools/backfill_vix_history.py --start 2022-01-01 --end 2026-11-20
# 確認目標 DB 後才寫
python tools/backfill_vix_history.py --start 2022-01-01 --end 2026-11-20 --apply
```

- **只補 `tw_vix_close IS NULL` 的列，不覆蓋、不 INSERT。** 指數專區偶爾沿用前一天的值：
  2026-08-14 回 31.09（= 08-13 的值），月檔實際是 30.22。所以它的可信度排在當日檔、月檔之後，
  既有值一律不動，與既有值不同的日期只列出來。
- 網頁寫「可查詢最近三年」只是日期選擇器的限制，端點實測可回 2022-01-03（DEV 的最早日）。
- 2026-11-23 與 DEV 的月檔值逐日比對：75 天中 74 天相同，唯一不同就是上面的 08-14。
- 與前一交易日同值、無法查證的日期照寫並印 `⚠`（2022-08-18、2023-09-20、2026-06-18）；只列這次會寫入的日期
  （DB 裡是 NULL），不在 `market_daily` 的日期不列。
- 目標 DB 取 `DATABASE_URL`（已 export 的優先，沒有才讀 `.env`）。結果冪等，重跑只會寫 0 列。

#### 上市大盤當沖統計（day_trade_*）

來源是 TWSE「當日沖銷交易標的及成交量值」（`GET https://www.twse.com.tw/rwd/zh/dayTrading/TWTB4U`，
`selectType=All`）回應中的「當日沖銷交易統計資訊」表，**照 TWSE 原樣存 6 欄**，不自己挑「哪個才是
當沖率」（新聞常說的「當沖占比」是金額占比）。同一回應的個股明細不存。

| 欄位 | 意義 | 2026-11-20 實測 |
|------|------|------|
| `day_trade_shares` | 當沖成交股數（股） | 4,460,672,000 |
| `day_trade_shares_pct` | 當沖成交股數 ÷ 整體市場成交股數 | 0.2610 |
| `day_trade_buy_amount` | 當沖買進成交金額（元） | 322,561,954,550 |
| `day_trade_buy_amount_pct` | 當沖買進金額 ÷ ((市場買進 + 賣出金額) ÷ 2) | 0.3448 |
| `day_trade_sell_amount` | 當沖賣出成交金額（元） | 322,720,245,100 |
| `day_trade_sell_amount_pct` | 當沖賣出金額 ÷ ((市場買進 + 賣出金額) ÷ 2) | 0.3450 |

- 占比存**小數**（TWSE 的 26.1% → 0.2610），與 `foreign_holding_pct` 慣例一致。分母含一般、盤後定價、
  零股、鉅額交易（TWSE 附註）。只有上市，不含上櫃。
- 驗證：`stat` 必須 `OK`、資料日期必須等於請求日、表頭 6 欄名稱必須完全相同且恰好 1 列，否則整筆
  不寫並印 `大盤當沖統計取得失敗：{原因}`（原因帶 `stat` 原文，限流字串看得出來）。單一數值是 `--`
  只讓該欄 `NULL`。
- **TWSE 在 T 日晚間公布初版，T+1、T+2 晚間各修正一次，T+2 為最終值。** daily 寫的是 D 日初版，
  收尾再重抓 **DB 往前第 3 個交易日**、只 UPDATE 那一列（`_settle_market_day_trade`）：
  - 為什麼是第 3 個：T+2 的更新與 22:00 的 daily 幾乎同時，不保證已更新；第 3 個保證是最終值，
    請求數一樣，代價只是最終值晚一天到位。
  - 同時是備援：D 當晚 TWSE 若還沒公布（成交量大時會延後），D 先是 `NULL`，3 個交易日後補上。
  - 只在 daily 做（每天固定多 1 次 TWSE 請求）；`--date` 歷史日與區間回補不做 —— 舊日期抓到的
    本來就是最終值，最近 3 天內的由之後的 daily 校正到。
  - 已知缺口：daily 的校正**只有這一次機會**。漏掉時該日停在 **D 當晚的初版**；若 D 當晚 TWSE 還沒公布，
    就停在 `NULL`，直到手動補（見下面的修法）。會漏的情況：
    - 校正請求失敗（TWSE 限流回空殼、網路錯誤）：只印 `大盤當沖統計校正失敗`，不重試。
    - 「往前第 3 個」是用 DB 的列數算的：事後才用 `--date` 補進 DB 的日期會讓列數位移，
      附近某一天可能被跳過。單純某天 daily 沒跑不會漏（那天沒有列，之後的 daily 照列數接著校正）。
    - 修法：值是 `NULL` 的日子用 `python tools/backfill_market_nulls.py --only day-trade --apply` 補
      （只補 NULL，見「一次性補 market_daily 的 NULL 欄位」）；值停在初版（非 NULL）的日子對該日跑
      `tw-stock-rawdata --date X`，X 已過 T+2，抓到的就是最終值，代價是會重跑該日全部個股。
- 寫入路徑：daily、`--date`、一般區間回補（都經 `_fetch_and_upsert_market_daily`），以及
  `tools/backfill_market_nulls.py --only day-trade`（只補 NULL）。TWSE 2014-01-06 起都有資料。

### 臺指選擇權未平倉 P/C 比（market_daily.txo_pc_oi_ratio）

給下游做大盤區間高低點分析。只存**未平倉** P/C 比（成交量 P/C 比與四個原始口數不存）。

| 欄位 | 意義 | 2026-12-09 實測 |
|------|------|------|
| `txo_pc_oi_ratio` | 臺指選擇權賣權未平倉量 ÷ 買權未平倉量，期交所公布值，存**小數** | 52.61% → 0.5261 |

- **來源**：期交所「臺指選擇權 Put/Call 比」下載（`POST https://www.taifex.com.tw/cht/3/pcRatioDown`，
  form `down_type=`、`queryStartDate`／`queryEndDate` = `YYYY/MM/DD`）。cp950 CSV，每個交易日 1 列，
  取「買賣權未平倉量比率%」÷ 100。存公布值、不以口數自己重算，跟官網數字一致。
- **區間上限一個月**：超過回 `alert("日期時間錯誤 DateTime error")`（HTTP 200 + HTML）；
  **休市回只有表頭的 CSV**（不是 alert）；每列比表頭多一個尾逗號（以 `index_col=False` 讀）。
- **歷史完整**：2001-12（TXO 上市）起都查得到，沒有 VIX／期貨法人那種保留期限。當日 17:47 已有當日資料。
- **daily**：`market_daily` 台指 VIX 之後的子來源，每天 1 次請求；失敗或期交所沒有該日只讓這欄不寫並印
  `臺指選擇權 P/C 比取得失敗：…`。`--date` 與一般區間回補同樣會寫；`--backfill-stocks` 不動 `market_daily`。

#### 一次性回補（tools/backfill_pc_ratio.py）

```bash
# 預設只模擬：印目標 DB host、範圍、請求數、將寫入天數、對不上的日期、失敗段
python tools/backfill_pc_ratio.py
# 確認目標 DB 後才寫
python tools/backfill_pc_ratio.py --apply
# 補 daily 失敗留下的 NULL：縮小範圍
python tools/backfill_pc_ratio.py --start 2026-12-01 --end 2026-12-09 --apply
```

- **範圍**：預設 `market_daily` 最早～最晚日；`--start`／`--end` 縮小時取區間內的 DB 最早～最晚日。
- **請求數**：每個日曆月 1 次（2022-01 至今約 60 次）。某段失敗 → 印出該段、其餘照寫，重跑即可補上。
- **只 UPDATE 已存在的列、不 INSERT**（理由同 `--backfill-futures-oi`）。非 `NULL` 直接覆寫（歷史值是最終值）。
- 目標 DB 取 `DATABASE_URL`（已 export 的優先，沒有才讀 `.env`）。結果冪等，可重複執行。
- **先建欄再跑**：這支不建欄。目標 DB 要先跑過一次新版 `tw-stock-rawdata`（啟動時的 `init_schema` 會加欄）；
  欄位不在時，模擬與 `--apply` 都會在打期交所之前直接停下。

### 一次性補 market_daily 的 NULL 欄位（tools/backfill_market_nulls.py）

補 `market_daily` 裡還是 `NULL` 的格子，**只補 NULL、不覆蓋、不 INSERT**（每列只帶目前是 NULL 的欄位進
UPDATE）。分三組，可用 `--only` 分開跑：

| 組 | 欄位 | 來源 | 請求數 |
|----|------|------|--------|
| `day-trade` | `day_trade_*` 6 欄 | TWSE TWTB4U（`fetch_twse_day_trade`） | 每天 1 次 |
| `txf` | `txf_*` 8 欄 | FinMind `TaiwanFuturesInstitutionalInvestors`（`data_id=TX`） | 整段 1 次 |
| `foreign-net` | `foreign_net` | TWSE BFI82U（`fetch_twse_foreign_net`） | 每天 1 次 |

```bash
python tools/backfill_market_nulls.py                          # 模擬：印目標 DB、各組缺幾天
python tools/backfill_market_nulls.py --only txf --apply       # 寫入
python tools/backfill_market_nulls.py --only day-trade --apply # TWSE 逐日，預設間隔 3 秒
```

- **`txf` 用第三方的原因**：期交所伺服器端只給近三年（回「無法查詢 2023/11/23 日以前資料」）。
  2026-11-23 與 DEV 重疊的 272 天、2,176 格逐格比對 FinMind 完全一致；口數淨額 = 多 − 空未平倉口數，
  金額淨額 = (多 − 空) 契約金額（千元）× 1000，合計欄只在三個身份別都在時才算。
- **TWSE 限流**：要補的日期在 `market_daily` 已有列 = 確定是交易日，所以連續 3 次抓不到就當成限流、停下來。
  限流以 IP 計，`foreign-net` 被擋下後同一次執行的 `day-trade` 也略過（印 `[day-trade] 略過`）；`txf` 走 FinMind 照跑。
  每 20 天寫入一次，中斷（含 Ctrl-C）前已抓到的會先寫進去；重跑只補剩下的 NULL。
- 模擬模式下 TWSE 逐日組不發請求（只印天數與預估時間），`txf` 會打 1 次 FinMind 以列出覆蓋情況。
- 不處理的欄位有 NULL 時會列出來：`tw_vix_close` 走 `tools/backfill_vix_history.py`；`txo_pc_oi_ratio` 走 `tools/backfill_pc_ratio.py`；
  `margin_balance_change` 在 DB 第一天（沒有前一交易日）是刻意的 NULL，不補。
- 目標 DB 取 `DATABASE_URL`（已 export 的優先，沒有才讀 `.env`）。結果冪等。

### 回補特定股票（--backfill-stocks）

`--backfill-stocks` 走 **per-stock 區間抓取**，與其他回補模式的成本結構不同：

- OHLCV + 漲跌價差：每檔**每月 1 次**請求（上市走 TWSE `STOCK_DAY`、
  上櫃走 TPEX 個股月表 `afterTrading/tradingStock`）。TPEX 月表的成交量欄名隨年份不同
  （舊年份「成交仟股」、近年「成交張數」，單位相同），兩個都要認；2026-12 以前只認後者，
  回補舊年份上櫃股時 volume / turnover_rate 會是 NULL
- 三大法人：每檔**整段 1 次**請求（MoneyDJ `zcl`，與外資/法人/投信持股佔比同一頁，
  故為零額外請求）
- 融資融券：每檔整段 1 次（MoneyDJ）
- 處置股名單：兩市場各切成 ≤ 6 個月的窗口查詢（回補 3 年共 14 次，見上一節）

回補 1 檔 3 年約 **50 次請求**（一般日期區間回補每個交易日約 16 次：個股 4 次全市場批次
〔T86、MI_INDEX、TPEX 日行情、TPEX 三大法人〕＋ `market_daily` 12 次，同樣範圍約 1.2 萬次；另加每檔
MoneyDJ 融資融券、持股各 1 次預取）。**呼叫端不需要自己分段執行或在段間 sleep**：唯一有截斷疑慮的
處置股名單已經由本工具內部自動切段（見上一節），其餘來源都是逐月／逐檔的小請求。

行為細節：
- 某檔的 MoneyDJ（三大法人）整段取得失敗時，該檔**整檔跳過**、連月表都不抓：
  那些價格每一天都過不了三大法人 gating，一列也寫不進去。留待重跑補上。
- 個股中途換市場（上櫃轉上市等）時，`stocks.market_type` 只記得轉換後的市場；
  轉換前的月份在該市場的月表會回空，此時會自動改試另一個市場的月表，不會誤判成限流。
- 月表整月回空、但 MoneyDJ 顯示該月有交易，且兩個市場都拿不到時，判定為限流／取得
  失敗，該月不寫入並印出 ⚠ 警告（請稍後重跑該區間）。單純沒交易的空月份不會印訊息。
- 跑完會印一段收尾摘要：寫入／未寫入天數、三大法人整檔失敗的個股、判定失敗的月份。

已知差異（設計時確認接受）：
- 三大法人與上櫃成交量來自「張」為單位的來源，與交易所股數經 `// 1000` 的結果
  最多差 1 張。
- 上櫃股**除權息日**的漲跌價差，此模式取得的是正確值（daily 模式的來源只給
  文字標記，寫 NULL）。搭配 upsert 的 `COALESCE`，回補過的日子資料較完整。
- `--backfill-stocks` 仍**不寫** `market_daily`。

### ETF（如 00981A）

ETF 不在上市 / 上櫃公司基本資料裡，`--update-shares` 不會建立它的 `stocks` 列，要手動新增：

```sql
INSERT INTO stocks (symbol, name, market_type, enabled, alpha_pick_enabled)
VALUES ('00981A', '主動統一台股增長', 'twse', TRUE, FALSE);
```

之後每日抓取就會帶到它（整批來源 `STOCK_DAY_ALL` / `MI_INDEX` / `T86` / `MI_MARGN`
都含 ETF），歷史資料用 `--backfill-stocks` 回補。與普通股的差異：

- `limit_up` / `limit_down` 用 ETF 的升降單位（見「漲跌停價」一節）。
- `turnover_rate` 為 `NULL`：`issued_shares` 沒有值（ETF 受益權單位數每天變動，
  公司基本資料不提供）。
- `insti_holding_pct` / `trust_holding_pct` 為 `NULL`：MoneyDJ 對 ETF 的法人持股比重
  給 `--`；`foreign_holding_pct` 與三大法人買賣超照常有值。

### ETF 規模與受益人數（etfs / etf_daily）

記錄幾檔熱門上市 ETF 的規模（每天）與受益人數（每週），給人查看用，不供下游判斷。
與上一節的 `stocks` 無關：ETF 不必在 `stocks` 裡也能追蹤。

**清單 `etfs`**（手動維護，改清單不需改程式或重新部署）：

```sql
INSERT INTO etfs (symbol, name) VALUES
    ('0050', '元大台灣50'), ('0056', '元大高股息'), ('00878', '國泰永續高股息'),
    ('00919', '群益台灣精選高息'), ('00981A', '主動統一台股增長'), ('00403A', '主動統一升級50')
ON CONFLICT (symbol) DO NOTHING;
-- 停止追蹤：UPDATE etfs SET enabled = FALSE WHERE symbol = '...';
```

**資料 `etf_daily`**（PK `(symbol, trade_date)`）：

| 欄位 | 意義 |
|---|---|
| `units` | 已發行受益權單位數 |
| `nav` | 前一營業日單位淨值 |
| `aum_100m` | 規模（億元）= `units × nav ÷ 1e8`；月底回補的列取 e添富「月規模」 |
| `holders` | 受益人數（TDCC 集保戶股權分散表「合計」人數），只有 TDCC 週資料日有值 |

一列可能只有部分欄位（週資料日只有 `holders`、月規模回補列只有 `aum_100m`）。
寫入一律 upsert + `COALESCE`，各來源寫同一列時互不蓋掉。

**規模：daily 每天寫**（`_update_etf_daily`，收尾子步驟）

- 來源：TWSE MIS `https://mis.twse.com.tw/stock/data/all_etf.txt`，1 次請求回全部 ETF 的當下快照。
  用到的欄位：`a` 代號、`c` 已發行受益權單位數、`h` 前一營業日單位淨值、`i` 資料日期。
  同一份回應裡數值有的是 JSON number、有的是字串（如 `"94.8800"`），兩種都吃。
- 口徑同 e添富「資產規模」：`c × h`（0050：264.33 億單位 × 94.88 = 25,079 億元）。
  列的日期 = 資料日期 `i`，所以 `nav` 是那天的**前一營業日**淨值。
- 只在抓今天時跑（daily 與 `--date <今天>`），不看個股是否寫入成功；`--date <過去日>` 與各種回補都不跑
  （MIS 沒有歷史）。
- 資料日期不是今天、清單代號不在 MIS、單位數或淨值不是正數、單位數不是整數 → 該檔不寫，印
  `⚠ ETF <代號> 規模未寫入：<原因>`。暫時性錯誤（5xx、斷線）會重試（同其他每日整批抓取）；
  仍失敗或寫入失敗只印 log，不讓 daily 失敗。MIS 沒有歷史，當天沒抓到就補不回來。

**受益人數：`--dahu` 每週寫**

- 來源：TDCC 集保戶股權分散表「合計」列的人數（e添富顯示的受益人次就是這個數字，所以只有每週一筆）。
- `--dahu` 的對象 = 啟用個股 ∪ 啟用 ETF；給 `--stocks` 時就是指定的代號。每個代號每個日期只打 1 次 TDCC：
  - 在 `etfs` → 寫 `etf_daily.holders`。
  - 只在 `etfs`、不在 `stocks` 的代號**不寫** `stock_holder_percent`；同時在兩邊的（如 00981A）兩邊都寫。
- 歷史回補（TDCC 只能查最近約 51 週）：

  ```bash
  tw-stock-rawdata --dahu --stocks 0050,0056,00878,00919,00981A,00403A --from 2025-11-28 --to 2026-11-20
  ```

  上市晚於區間起日的 ETF（如 00403A，2026-05 上市），上市前的週查不到資料，會重試後跳過，屬預期。

**規模歷史：一次性回補月規模（`tools/backfill_etf_month_aum.py`）**

MIS 沒有歷史，daily 只能從上線那天開始累積；更早的規模用 e添富 ETF 商品頁
（`https://www.twse.com.tw/zh/ETFortune/etfInfo/<代號>`）內嵌的「月規模」補：

- 近 12 個月、每月一筆，頁面說明是「每個月最後一個營業日的資產規模」（億元），
  所以寫在 `market_daily` 該月最後一個 `trade_date`。標籤只有英文月份，年份由最近一筆往前推；
  標籤不連續就該檔中止。
- **只寫 `etf_daily` 沒有列、或 `aum_100m` 為 NULL 的日子**（判斷依據是執行開頭讀的快照），不覆蓋 daily
  寫的值、不碰其他欄位；多數月底原本沒有列，所以實際上大多是 INSERT 新列。上市前的月份（值 <= 0）略過。
- 每檔 1 次 www.twse.com.tw 請求（限速）；某檔失敗（含限流時的空殼頁面）印出後繼續下一檔，重跑即可。
- 預設只模擬，加 `--apply` 才寫；先印目標 DB host。

```bash
python tools/backfill_etf_month_aum.py           # 模擬
python tools/backfill_etf_month_aum.py --apply   # 寫入
```

### OHLCV 來源順序（逐檔請求最小化）

> 本節只適用於 **daily 模式與一般日期區間回補**（`BatchSourceProvider`，走
> `_fetch_ohlcv_with_fallback`）。`--backfill-stocks` 走完全不同的
> `PerSymbolRangeProvider`，不會進到這條 fallback 鏈，見上面「回補特定股票
> （--backfill-stocks）」一節。

`_fetch_ohlcv_with_fallback` 的 fallback 鏈是：

```
STOCK_DAY_ALL → MI_INDEX → TPEX quotes → STOCK_DAY 月表
  (整批)         (整批)      (整批)        (逐檔 HTTP，最後手段)
```

前三個都是每日各抓一次的全市場批次資料，逐檔組列時只是記憶體查表、零額外請求；
只有 `STOCK_DAY` 月表是**每檔各打一次** `www.twse.com.tw`。`STOCK_DAY_ALL` 只有當天的快照，所以只在抓今天時打；
`--date` 歷史日與一般區間回補實際的鏈是 `MI_INDEX → TPEX quotes → STOCK_DAY`。順序的重點就是把月表墊底：

- **上櫃股（`stocks.market_type = 'tpex'`）完全跳過 `STOCK_DAY`。** 那支 API 只有上市
  資料，對上櫃代號必定回「很抱歉，沒有符合條件的資料!」，打了純粹消耗限流配額。
- `market_type` 未知（`NULL`）時維持既有行為往下打，不誤殺。
- `market_type` 欄本 repo 只讀不寫（`upsert_stock_shares` 不碰它），值由
  `TWStockAnalysis-RealtimeJob/scripts/backfill_market_type.py` 填（一次性 script，只處理 NULL）。新股經
  `upsert_stock_shares` 插入後是 `NULL`，要重跑那支 script 才會填；在那之前照上一點往下打 `STOCK_DAY`。
  `db.py` 的 `CREATE TABLE stocks` 本身就有這欄（全新 DB 用），另有 `ADD COLUMN IF NOT EXISTS`
  給既有 DB 做線上 migration。
- **同一天遇到網路錯誤就斷路。** `STOCK_DAY` 重試用盡後的網路錯誤（5xx、斷線、逾時）只讓該檔缺值，
  並且當天其餘個股不再打 `STOCK_DAY`（直接缺值寫 `NULL`）：TWSE 掛掉時每檔都要跑完 3 次重試
  （逾時每次 30 秒），數百檔會把 daily 拖上數小時、也會踩到限流。斷路只維持一天（狀態在每天新建的
  `BatchSourceProvider` 上），回補的下一天會重新嘗試。「沒資料」（`DataUnavailableError`）不重試、
  每檔只打 1 次，不觸發斷路。

`--backfill-stocks` 對市場別未知（DB 查不到該代號）的處理方式不同：`PerSymbolRangeProvider`
（見 `_prefetch_symbol_ohlcv`）用第一個抓到資料的月份定調——先試 TWSE STOCK_DAY，
回空再試 TPEX 個股月表，之後整段沿用該市場別；不會經過上面這條 fallback 鏈。

**為什麼順序重要**：`STOCK_DAY` 原本排在 `MI_INDEX` 前面，只要 `STOCK_DAY_ALL` 沒補滿
五個欄位就會觸發。2026-08-19 它「無法解析日期」而整批棄用，結果 217 檔全部各打一次
API（`逐檔組列` 階段耗時 224 秒 ≈ 217 × `TWSE_MIN_INTERVAL`），數百次請求足以踩到
TWSE 限流——而限流回應與「真的沒資料」是同一個字串，無法區分。`MI_INDEX` 本來就涵蓋
全部上市股且同樣有五欄，提前之後同一情境的逐檔請求從 217 次降到 1 次。

### 來源回應的驗證政策

各端點回應的 `stat` 欄判準**刻意不統一**，分野有實測依據（2026-08-24 驗證）：

- **TWSE 端點採嚴格判準**（`stat` 必須是 `"OK"`）。缺 `stat` 鍵也視為異常——實測
  MI_INDEX 在交易日、休市日、無效參數、缺參數四種情境下一律回傳帶 `stat` 的 dict。
  **例外**：處置股公告 `fetch_twse_disposition`（`rwd/zh/announcement/punish`）接受缺鍵與 `"ok"`／`"OK"`。
  限流空殼的 `stat` 是一串中文，照樣會被擋；要改成嚴格版前先實打確認它回大寫 `"OK"`。
- **TPEX 端點採寬鬆判準**（接受缺鍵與小寫 `"ok"`）。小寫 `ok` 確實只出現在 TPEX。

**不要為了「統一」把 TWSE 放寬**：`www.twse.com.tw` 被限流時回 HTTP 200 +
`{"stat":"很抱歉，沒有符合條件的資料!"}`，與「該日真的沒資料」是同一個字串，
無法從回應區分。放寬判準只會讓異常 payload 更容易被當成有效資料。

抓取的日期驗證同樣分兩種政策：

- `STOCK_DAY_ALL` / `MI_INDEX` / TWSE 融資融券：資料日期不等於請求日期就**棄用**
  （TWSE 尚未發布時會回前一日資料，寫下去等於把 D-1 標成 D）。
- 官方外資持股表（`MI_QFIIS`、TPEX `insti/qfii`）：同樣日期不符就棄用；另外 0 列（休市、
  TPEX 尚未公布）也視為沒資料，不當成「全部個股都沒有外資」。
- TPEX 整批（日行情、三大法人）：日期不符同樣**棄用**（`_fetch_tpex_sources`），印
  `TPEX 日行情／三大法人日期不匹配`，上櫃股該日因無價格或法人來源而跳過。回應日期解析不出來（`None`）時
  也棄用，但目前**不印**原因。
- 期交所台指期未平倉：CSV 以日期為鍵，只取請求日（daily）或 DB 已有的日子（回補）。
- `MI_INDEX` 額外有一條 fallback：端點沒宣告日期但確實有資料、且抓的就是今天時，
  視為今天；歷史日不做這個推定。

HTML 頁面（MoneyDJ 融資融券／法人持股、TDCC 集保分布）的 `pd.read_html` 一律指定
`flavor="lxml"`。不指定時，lxml 找不到表格會改試 bs4＋html5lib，而兩者都不是依賴
（Docker 只裝 `pyproject.toml` 宣告的套件），錯誤頁／限流頁就會拋 `ImportError`、
繞過重試與「該檔取得失敗就跳過」的處理，中斷整個 daily 或回補。指定後一律是
`ValueError`，最後都變成 `DataUnavailableError`：MoneyDJ 融資融券經 `_retry_on_transient` 重試後轉換；
MoneyDJ 持股頁不重試（429 是總量配額，見「持股比例」）、直接轉換；TDCC 直接轉換，由 run 層
`_fetch_tdcc_with_retry` 最多試 3 次。**不要**為了讓備援可用而加裝 html5lib：
沒有表格的頁面換哪個解析器都一樣找不到表格。

### 來源失敗一律印 log

任何來源取得失敗都要印出「哪個來源、哪一檔、什麼原因」，**不可靜默吞掉**——即使該來源
不 gating（缺了照寫、該欄為 `NULL`）也一樣。曾因 TPEX 改版讓上櫃股處置欄連續 6 週全寫
`NULL` 而無人察覺。持股佔比與處置名單的訊息見各自章節；其餘逐檔來源：

- 歷史單日回補（無 cache）的 MoneyDJ 融資融券：`{symbol} 融資融券取得失敗：{原因}`。
- OHLCV fallback 鏈最後一環 `STOCK_DAY` 月表：`{symbol} STOCK_DAY 月表取得失敗：{原因}`
  （該檔 OHLCV 缺值寫 `NULL`；沒資料與重試用盡後的網路錯誤都一樣，不中斷整天）。網路錯誤時另印
  `STOCK_DAY 網路錯誤，{日期} 其餘個股略過 STOCK_DAY（缺值寫 NULL）`，當天之後需要月表的個股各印
  `{symbol} STOCK_DAY 略過（{日期} 已遇網路錯誤）`（見「OHLCV 來源順序」的斷路說明）。
- `market_daily` 的 12 個子來源各自印失敗原因：`大盤 OHLC 取得失敗`、`大盤成交金額取得失敗`、
  `大盤外資買賣超取得失敗`、`大盤融資餘額取得失敗（D-1 校正一併跳過）`、`台指期三大法人未平倉取得失敗`、
  `{小台|微台}三大法人未平倉取得失敗`、`{小台|微台}全市場未平倉取得失敗`、`台指 VIX 取得失敗`、
  `臺指選擇權 P/C 比取得失敗`、`大盤當沖統計取得失敗`（後面都接 `：{原因}`）。包含「月表抓到了但沒有當日」
  （`MI_5MINS_HIST`、`FMTQIK`；期交所大台／小台／微台法人與 P/C 印「期交所沒有 {日期}」，小台／微台全市場印
  「期交所行情沒有 {日期}」）與 TWSE `stat` 不是 `OK`
  （`BFI82U`、`MI_MARGN`，原因帶 `stat` 原文，限流字串看得出來）。另有 `大盤 D-1 margin_balance 校正失敗`；收尾的 `大盤融資收尾校正略過／失敗`、
  `大盤當沖統計校正失敗`。
- daily 本身不會回頭補這些 `NULL`（大盤當沖統計例外：daily 收尾會重抓往前第 3 個交易日，見上），要靠
  `--date`、`--backfill-futures-oi`、`--backfill-vix`、`tools/backfill_market_nulls.py`（當沖、大台、外資買賣超）、
  `tools/backfill_mini_futures_oi.py`、`tools/backfill_pc_ratio.py` 補。`MI_MARGN` 失敗還會連帶跳過 D-1
  校正，曾因此讓 DEV／PROD 的大盤融資餘額與外資買賣超各自缺漏而無人察覺。

### 每日 D-1 融資融券修正

daily 寫完 D 之後（回補則在收尾時對起點的前一天），以 MoneyDJ 覆寫 DB 上前一個交易日
D-1 的融資融券 9 欄：當日 OpenAPI 拿到的是速報版，MoneyDJ 是修正後的版本（餘額即交易所
隔日公布的前日餘額，兩者在連假前後最常不同）。每檔 1 次請求。

- D-1 取 `stock_daily_raw` 與 `market_daily` 兩表共識的前一交易日；兩表不一致就略過。
- 連假後第一個交易日照常修正（D-1 可能在好幾個日曆日之前，例如春節後的 D-1 是 9 天前）。
- DB 缺交易日時**整批略過、不寫**（部分回補，例如 DB 只到 05-13 卻跑 `--date 05-20`）：
  MoneyDJ 的查詢區間延伸到 D 的前一天，任一檔在 D-1 與 D 之間有資料就判定為缺日，並印出
  缺的是哪一天。缺日是全市場的，通常第一檔就看得出來，只多花 1 次請求。

### 大盤融資餘額 D-1 校正（market_daily.margin_balance）

`MI_MARGN` 當日回的「今日餘額」是速報值，交易所常在隔日的「前日餘額」事後修正（抽查 9 天
全部有差，-45.5 萬～+8.48 億元）。D 的 `margin_balance` 以 D+1 公布的前日餘額為準，
`margin_balance_change` 為「D 餘額 − D-1 餘額」（與餘額差恆等）：

- **daily**：寫完 D 後，用 D 的前日餘額覆寫 D-1（取兩表共識的前一交易日，不一致就略過）。
  `MI_MARGN` 失敗時這一步一併跳過，並印「大盤融資餘額取得失敗（D-1 校正一併跳過）」——
  之後可用 `--date D+1` 重跑補回。
- **重寫歷史日的收尾校正**：處理 D 時寫入的是 D 當日的速報值，只有處理 D+1 才會校正 D。
  `--date D`（D 不是今天）與一般回補區間的最後一個寫入日沒有下一天可處理，因此收尾時若
  `market_daily` 已有 D 的下一交易日 N，就抓 N 的前日餘額校正 D。整個指令只多 **1 次**
  請求（不是每天一次）。略過：DB 沒有 N（交給明天的 daily）、N 的兩表共識前一交易日不是
  D（DB 缺日）；失敗只印 log，不中斷指令。`--backfill-stocks` 不碰 `market_daily`，不做。

### 休市開關（config.is_trading_day）

「純 daily 模式」（不帶任何模式參數，見 `_is_daily_mode`）啟動時，會先讀共用 `config` 表（由
`TWStockAnalysis-RealtimeJob` 建立，本 repo 只讀不寫）中 `key = 'is_trading_day'` 的值。只帶
`--stocks`、`--from`、`--to` 也算純 daily 模式（這幾個參數單獨使用時沒有作用、不會警告）：

- `false` / `0` / `no`（不分大小寫）→ 印出休市訊息後直接結束（exit 0），不做任何抓取。
- `true` / `1` / `yes` → 照常執行。
- 讀不到（表或 key 不存在、值無法辨識、DB 錯誤）→ **fail-open**：印警告後照常執行。

手動操作（`--date`、`--backfill-*`、`--update-shares`、`--dahu`）**不受**此開關影響，隨時可跑。

### 階段計時 log

每日流程在逐檔進度（`YYYY-MM-DD N/總數 symbol 名稱`）出現之前，還要跑完 DB 連線、
schema、休市檢查、發行股數與數組整批抓取；這些階段原本在 happy path 上完全不印東西，
慢下來時無從歸因。現在下列階段都會輸出起訖與耗時：

```
[階段] DB 連線與 schema 開始
[階段] DB 連線與 schema 完成 0.4s
[階段] 2026-08-17 TWSE 三大法人 開始
[階段] 2026-08-17 TWSE 三大法人 完成 1.2s
[階段] 2026-08-17 TPEX 整批（日行情＋三大法人） 開始
[階段] 2026-08-17 TPEX 整批（日行情＋三大法人） 失敗 56.3s（DataUnavailableError）
[階段] 2026-08-17 TWSE 外資持股（整批） 開始
[階段] 2026-08-17 TWSE 外資持股（整批） 完成 0.1s
```

- 進入階段時就印「開始」——階段若卡住不返回，至少定位得到卡在哪一段。
- 階段拋例外時印「失敗」與耗時（例外照樣往外拋，不影響既有錯誤處理）。多數整批抓取包在
  長窗口 retry 裡（`RETRY_ATTEMPTS=6`，backoff 的 sleep 合計上限約 56 秒，不含每次請求的 timeout；
  `STOCK_DAY_ALL` 沒有包 retry），最貴的階段往往正是重試到放棄的那個，所以失敗也必須計時。
- 涵蓋的階段（`[階段]` 後的名稱，單日階段前面帶 `YYYY-MM-DD`）：
  - 啟動：`DB 連線與 schema`、`休市檢查`、`載入啟用個股`、`載入發行股數`。
  - 每日：`TWSE 三大法人`、`TWSE STOCK_DAY_ALL`、`TWSE MI_INDEX`、`TPEX 整批（日行情＋三大法人）`、
    `TWSE 融資融券`、`TPEX 融資融券 V2`（失敗時再加 `TPEX 融資融券 OpenAPI（V2 回退）`）、
    `{TWSE|TPEX} 外資持股（整批）`、`持股比例起點`、`處置股名單`、`逐檔組列（N 檔）`、
    `寫入 stock_daily_raw（N 列）`、`大盤行情 market_daily`、`持股比例校正（週X組 N 檔）`。
  - 回補專用：`預取處置股名單`、`預取個股區間 OHLCV／三大法人`（`--backfill-stocks`）。
- **沒有計時**的步驟：D-1 融資融券修正（`_refresh_prev_day_margin`，每檔 1 次 MoneyDJ，約 272 次請求）、
  `_settle_market_day_trade`、`_update_etf_daily`、`_settle_market_margin`；一般回補的 MoneyDJ 融資融券／
  持股預取也沒有。

### 重構前後的資料一致性驗證

`tools/replay/` 是一套錄製／重放比對工具：用真實上游回應驗證「重構前後產出是否相同」。
單元測試餵的是合成輸入，證明不了這件事。

```bash
git worktree add --detach /tmp/base-tree <重構前的 commit>
# 1. 用基準版錄製（真的打 API）
python tools/replay/capture.py --src /tmp/base-tree/src --mode daily --record \
    --tape /tmp/tape.json --out /tmp/base.json
# 2. 兩個版本都離線重放同一份 tape
python tools/replay/capture.py --src /tmp/base-tree/src --mode daily \
    --tape /tmp/tape.json --out /tmp/base.json
python tools/replay/capture.py --src ./src --mode daily \
    --tape /tmp/tape.json --out /tmp/dev.json
# 3. 比對（退出碼 0 = 完全相同）
python tools/replay/compare.py /tmp/base.json /tmp/dev.json base dev
```

三種模式（`daily` / `dahu` / `backfill-stocks`）分別涵蓋三條抓取路徑。比對的是每次
`fetch_*` / `prepare_*` 的呼叫順序、參數、完整回傳值，外加被攔下的 DB 寫入內容
（`upsert_daily_raw`、`upsert_market_daily`、`upsert_holder_percent` 三種；`upsert_etf_daily` 也攔下，但 ETF 清單
攔成空的，實際不會有這種寫入）；任一邊拋出例外（`dahu`／`backfill-stocks` 的頂層、`daily` 的任何一天）
`compare.py` 就判定失敗。涵蓋範圍有限：`daily` 模式直接呼叫
`_run_for_date` 跑歷史日，不經 `_main_inner`，所以 daily 收尾（大盤融資／當沖校正、持股比例校正、ETF 規模）、
發行股數刷新、一般回補的 MoneyDJ 預取、只在當天才走的持股估算都沒有涵蓋；`dahu` 模式的 ETF 清單攔成空的，
ETF 受益人數那段也不會跑到。詳見 `tools/replay/README.md`。

**為什麼是錄製／重放而不是各跑一次**：直接讓兩個版本各打一次 API，請求量翻倍
（20 天約 17,680 次），且 TWSE 限流回應與「沒資料」同字串，上游不穩會被誤判成
程式差異。錄一次、重放兩次，網路只打 1×，重放完全離線可無限重跑。

## Docker

兩個映像：`Dockerfile`（daily，`CMD ["tw-stock-rawdata"]`）與 `Dockerfile-dahu`（每週，
`CMD ["tw-stock-rawdata", "--dahu"]`）。都沒有 ENTRYPOINT，所以 `docker run`／`compose run` 後面接的參數會
**整個取代** CMD，要帶完整指令。

兩個映像都以 `PYTHONUNBUFFERED=1` 執行。容器內 stdout 不是 TTY，Python 預設走 8KB 區塊緩衝，
輸出會累積到緩衝區滿才一次沖出——在 Railway 上看起來就像「啟動後靜默數分鐘」，而且同批
沖出的行時間戳只差微秒，無法用來判斷各階段實際耗時。**不要拿掉這個環境變數**，否則上面
的階段計時會失去意義。

PG infra 由下游 TWStockAnalysis repo 擁有：

```bash
# 1. 先在 TWStockAnalysis repo 啟動 PG
cd ../TWStockAnalysis && docker compose up -d postgres

# 2. 在本 repo 用 compose profile 跑（參數會取代 CMD，要寫完整指令）
docker compose --profile app run --rm rawdata tw-stock-rawdata --date 2025-10-15
```

## 測試

```bash
pip install -e ".[test]"
pytest                     # 全部（1100 個，無網路、無 DB）

# 覆蓋率
pytest --cov=src/tw_stock_rawdata --cov-report=term-missing
```

測試不碰網路也不碰 DB：`tests/conftest.py` 提供兩組共用替身——

- `FakeCursor` / `FakeConn` / `FakePool` + `install_fake_pool(monkeypatch, module, ...)`：
  psycopg 連線池。注意 patch 要打在**呼叫 `get_pool` 的那個模組**（通常是 `db_utils`），
  不是定義它的 `db`——`from .db import get_pool` 綁定的名稱不會被換掉。
- `fake_pool` fixture：上面那組的 pytest fixture 版。
- `FakeResponse` / `FakeSession`：HTTP 回應，同時支援 `.text` 與 `.json()`，
  並記錄每次 GET 的 `(url, params)` 供斷言。`FakeSession` 只有 `.get`；期交所的 POST 端點由各測試檔自備替身。

目前覆蓋率（`pytest --cov`，2026-12-17）：

| 模組 | 覆蓋率 |
|---|---:|
| `price_limit.py` | 100% |
| `db_utils.py` | 98% |
| `run.py` | 92% |
| `config.py` | 90% |
| `sources.py` | 88% |
| `prepare.py` | 86% |
| `db.py` | 37% |
| **總計** | **90%** |

`db.py` 偏低是因為它主體是約 245 行的 schema DDL 字串與連線池，需要真的 DB 才走得到；
其邏輯分支極少（radon 平均 CC 1.75，無任何 rank B 以上函式）。

## 其他文件

- `README.md`（本檔）、`CLAUDE.md`、`tools/replay/README.md` 隨程式維護。
- `docs/superpowers/specs/`、`docs/superpowers/plans/`、`docs/refactor-map.md`、`docs/refactor-plan.md` 是有日期的
  設計／重構紀錄，描述的是當時的程式（行號、函式名、測試數都會過時），**不隨程式更新**；與現行行為衝突時以
  程式和本檔為準。
