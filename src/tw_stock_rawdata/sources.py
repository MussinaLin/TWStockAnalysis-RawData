from __future__ import annotations

import calendar
import datetime as dt
import functools
import io
import json
import os
import random
import re
import threading
import time
import urllib3
from decimal import Decimal, InvalidOperation
from typing import Any, NamedTuple

import pandas as pd
import requests
from requests.adapters import HTTPAdapter

TWSE_STOCK_DAY_URL = "https://www.twse.com.tw/exchangeReport/STOCK_DAY"
TWSE_T86_URL = "https://www.twse.com.tw/fund/T86"
TWSE_STOCK_DAY_ALL_URL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
TWSE_MI_INDEX_URL = "https://www.twse.com.tw/exchangeReport/MI_INDEX"
TPEX_DAILY_QUOTES_V2_URL = (
    "https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes"
)
TPEX_3INSTI_V2_URL = (
    "https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade"
)
TPEX_STOCK_DAY_URL = (
    "https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock"
)
# 不可改回 dts.twse.com.tw 的 t187ap03_L.csv：該檔出表日期停在 2024-05-22（1130522）不再更新，
# 之後上市的股票都不在裡面，既有股票的股數也停在當時。OpenAPI 同一份資料集每天更新、欄名相同。
TWSE_COMPANY_BASIC_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
TPEX_COMPANY_BASIC_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"
TWSE_TAIEX_OHLC_URL = "https://www.twse.com.tw/indicesReport/MI_5MINS_HIST"
TWSE_MARKET_VOLUME_URL = "https://www.twse.com.tw/exchangeReport/FMTQIK"
TWSE_FOREIGN_NET_URL = "https://www.twse.com.tw/fund/BFI82U"
TWSE_MARKET_MARGIN_URL = "https://www.twse.com.tw/exchangeReport/MI_MARGN"
TWSE_DAY_TRADE_URL = "https://www.twse.com.tw/rwd/zh/dayTrading/TWTB4U"
TPEX_MARGIN_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_margin_balance"
TPEX_MARGIN_V2_URL = "https://www.tpex.org.tw/www/zh-tw/margin/balance"
# 外資持股比例（全市場整批）。MoneyDJ 持股頁的外資比例就是這兩張表的數字（2026-12-11
# 比對 271/271 相同），daily 改抓這裡，避開 MoneyDJ 逐檔請求的配額（約 150 個就 429）。
TWSE_QFIIS_URL = "https://www.twse.com.tw/rwd/zh/fund/MI_QFIIS"
TPEX_QFII_V2_URL = "https://www.tpex.org.tw/www/zh-tw/insti/qfii"
# 處置股公告。兩支都吃日期區間，一次呼叫涵蓋整段（實測半年 314 / 574 筆無截斷）。
# 刻意不用 OpenAPI 版（openapi.twse.com.tw/v1/announcement/punish、
# tpex.org.tw/openapi/v1/tpex_disposal_information）：那兩支只回最近幾個公布日的快照，
# 處置期間最長 10 個營業日、公告日又早於期間起日，用快照會漏掉處置期間中段的個股。
TWSE_PUNISH_URL = "https://www.twse.com.tw/rwd/zh/announcement/punish"
TPEX_DISPOSAL_V2_URL = "https://www.tpex.org.tw/www/zh-tw/bulletin/disposal"
# 期交所三大法人「區分各期貨契約」CSV 下載。吃日期區間（實測近三年整段一發回完），
# 但只保留近三年；休市、超出範圍都回 HTTP 200 + HTML alert，見 fetch_taifex_txf_institutional。
TAIFEX_FUT_CONTRACTS_DOWN_URL = "https://www.taifex.com.tw/cht/3/futContractsDateDown"
# 期交所「期貨每日交易行情」CSV 下載（全市場未沖銷契約數）。區間上限約一個月；休市回只有表頭的 CSV，
# 見 fetch_taifex_fut_daily_report。
TAIFEX_FUT_DAILY_REPORT_URL = "https://www.taifex.com.tw/cht/3/futDataDown"
# 臺指選擇權 Put/Call 比下載（一次最多查一個月）。
TAIFEX_PC_RATIO_DOWN_URL = "https://www.taifex.com.tw/cht/3/pcRatioDown"
# 台指 VIX：daily 用當日檔（收盤後即有 13:45 列），回補用月檔（只保留近 4 個月）。
TAIFEX_VIX_DAILY_URL = "https://www.taifex.com.tw/cht/7/getVixData"
TAIFEX_VIX_MONTH_URL = (
    "https://www.taifex.com.tw/file/taifex/Dailydownload/vix/log2data/{yyyymm}new.txt"
)
# ETF 即時淨值揭露（1 次回全部 ETF 的當下快照：已發行單位數、前一營業日淨值）。
TWSE_MIS_ALL_ETF_URL = "https://mis.twse.com.tw/stock/data/all_etf.txt"
# e添富 ETF 商品頁（內嵌 chartData，含近 12 個月的月規模；一次性回補用）。
TWSE_ETF_INFO_URL = "https://www.twse.com.tw/zh/ETFortune/etfInfo/{symbol}"
MONEYDJ_MARGIN_URL = "https://concords.moneydj.com/z/zc/zcn/zcn.djhtm"
MONEYDJ_HOLDING_URL = "https://concords.moneydj.com/z/zc/zcl/zcl.djhtm"
TDCC_QRY_STOCK_URL = "https://www.tdcc.com.tw/portal/zh/smWeb/qryStock"

# pd.read_html 一律指定 lxml。不指定時 lxml 找不到表格會改試 bs4＋html5lib，而兩者都不是
# 依賴（Docker 只裝 pyproject 宣告的套件）→ 拋 ImportError 而非 ValueError，穿過所有
# except ValueError 與 _retry_on_transient，錯誤頁／限流頁會中斷整個 daily 或回補。
_READ_HTML_FLAVOR = "lxml"


class DataUnavailableError(RuntimeError):
    pass


# www.twse.com.tw 對同 IP 高頻請求會限流，但不是回 5xx / 斷線，而是回一個
# HTTP 200 + {"stat":"很抱歉，沒有符合條件的資料!","total":0} 的空殼——這與「真休市」
# 的回應逐位元組相同，故 fetcher 會丟 DataUnavailableError，而該例外在 _retry_on_transient
# 是「不重試直接放棄」→ 限流被誤判成沒資料、整批跳過（使用者感受到「TWSE 常常連線失敗」）。
# 對策：對 www.twse.com.tw 強制最小請求間隔，從源頭避免觸發限流（不動 retry 語意）。
TWSE_WWW_PREFIX = "https://www.twse.com.tw"
DEFAULT_TWSE_MIN_INTERVAL = 1.0


class _MinIntervalAdapter(HTTPAdapter):
    """強制透過此 adapter 送出的請求之間至少間隔 min_interval 秒（序列化 + 最小間隔）。

    間隔以「上一次請求派送時刻」為基準量測；請求本身耗時已自然算進間隔內，
    min_interval 只是下限。lock 讓多執行緒下仍序列化 pacing（本批次為單執行緒，無妨）。
    """

    def __init__(self, *args, min_interval: float = DEFAULT_TWSE_MIN_INTERVAL, **kwargs):
        self._min_interval = max(0.0, min_interval)
        self._lock = threading.Lock()
        self._last_ts = 0.0
        super().__init__(*args, **kwargs)

    def send(self, *args, **kwargs):
        with self._lock:
            if self._last_ts:
                wait = self._min_interval - (time.monotonic() - self._last_ts)
                if wait > 0:
                    time.sleep(wait)
            self._last_ts = time.monotonic()
        return super().send(*args, **kwargs)


def build_session(min_interval: float | None = None) -> requests.Session:
    """建立帶 www.twse.com.tw pacing 的 HTTP session。

    只對 www.twse.com.tw 加最小請求間隔（避免限流空殼回應，見 _MinIntervalAdapter）；
    openapi.twse.com.tw / TPEX / MoneyDJ / TDCC 等其他 host 不受影響。
    min_interval=None 時預設讀環境變數 TWSE_MIN_INTERVAL，否則用 DEFAULT_TWSE_MIN_INTERVAL，
    讓使用者免改 code 即可調參。
    """
    if min_interval is None:
        raw = os.environ.get("TWSE_MIN_INTERVAL")
        try:
            min_interval = float(raw) if raw is not None else DEFAULT_TWSE_MIN_INTERVAL
        except ValueError:
            min_interval = DEFAULT_TWSE_MIN_INTERVAL

    session = requests.Session()
    session.headers.update({"User-Agent": "tw-stock-rawdata/0.1"})
    session.mount(TWSE_WWW_PREFIX, _MinIntervalAdapter(min_interval=min_interval))
    return session


# Retry config for the once-per-date TWSE/TPEX fetches (T86 / MI_INDEX / TPEX quotes & 3insti).
# 窗口需撐得過 TPEX/Cloudflare 暫時性 5xx（例如 520，常需數十秒才恢復），
# 故 attempts 拉到 6、單次 backoff 以 max_delay 設上限，再疊加 additive jitter 去同步化固定間隔。
# deterministic capped delays 為 [2,4,8,16,16]（5 次 sleep）≈ 46s 保底，加 jitter 後上限 ~56s 才放棄。
# 註：超過分鐘級的長時間中斷不在此處理——當天 OTC 視為缺漏、由後續回補補齊（與既有 skip 語意一致）。
RETRY_ATTEMPTS = 6
RETRY_BASE_DELAY = 2.0
RETRY_MAX_DELAY = 16.0
# Additive jitter（上限秒數）疊加在 deterministic backoff 之上——只會等更久、不會更短，
# 故不會縮短任何 profile 既有的重試窗口，只用來打散固定間隔避免每次撞同一台復原中的伺服器。
RETRY_JITTER = 2.0

# 較短的 retry profile，給「每檔個股各打一次」的請求使用：fetch_twse_stock_day、
# fetch_tpex_stock_day、fetch_moneydj_margin。這類函式對每個 holding 各呼叫一次，若套用上面的長窗口，
# 單一上游中斷會被乘上數百檔 → 整批 stall 數小時。3 次只 sleep 2 次，deterministic delays 為 [2,4]
# （MAX_DELAY=8 實際碰不到），保留原本約 6s 的短窗口（additive jitter 只會略為加長，不會提早放棄）。
PER_SYMBOL_RETRY_ATTEMPTS = 3
PER_SYMBOL_RETRY_MAX_DELAY = 8.0


def _retry_backoff_delay(attempt: int, max_delay: float = RETRY_MAX_DELAY) -> float:
    """Additive-jitter exponential backoff for retry attempt index (0-based).

    deterministic backoff = min(max_delay, base * 2**attempt)，再疊加 uniform(0, RETRY_JITTER)。
    additive（而非 equal）jitter 確保等候時間「永遠 ≥ deterministic backoff」，
    所以不會把既定窗口縮短、讓最後一次重試提早觸發；jitter 只負責打散固定間隔。
    長 profile 的 deterministic delays 為 [2,4,8,16,16]，總窗口約 46–56s。
    """
    base = min(max_delay, RETRY_BASE_DELAY * (2 ** attempt))
    return base + random.uniform(0, RETRY_JITTER)


def _retry_on_transient(
    fn=None,
    *,
    attempts: int = RETRY_ATTEMPTS,
    max_delay: float = RETRY_MAX_DELAY,
):
    """Retry a fetch on偶發/格式異常的回應（可調 attempts 與 backoff 上限）。

    TWSE/TPEX 偶發回傳不一致的 JSON（例如 fields 與 data 欄數不符 → ValueError）或
    暫時性網路錯誤（含 5xx，如 Cloudflare 520）。重新發請求通常就正常，故以 backoff 重試數次。
    DataUnavailableError（合法的「沒資料/休市」）不重試、立即往上拋。

    用盡所有 attempts 後依例外型別決定處置：
    - ValueError（格式/解析異常）→ 轉成 DataUnavailableError，讓呼叫端跨過該日而非中斷。
    - requests.RequestException（網路）→ 原樣重拋，維持呼叫端既有的網路錯誤語意。

    可當 bare decorator（`@_retry_on_transient`，用長窗口預設值）或帶參數
    （`@_retry_on_transient(attempts=..., max_delay=...)`，給 per-symbol 短窗口）使用。
    """

    def decorate(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            last_exc: Exception | None = None
            for attempt in range(attempts):
                try:
                    return func(*args, **kwargs)
                except DataUnavailableError:
                    raise
                except (requests.RequestException, ValueError) as exc:
                    last_exc = exc
                    if attempt < attempts - 1:
                        time.sleep(_retry_backoff_delay(attempt, max_delay))
            if isinstance(last_exc, requests.RequestException):
                raise last_exc
            raise DataUnavailableError(
                f"{func.__name__} 連續 {attempts} 次取得失敗（疑似偶發 API 異常）：{last_exc}"
            )

        return wrapper

    # bare usage: @_retry_on_transient
    if fn is not None:
        return decorate(fn)
    # parametrized usage: @_retry_on_transient(attempts=..., max_delay=...)
    return decorate


def _parse_roc_date(value: str) -> dt.date | None:
    """Parse ROC date string (e.g. '114/03/18') to dt.date. Returns None on failure."""
    match = re.match(r"^(\d{2,3})[/-](\d{1,2})[/-](\d{1,2})$", value.strip())
    if not match:
        return None
    year = int(match.group(1)) + 1911
    month = int(match.group(2))
    day = int(match.group(3))
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None


def _parse_date_any(value: str) -> dt.date | None:
    """Parse date from multiple formats: YYYYMMDD, YYYY-MM-DD, YYYY/MM/DD, or ROC."""
    text = value.strip()
    if not text:
        return None

    match = re.match(r"^(\d{4})(\d{2})(\d{2})$", text)
    if match:
        try:
            return dt.date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None

    match = re.match(r"^(\d{4})[/-](\d{1,2})[/-](\d{1,2})$", text)
    if match:
        try:
            return dt.date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None

    roc_date = _parse_roc_date(text)
    if roc_date:
        return roc_date

    return None


def _clean_number(value: Any) -> float | None:
    """Convert value to float, handling commas, '--', NaN. Returns None on failure."""
    if value is None:
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    if text in {"--", "---", "", "None"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _clean_int(value: Any) -> int | None:
    """Convert value to int via _clean_number, rounding. Returns None on failure."""
    number = _clean_number(value)
    if number is None:
        return None
    if pd.isna(number):
        return None
    return int(round(number))


def _roc_to_date(roc_date: str) -> dt.date | None:
    match = re.match(r"^(\d{2,3})/(\d{1,2})/(\d{1,2})$", roc_date.strip())
    if not match:
        return None
    year = int(match.group(1)) + 1911
    month = int(match.group(2))
    day = int(match.group(3))
    return dt.date(year, month, day)


def _date_to_roc(date: dt.date) -> str:
    return f"{date.year - 1911}/{date.month:02d}/{date.day:02d}"


def _extract_twse_table(payload: dict[str, Any]) -> pd.DataFrame:
    """Extract the OHLCV table from TWSE MI_INDEX JSON payload.

    Searches through 'tables' array or 'fieldsN'/'dataN' pairs for a table
    containing stock code and OHLC columns. Raises DataUnavailableError if not found.
    """
    tables = payload.get("tables")
    if isinstance(tables, list):
        for table in tables:
            fields = table.get("fields")
            data = table.get("data")
            if not isinstance(fields, list) or not isinstance(data, list):
                continue
            joined = "".join(map(str, fields))
            if ("證券代號" in joined or "代號" in joined) and ("開盤" in joined) and ("收盤" in joined):
                return pd.DataFrame(data, columns=fields)

    for key, fields in payload.items():
        if not key.startswith("fields"):
            continue
        if not isinstance(fields, list):
            continue
        suffix = key.replace("fields", "")
        data_key = f"data{suffix}"
        data = payload.get(data_key)
        if not isinstance(data, list):
            continue
        joined = "".join(map(str, fields))
        if ("證券代號" in joined or "代號" in joined) and ("開盤" in joined) and ("收盤" in joined):
            return pd.DataFrame(data, columns=fields)

    raise DataUnavailableError("TWSE MI_INDEX 無法找到行情表格。")


def _http_get(
    session: requests.Session,
    url: str,
    params: dict | None = None,
) -> requests.Response:
    """送出上游端點的 GET 請求並確認 HTTP 狀態。TWSE / TPEX / MoneyDJ 共用。

    抽出的是各 fetcher 完全一致的那三行（停用自簽憑證警告 → GET(timeout=30,
    verify=False) → raise_for_status），**不含**回應的解析：各端點在這之後差異
    很大（stat 判準有嚴格與寬鬆兩種、有的先看 response.text 是否空白、有的要
    改編碼、有的回 list 而非 dict、有的要驗月份回聲、MoneyDJ 走 read_html），
    把那些一併吞進來只會讓真正的差異藏進參數裡。

    verify=False 是既有行為：這幾家上游的憑證鏈在部分環境都驗不過。集中在此
    之後，日後要改回驗證只需動一個地方——但也代表改動會同時影響所有上游，
    要分開處理就得再拆。

    兩處刻意不涵蓋（見 docs/refactor-plan.md X1）：
    - fetch_twse_disposition：該端點沒有 verify=False，納入會改變其 TLS 行為。
    - TDCC 兩個 fetcher：其中 fetch_tdcc_distribution 是 POST，只遷移另一個
      會讓那一對讀起來不對稱，且兩者覆蓋率僅 6% / 4%。

    raise_for_status 的例外原樣往外拋，由 _retry_on_transient 判斷是否重試。
    """
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    response = session.get(url, params=params, timeout=30, verify=False)
    response.raise_for_status()
    return response


@_retry_on_transient(
    attempts=PER_SYMBOL_RETRY_ATTEMPTS, max_delay=PER_SYMBOL_RETRY_MAX_DELAY
)
def fetch_twse_stock_day(
    session: requests.Session,
    stock_no: str,
    date: dt.date,
) -> pd.DataFrame:
    """Fetch monthly OHLCV data for a single stock from TWSE STOCK_DAY.

    Returns raw DataFrame with ROC-date columns (日期, 開盤價, 收盤價, etc.).
    Queries the full month containing `date`.
    """
    month_start = date.replace(day=1)
    params = {
        "response": "json",
        "date": month_start.strftime("%Y%m%d"),
        "stockNo": stock_no,
    }
    response = _http_get(session, TWSE_STOCK_DAY_URL, params)
    if not response.text.strip():
        raise DataUnavailableError("TWSE STOCK_DAY 回傳空白")
    try:
        payload = response.json()
    except (ValueError, requests.exceptions.JSONDecodeError):
        raise DataUnavailableError("TWSE STOCK_DAY 回傳非 JSON")
    if payload.get("stat") != "OK":
        raise DataUnavailableError(payload.get("stat") or "TWSE STOCK_DAY 回傳異常")

    data = payload.get("data") or []
    fields = payload.get("fields") or []
    if not data or not fields:
        raise DataUnavailableError("TWSE STOCK_DAY 無資料")

    df = pd.DataFrame(data, columns=fields)
    return df


def find_twse_ohlcv(
    df: pd.DataFrame, date: dt.date
) -> tuple[float | None, float | None, float | None, float | None, int | None]:
    """Extract (open, high, low, close, volume) for a date from a STOCK_DAY DataFrame."""
    if "日期" not in df.columns:
        return None, None, None, None, None

    df = df.copy()
    df["_gregorian"] = df["日期"].map(_roc_to_date)
    row = df.loc[df["_gregorian"] == date]
    if row.empty:
        return None, None, None, None, None

    open_price = _clean_number(row.iloc[0].get("開盤價"))
    high_price = _clean_number(row.iloc[0].get("最高價"))
    low_price = _clean_number(row.iloc[0].get("最低價"))
    close_price = _clean_number(row.iloc[0].get("收盤價"))
    volume = _clean_int(row.iloc[0].get("成交股數")) or _clean_int(row.iloc[0].get("成交量"))
    return open_price, high_price, low_price, close_price, volume


@_retry_on_transient
def fetch_twse_t86(session: requests.Session, date: dt.date) -> pd.DataFrame:
    """Fetch institutional investor buy/sell data from TWSE T86 (三大法人買賣超).

    Returns raw DataFrame with columns like 證券代號, 買進股數, 賣出股數, etc.
    """
    params = {
        "response": "json",
        "date": date.strftime("%Y%m%d"),
        "selectType": "ALL",
    }
    response = _http_get(session, TWSE_T86_URL, params)
    payload = response.json()
    if payload.get("stat") != "OK":
        raise DataUnavailableError(payload.get("stat") or "TWSE T86 回傳異常")

    fields = payload.get("fields") or []
    data = payload.get("data") or []
    if not data or not fields:
        raise DataUnavailableError("TWSE T86 無資料")

    df = pd.DataFrame(data, columns=fields)
    return df


def fetch_twse_stock_day_all(session: requests.Session) -> tuple[pd.DataFrame, dt.date | None]:
    """Fetch all-stocks OHLCV from TWSE OpenAPI (STOCK_DAY_ALL).

    Returns (DataFrame of all stocks, data_date). data_date is extracted from
    the first record's Date field; None if unparseable.
    """
    response = _http_get(session, TWSE_STOCK_DAY_ALL_URL)
    payload = response.json()
    if not isinstance(payload, list):
        raise DataUnavailableError("TWSE STOCK_DAY_ALL 回傳格式異常")
    if not payload:
        raise DataUnavailableError("TWSE STOCK_DAY_ALL 無資料")
    data_date = None
    sample = payload[0]
    if isinstance(sample, dict):
        for key in ("Date", "date", "日期"):
            if key in sample:
                data_date = _parse_date_any(str(sample.get(key, "")))
                if data_date:
                    break
        if data_date is None:
            for key, value in sample.items():
                if "date" in str(key).lower() or "日期" in str(key):
                    data_date = _parse_date_any(str(value))
                    if data_date:
                        break
    return pd.DataFrame(payload), data_date


@_retry_on_transient
def fetch_twse_mi_index(session: requests.Session, date: dt.date) -> tuple[pd.DataFrame, dt.date | None]:
    """Fetch market index data from TWSE MI_INDEX (fallback for individual stock OHLCV).

    Returns (DataFrame with per-stock rows, data_date).
    """
    params = {
        "response": "json",
        "date": date.strftime("%Y%m%d"),
        "type": "ALLBUT0999",
    }
    response = _http_get(session, TWSE_MI_INDEX_URL, params)
    payload = response.json()
    # 型別檢查必須在 payload.get() 之前：回傳 JSON 陣列時 list 沒有 .get，
    # 先取值會丟 AttributeError 而非 DataUnavailableError，繞過既有錯誤處理。
    if not isinstance(payload, dict):
        raise DataUnavailableError("TWSE MI_INDEX 回傳格式異常")

    # 與其他 TWSE 端點一致採嚴格判準。2026-08-24 實測（交易日 / 休市日 / 無效 type /
    # 缺 type 四種情境）MI_INDEX 一律回 dict 且一律帶 stat，故不接受缺鍵。
    if payload.get("stat") != "OK":
        raise DataUnavailableError(payload.get("stat") or "TWSE MI_INDEX 回傳異常")

    data_date = None
    for key in ("date", "Date", "reportDate", "dataDate", "REPORTDATE", "DATADATE"):
        if key in payload:
            data_date = _parse_date_any(str(payload.get(key, "")))
            if data_date:
                break
    if data_date is None:
        for key, value in payload.items():
            if "date" in str(key).lower():
                data_date = _parse_date_any(str(value))
                if data_date:
                    break

    return _extract_twse_table(payload), data_date


def _extract_tpex_v2_table(
    payload: dict, title_keyword: str = "上櫃股票"
) -> pd.DataFrame:
    """Extract DataFrame from new TPEX JSON API (tables/fields/data format)."""
    tables = payload.get("tables", [])
    for table in tables:
        if not isinstance(table, dict):
            continue
        title = table.get("title", "")
        fields = table.get("fields", [])
        data = table.get("data", [])
        if title_keyword in title and fields and data:
            return pd.DataFrame(data, columns=fields)
    raise DataUnavailableError(f"TPEX V2 找不到包含「{title_keyword}」的表格。")


def _fetch_tpex_v2(
    session: requests.Session,
    date: dt.date,
    url: str,
    table_keyword: str,
    error_label: str,
    extra_params: dict | None = None,
) -> tuple[pd.DataFrame, dt.date | None]:
    """TPEX V2 系列端點的共用抓取流程。

    三個 V2 端點（行情 / 三大法人 / 融資融券）的請求與解析完全同構，只差 URL、
    額外參數、表格標題關鍵字與錯誤訊息。

    stat 判準沿用 TPEX 的寬鬆版（缺鍵與小寫 ok 都接受）——與 TWSE 端點的嚴格版
    刻意不同，理由見 docs/refactor-plan.md D2 的實測紀錄，不可為了「統一」而收斂。

    回傳 (DataFrame, payload 宣告的資料日期)；日期解析不出來時第二個值為 None，
    由呼叫端比對後決定要不要採用。
    """
    params = {"date": _date_to_roc(date), "response": "json"}
    if extra_params:
        params.update(extra_params)

    payload = _http_get(session, url, params).json()

    if payload.get("stat") not in {None, "ok", "OK"}:
        raise DataUnavailableError(payload.get("stat") or error_label)

    data_date = _parse_date_any(str(payload.get("date", "")))
    return _extract_tpex_v2_table(payload, table_keyword), data_date


@_retry_on_transient
def fetch_tpex_daily_quotes_v2(
    session: requests.Session,
    date: dt.date,
) -> tuple[pd.DataFrame, dt.date | None]:
    """Fetch TPEX daily quotes using the new API that supports historical queries."""
    return _fetch_tpex_v2(
        session, date, TPEX_DAILY_QUOTES_V2_URL,
        table_keyword="上櫃股票",
        error_label="TPEX V2 行情回傳異常",
    )


@_retry_on_transient
def fetch_tpex_3insti_v2(
    session: requests.Session,
    date: dt.date,
) -> tuple[pd.DataFrame, dt.date | None]:
    """Fetch TPEX 3-institutional-investors data using the new API."""
    df, data_date = _fetch_tpex_v2(
        session, date, TPEX_3INSTI_V2_URL,
        table_keyword="三大法人",
        error_label="TPEX V2 三大法人回傳異常",
        extra_params={"type": "Daily", "se": "EW"},
    )

    # The fields have duplicated names (買進股數/賣出股數/買賣超股數 repeated for each
    # institutional category). Rename by position:
    #   [0] 代號, [1] 名稱,
    #   [2-4] 外資及陸資(不含自營商),
    #   [5-7] 外資自營商,
    #   [8-10] 外資及陸資合計,
    #   [11-13] 投信,
    #   [14-16] 自營商(自行買賣),
    #   [17-19] 自營商(避險),
    #   [20-22] 自營商合計,
    #   [23] 三大法人合計
    if len(df.columns) >= 24:
        cols = list(df.columns)
        cols[4] = "外資及陸資買賣超股數"
        cols[10] = "外資合計買賣超股數"
        cols[13] = "投信買賣超股數"
        cols[22] = "自營商合計買賣超股數"
        cols[23] = "三大法人買賣超股數合計"
        df.columns = cols

    return df, data_date


def _require_data_date(data_date: dt.date | None, date: dt.date, label: str) -> None:
    """回應的資料日期不是查詢日就拋錯：用了會寫進別天的數字，而且事後看不出來。"""
    if data_date != date:
        raise DataUnavailableError(f"{label} 回傳日期 {data_date} 與查詢日 {date} 不符")


@_retry_on_transient
def fetch_twse_foreign_holding(session: requests.Session, date: dt.date) -> pd.DataFrame:
    """上市個股外資持股統計（MI_QFIIS），回傳原始欄名的 DataFrame。

    收盤後到公布前查當天會回 stat 錯誤訊息；休市日回 stat OK 但 0 列——兩者都是
    「沒資料」，拋 DataUnavailableError（不重試）。
    """
    params = {"date": date.strftime("%Y%m%d"), "selectType": "ALLBUT0999", "response": "json"}
    payload = _http_get(session, TWSE_QFIIS_URL, params).json()
    if payload.get("stat") != "OK":
        raise DataUnavailableError(payload.get("stat") or "TWSE 外資持股回傳異常")

    _require_data_date(
        _parse_date_any(str(payload.get("date") or "")), date, "TWSE 外資持股"
    )
    fields = payload.get("fields") or []
    data = payload.get("data") or []
    if not fields or not data:
        raise DataUnavailableError(f"TWSE 外資持股 {date} 無資料")
    return pd.DataFrame(data, columns=fields)


@_retry_on_transient
def fetch_tpex_foreign_holding(session: requests.Session, date: dt.date) -> pd.DataFrame:
    """上櫃個股僑外資及陸資持股比例（insti/qfii），回傳原始欄名的 DataFrame。

    請求形狀與其他 TPEX V2 端點相同（民國日期），休市日與尚未公布都回 stat ok＋空表，
    由 `_extract_tpex_v2_table` 拋 DataUnavailableError。
    """
    df, data_date = _fetch_tpex_v2(
        session, date, TPEX_QFII_V2_URL,
        table_keyword="僑外資及陸資持股比例",
        error_label="TPEX 外資持股回傳異常",
    )
    _require_data_date(data_date, date, "TPEX 外資持股")
    return df


@_retry_on_transient(
    attempts=PER_SYMBOL_RETRY_ATTEMPTS, max_delay=PER_SYMBOL_RETRY_MAX_DELAY
)
def fetch_tpex_stock_day(
    session: requests.Session,
    stock_no: str,
    date: dt.date,
) -> pd.DataFrame:
    """抓單檔上櫃股在 `date` 所屬整月的日成交資訊（TPEX 個股月表）。

    回傳原始 DataFrame，欄位為
    `日 期 / 成交張數 / 成交仟元 / 開盤 / 最高 / 最低 / 收盤 / 漲跌 / 筆數`
    （舊年份的成交量欄叫「成交仟股」，單位同「成交張數」，見 `expand_tpex_stock_day`）。
    上市股對應的是 `fetch_twse_stock_day`（TWSE STOCK_DAY）。

    2026-08-22 實測到三個容易踩的坑，改動前必讀：

    1. `date` 參數是**西元** `yyyy/MM/dd`。TPEX 日資料 v2 端點
       （`dailyQuotes` / `insti/dailyTrade` / `margin/balance`）用 `_date_to_roc()` 的民國格式，
       這一支相反（處置公告 `bulletin/disposal` 的 `startDate`／`endDate` 也是西元）。若為了「一致性」
       改成民國，端點會回 `{"stat":"參數輸入錯誤"}`。實測 `114/07`、`114/07/01`、
       `1140701` 三種民國寫法全部失敗。
    2. **不可**帶 `response=json`。這端點本來就直接回 JSON，多帶這個參數同樣會回
       「參數輸入錯誤」。
    3. **參數名打錯不會報錯，會靜默 fallback 回「當月」資料且 `stat=ok`**
       （實測 `d=` / `ym=` / `yearMonth=` / `year=&month=` 全部被忽略）。所以回應的
       `date` 必須驗證落在請求月份 —— 否則整段歷史回補會被寫入當月數字，而且
       完全沒有任何錯誤訊號。這是本模組最容易靜默出錯的地方。

    該檔該月無資料時 `_extract_tpex_v2_table` 會拋 `DataUnavailableError`，
    而 `_retry_on_transient` 對它明確不重試，因此空月不會浪費請求配額。
    """
    month_start = date.replace(day=1)
    params = {
        "code": stock_no,
        # 坑 1：西元，不是 _date_to_roc()
        "date": f"{month_start.year}/{month_start.month:02d}/01",
        # 坑 2：不加 response=json
    }
    response = _http_get(session, TPEX_STOCK_DAY_URL, params)
    try:
        payload = response.json()
    except (ValueError, requests.exceptions.JSONDecodeError):
        raise DataUnavailableError("TPEX 個股月表回傳非 JSON")

    if payload.get("stat") not in {None, "ok", "OK"}:
        raise DataUnavailableError(payload.get("stat") or "TPEX 個股月表回傳異常")

    # 坑 3 的防線：回應的 date 是 yyyyMMdd，前 6 碼必須等於請求月份。
    echoed = str(payload.get("date") or "")
    if echoed[:6] != month_start.strftime("%Y%m"):
        raise DataUnavailableError(
            f"TPEX 個股月表月份不匹配：回傳 {echoed!r}，請求 {month_start:%Y%m}"
            "（端點對未知參數會靜默回當月，勿當成有效資料）"
        )

    return _extract_tpex_v2_table(payload, "個股日成交資訊")


def fetch_twse_company_basic(session: requests.Session) -> pd.DataFrame:
    """上市公司基本資料（含「已發行普通股數或TDR原股發行股數」），TWSE OpenAPI。

    回傳 JSON list，欄名與舊 CSV 相同（公司代號／公司簡稱／已發行普通股數或TDR原股發行股數…），
    `prepare_twse_issued_shares` 不必改。來源為何不用 dts CSV 見 `TWSE_COMPANY_BASIC_URL`。
    """
    response = _http_get(session, TWSE_COMPANY_BASIC_URL)
    payload = response.json()

    if not isinstance(payload, list):
        raise DataUnavailableError("TWSE 公司基本資料回傳格式異常")
    if not payload:
        raise DataUnavailableError("TWSE 公司基本資料無資料")

    return pd.DataFrame(payload)


def fetch_tpex_company_basic(session: requests.Session) -> pd.DataFrame:
    """Fetch TPEX OTC company basic info including issued shares."""
    response = _http_get(session, TPEX_COMPANY_BASIC_URL)
    payload = response.json()

    if not isinstance(payload, list):
        raise DataUnavailableError("TPEX 公司基本資料回傳格式異常")
    if not payload:
        raise DataUnavailableError("TPEX 公司基本資料無資料")

    return pd.DataFrame(payload)


def _parse_roc_date_compact(value: str) -> dt.date | None:
    """Parse ROC date in compact format like '1150211' (YYYMMDD)."""
    text = value.strip()
    if not text or len(text) != 7:
        return None
    try:
        year = int(text[:3]) + 1911
        month = int(text[3:5])
        day = int(text[5:7])
        return dt.date(year, month, day)
    except (ValueError, IndexError):
        return None


# Dated MI_MARGN (selectType=ALL) 個股融資融券表結構。
# fields 有重複欄名（融資/融券各一組 買進/賣出/前日餘額/今日餘額），必須靠位置對映；
# 結構不符即拒收（寧缺勿錯，缺值交給 D+1 MoneyDJ 修正機制補）。
_TWSE_MARGIN_ALL_FIELDS = [
    "代號", "名稱",
    "買進", "賣出", "現金償還", "前日餘額", "今日餘額", "次一營業日限額",
    "買進", "賣出", "現券償還", "前日餘額", "今日餘額", "次一營業日限額",
    "資券互抵", "註記",
]
# 重組為 OpenAPI 相容的無歧義中文欄名，讓 prepare_twse_margin() 無需改動。
_TWSE_MARGIN_ALL_COLUMNS = [
    "股票代號", "股票名稱",
    "融資買進", "融資賣出", "融資現金償還", "融資前日餘額", "融資今日餘額", "融資限額",
    "融券買進", "融券賣出", "融券現券償還", "融券前日餘額", "融券今日餘額", "融券限額",
    "資券互抵", "註記",
]


def _parse_twse_margin_all_payload(
    payload: dict,
) -> tuple[pd.DataFrame, dt.date | None]:
    """Parse dated MI_MARGN (selectType=ALL) payload into per-stock margin data.

    Returns (DataFrame with OpenAPI-compatible Chinese column names, data date).

    Raises:
        DataUnavailableError: stat != OK（尚未發布/休市）— 合法無資料，
            _retry_on_transient 不重試、立即往上拋。
        ValueError: 表結構/欄位不符（偶發壞 payload 或 TWSE 改版）— 交給
            _retry_on_transient 重試，用盡後轉 DataUnavailableError。
    """
    if payload.get("stat") != "OK":
        raise DataUnavailableError(payload.get("stat") or "TWSE MI_MARGN 回傳異常")

    table = None
    for t in payload.get("tables", []):
        if "融資融券彙總" in str(t.get("title", "")):
            table = t
            break
    if table is None:
        raise ValueError("TWSE MI_MARGN 缺少融資融券彙總表")

    fields = [str(f).strip() for f in table.get("fields", [])]
    if fields != _TWSE_MARGIN_ALL_FIELDS:
        raise ValueError(f"TWSE MI_MARGN 欄位結構不符：{fields}")

    rows = table.get("data") or []
    if not rows:
        raise ValueError("TWSE MI_MARGN 融資融券彙總表無資料")

    # 欄數與 columns 不符時 pandas 會拋 ValueError → 交給 retry decorator 處理
    df = pd.DataFrame(rows, columns=_TWSE_MARGIN_ALL_COLUMNS)
    data_date = _parse_date_any(str(payload.get("date", "")))
    return df, data_date


@_retry_on_transient
def fetch_twse_margin(
    session: requests.Session, date: dt.date
) -> tuple[pd.DataFrame, dt.date | None]:
    """Fetch TWSE per-stock margin trading data for a single date.

    使用盤後報表 MI_MARGN（帶 date 參數、selectType=ALL）。payload 含 stat 與 date，
    呼叫端可驗證資料確實屬於 ``date``。
    （舊版走 OpenAPI 鏡像：不含日期且晚一天更新，21:41 daily 跑時拿到的其實是
    D-1 的資料集、被誤標成 D 寫入 → cond_margin_surge 在 daily 永遠無法觸發。）

    Returns DataFrame and data date. The DataFrame has Chinese column names.
    Key columns: 股票代號, 融資買進, 融資賣出, 融資現金償還, 融資今日餘額,
                 融券賣出, 融券買進, 融券現券償還, 融券今日餘額
    """
    params = {
        "response": "json",
        "date": date.strftime("%Y%m%d"),
        "selectType": "ALL",
    }
    response = _http_get(session, TWSE_MARKET_MARGIN_URL, params)
    return _parse_twse_margin_all_payload(response.json())


@_retry_on_transient
def fetch_tpex_margin(session: requests.Session) -> tuple[pd.DataFrame, dt.date | None]:
    """Fetch TPEX margin trading data for all OTC stocks (today only).

    Returns DataFrame and data date. The DataFrame has English column names.
    Key columns: SecuritiesCompanyCode, MarginPurchase, MarginSales, CashRedemption,
                 MarginPurchaseBalance, ShortSale, ShortCovering, StockRedemption,
                 ShortSaleBalance
    """
    response = _http_get(session, TPEX_MARGIN_URL)
    payload = response.json()

    if not isinstance(payload, list):
        raise DataUnavailableError("TPEX margin 回傳格式異常")
    if not payload:
        raise DataUnavailableError("TPEX margin 無資料")

    # Extract date from first record
    # TPEX uses compact ROC format like "1150211" (YYY/MM/DD without separators)
    data_date = None
    sample = payload[0]
    if isinstance(sample, dict):
        for key in ("Date", "date", "日期", "ReportDate"):
            if key in sample:
                date_str = str(sample.get(key, ""))
                # Try compact ROC format first (e.g., "1150211")
                data_date = _parse_roc_date_compact(date_str)
                if data_date:
                    break
                # Fallback to other formats
                data_date = _parse_date_any(date_str)
                if data_date:
                    break

    return pd.DataFrame(payload), data_date


@_retry_on_transient
def fetch_tpex_margin_v2(
    session: requests.Session,
    date: dt.date,
) -> tuple[pd.DataFrame, dt.date | None]:
    """Fetch TPEX margin trading data using the V2 API that supports historical dates.

    Returns DataFrame and data date. The DataFrame has Chinese column names
    (代號, 資買, 資賣, 資餘額, 前資餘額, 券賣, 券買, 券餘額, 前券餘額, etc.).
    """
    return _fetch_tpex_v2(
        session, date, TPEX_MARGIN_V2_URL,
        table_keyword="上櫃股票",
        error_label="TPEX V2 融資融券回傳異常",
    )


@_retry_on_transient
def fetch_twse_disposition(
    session: requests.Session,
    start: dt.date,
    end: dt.date,
) -> pd.DataFrame:
    """Fetch TWSE 公布處置有價證券資訊 for a date range.

    回傳欄位：編號 / 公布日期 / 證券代號 / 證券名稱 / 累計 / 處置條件 /
    處置起迄時間 / 處置措施 / 處置內容 / 備註。

    此端點會一併回傳「公布日早於 start、但處置期間跨進區間」的公告，
    所以呼叫端只要把窗口往前推就能涵蓋處置期間中段的個股。
    """
    params = {
        "startDate": start.strftime("%Y%m%d"),
        "endDate": end.strftime("%Y%m%d"),
        "response": "json",
    }
    response = session.get(TWSE_PUNISH_URL, params=params, timeout=30)
    response.raise_for_status()
    payload = response.json()

    stat = payload.get("stat")
    if stat not in {None, "ok", "OK"}:
        raise DataUnavailableError(stat or "TWSE 處置股回傳異常")

    fields = payload.get("fields")
    data = payload.get("data")
    if not isinstance(fields, list) or not isinstance(data, list):
        raise DataUnavailableError("TWSE 處置股回傳格式異常（缺 fields/data）。")
    return pd.DataFrame(data, columns=fields)


@_retry_on_transient
def fetch_tpex_disposition(
    session: requests.Session,
    start: dt.date,
    end: dt.date,
) -> pd.DataFrame:
    """Fetch TPEX 上櫃處置有價證券 for a date range.

    回傳欄位：編號 / 公布日期 / 證券代號 / 證券名稱 / 累計 / 處置起訖時間 /
    處置原因 / 處置措施 / 處置內容 / 收盤價 / 本益比。注意「起訖」與 TWSE 的「起迄」用字不同。

    表格標題 2026-08 底由「上櫃處置有價證券資訊」改成「上櫃處置有價證券」（同時新增
    「處置措施」欄）。關鍵字取兩者共同子字串，新舊都吃；舊關鍵字曾讓 TPEX 名單整段
    取得失敗、上櫃股處置欄全寫 NULL。
    """
    params = {
        "startDate": start.strftime("%Y/%m/%d"),
        "endDate": end.strftime("%Y/%m/%d"),
        "response": "json",
    }
    response = _http_get(session, TPEX_DISPOSAL_V2_URL, params)
    payload = response.json()

    if payload.get("stat") not in {None, "ok", "OK"}:
        raise DataUnavailableError(payload.get("stat") or "TPEX 處置股回傳異常")

    return _extract_tpex_v2_table(payload, "上櫃處置有價證券")


_MONEYDJ_ROC_DATE_RE = re.compile(r"^\d{2,3}/\d{1,2}/\d{1,2}$")


def _is_moneydj_date_row(val) -> bool:
    """MoneyDJ 表格的第一欄是否為民國日期（如 115/02/11）。

    用來濾掉合計列、空列與其他非資料列——兩個 MoneyDJ fetcher（融資融券 /
    法人持股）共用同一份判準。表格是靠位置取欄的，混進非資料列會整列錯位。
    """
    if pd.isna(val):
        return False
    return bool(_MONEYDJ_ROC_DATE_RE.match(str(val).strip()))


@_retry_on_transient(
    attempts=PER_SYMBOL_RETRY_ATTEMPTS, max_delay=PER_SYMBOL_RETRY_MAX_DELAY
)
def fetch_moneydj_margin(
    session: requests.Session,
    symbol: str,
    start: dt.date,
    end: dt.date,
) -> pd.DataFrame:
    """Fetch historical margin trading data from MoneyDJ for a single stock.

    Args:
        session: HTTP session
        symbol: Stock symbol (e.g., "2330")
        start: Start date
        end: End date

    Returns:
        DataFrame with columns: date, margin_buy, margin_sell, margin_balance,
                               margin_change, short_sell, short_buy, short_balance,
                               short_change (units: lots/張)
    """
    # MoneyDJ uses YYYY-M-D format (no zero padding)
    start_str = f"{start.year}-{start.month}-{start.day}"
    end_str = f"{end.year}-{end.month}-{end.day}"

    params = {"a": symbol, "c": start_str, "d": end_str}

    response = _http_get(session, MONEYDJ_MARGIN_URL, params)

    # Parse HTML tables。
    # 不在此攔截 read_html 的 ValueError：讓它往上拋給 _retry_on_transient 重試
    # （MoneyDJ 偶發回傳壞/不完整 HTML 的暫時性情境）；用盡 retry 後 decorator 會
    # 把 ValueError 轉成 DataUnavailableError，呼叫端語意不變。
    tables = pd.read_html(
        io.StringIO(response.text), encoding="utf-8", flavor=_READ_HTML_FLAVOR
    )

    # Find the margin data table - it's typically the largest table with date data
    # MoneyDJ table structure:
    # - Row 5: top-level headers (融資, 融券)
    # - Row 6: sub-headers (日期, 買進, 賣出, 現償, 餘額, 增減, ...)
    # - Row 7+: data rows
    target_table = None
    for table in tables:
        # Check if table has enough rows and columns for margin data
        if len(table) < 8 or len(table.columns) < 12:
            continue
        # Check if row 6 contains "日期" (date header)
        row6 = table.iloc[6] if len(table) > 6 else None
        if row6 is not None:
            row6_str = " ".join(str(v) for v in row6.values if pd.notna(v))
            if "日期" in row6_str and ("買進" in row6_str or "賣出" in row6_str):
                target_table = table
                break

    if target_table is None:
        raise DataUnavailableError("MoneyDJ 找不到融資融券表格")

    # Extract data rows (skip header rows 0-6)
    data_rows = target_table.iloc[7:].copy()

    # 濾掉合計列與其他非資料列（見 _is_moneydj_date_row）
    valid_mask = data_rows.iloc[:, 0].apply(_is_moneydj_date_row)
    data_rows = data_rows[valid_mask]

    if data_rows.empty:
        raise DataUnavailableError("MoneyDJ 融資融券無有效資料")

    # MoneyDJ column mapping (0-indexed):
    # 0: 日期, 1: 融資買進, 2: 融資賣出, 3: 融資現償, 4: 融資餘額, 5: 融資增減,
    # 6: 融資限額, 7: 融資使用率, 8: 融券賣出, 9: 融券買進, 10: 融券券償,
    # 11: 融券餘額, 12: 融券增減, 13: 券資比, 14: 資券相抵
    col_map = {
        0: "date",
        1: "margin_buy",
        2: "margin_sell",
        4: "margin_balance",
        5: "margin_change",
        8: "short_sell",
        9: "short_buy",
        11: "short_balance",
        12: "short_change",
        # 13: 券資比 — ignored, always calculated from short_balance / margin_balance
    }

    result = pd.DataFrame()
    for idx, col_name in col_map.items():
        if idx < len(data_rows.columns):
            result[col_name] = data_rows.iloc[:, idx].values

    return result


def _check_moneydj_zcl_header(table: pd.DataFrame) -> None:
    """驗證 MoneyDJ zcl 表頭結構，對不上就拋 `DataUnavailableError`。

    zcl 的欄位全靠**位置**取（col 1-3 三大法人買賣超、col 6 / 8 投信與合計估計持股、
    col 9-10 持股比重），而 row 6 的子表頭無法單獨定位：「外資」在 row 6 出現兩次
    （index 1 屬買賣超、index 5 屬估計持股），只有 row 5 的分組表頭分得出兩組，
    所以兩列必須一起驗。

    為什麼一定要擋：col 1-3 是純整數，MoneyDJ 若插入/移除一欄，錯位後會把投信的
    數字寫進 `foreign_net`——數量級合理、不會拋例外、也不會變成 NULL，等於永久
    寫錯資料。拋出後 `--backfill-stocks` 會判定該檔 `insti_ok=False` 整檔跳過，
    操作者看得見，這正是設計對 MoneyDJ 失敗既定的處理方式。col 6 / 8 是反推
    投信持股比例的分子與分母，錯位同樣會算出看不出來的錯值，一併驗。
    """

    def cell(row: pd.Series, idx: int) -> str:
        return str(row.iloc[idx]).strip()

    row5 = table.iloc[5]
    row6 = table.iloc[6]

    groups_buy_sell = [cell(row5, i) for i in range(1, 5)]
    groups_holding_pct = [cell(row5, i) for i in (9, 10)]
    sub_headers = [cell(row6, i) for i in range(1, 4)]

    if groups_buy_sell != ["買賣超"] * 4:
        raise DataUnavailableError(
            f"MoneyDJ zcl 表頭結構改變：col 1-4 的分組不是「買賣超」（{groups_buy_sell}）"
        )
    if groups_holding_pct != ["持股比重"] * 2:
        raise DataUnavailableError(
            f"MoneyDJ zcl 表頭結構改變：col 9-10 的分組不是「持股比重」（{groups_holding_pct}）"
        )
    if cell(row6, 0) != "日期":
        raise DataUnavailableError(
            f"MoneyDJ zcl 表頭結構改變：col 0 不是「日期」（{cell(row6, 0)}）"
        )
    if sub_headers != ["外資", "投信", "自營商"]:
        raise DataUnavailableError(
            f"MoneyDJ zcl 表頭結構改變：col 1-3 不是外資／投信／自營商（{sub_headers}）"
        )

    groups_estimated = [cell(row5, i) for i in range(5, 9)]
    estimated_sub_headers = [cell(row6, i) for i in range(5, 9)]

    if groups_estimated != ["估計持股"] * 4:
        raise DataUnavailableError(
            f"MoneyDJ zcl 表頭結構改變：col 5-8 的分組不是「估計持股」（{groups_estimated}）"
        )
    if estimated_sub_headers != ["外資", "投信", "自營商", "單日合計"]:
        raise DataUnavailableError(
            "MoneyDJ zcl 表頭結構改變：col 5-8 不是外資／投信／自營商／單日合計"
            f"（{estimated_sub_headers}）"
        )


def fetch_moneydj_holding_pct(
    session: requests.Session,
    symbol: str,
    start: dt.date,
    end: dt.date,
) -> pd.DataFrame:
    """Fetch institutional holding percentage from MoneyDJ for a single stock.

    Args:
        session: HTTP session
        symbol: Stock symbol (e.g., "2330")
        start: Start date
        end: End date

    Returns:
        DataFrame with columns: date, foreign_net_lots, trust_net_lots,
        dealer_net_lots (買賣超，單位張), foreign_holding_pct, insti_holding_pct
        (percentage strings like "35.03%"), trust_holding_lots, insti_holding_lots
        (估計持股：投信 / 單日合計，單位張；供 prepare 反推投信持股比例)
    """
    start_str = f"{start.year}-{start.month}-{start.day}"
    end_str = f"{end.year}-{end.month}-{end.day}"

    params = {"a": symbol, "c": start_str, "d": end_str}

    response = _http_get(session, MONEYDJ_HOLDING_URL, params)

    try:
        tables = pd.read_html(io.StringIO(response.text), flavor=_READ_HTML_FLAVOR)
    except ValueError as exc:
        raise DataUnavailableError(f"MoneyDJ 法人持股頁面解析失敗：{exc}") from exc

    # Find the holding data table (11 columns, has header rows with 持股比重)
    # Table structure:
    # - Row 5: top-level headers (買賣超, 估計持股, 持股比重)
    # - Row 6: sub-headers (日期, 外資, 投信, 自營商, ...)
    # - Row 7+: data rows
    target_table = None
    for table in tables:
        if len(table) < 8 or len(table.columns) < 11:
            continue
        row6 = table.iloc[6] if len(table) > 6 else None
        if row6 is not None:
            row6_str = " ".join(str(v) for v in row6.values if pd.notna(v))
            if "日期" in row6_str and "外資" in row6_str:
                target_table = table
                break

    if target_table is None:
        raise DataUnavailableError("MoneyDJ 找不到法人持股表格")

    # 位置取欄之前先驗表頭結構（見 `_check_moneydj_zcl_header`）。
    _check_moneydj_zcl_header(target_table)

    data_rows = target_table.iloc[7:].copy()

    # 濾掉合計列與其他非資料列（見 _is_moneydj_date_row）
    valid_mask = data_rows.iloc[:, 0].apply(_is_moneydj_date_row)
    data_rows = data_rows[valid_mask]

    if data_rows.empty:
        raise DataUnavailableError("MoneyDJ 法人持股無有效資料")

    # MoneyDJ zcl 欄位對映（0-indexed）：
    #   0     日期
    #   1-4   買賣超：外資 / 投信 / 自營商 / 單日合計（單位：張）
    #   5-8   估計持股：外資 / 投信 / 自營商 / 單日合計
    #   9-10  持股比重：外資 / 三大法人
    # 三大法人買賣超與持股比重在**同一頁**，所以取三大法人不需要額外 HTTP 請求。
    # 估計持股只取 col 6（投信）與 col 8（單日合計），用來反推投信持股比例。
    # 這個位置對映的正確性由上面的 `_check_moneydj_zcl_header` 把關，不可省略。
    # 這裡只做欄位切出，型別轉換留給 prepare_moneydj_holding_pct /
    # prepare_moneydj_insti，維持 fetch 層只負責取得與定位的分工。
    result = pd.DataFrame()
    result["date"] = data_rows.iloc[:, 0].values
    result["foreign_net_lots"] = data_rows.iloc[:, 1].values
    result["trust_net_lots"] = data_rows.iloc[:, 2].values
    result["dealer_net_lots"] = data_rows.iloc[:, 3].values
    result["foreign_holding_pct"] = data_rows.iloc[:, 9].values
    result["insti_holding_pct"] = data_rows.iloc[:, 10].values
    result["trust_holding_lots"] = data_rows.iloc[:, 6].values
    result["insti_holding_lots"] = data_rows.iloc[:, 8].values

    return result


# ---------------------------------------------------------------------------
# Market daily (大盤每日交易行情) fetch functions
# ---------------------------------------------------------------------------


def fetch_twse_taiex_ohlc(
    session: requests.Session, month_date: dt.date
) -> dict[dt.date, dict]:
    """Fetch monthly TAIEX OHLC from MI_5MINS_HIST.

    Args:
        month_date: Any date in the target month (day is ignored).

    Returns:
        dict mapping trade_date -> {taiex_open, taiex_high, taiex_low, taiex_close}
    """
    first = month_date.replace(day=1)
    params = {"response": "json", "date": first.strftime("%Y%m%d")}
    resp = _http_get(session, TWSE_TAIEX_OHLC_URL, params)
    payload = resp.json()
    if payload.get("stat") != "OK":
        raise DataUnavailableError(payload.get("stat") or "MI_5MINS_HIST 回傳異常")

    result: dict[dt.date, dict] = {}
    for row in payload.get("data", []):
        d = _roc_to_date(row[0])
        if d:
            result[d] = {
                "taiex_open": _clean_number(row[1]),
                "taiex_high": _clean_number(row[2]),
                "taiex_low": _clean_number(row[3]),
                "taiex_close": _clean_number(row[4]),
            }
    return result


def fetch_twse_market_volume(
    session: requests.Session, month_date: dt.date
) -> dict[dt.date, int | None]:
    """Fetch monthly market turnover (成交金額) from FMTQIK.

    Returns:
        dict mapping trade_date -> total_volume (元)
    """
    first = month_date.replace(day=1)
    params = {"response": "json", "date": first.strftime("%Y%m%d")}
    resp = _http_get(session, TWSE_MARKET_VOLUME_URL, params)
    payload = resp.json()
    if payload.get("stat") != "OK":
        raise DataUnavailableError(payload.get("stat") or "FMTQIK 回傳異常")

    result: dict[dt.date, int | None] = {}
    for row in payload.get("data", []):
        d = _roc_to_date(row[0])
        if d:
            result[d] = _clean_int(row[2])  # 成交金額(元)
    return result


def fetch_twse_foreign_net(
    session: requests.Session, date: dt.date
) -> int:
    """Fetch foreign investor net buy/sell (外資買賣超) from BFI82U for a single date.

    Returns:
        foreign net amount (元), positive = net buy, negative = net sell.

    Raises:
        DataUnavailableError: stat 不是 OK、無資料、找不到外資列或數值無法解析。訊息帶
            TWSE 的 stat——限流回應與「沒資料」是同一句，至少要讓 log 看得到是哪一句。
    """
    params = {"response": "json", "dayDate": date.strftime("%Y%m%d"), "type": "day"}
    resp = _http_get(session, TWSE_FOREIGN_NET_URL, params)
    payload = resp.json()
    if payload.get("stat") != "OK" or not payload.get("data"):
        raise DataUnavailableError(f"BFI82U：{payload.get('stat') or '無資料'}")

    for row in payload["data"]:
        if "外資及陸資(不含外資自營商)" in str(row[0]):
            value = _clean_int(row[3])  # 買賣差額
            if value is None:
                raise DataUnavailableError(f"BFI82U 外資買賣差額無法解析：{row[3]!r}")
            return value
    raise DataUnavailableError("BFI82U 找不到「外資及陸資(不含外資自營商)」列")


def _parse_market_margin_payload(payload: dict) -> dict | None:
    """Parse MI_MARGN JSON payload into margin balance fields.

    Returns:
        {margin_balance, margin_balance_change, prev_margin_balance} (元) or None.
        prev_margin_balance is row[4] × 1000 (TWSE 當下回報的前日餘額) — used to
        reconcile DB 上 D-1 的 margin_balance 是否需要套用 TWSE 事後修正版。
    """
    if payload.get("stat") != "OK":
        return None
    for table in payload.get("tables", []):
        for row in table.get("data", []):
            if "融資金額" in str(row[0]):
                # row: [項目, 買進, 賣出, 現金償還, 前日餘額, 今日餘額] (單位: 仟元)
                today_bal = _clean_int(row[5])
                yesterday_bal = _clean_int(row[4])
                if today_bal is None:
                    return None
                return {
                    "margin_balance": today_bal * 1000,
                    "margin_balance_change": (
                        (today_bal - yesterday_bal) * 1000
                        if yesterday_bal is not None
                        else None
                    ),
                    "prev_margin_balance": (
                        yesterday_bal * 1000 if yesterday_bal is not None else None
                    ),
                }
    return None


def fetch_twse_market_margin(
    session: requests.Session, date: dt.date
) -> dict:
    """Fetch market margin summary (融資融券彙總) from MI_MARGN for a single date.

    Returns:
        {margin_balance, margin_balance_change, prev_margin_balance} (元).

    Raises:
        DataUnavailableError: stat 不是 OK 或找不到融資金額列，訊息帶 TWSE 的 stat。
            原本回 None、呼叫端靜默略過，連帶跳過 D-1 校正而無人察覺。
    """
    params = {"response": "json", "date": date.strftime("%Y%m%d"), "selectType": "MS"}
    resp = _http_get(session, TWSE_MARKET_MARGIN_URL, params)
    payload = resp.json()
    parsed = _parse_market_margin_payload(payload)
    if parsed is None:
        stat = payload.get("stat")
        reason = stat if stat != "OK" else "找不到「融資金額」列或今日餘額無法解析"
        raise DataUnavailableError(f"MI_MARGN：{reason or '回傳異常'}")
    return parsed


# TWTB4U「當日沖銷交易統計資訊」表的欄位（依序）→ market_daily 欄名。占比欄存小數。
_DAY_TRADE_FIELDS: list[tuple[str, str]] = [
    ("當日沖銷交易總成交股數", "day_trade_shares"),
    ("當日沖銷交易總成交股數占市場比重%", "day_trade_shares_pct"),
    ("當日沖銷交易總買進成交金額", "day_trade_buy_amount"),
    ("當日沖銷交易總買進成交金額占市場比重%", "day_trade_buy_amount_pct"),
    ("當日沖銷交易總賣出成交金額", "day_trade_sell_amount"),
    ("當日沖銷交易總賣出成交金額占市場比重%", "day_trade_sell_amount_pct"),
]


@_retry_on_transient
def fetch_twse_day_trade(
    session: requests.Session, date: dt.date
) -> dict[str, int | float | None]:
    """抓上市大盤當沖統計（TWTB4U「當日沖銷交易統計資訊」表），照 TWSE 原樣回 6 欄。

    股數（股）、金額（元）為 int；占比為小數（26.1% → 0.261）。單一數值解析不出來
    該欄為 None，不整筆丟棄。T 日晚間公布初版、T+1／T+2 各再修正一次，T+2 為最終值
    （校正見 run._settle_market_day_trade）。同一回應的個股明細表不使用。

    Raises:
        DataUnavailableError: stat 不是 OK（訊息帶 stat 原文，限流字串看得出來）、
            資料日期不是請求日、找不到統計表、表頭改版、資料列不是恰好 1 列。
    """
    params = {"date": date.strftime("%Y%m%d"), "selectType": "All", "response": "json"}
    payload = _http_get(session, TWSE_DAY_TRADE_URL, params).json()
    # 形狀檢查一律轉成 DataUnavailableError：AttributeError／TypeError 會繞過 daily 的
    # except，讓當天整列 market_daily 寫不進去。
    if not isinstance(payload, dict):
        raise DataUnavailableError(f"TWTB4U 回傳不是物件：{type(payload).__name__}")
    if payload.get("stat") != "OK":
        raise DataUnavailableError(f"TWTB4U：{payload.get('stat') or '回傳異常'}")

    data_date = _parse_date_any(str(payload.get("date", "")))
    if data_date != date:
        raise DataUnavailableError(f"TWTB4U 資料日期 {data_date} 不是請求日 {date}")

    tables = payload.get("tables")
    table = next(
        (t for t in (tables if isinstance(tables, list) else [])
         if isinstance(t, dict) and "當日沖銷交易統計資訊" in str(t.get("title", ""))),
        None,
    )
    if table is None:
        raise DataUnavailableError("TWTB4U 找不到「當日沖銷交易統計資訊」表")

    expected = [name for name, _ in _DAY_TRADE_FIELDS]
    if table.get("fields") != expected:
        raise DataUnavailableError(f"TWTB4U 統計表表頭改版：{table.get('fields')!r}")
    rows = table.get("data")
    if not (
        isinstance(rows, list) and len(rows) == 1
        and isinstance(rows[0], list) and len(rows[0]) == len(expected)
    ):
        raise DataUnavailableError(f"TWTB4U 統計表應為 1 列 {len(expected)} 欄，實際 {rows!r}")

    result: dict[str, int | float | None] = {}
    for (_, col), raw in zip(_DAY_TRADE_FIELDS, rows[0]):
        if col.endswith("_pct"):
            pct = _clean_number(raw)
            result[col] = None if pct is None else pct / 100
        else:
            result[col] = _clean_int(raw)
    return result


# ---------------------------------------------------------------------------
# TAIFEX 期交所
# ---------------------------------------------------------------------------

_TAIFEX_ALERT_RE = re.compile(r'alert\(\s*"([^"]*)"\s*\)')


class MiniFuture(NamedTuple):
    """小台／微台在各端點的代碼與名稱（market_daily 欄名前綴、log 用名、法人／行情代碼、法人 CSV 商品名稱）。"""

    prefix: str
    label: str
    inst_id: str
    report_id: str
    product: str


# 小台的法人端點代碼是 MXF（填 MTX 回「查無資料」），行情端點才是 MTX。
MINI_FUTURES: tuple[MiniFuture, ...] = (
    MiniFuture("mtx", "小台", "MXF", "MTX", "小型臺指期貨"),
    MiniFuture("tmf", "微台", "TMF", "TMF", "微型臺指期貨"),
)


def month_chunks(start: dt.date, end: dt.date) -> list[tuple[dt.date, dt.date]]:
    """把 [start, end] 按日曆月切段（首尾截到區間內），每段不超過期交所端點的一個月上限。

    期交所「期貨每日交易行情」與「臺指選擇權 Put/Call 比」下載都一次最多查一個月，回補時共用。
    """
    chunks: list[tuple[dt.date, dt.date]] = []
    lo = start
    while lo <= end:
        month_end = lo.replace(day=calendar.monthrange(lo.year, lo.month)[1])
        hi = min(month_end, end)
        chunks.append((lo, hi))
        lo = hi + dt.timedelta(days=1)
    return chunks


def _taifex_csv_text(
    content: bytes, start: dt.date, end: dt.date, range_hint: str
) -> str:
    """期交所 CSV 下載的共用錯誤判斷：HTML alert 頁丟 DataUnavailableError，否則回 cp950 解碼文字。

    錯誤一律是 HTTP 200 + UTF-8 的 HTML alert 頁，只能從內容分辨。「日期時間錯誤」的意思
    依端點而異（法人：起日超過近三年；行情：區間超過一個月），由呼叫端以 range_hint 說明。
    """
    if content.lstrip().startswith(b"<"):
        page = content.decode("utf-8", errors="replace")
        match = _TAIFEX_ALERT_RE.search(page)
        if match is None:
            raise DataUnavailableError("期交所回傳非 CSV 內容（亦無錯誤訊息）")
        message = match.group(1)
        if "日期時間錯誤" in message:
            raise DataUnavailableError(f"期交所回應「{message}」：{range_hint}")
        raise DataUnavailableError(f"期交所回應「{message}」（{start} ~ {end}）")
    return content.decode("cp950")


@_retry_on_transient
def fetch_taifex_fut_institutional(
    session: requests.Session,
    start: dt.date,
    end: dt.date,
    commodity_id: str,
) -> pd.DataFrame:
    """抓某期貨契約在 [start, end] 的三大法人交易與未平倉，回傳原始字串表。

    commodity_id 是期交所「三大法人－區分各期貨契約」的代碼（大台 TXF、小台 MXF、微台 TMF）。
    每個交易日 3 列（自營商／投信／外資及陸資）。端點吃區間，回補整段只需一發。

    回應是 cp950 CSV（content-type 卻標 text/html）。錯誤一律是 HTTP 200 + UTF-8 的
    HTML alert 頁，只能從內容分辨：休市回「查無資料」、起日早於近三年回「日期時間錯誤」。
    兩者都丟 DataUnavailableError（不重試）。

    不經 `_http_get`：這是 POST，且期交所憑證鏈驗得過，維持預設的 TLS 驗證。
    """
    data = {
        "queryStartDate": start.strftime("%Y/%m/%d"),
        "queryEndDate": end.strftime("%Y/%m/%d"),
        "commodityId": commodity_id,
    }
    response = session.post(TAIFEX_FUT_CONTRACTS_DOWN_URL, data=data, timeout=30)
    response.raise_for_status()
    text = _taifex_csv_text(
        response.content, start, end,
        f"該端點只提供近三年資料，起日 {start} 可能太舊",
    )
    return pd.read_csv(io.StringIO(text), dtype=str)


def fetch_taifex_txf_institutional(
    session: requests.Session,
    start: dt.date,
    end: dt.date,
) -> pd.DataFrame:
    """抓臺股期貨（大台，TXF）在 [start, end] 的三大法人交易與未平倉，回傳原始字串表。

    重試在 fetch_taifex_fut_institutional 上，這裡不再加 decorator（避免重試巢狀）。
    """
    return fetch_taifex_fut_institutional(session, start, end, "TXF")


@_retry_on_transient
def fetch_taifex_fut_daily_report(
    session: requests.Session,
    commodity_id: str,
    start: dt.date,
    end: dt.date,
) -> pd.DataFrame:
    """抓某期貨商品在 [start, end] 的「期貨每日交易行情」，回傳原始字串表。

    commodity_id 是行情端點的代碼（小台 MTX、微台 TMF）。每個交易日每個到期月份有「一般」
    「盤後」兩列，另有價差列（到期月份含 `/`）；只有一般單式列有未沖銷契約數，其餘是 `-`。

    - 區間上限約一個月，超過回「日期時間錯誤」alert → DataUnavailableError。
    - 休市日**不回 alert**，回只有表頭的 CSV → 空 DataFrame（由 prepare 當成沒有該日）。
    - 每列比表頭多一個尾逗號，必須 `index_col=False`，否則 pandas 把第一欄當 index、整列錯位。
    """
    data = {
        "down_type": "1",
        "commodity_id": commodity_id,
        "commodity_id2": "",
        "queryStartDate": start.strftime("%Y/%m/%d"),
        "queryEndDate": end.strftime("%Y/%m/%d"),
    }
    response = session.post(TAIFEX_FUT_DAILY_REPORT_URL, data=data, timeout=30)
    response.raise_for_status()
    text = _taifex_csv_text(
        response.content, start, end, f"該端點一次最多查一個月（{start} ~ {end}）"
    )
    return pd.read_csv(io.StringIO(text), dtype=str, index_col=False)


@_retry_on_transient
def fetch_taifex_pc_ratio(
    session: requests.Session,
    start: dt.date,
    end: dt.date,
) -> pd.DataFrame:
    """抓臺指選擇權（TXO）在 [start, end] 的 Put/Call 比，回傳原始字串表（每個交易日 1 列）。

    欄位：日期、賣權成交量、買權成交量、買賣權成交量比率%、賣權未平倉量、買權未平倉量、
    買賣權未平倉量比率%。比率是百分比（52.61 = 52.61%）。歷史從 2001-12（TXO 上市）起都有。

    - 區間上限一個月，超過回「日期時間錯誤」alert → DataUnavailableError。
    - 休市日**不回 alert**，回只有表頭的 CSV → 空 DataFrame（由 prepare 當成沒有該日）。
    - 每列比表頭多一個尾逗號，必須 `index_col=False`，否則整列錯位。
    """
    data = {
        "down_type": "",
        "queryStartDate": start.strftime("%Y/%m/%d"),
        "queryEndDate": end.strftime("%Y/%m/%d"),
    }
    response = session.post(TAIFEX_PC_RATIO_DOWN_URL, data=data, timeout=30)
    response.raise_for_status()
    text = _taifex_csv_text(
        response.content, start, end, f"該端點一次最多查一個月（{start} ~ {end}）"
    )
    return pd.read_csv(io.StringIO(text), dtype=str, index_col=False)


_VIX_DAILY_HEADER = ["交易日期", "時間(時/分/秒/毫秒)", "臺指選擇權波動率指數"]
_VIX_MONTH_HEADER = [*_VIX_DAILY_HEADER, "收盤前1分鐘平均指數"]
# 台指 VIX 的收盤時刻（期交所時間欄格式 時分秒毫秒）。月檔的「收盤」就是這一列。
_VIX_CLOSE_TIME = "13450000"


def _parse_taifex_vix_rows(
    content: bytes, expected_header: list[str], label: str
) -> list[list[str]]:
    """期交所 VIX 文字檔 → 資料列（每列為去掉空欄後的字串 list）。

    格式：cp950、tab 分隔（欄間有多個 tab）、首行表頭、次行 `----` 分隔線。實測行尾
    CRLF 與 LF 混用。錯誤頁是 HTML（過期月檔會 302 到 404.htm，最終仍是 HTTP 200），
    與解碼失敗、表頭改版一律 DataUnavailableError。
    """
    if content.lstrip().startswith(b"<"):
        raise DataUnavailableError(f"{label}：期交所回傳 HTML 而非資料檔")
    try:
        text = content.decode("cp950")
    except UnicodeDecodeError as exc:
        raise DataUnavailableError(f"{label}：內容無法以 cp950 解碼") from exc

    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise DataUnavailableError(f"{label}：檔案是空的")
    header = [c.strip() for c in lines[0].split("\t") if c.strip()]
    if header != expected_header:
        raise DataUnavailableError(f"{label} 表頭改版：{header!r}")
    return [
        [c.strip() for c in line.split("\t") if c.strip()]
        for line in lines[1:]
        if not line.lstrip().startswith("-")
    ]


@_retry_on_transient
def fetch_taifex_vix_close(session: requests.Session, date: dt.date) -> float:
    """抓台指 VIX 在 date 的收盤值（13:45:00 那一列）。

    用當日檔而非月檔：月檔在收盤後數小時內還沒有當日列（2026-11-23 15:29 實測）。
    找不到 13:45 列就丟錯、**不**退而取最後一筆 tick：盤中抓到的不完整檔案，
    最後一筆不是收盤，寫下去是看不出來的錯值。
    """
    key = date.strftime("%Y%m%d")
    response = session.get(TAIFEX_VIX_DAILY_URL, params={"filesname": key}, timeout=30)
    response.raise_for_status()
    rows = _parse_taifex_vix_rows(
        response.content, _VIX_DAILY_HEADER, f"期交所 VIX 當日檔 {date}"
    )
    for row in rows:
        if len(row) >= 3 and row[0] == key and row[1] == _VIX_CLOSE_TIME:
            value = _clean_number(row[2])
            if value is None:
                raise DataUnavailableError(f"期交所 VIX {date} 13:45 收盤值無法解析：{row[2]!r}")
            return value
    raise DataUnavailableError(
        f"期交所 VIX 當日檔沒有 {date} 13:45:00 收盤列（檔案可能尚未完整）"
    )


@_retry_on_transient
def fetch_taifex_vix_month(
    session: requests.Session, month: dt.date
) -> dict[dt.date, float]:
    """抓台指 VIX 在 month 所屬月份的每日收盤（--backfill-vix 用）。

    期交所只保留近 4 個月的月檔；更早的月份回 HTML，丟 DataUnavailableError。
    收盤值無法解析的日子略過（不放進回傳值）。
    """
    label = f"期交所 VIX 月檔 {month:%Y-%m}（只提供近 4 個月）"
    url = TAIFEX_VIX_MONTH_URL.format(yyyymm=month.strftime("%Y%m"))
    response = session.get(url, timeout=30)
    response.raise_for_status()
    rows = _parse_taifex_vix_rows(response.content, _VIX_MONTH_HEADER, label)

    result: dict[dt.date, float] = {}
    for row in rows:
        if len(row) < 3:
            continue
        day = _parse_date_any(row[0])
        value = _clean_number(row[2])
        if day is not None and value is not None:
            result[day] = value
    return result


# ---------------------------------------------------------------------------
# ETF 規模（TWSE MIS all_etf.txt）
# ---------------------------------------------------------------------------


@_retry_on_transient
def fetch_mis_etf_snapshot(session: requests.Session) -> list[dict]:
    """抓 MIS「ETF 即時淨值揭露」的當下快照，攤平成每檔一個 dict（原樣不轉型）。

    欄位：a 代號、b 名稱、c 已發行受益權單位數、d 與前日單位差異、e 成交價、f 預估淨值、
    g 預估折溢價、h 前一營業日單位淨值、i 資料日期（YYYYMMDD）、j 時間。同一份回應裡
    數值有的是 JSON number、有的是字串，轉型交給 prepare_mis_etf_rows。只有當下快照，
    沒有歷史，也沒有回補路徑，所以和其他每日整批抓取一樣用長窗口重試吸收暫時性錯誤。

    Raises:
        DataUnavailableError: 回應不是物件、`a1` 不是 list、或攤平後沒有任何一檔（不重試）。
    """
    payload = _http_get(session, TWSE_MIS_ALL_ETF_URL).json()
    if not isinstance(payload, dict) or not isinstance(payload.get("a1"), list):
        raise DataUnavailableError("MIS all_etf.txt 回應格式異常（沒有 a1 陣列）")
    entries = [
        entry
        for block in payload["a1"] if isinstance(block, dict)
        for entry in (block.get("msgArray") or []) if isinstance(entry, dict)
    ]
    if not entries:
        raise DataUnavailableError("MIS all_etf.txt 沒有任何 ETF 資料")
    return entries


_CHART_DATA_RE = re.compile(r"let chartData\s*=\s*(\{.*?\});", re.S)


def fetch_etf_month_aum(session: requests.Session, symbol: str) -> list[tuple[str, Decimal]]:
    """抓 e添富 ETF 商品頁內嵌的「月規模」：[(英文月份標籤, 億元)]，依時間由舊到新。

    頁面 tooltip：「顯示過去12個月，每個月最後一個營業日的資產規模」。標籤沒有年份，
    推年份交給 prepare.resolve_month_labels。www.twse.com.tw 限流時回的頁面沒有
    chartData，同樣丟 DataUnavailableError。

    Raises:
        DataUnavailableError: 找不到 chartData、JSON 解析失敗、totalMonthAv 形狀不對。
    """
    html = _http_get(session, TWSE_ETF_INFO_URL.format(symbol=symbol)).text
    match = _CHART_DATA_RE.search(html)
    if not match:
        raise DataUnavailableError(f"e添富 {symbol} 頁面沒有 chartData（可能被限流）")
    try:
        months = json.loads(match.group(1)).get("totalMonthAv")
    except (json.JSONDecodeError, AttributeError) as exc:
        raise DataUnavailableError(f"e添富 {symbol} chartData 解析失敗：{exc}") from exc
    if not isinstance(months, list):
        raise DataUnavailableError(f"e添富 {symbol} chartData 沒有 totalMonthAv 陣列")
    out: list[tuple[str, Decimal]] = []
    for item in months:
        try:
            out.append((str(item["date"]).strip(), Decimal(str(item["count"]))))
        except (KeyError, TypeError, InvalidOperation) as exc:
            raise DataUnavailableError(f"e添富 {symbol} 月規模資料異常：{item!r}") from exc
    return out


# ---------------------------------------------------------------------------
# TDCC 集保戶股權分散表（大戶持股佔比）fetch functions
# ---------------------------------------------------------------------------

_TDCC_TOKEN_RE = re.compile(
    r'name="SYNCHRONIZER_TOKEN"[^>]*value="([^"]*)"'
)
_TDCC_DATE_OPTION_RE = re.compile(r'<option[^>]*value="(\d{8})"')


def fetch_tdcc_token_and_dates(
    session: requests.Session,
) -> tuple[str, list[dt.date]]:
    """GET the TDCC qryStock page; return (synchronizer_token, available_dates).

    available_dates 是 scaDate 下拉選單中所有可查的週資料日期（皆為週五結算日），
    由新到舊排序。token 為 CSRF synchronizer token，需帶入後續 POST。
    """
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    resp = session.get(TDCC_QRY_STOCK_URL, timeout=30, verify=False)
    resp.raise_for_status()

    token_match = _TDCC_TOKEN_RE.search(resp.text)
    if not token_match:
        raise DataUnavailableError("TDCC 頁面找不到 SYNCHRONIZER_TOKEN")
    token = token_match.group(1)

    dates: list[dt.date] = []
    seen: set[dt.date] = set()
    for raw in _TDCC_DATE_OPTION_RE.findall(resp.text):
        parsed = _parse_date_any(raw)
        if parsed and parsed not in seen:
            seen.add(parsed)
            dates.append(parsed)
    if not dates:
        raise DataUnavailableError("TDCC 頁面找不到可查詢日期")

    return token, dates


def fetch_tdcc_distribution(
    session: requests.Session,
    token: str,
    symbol: str,
    date: dt.date,
) -> tuple[pd.DataFrame, str]:
    """Fetch TDCC 集保戶股權分散表 for a single stock and date.

    重點：
    - firDate 必須等於 scaDate（查詢日），否則 TDCC 回「查無此資料」。
    - SYNCHRONIZER_TOKEN 為單次有效：每次 POST 的回應都帶一個全新的 token，
      連續查詢時必須用「上一次回應回傳的新 token」，否則第二次起會回「查無此資料」。

    Returns:
        (分散表 DataFrame, next_token)。DataFrame 欄位含「持股/單位數分級」
        「占集保庫存數比例 (%)」等，通常 17 列（15 個分級 + 差異數調整 + 合計）；
        next_token 供呼叫端鏈接下一次查詢。
        查無資料或解析失敗 → DataUnavailableError。
    """
    date_str = date.strftime("%Y%m%d")
    data = {
        "SYNCHRONIZER_TOKEN": token,
        "SYNCHRONIZER_URI": "/portal/zh/smWeb/qryStock",
        "method": "submit",
        "firDate": date_str,
        "scaDate": date_str,
        "sqlMethod": "StockNo",
        "stockNo": symbol,
        "stockName": "",
    }
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    resp = session.post(TDCC_QRY_STOCK_URL, data=data, timeout=30, verify=False)
    resp.raise_for_status()

    # 取出回應內的新 token 供下一次查詢使用；找不到就退回沿用舊 token。
    token_match = _TDCC_TOKEN_RE.search(resp.text)
    next_token = token_match.group(1) if token_match else token

    try:
        tables = pd.read_html(io.StringIO(resp.text), flavor=_READ_HTML_FLAVOR)
    except ValueError as exc:
        raise DataUnavailableError(f"TDCC {symbol} {date_str} 頁面解析失敗：{exc}") from exc

    distribution = None
    for table in tables:
        joined = "".join(str(c) for c in table.columns)
        if "持股" in joined and "占集保庫存數比例" in joined:
            distribution = table
            break

    if distribution is None:
        raise DataUnavailableError(f"TDCC {symbol} {date_str} 找不到股權分散表")

    # 「查無此資料」會回傳一個欄位相符、但只有單列佔位字串的表，須視為無資料。
    body = distribution.to_string()
    if "查無此資料" in body or len(distribution) < 2:
        raise DataUnavailableError(f"TDCC {symbol} {date_str} 查無此資料")

    return distribution, next_token
