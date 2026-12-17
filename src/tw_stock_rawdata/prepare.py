"""Data preparation and normalization functions for stock data."""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import pandas as pd

import datetime as dt

from .sources import (
    _clean_int,
    _clean_number,
    _parse_date_any,
    _parse_roc_date,
    _parse_roc_date_compact,
    _roc_to_date,
    DataUnavailableError,
)


def _normalize_col(text: str) -> str:
    """Normalize column name by removing BOM, whitespace, and lowercasing."""
    cleaned = text.replace("\ufeff", "")
    cleaned = re.sub(r"\s+", "", cleaned)
    return cleaned.lower()


def _find_column(df: pd.DataFrame, keywords: list[str]) -> str | None:
    """Find column that contains all keywords (normalized)."""
    normalized_keywords = [_normalize_col(keyword) for keyword in keywords]
    for col in df.columns:
        text = _normalize_col(str(col))
        if all(keyword in text for keyword in normalized_keywords):
            return col
    return None


def _find_columns(df: pd.DataFrame, col_specs: dict[str, list[list[str]]]) -> dict[str, str | None]:
    """Find multiple columns based on spec dict.

    Args:
        df: DataFrame to search
        col_specs: Dict mapping output name to list of keyword alternatives
                   e.g. {"symbol": [["證券代號"], ["代號"]], "open": [["開盤"], ["開盤價"]]}

    Returns:
        Dict mapping output name to found column name (or None)
    """
    result = {}
    for name, alternatives in col_specs.items():
        found = None
        for keywords in alternatives:
            found = _find_column(df, keywords)
            if found:
                break
        result[name] = found
    return result


def _extract_standard_columns(
    df: pd.DataFrame,
    cols: dict[str, str | None],
    required: list[str],
    error_msg: str,
) -> pd.DataFrame:
    """Extract and rename columns to standard names.

    Args:
        df: Source DataFrame
        cols: Mapping from standard name to source column name
        required: List of required standard names
        error_msg: Error message if required columns missing

    Returns:
        DataFrame with standardized column names
    """
    # Check required columns
    missing = [r for r in required if not cols.get(r)]
    if missing:
        available = ", ".join([str(c) for c in df.columns[:10]])
        raise DataUnavailableError(f"{error_msg}，缺少 {missing}，可用欄位={available}")

    # Build column mapping (only non-None)
    use_cols = []
    rename_map = {}
    for std_name, src_col in cols.items():
        if src_col:
            use_cols.append(src_col)
            rename_map[src_col] = std_name

    temp = df[use_cols].copy()
    temp = temp.rename(columns=rename_map)
    return temp


def _merge_change_sign(sign_text, magnitude) -> float | None:
    """把 MI_INDEX 分離的正負號欄併回漲跌價差。

    `漲跌(+/-)` 欄的值是 HTML，去標籤後只有 `+` / `-` / 空字串 / `X` 四種。
    `X` 表該檔當日除權息，交易所未提供相對前一交易日的漲跌，推不出參考價 → 回 None。
    """
    value = _clean_number(magnitude)
    if value is None:
        return None
    sign = re.sub(r"<[^>]*>", "", str(sign_text or "")).strip()
    if sign.upper() == "X":
        return None
    if sign == "" and value != 0:
        # 空號只可能對應 0.00（spec 實測 130 筆皆然）。非 0 卻無號，代表正負號欄
        # 找不到或格式跑掉（欄位改名/消失時 sign_text 會是 None）——這種情況正負號
        # 未知，不可默認當正值，寧可回 None 讓上游把 change 寫成 NULL。
        return None
    return -value if sign == "-" else value


def prepare_tpex_quotes(df: pd.DataFrame) -> pd.DataFrame:
    """Prepare TPEX daily quotes into standard format."""
    cols = _find_columns(df, {
        "symbol": [["證券代號"], ["代號"]],
        "name": [["名稱"]],
        "open": [["開盤"], ["開盤價"]],
        "close": [["收盤"], ["收盤價"]],
        "high": [["最高"], ["最高價"]],
        "low": [["最低"], ["最低價"]],
        "volume": [["成交股數"], ["成交量"]],
        "change": [["漲跌"]],
    })

    temp = _extract_standard_columns(
        df, cols, required=["symbol", "open", "close"],
        error_msg="TPEX 行情欄位解析失敗"
    )

    # Clean and convert
    if "name" in temp.columns:
        temp["name"] = temp["name"].astype(str).str.strip().replace({"nan": ""})
    else:
        temp["name"] = ""
    temp["symbol"] = temp["symbol"].astype(str).str.strip()
    temp["open"] = temp["open"].map(_clean_number)
    temp["close"] = temp["close"].map(_clean_number)
    if "high" in temp.columns:
        temp["high"] = temp["high"].map(_clean_number)
    else:
        temp["high"] = None
    if "low" in temp.columns:
        temp["low"] = temp["low"].map(_clean_number)
    else:
        temp["low"] = None
    if "volume" in temp.columns:
        temp["volume"] = temp["volume"].map(_clean_int)
    else:
        temp["volume"] = None
    if "change" in temp.columns:
        temp["change"] = temp["change"].map(_clean_number)
    else:
        temp["change"] = None

    return temp


def prepare_tpex_3insti(df: pd.DataFrame) -> pd.DataFrame:
    """Prepare TPEX institutional investors data into standard format."""
    cols = _find_columns(df, {
        "symbol": [["證券代號"], ["代號"]],
        "name": [["名稱"]],
        "foreign_net": [["外資", "買賣超"], ["外資合計買賣超"]],
        "trust_net": [["投信", "買賣超"]],
        "dealer_net": [["自營商", "買賣超"], ["自營商合計買賣超"]],
    })

    temp = _extract_standard_columns(
        df, cols, required=["symbol", "foreign_net", "trust_net", "dealer_net"],
        error_msg="TPEX 三大法人欄位解析失敗"
    )

    if "name" in temp.columns:
        temp["name"] = temp["name"].astype(str).str.strip().replace({"nan": ""})
    else:
        temp["name"] = ""
    temp["symbol"] = temp["symbol"].astype(str).str.strip()
    temp["foreign_net"] = temp["foreign_net"].map(_clean_int)
    temp["trust_net"] = temp["trust_net"].map(_clean_int)
    temp["dealer_net"] = temp["dealer_net"].map(_clean_int)

    return temp


_TWSE_DEALER_NET_COL = _normalize_col("自營商買賣超股數")


def _find_twse_dealer_net_column(df: pd.DataFrame) -> str | None:
    """T86 的自營商合計欄（正規化後完全等於「自營商買賣超股數」）。

    不可用「包含關鍵字」比對：「外資自營商買賣超股數」排在合計欄前面，字面上也含
    「自營商買賣超」，會被先抓到（多數個股為 0）；「自營商買賣超股數(自行買賣)／(避險)」
    則是拆項。找不到就回 None，由必要欄位檢查擋下，不退而取近似欄。
    """
    for col in df.columns:
        if _normalize_col(str(col)) == _TWSE_DEALER_NET_COL:
            return col
    return None


def prepare_twse_3insti(df: pd.DataFrame) -> pd.DataFrame:
    """Prepare TWSE institutional investors data into standard format."""
    cols = _find_columns(df, {
        "symbol": [["證券代號"], ["代號"]],
        "name": [["名稱"]],
        "foreign_net": [["外陸資", "買賣超"], ["外資", "買賣超"]],
        "trust_net": [["投信", "買賣超"]],
    })
    cols["dealer_net"] = _find_twse_dealer_net_column(df)

    temp = _extract_standard_columns(
        df, cols, required=["symbol", "foreign_net", "trust_net", "dealer_net"],
        error_msg="TWSE 三大法人欄位解析失敗"
    )

    if "name" in temp.columns:
        temp["name"] = temp["name"].astype(str).str.strip().replace({"nan": ""})
    else:
        temp["name"] = ""
    temp["symbol"] = temp["symbol"].astype(str).str.strip()
    temp["foreign_net"] = temp["foreign_net"].map(_clean_int)
    temp["trust_net"] = temp["trust_net"].map(_clean_int)
    temp["dealer_net"] = temp["dealer_net"].map(_clean_int)

    return temp


def prepare_twse_day_all(df: pd.DataFrame) -> pd.DataFrame:
    """Prepare TWSE STOCK_DAY_ALL data into standard format."""
    cols = _find_columns(df, {
        "symbol": [["code"], ["證券代號"], ["代號"]],
        "name": [["name"], ["證券名稱"], ["名稱"]],
        "open": [["openingprice"], ["open"], ["開盤價"], ["開盤"]],
        "close": [["closingprice"], ["close"], ["收盤價"], ["收盤"]],
        "high": [["highestprice"], ["high"], ["最高價"], ["最高"]],
        "low": [["lowestprice"], ["low"], ["最低價"], ["最低"]],
        "volume": [["tradevolume"], ["成交股數"], ["成交量"]],
    })

    temp = _extract_standard_columns(
        df, cols, required=["symbol", "open", "close"],
        error_msg="TWSE STOCK_DAY_ALL 欄位解析失敗"
    )

    if "name" in temp.columns:
        temp["name"] = temp["name"].astype(str).str.strip().replace({"nan": ""})
    else:
        temp["name"] = ""
    temp["symbol"] = temp["symbol"].astype(str).str.strip()
    temp["open"] = temp["open"].map(_clean_number)
    temp["close"] = temp["close"].map(_clean_number)
    if "high" in temp.columns:
        temp["high"] = temp["high"].map(_clean_number)
    else:
        temp["high"] = None
    if "low" in temp.columns:
        temp["low"] = temp["low"].map(_clean_number)
    else:
        temp["low"] = None
    if "volume" in temp.columns:
        temp["volume"] = temp["volume"].map(_clean_int)
    else:
        temp["volume"] = None

    return temp


def prepare_twse_mi_index(df: pd.DataFrame) -> pd.DataFrame:
    """Prepare TWSE MI_INDEX data into standard format."""
    cols = _find_columns(df, {
        "symbol": [["證券代號"], ["代號"]],
        "name": [["證券名稱"], ["名稱"]],
        "open": [["開盤價"], ["開盤"]],
        "close": [["收盤價"], ["收盤"]],
        "high": [["最高價"], ["最高"]],
        "low": [["最低價"], ["最低"]],
        "volume": [["成交股數"], ["成交量"]],
        "change": [["漲跌價差"]],
        "change_sign": [["漲跌(+/-)"]],
    })

    temp = _extract_standard_columns(
        df, cols, required=["symbol", "open", "close"],
        error_msg="TWSE MI_INDEX 欄位解析失敗"
    )

    if "name" in temp.columns:
        temp["name"] = temp["name"].astype(str).str.strip().replace({"nan": ""})
    else:
        temp["name"] = ""
    temp["symbol"] = temp["symbol"].astype(str).str.strip()
    temp["open"] = temp["open"].map(_clean_number)
    temp["close"] = temp["close"].map(_clean_number)
    if "high" in temp.columns:
        temp["high"] = temp["high"].map(_clean_number)
    else:
        temp["high"] = None
    if "low" in temp.columns:
        temp["low"] = temp["low"].map(_clean_number)
    else:
        temp["low"] = None
    if "volume" in temp.columns:
        temp["volume"] = temp["volume"].map(_clean_int)
    else:
        temp["volume"] = None
    if "change" in temp.columns:
        signs = (
            temp["change_sign"] if "change_sign" in temp.columns else [None] * len(temp)
        )
        temp["change"] = [
            _merge_change_sign(sign, value)
            for sign, value in zip(signs, temp["change"])
        ]
    else:
        temp["change"] = None
    temp = temp.drop(columns=["change_sign"], errors="ignore")

    return temp


def prepare_twse_issued_shares(df: pd.DataFrame) -> pd.DataFrame:
    """Prepare TWSE company basic data to extract issued shares.

    Returns DataFrame with columns: symbol, name, issued_shares
    """
    cols = _find_columns(df, {
        "symbol": [["公司代號"], ["代號"]],
        "name": [["公司簡稱"], ["公司名稱"], ["名稱"]],
        "issued_shares": [["已發行普通股數"], ["發行股數"]],
        "paid_in_capital": [["實收資本額"]],
        "par_value": [["普通股每股面額"], ["每股面額"]],
    })

    # Try to get issued shares directly, or calculate from capital/par value
    symbol_col = cols.get("symbol")
    name_col = cols.get("name")
    issued_col = cols.get("issued_shares")
    capital_col = cols.get("paid_in_capital")
    par_col = cols.get("par_value")

    if not symbol_col:
        raise DataUnavailableError("TWSE 公司基本資料缺少代號欄位")

    result = pd.DataFrame()
    result["symbol"] = df[symbol_col].astype(str).str.strip()

    if name_col:
        result["name"] = df[name_col].astype(str).str.strip()
    else:
        result["name"] = ""

    if issued_col:
        result["issued_shares"] = df[issued_col].map(_clean_int)
    elif capital_col and par_col:
        # Calculate: issued_shares = paid_in_capital / par_value
        def _extract_par_value(val):
            if pd.isna(val):
                return None
            text = str(val)
            # Extract number from "新台幣 10.0000元"
            match = re.search(r"([\d.]+)", text)
            if match:
                return float(match.group(1))
            return _clean_number(text)

        capital = df[capital_col].map(_clean_int)
        par = df[par_col].map(_extract_par_value)
        result["issued_shares"] = (capital / par).map(
            lambda x: int(x) if pd.notna(x) else None
        )
    else:
        raise DataUnavailableError("TWSE 公司基本資料缺少發行股數或資本額/面額欄位")

    return result.dropna(subset=["issued_shares"])


def prepare_tpex_issued_shares(df: pd.DataFrame) -> pd.DataFrame:
    """Prepare TPEX company basic data to extract issued shares.

    Returns DataFrame with columns: symbol, name, issued_shares
    """
    # TPEX JSON API uses English field names
    symbol_col = None
    name_col = None
    issued_col = None

    for col in df.columns:
        col_lower = col.lower()
        if col_lower in ("securitiescompanycode", "companycode", "code"):
            symbol_col = col
        elif col_lower in ("companyabbreviation", "companyname"):
            name_col = col
        elif col_lower == "issueshares":
            issued_col = col

    if not symbol_col:
        # Fallback to Chinese column names
        cols = _find_columns(df, {
            "symbol": [["公司代號"], ["代號"]],
            "name": [["公司簡稱"], ["公司名稱"], ["名稱"]],
            "issued_shares": [["已發行普通股數"], ["發行股數"]],
        })
        symbol_col = cols.get("symbol")
        name_col = cols.get("name")
        issued_col = cols.get("issued_shares")

    if not symbol_col:
        raise DataUnavailableError("TPEX 公司基本資料缺少代號欄位")
    if not issued_col:
        raise DataUnavailableError("TPEX 公司基本資料缺少發行股數欄位")

    result = pd.DataFrame()
    result["symbol"] = df[symbol_col].astype(str).str.strip()
    if name_col:
        result["name"] = df[name_col].astype(str).str.strip()
    else:
        result["name"] = ""
    result["issued_shares"] = df[issued_col].map(_clean_int)

    return result.dropna(subset=["issued_shares"])


def _pct_to_decimal_4dp(value) -> float | None:
    """持股比率（百分比，數字或帶 % 的字串）→ 小數 4 位，與 DB 的 NUMERIC(8,4) 同精度。"""
    number = _clean_number(str(value).replace("%", "") if isinstance(value, str) else value)
    if number is None:
        return None
    return round(number / 100, 4)


def prepare_foreign_holding(df: pd.DataFrame) -> pd.DataFrame:
    """官方外資持股表（TWSE MI_QFIIS／TPEX insti/qfii）→ symbol, foreign_holding_pct, issued_shares。

    兩市場欄名不同（證券代號／代號、發行股數／發行股數(A)、全體外資及陸資持股比率／
    僑外資及陸資持股比率(E=C/A)），一律以欄名找欄、不靠位置：同表還有「尚可投資比率」，
    數量級相同，錯拿了看不出來。

    issued_shares 是這張表當天的發行股數，也就是 MoneyDJ 持股頁用的股本，作為投信、
    法人持股估算的分母。**不要**拿它算週轉率（上市股數不含私募，見 `_get_issued_shares`）。
    """
    cols = _find_columns(df, {
        "symbol": [["證券代號"], ["代號"]],
        "issued_shares": [["發行股數"]],
        "foreign_holding_pct": [["全體外資及陸資持股比率"], ["僑外資及陸資持股比率"]],
    })
    missing = [name for name, col in cols.items() if col is None]
    if missing:
        raise DataUnavailableError(f"外資持股比率表缺少欄位：{missing}（{list(df.columns)}）")

    result = pd.DataFrame()
    result["symbol"] = df[cols["symbol"]].astype(str).str.strip()
    result["foreign_holding_pct"] = df[cols["foreign_holding_pct"]].map(_pct_to_decimal_4dp)
    result["issued_shares"] = df[cols["issued_shares"]].map(_clean_int)
    return result


def _int_col_or_nulls(df: pd.DataFrame, cols: dict, col_name: str) -> pd.Series:
    """取出某個標準欄位並轉整數；該欄未對應到來源欄位時回一整排 None。

    兩個融資融券 normalize（TWSE / TPEX）共用。cols 的值必定是 df 的真實欄位
    或 None（TWSE 側來自 _find_columns、TPEX 側來自 df_cols_lower），故只需
    檢查真假，不需要再 `in df.columns`。
    """
    src_col = cols.get(col_name)
    if src_col:
        return df[src_col].map(_clean_int)
    return pd.Series([None] * len(df))


def prepare_twse_margin(df: pd.DataFrame) -> pd.DataFrame:
    """Prepare TWSE margin trading data into standard format.

    Columns: symbol, margin_buy, margin_sell, margin_balance, margin_change,
             short_sell, short_buy, short_balance, short_change,
             prev_margin_balance, prev_short_balance（交易所公布的前日餘額，
             --backfill-margin 用來校正 D-1 的餘額；daily 不讀）
    Units: lots (張) — API already returns lots since ~2026-03
    """
    cols = _find_columns(df, {
        "symbol": [["股票代號"], ["代號"]],
        "margin_buy": [["融資買進"]],
        "margin_sell": [["融資賣出"]],
        "margin_cash_repay": [["融資現金償還"]],
        "margin_balance": [["融資今日餘額"], ["融資餘額"]],
        "prev_margin_balance": [["融資前日餘額"]],
        "short_sell": [["融券賣出"]],
        "short_buy": [["融券買進"]],
        "short_stock_repay": [["融券現券償還"]],
        "short_balance": [["融券今日餘額"], ["融券餘額"]],
        "prev_short_balance": [["融券前日餘額"]],
    })

    symbol_col = cols.get("symbol")
    if not symbol_col:
        raise DataUnavailableError("TWSE 融資融券欄位解析失敗，缺少 symbol")

    result = pd.DataFrame()
    result["symbol"] = df[symbol_col].astype(str).str.strip()

    result["margin_buy"] = _int_col_or_nulls(df, cols, "margin_buy")
    result["margin_sell"] = _int_col_or_nulls(df, cols, "margin_sell")
    result["margin_balance"] = _int_col_or_nulls(df, cols, "margin_balance")
    result["short_sell"] = _int_col_or_nulls(df, cols, "short_sell")
    result["short_buy"] = _int_col_or_nulls(df, cols, "short_buy")
    result["short_balance"] = _int_col_or_nulls(df, cols, "short_balance")
    result["prev_margin_balance"] = _int_col_or_nulls(df, cols, "prev_margin_balance")
    result["prev_short_balance"] = _int_col_or_nulls(df, cols, "prev_short_balance")

    # Calculate margin_change: buy - sell - cash_repay
    margin_buy = _int_col_or_nulls(df, cols, "margin_buy")
    margin_sell = _int_col_or_nulls(df, cols, "margin_sell")
    margin_cash = _int_col_or_nulls(df, cols, "margin_cash_repay")

    if margin_buy is not None and margin_sell is not None:
        margin_change = margin_buy - margin_sell
        if margin_cash is not None:
            margin_change = margin_change - margin_cash.fillna(0)
        result["margin_change"] = margin_change.map(lambda x: int(x) if pd.notna(x) else None)
    else:
        result["margin_change"] = None

    # Calculate short_change: sell - buy - stock_repay
    short_sell_raw = _int_col_or_nulls(df, cols, "short_sell")
    short_buy_raw = _int_col_or_nulls(df, cols, "short_buy")
    short_stock = _int_col_or_nulls(df, cols, "short_stock_repay")

    if short_sell_raw is not None and short_buy_raw is not None:
        short_change = short_sell_raw - short_buy_raw
        if short_stock is not None:
            short_change = short_change - short_stock.fillna(0)
        result["short_change"] = short_change.map(lambda x: int(x) if pd.notna(x) else None)
    else:
        result["short_change"] = None

    return result


def prepare_tpex_margin(df: pd.DataFrame) -> pd.DataFrame:
    """Prepare TPEX margin trading data into standard format.

    Columns: symbol, margin_buy, margin_sell, margin_balance, margin_change,
             short_sell, short_buy, short_balance, short_change
    Units: lots (張) — API already returns lots since ~2026-03
    """
    # TPEX uses English column names
    col_mapping = {
        "symbol": "SecuritiesCompanyCode",
        "margin_buy": "MarginPurchase",
        "margin_sell": "MarginSales",
        "margin_cash_repay": "CashRedemption",
        "margin_balance": "MarginPurchaseBalance",
        "short_sell": "ShortSale",
        "short_buy": "ShortCovering",
        "short_stock_repay": "StockRedemption",
        "short_balance": "ShortSaleBalance",
    }

    # Find actual column names (case insensitive)
    # 不變量：df_cols_lower 的值全部取自 df.columns，故 cols 的每個值必定是
    # df 的真實欄位或 None。下面各處只需檢查真假，不需要再 `in df.columns`
    # ——那是恆為真的冗餘檢查（prepare_twse_margin 走 _find_columns，
    # 回傳的也是 df.columns 的成員或 None，同樣的不變量）。
    df_cols_lower = {c.lower(): c for c in df.columns}
    cols = {}
    for std_name, tpex_name in col_mapping.items():
        actual_col = df_cols_lower.get(tpex_name.lower())
        cols[std_name] = actual_col

    symbol_col = cols.get("symbol")
    if not symbol_col:
        raise DataUnavailableError("TPEX 融資融券欄位解析失敗，缺少 symbol")

    result = pd.DataFrame()
    result["symbol"] = df[symbol_col].astype(str).str.strip()

    result["margin_buy"] = _int_col_or_nulls(df, cols, "margin_buy")
    result["margin_sell"] = _int_col_or_nulls(df, cols, "margin_sell")
    result["margin_balance"] = _int_col_or_nulls(df, cols, "margin_balance")
    result["short_sell"] = _int_col_or_nulls(df, cols, "short_sell")
    result["short_buy"] = _int_col_or_nulls(df, cols, "short_buy")
    result["short_balance"] = _int_col_or_nulls(df, cols, "short_balance")

    # Calculate margin_change: buy - sell - cash_repay
    margin_buy_col = cols.get("margin_buy")
    margin_sell_col = cols.get("margin_sell")
    margin_cash_col = cols.get("margin_cash_repay")

    if margin_buy_col and margin_sell_col:
        margin_buy = df[margin_buy_col].map(_clean_int)
        margin_sell = df[margin_sell_col].map(_clean_int)
        margin_change = margin_buy - margin_sell
        if margin_cash_col:
            margin_cash = df[margin_cash_col].map(_clean_int)
            margin_change = margin_change - margin_cash.fillna(0)
        result["margin_change"] = margin_change.map(lambda x: int(x) if pd.notna(x) else None)
    else:
        result["margin_change"] = None

    # Calculate short_change: sell - buy - stock_repay
    short_sell_col = cols.get("short_sell")
    short_buy_col = cols.get("short_buy")
    short_stock_col = cols.get("short_stock_repay")

    if short_sell_col and short_buy_col:
        short_sell_raw = df[short_sell_col].map(_clean_int)
        short_buy_raw = df[short_buy_col].map(_clean_int)
        short_change = short_sell_raw - short_buy_raw
        if short_stock_col:
            short_stock = df[short_stock_col].map(_clean_int)
            short_change = short_change - short_stock.fillna(0)
        result["short_change"] = short_change.map(lambda x: int(x) if pd.notna(x) else None)
    else:
        result["short_change"] = None

    return result


def prepare_tpex_margin_v2(df: pd.DataFrame) -> pd.DataFrame:
    """Prepare TPEX margin V2 data (Chinese column names) into standard format.

    Columns: symbol, margin_buy, margin_sell, margin_balance, margin_change,
             short_sell, short_buy, short_balance, short_change, short_margin_ratio,
             prev_margin_balance, prev_short_balance（前資／前券餘額，缺欄為 NA；
             --backfill-margin 用來校正 D-1 的餘額；daily 不讀）
    Units: lots (張). margin_change/short_change are computed from balance diffs.
    """
    cols = _find_columns(df, {
        "symbol": [["代號"], ["證券代號"]],
        "margin_buy": [["資買"]],
        "margin_sell": [["資賣"]],
        "margin_balance": [["資餘額"]],
        "margin_cash_repay": [["現償"]],
        "prev_margin_balance": [["前資餘額"]],
        "short_sell": [["券賣"]],
        "short_buy": [["券買"]],
        "short_balance": [["券餘額"]],
        "short_stock_repay": [["券償"]],
        "prev_short_balance": [["前券餘額"]],
    })

    # Fix ambiguous substring matches: "資餘額" matches "前資餘額(張)" first because
    # it appears earlier in the API response. Resolve by re-finding the non-"前" column.
    for bal_key, prev_key in [
        ("margin_balance", "prev_margin_balance"),
        ("short_balance", "prev_short_balance"),
    ]:
        if cols.get(bal_key) and cols.get(prev_key) and cols[bal_key] == cols[prev_key]:
            prev_col = cols[prev_key]
            for col in df.columns:
                norm = _normalize_col(str(col))
                prev_norm = _normalize_col(str(prev_col))
                if norm != prev_norm and _normalize_col("餘額") in norm and "前" not in norm:
                    # Verify it's the right type (資 or 券)
                    prefix = "資" if "margin" in bal_key else "券"
                    if prefix in norm:
                        cols[bal_key] = col
                        break

    temp = _extract_standard_columns(
        df, cols,
        required=["symbol", "margin_buy", "margin_sell", "margin_balance",
                   "short_sell", "short_buy", "short_balance"],
        error_msg="TPEX V2 融資融券欄位解析失敗",
    )

    result = pd.DataFrame()
    result["symbol"] = temp["symbol"].astype(str).str.strip()

    for col in ["margin_buy", "margin_sell", "margin_balance",
                "short_sell", "short_buy", "short_balance"]:
        result[col] = temp[col].map(_clean_int)

    # margin_change = 資餘額 - 前資餘額 (fallback: buy - sell - 現償)
    if "prev_margin_balance" in temp.columns:
        prev_margin = temp["prev_margin_balance"].map(_clean_int)
        result["margin_change"] = result["margin_balance"] - prev_margin
    else:
        cash_repay = temp["margin_cash_repay"].map(_clean_int) if "margin_cash_repay" in temp.columns else 0
        result["margin_change"] = result["margin_buy"] - result["margin_sell"] - cash_repay

    # short_change = 券餘額 - 前券餘額 (fallback: sell - buy - 券償)
    if "prev_short_balance" in temp.columns:
        prev_short = temp["prev_short_balance"].map(_clean_int)
        result["short_change"] = result["short_balance"] - prev_short
    else:
        stock_repay = temp["short_stock_repay"].map(_clean_int) if "short_stock_repay" in temp.columns else 0
        result["short_change"] = result["short_sell"] - result["short_buy"] - stock_repay

    # short_margin_ratio = short_balance / margin_balance (None when margin_balance is 0)
    mb = result["margin_balance"].astype(float)
    sb = result["short_balance"].astype(float)
    ratio = sb / mb
    result["short_margin_ratio"] = ratio.where(mb != 0, other=None)

    for prev_col in ("prev_margin_balance", "prev_short_balance"):
        result[prev_col] = temp[prev_col].map(_clean_int) if prev_col in temp.columns else None

    return result


# 處置公告裡描述撮合頻率的句子。TWSE 用國字（「約每二十五分鐘撮合一次」），
# TPEX 用阿拉伯數字（「約每25分鐘撮合一次」），兩種都要吃。
_DISPOSITION_MINUTES_RE = re.compile(
    r"約每([0-9０-９一二三四五六七八九十]+)分鐘撮合一次"
)
_CN_DIGITS = {
    "零": 0, "一": 1, "二": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}


def _cn_to_int(text: str) -> int | None:
    """把「25」「２５」「十」「二十」「二十五」等轉成 int；無法解析回 None。

    只需支援處置公告出現過的量級（實測值域 2/5/10/20/25/45/60），故十進位規則
    只處理「X十Y」單一個十位，不做完整中文數字剖析。
    """
    normalized = text.strip().translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    if not normalized:
        return None
    if normalized.isdigit():
        return int(normalized)
    if "十" not in normalized:
        return _CN_DIGITS.get(normalized)

    head, _, tail = normalized.partition("十")
    tens = 1 if not head else _CN_DIGITS.get(head)
    ones = 0 if not tail else _CN_DIGITS.get(tail)
    if tens is None or ones is None:
        return None
    return tens * 10 + ones


def _parse_disposition_period(value: str) -> tuple[dt.date | None, dt.date | None]:
    """拆解處置起訖字串成 (start, end)。

    分隔符兩家不同：TWSE 用全形「～」、TPEX v2 用半形「~」。日期為民國年，
    v2 給 `115/06/30` 形式，OpenAPI 快照版則是 `1150630`，兩種都接。
    """
    parts = re.split(r"[～~]", str(value).strip())
    if len(parts) != 2:
        return None, None
    bounds = []
    for part in parts:
        text = part.strip()
        bounds.append(_parse_roc_date(text) or _parse_roc_date_compact(text))
    return bounds[0], bounds[1]


_DISPOSITION_COLUMNS = ["symbol", "start_date", "end_date", "match_minutes"]


def prepare_disposition(df: pd.DataFrame) -> pd.DataFrame:
    """Normalize 處置公告（TWSE / TPEX 通用）成 symbol/start_date/end_date/match_minutes。

    兩家欄位名幾乎一致，只有期間欄用字不同（TWSE「處置起迄時間」、TPEX「處置起訖時間」），
    故以關鍵字比對吃下兩者。

    丟棄的列：
    - 證券代號為空 —— TPEX 會夾帶「本日無處置資料」的佔位列。
    - 處置期間無法解析成合法且 start <= end 的民國日期區間。
    撮合分鐘數解析不到時仍保留該列、match_minutes 為 None（處置這件事仍然成立）。

    名單含權證（6 碼）與可轉債（5 碼），此處刻意不濾：呼叫端只寫 stocks 內的
    symbol，非個股自然被排除。可轉債的處置內容偶爾夾兩段撮合描述（併同標的股票
    處置），一律取第一個出現的數字＝該公告主區間的撮合頻率。
    """
    if df is None or df.empty:
        return pd.DataFrame(columns=_DISPOSITION_COLUMNS)

    cols = _find_columns(df, {
        "symbol": [["證券代號"], ["代號"]],
        "period": [["處置起迄"], ["處置起訖"], ["處置期間"]],
        "detail": [["處置內容"]],
    })
    if not cols["symbol"] or not cols["period"]:
        raise DataUnavailableError("處置股資料缺少證券代號或處置期間欄位。")

    rows = []
    for _, row in df.iterrows():
        symbol = str(row[cols["symbol"]]).strip()
        if not symbol or symbol.lower() == "nan":
            continue

        start_date, end_date = _parse_disposition_period(row[cols["period"]])
        if start_date is None or end_date is None or end_date < start_date:
            continue

        match_minutes = None
        if cols["detail"]:
            found = _DISPOSITION_MINUTES_RE.search(str(row[cols["detail"]]))
            if found:
                match_minutes = _cn_to_int(found.group(1))

        rows.append({
            "symbol": symbol,
            "start_date": start_date,
            "end_date": end_date,
            "match_minutes": match_minutes,
        })

    return pd.DataFrame(rows, columns=_DISPOSITION_COLUMNS)


def _parse_moneydj_date(val) -> dt.date | None:
    """MoneyDJ 的民國日期（如 115/02/11）轉西元；缺值或空字串回 None。

    兩個 MoneyDJ normalize（融資融券 / 法人持股）共用。回 None 的列會在各自的
    尾端被 dropna(subset=["date"]) 丟掉——MoneyDJ 表格常帶合計列與空列。
    """
    if pd.isna(val):
        return None
    text = str(val).strip()
    if not text:
        return None
    return _parse_roc_date(text)


def prepare_moneydj_margin(df: pd.DataFrame) -> pd.DataFrame:
    """Prepare MoneyDJ margin trading data into standard format.

    Input DataFrame from fetch_moneydj_margin with columns:
    date, margin_buy, margin_sell, margin_balance, margin_change,
    short_sell, short_buy, short_balance, short_change

    Returns DataFrame with same columns but with parsed dates and cleaned integers.
    Units: lots/張 (already in lots from MoneyDJ)
    """
    if "date" not in df.columns:
        raise DataUnavailableError("MoneyDJ 融資融券欄位解析失敗，缺少 date")

    result = pd.DataFrame()

    result["date"] = df["date"].map(_parse_moneydj_date)

    # MoneyDJ values are already in lots (張), no conversion needed
    for col_name in ["margin_buy", "margin_sell", "margin_balance", "margin_change",
                     "short_sell", "short_buy", "short_balance", "short_change"]:
        if col_name in df.columns:
            result[col_name] = df[col_name].map(_clean_int)
        else:
            result[col_name] = None

    # 券資比: always calculate from short_balance / margin_balance
    # (MoneyDJ provides rounded integer % which is imprecise, so we ignore it)
    mb = result["margin_balance"].astype(float)
    sb = result["short_balance"].astype(float)
    ratio = sb / mb
    result["short_margin_ratio"] = ratio.where(mb != 0, other=None)

    # Drop rows with invalid dates
    result = result.dropna(subset=["date"])

    return result


def _trust_holding_pct(insti_pct, trust_lots: int | None, insti_lots: int | None) -> float | None:
    """由三大法人持股比例反推投信持股比例：insti_pct × 投信估計持股 ÷ 合計估計持股。

    合計 ≤ 0 卻有投信持股時反推不出分母，回 None；投信為 0 時直接回 0。
    """
    if pd.isna(insti_pct) or trust_lots is None or insti_lots is None:
        return None
    if trust_lots == 0:
        return 0.0
    if insti_lots <= 0:
        return None
    return round(insti_pct * trust_lots / insti_lots, 4)


def prepare_moneydj_holding_pct(df: pd.DataFrame) -> pd.DataFrame:
    """Prepare MoneyDJ institutional holding percentage data.

    Input DataFrame from fetch_moneydj_holding_pct with columns:
    date, foreign_holding_pct, insti_holding_pct, trust_holding_lots, insti_holding_lots

    Returns DataFrame with parsed dates and percentages as decimals (e.g., 0.3503):
    foreign_holding_pct, insti_holding_pct, trust_holding_pct.

    投信持股比例頁面沒有直接給，用同一天的三大法人比例反推分母（見
    `_trust_holding_pct`），分母因此就是 MoneyDJ 當天用的股本。**不要**改用
    stocks.issued_shares：那是目前的快照，回補歷史時遇到增資、減資、配股會算錯。
    insti_holding_pct 只有兩位小數（±0.005 個百分點），乘上 投信 ÷ 合計（≤ 1）後
    誤差不會更大，故四捨五入到 4 位，與外資、法人兩欄同精度（DB 皆 NUMERIC(8,4)）。
    """
    if "date" not in df.columns:
        raise DataUnavailableError("MoneyDJ 法人持股欄位解析失敗，缺少 date")

    result = pd.DataFrame()

    result["date"] = df["date"].map(_parse_moneydj_date)

    # Parse percentage strings like "35.03%" to decimal 0.3503
    def _parse_pct_to_decimal(val):
        if pd.isna(val):
            return None
        text = str(val).strip().replace("%", "")
        try:
            return round(float(text) / 100, 6)
        except ValueError:
            return None

    for col in ["foreign_holding_pct", "insti_holding_pct"]:
        if col in df.columns:
            result[col] = df[col].map(_parse_pct_to_decimal)
        else:
            result[col] = None

    def _lots(col: str) -> list[int | None]:
        if col not in df.columns:
            return [None] * len(df)
        return [_clean_int(v) for v in df[col]]

    result["trust_holding_pct"] = [
        _trust_holding_pct(pct, trust, total)
        for pct, trust, total in zip(
            result["insti_holding_pct"],
            _lots("trust_holding_lots"),
            _lots("insti_holding_lots"),
        )
    ]

    result = result.dropna(subset=["date"])

    return result


def prepare_moneydj_insti(df: pd.DataFrame) -> pd.DataFrame:
    """把 MoneyDJ zcl 的三大法人買賣超整理成標準格式。

    輸入來自 `fetch_moneydj_holding_pct`（同一份 HTML、同一次請求）：
    date / foreign_net_lots / trust_net_lots / dealer_net_lots。

    輸出 date（`dt.date`）+ foreign_net / trust_net / dealer_net，**單位為股**
    （張 × 1000），以符合 `RowSourceProvider.insti()` 的契約。

    MoneyDJ 的張數是四捨五入的，交易所 T86 的股數則會在 `_build_daily_rows` 被
    `// 1000` 往下取整（負數往更負的方向取），兩者最多差 1 張。實測 2330 / 2025-07-31：
    外資 T86 9,039,647 → 9039 張，MoneyDJ 9040 張。此誤差已於設計階段確認接受。

    MoneyDJ 的「外資」對應 T86 的「外陸資買賣超股數(不含外資自營商)」。實測
    2025-07-31 全市場 14,186 檔的「外資自營商」欄全為 0，兩種定義實務上等價。
    """
    if "date" not in df.columns:
        raise DataUnavailableError("MoneyDJ 三大法人欄位解析失敗，缺少 date")

    result = pd.DataFrame()
    result["date"] = df["date"].map(
        lambda v: None if pd.isna(v) else _parse_roc_date(str(v).strip())
    )

    def _lots_to_shares(val):
        lots = _clean_int(val)
        return None if lots is None else lots * 1000

    for out_col, in_col in [
        ("foreign_net", "foreign_net_lots"),
        ("trust_net", "trust_net_lots"),
        ("dealer_net", "dealer_net_lots"),
    ]:
        if in_col in df.columns:
            result[out_col] = df[in_col].map(_lots_to_shares)
        else:
            result[out_col] = None

    result = result.dropna(subset=["date"])

    return result


# 大戶門檻：400 張 = 400,000 股。TDCC 分級在 400,000/400,001 之間切開，
# 故「超過 400 張」= 分級下界 >= 400,001 的所有級距（400,001-600,000 起算）。
_MAJOR_HOLDER_MIN_SHARES = 400_001
# 散戶門檻：20 張 = 20,000 股。TDCC 分級在 20,000/20,001 之間切開，
# 故「20 張以下」= 分級下界 <= 20,000 的所有級距（含 15,001-20,000，排除 20,001-30,000 起）。
_RETAIL_HOLDER_MAX_SHARES = 20_000


def _grade_lower_bound(val) -> int | None:
    """解析 TDCC「持股/單位數分級」字串的數字下界（如 '400,001-600,000' → 400001）。

    「差異數調整」「合計」等無數字開頭的列回 None（呼叫端據此排除）。
    """
    if pd.isna(val):
        return None
    match = re.match(r"^([\d,]+)", str(val).strip())
    if not match:
        return None
    try:
        return int(match.group(1).replace(",", ""))
    except ValueError:
        return None


def _sum_grade_ratio(df: pd.DataFrame, include) -> float | None:
    """加總符合 ``include(lower_bound)`` 的級距「占集保庫存數比例」。

    自動排除無數字下界（差異數調整 / 合計）的列。

    Returns:
        ratio as decimal rounded to 6 places; None if columns missing 或沒有任何
        符合且可解析比例的級距（表示「無法解析」，避免寫入假性的 0.0）。
        真實的 0.00% 級距仍會被計入（n_parsed > 0）而正確回傳 0.0。
    """
    grade_col = _find_column(df, ["持股"])
    pct_col = _find_column(df, ["占集保庫存數比例"])
    if not grade_col or not pct_col:
        return None

    total_pct = 0.0
    n_parsed = 0
    for _, row in df.iterrows():
        lower = _grade_lower_bound(row[grade_col])
        if lower is None or not include(lower):
            continue
        # TDCC 多以裸數字回傳，但保險起見先去掉可能存在的 "%"（字串值才需處理）。
        raw_pct = row[pct_col]
        pct = _clean_number(raw_pct.replace("%", "") if isinstance(raw_pct, str) else raw_pct)
        if pct is not None:
            total_pct += pct
            n_parsed += 1

    if n_parsed == 0:
        return None

    return round(total_pct / 100, 6)


def prepare_tdcc_major_ratio(df: pd.DataFrame) -> float | None:
    """Compute 大戶持股佔比 from a TDCC 集保戶股權分散表 DataFrame.

    加總「持股/單位數分級」下界 >= 400,001 股（即超過 400 張）的「占集保庫存數比例」，
    自動排除「差異數調整」「合計」等無數字下界的列，回傳比例小數（如 0.7572）。

    Returns:
        ratio as decimal rounded to 6 places (e.g. 0.7572); None if columns missing.
    """
    return _sum_grade_ratio(df, lambda lower: lower >= _MAJOR_HOLDER_MIN_SHARES)


def prepare_tdcc_retail_ratio(df: pd.DataFrame) -> float | None:
    """Compute 散戶持股佔比 from a TDCC 集保戶股權分散表 DataFrame.

    加總「持股/單位數分級」下界 <= 20,000 股（即 20 張以下）的「占集保庫存數比例」，
    自動排除「差異數調整」「合計」等無數字下界的列，回傳比例小數（如 0.1520）。

    Returns:
        ratio as decimal rounded to 6 places (e.g. 0.1520); None if columns missing.
    """
    return _sum_grade_ratio(df, lambda lower: lower <= _RETAIL_HOLDER_MAX_SHARES)


def prepare_tdcc_holder_count(df: pd.DataFrame) -> int | None:
    """取 TDCC 集保戶股權分散表「合計」列的人數（ETF 即受益人數）。

    「持股/單位數分級」欄去掉所有空白（含全形空白，TDCC 寫成「合　計」）後等於「合計」
    的那列。找不到欄、找不到該列或人數無法解析 → None。
    """
    grade_col = _find_column(df, ["持股"])
    count_col = _find_column(df, ["人數"])
    if not grade_col or not count_col:
        return None
    for _, row in df.iterrows():
        if re.sub(r"\s", "", str(row[grade_col])) == "合計":
            return _clean_int(row[count_col])
    return None


# ---------------------------------------------------------------------------
# 個股月表展開
#
# 這兩個函式不發任何 HTTP：輸入 DataFrame、輸出 dict，屬於 normalize 而非抓取，
# 故與其他 prepare_* 同住此檔。兩者結構同構，但欄名、單位與來源不同（TWSE STOCK_DAY vs
# TPEX 個股月表），依 CLAUDE.md「結構相似但語意不同者不算重複」刻意不合併。
# ---------------------------------------------------------------------------


def expand_twse_stock_day(
    df: pd.DataFrame,
) -> dict[dt.date, dict[str, float | int | None]]:
    """把 TWSE STOCK_DAY 月表展開成 `date -> {open/high/low/close/volume/change}`。

    `volume` 單位是**股**（STOCK_DAY 的「成交股數」本來就是股，直接沿用）。
    成交量欄位名稱吃「成交股數」與「成交量」兩種——與 `find_twse_ohlcv` 的容忍度
    一致。少了別名時，若 TWSE 改用「成交量」，OHLC 有值而 volume 為 None 的列
    仍會被寫進 DB（`_build_daily_rows` 只看價格決定跳不跳），`turnover_rate`
    也跟著變 NULL，靜默缺一欄。

    除權息日的「漲跌價差」是 `X0.00`（X 為顯式除權息標記）。`_clean_number` 對它
    的 `float()` 會拋 ValueError 而回 None —— 這正是我們要的：change 為 None 時
    呼叫端算不出參考價，漲跌停寫 NULL。**絕不可**在此把 X 剝掉當成 0.0，那會讓
    參考價等於收盤價，算出完全錯誤的漲跌停區間。
    """
    if df.empty or "日期" not in df.columns:
        return {}

    out: dict[dt.date, dict[str, float | int | None]] = {}
    for _, row in df.iterrows():
        date = _roc_to_date(row.get("日期"))
        if date is None:
            continue
        volume = _clean_int(row.get("成交股數"))
        if volume is None:
            volume = _clean_int(row.get("成交量"))
        out[date] = {
            "open": _clean_number(row.get("開盤價")),
            "high": _clean_number(row.get("最高價")),
            "low": _clean_number(row.get("最低價")),
            "close": _clean_number(row.get("收盤價")),
            "volume": volume,
            "change": _clean_number(row.get("漲跌價差")),
        }
    return out


def expand_tpex_stock_day(
    df: pd.DataFrame,
) -> dict[dt.date, dict[str, float | int | None]]:
    """把 TPEX 個股月表展開成 `date -> {open/high/low/close/volume/change}`。

    TPEX 月表的成交量欄位是「成交張數」，舊年份叫「成交仟股」（2023-06 實測；2025-07
    為「成交張數」），兩者單位相同，**在此 × 1000 換算成股**，讓兩個市場的
    展開結果單位一致（呼叫端契約為股，`_build_daily_rows` 尾端再 `// 1000`）。
    只認其中一個欄名時，另一段年份的 volume / turnover_rate 會靜默變 NULL。
    代價是失去零股尾數：實測 3,709 張 × 1000 = 3,709,000，實際 3,709,228 股。
    對已寫入 DB 的「張」而言結果相同（3709 == 3709），僅 `turnover_rate` 有約
    0.006% 相對誤差，已於設計階段確認接受。

    日期欄位名稱是 `日 期`（中間有空白），不是 `日期`。

    與 TWSE 不同，TPEX 月表在除權息日給的是**相對除息參考價的正確漲跌**
    （6488 於 2025-07-16 除息 6 元，月表給 18.50 = 322.50 − 304.00），
    不是標記字串。因此上櫃股回補時漲跌停算得出來，daily 模式走的
    `dailyQuotes` 則因為漲跌欄是文字「除息」而為 NULL —— 這個不一致已於設計
    階段確認接受（backfill 較準，搭配 upsert COALESCE 不會被 daily 蓋掉）。
    """
    if df.empty or "日 期" not in df.columns:
        return {}

    out: dict[dt.date, dict[str, float | int | None]] = {}
    for _, row in df.iterrows():
        date = _roc_to_date(row.get("日 期"))
        if date is None:
            continue
        lots = _clean_int(row.get("成交張數", row.get("成交仟股")))
        out[date] = {
            "open": _clean_number(row.get("開盤")),
            "high": _clean_number(row.get("最高")),
            "low": _clean_number(row.get("最低")),
            "close": _clean_number(row.get("收盤")),
            "volume": None if lots is None else lots * 1000,
            "change": _clean_number(row.get("漲跌")),
        }
    return out


# 期交所身份別 -> market_daily 欄名中段。名稱改版時寧可報錯，也不要默默少寫一欄。
_TAIFEX_IDENTITIES = {"外資及陸資": "foreign", "投信": "trust", "自營商": "dealer"}
_TAIFEX_TXF_PRODUCT = "臺股期貨"
_TAIFEX_OI_LOTS_COL = "多空未平倉口數淨額"
_TAIFEX_OI_AMOUNT_COL = "多空未平倉契約金額淨額(千元)"


def prepare_taifex_txf_oi(df: pd.DataFrame) -> dict[dt.date, dict[str, int | None]]:
    """把期交所三大法人期貨 CSV 轉成 {date: market_daily 的 8 個台指期未平倉欄}。

    只取「臺股期貨」（大台）。欄位：`txf_{foreign,trust,dealer,total}_oi_net`（口）與
    對應的 `_amount`（元，CSV 是千元 × 1000）。total 是三個身份別相加，任一缺席就是
    None——缺的不當 0 加，交給 upsert 的 COALESCE 保留舊值。

    欄位一律按表頭名稱取，表頭、商品名稱、身份別或日期認不得都丟 DataUnavailableError。
    """
    df = df.rename(columns=lambda c: str(c).strip())
    required = ["日期", "商品名稱", "身份別", _TAIFEX_OI_LOTS_COL, _TAIFEX_OI_AMOUNT_COL]
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise DataUnavailableError(f"期交所 CSV 表頭缺少欄位：{'、'.join(missing)}")

    txf = df.loc[df["商品名稱"].astype(str).str.strip() == _TAIFEX_TXF_PRODUCT]
    if txf.empty:
        raise DataUnavailableError(f"期交所 CSV 找不到「{_TAIFEX_TXF_PRODUCT}」的列")

    out: dict[dt.date, dict[str, int | None]] = {}
    for _, row in txf.iterrows():
        date = _parse_date_any(str(row["日期"]))
        if date is None:
            raise DataUnavailableError(f"期交所 CSV 日期無法解析：{row['日期']!r}")
        identity = str(row["身份別"]).strip()
        who = _TAIFEX_IDENTITIES.get(identity)
        if who is None:
            raise DataUnavailableError(f"期交所 CSV 出現無法辨識的身份別：{identity!r}")

        day = out.setdefault(date, {
            f"txf_{w}_oi_net{suffix}": None
            for w in (*_TAIFEX_IDENTITIES.values(), "total")
            for suffix in ("", "_amount")
        })
        amount = _clean_int(row[_TAIFEX_OI_AMOUNT_COL])
        day[f"txf_{who}_oi_net"] = _clean_int(row[_TAIFEX_OI_LOTS_COL])
        day[f"txf_{who}_oi_net_amount"] = None if amount is None else amount * 1000

    for day in out.values():
        for suffix in ("", "_amount"):
            parts = [day[f"txf_{w}_oi_net{suffix}"] for w in _TAIFEX_IDENTITIES.values()]
            if all(p is not None for p in parts):
                day[f"txf_total_oi_net{suffix}"] = sum(parts)
    return out


_TAIFEX_LONG_OI_COL = "多方未平倉口數"
_TAIFEX_SHORT_OI_COL = "空方未平倉口數"


def prepare_taifex_inst_long_short(
    df: pd.DataFrame, product: str, prefix: str
) -> dict[dt.date, dict[str, int | None]]:
    """把期交所三大法人期貨 CSV 轉成 {date: {prefix_inst_long_oi, prefix_inst_short_oi}}（口）。

    只取商品名稱 == product 的列（小台「小型臺指期貨」、微台「微型臺指期貨」），三個身份別的
    多方／空方未平倉口數各自加總。每欄三個身份別都有值才加總，缺身份別或該欄空白就是 None——
    缺的不當 0 加，交給 COALESCE 保留舊值。

    與 prepare_taifex_txf_oi 結構相似但取的欄與語意不同（多／空分開 vs 淨額），不合併。
    表頭、商品名稱、身份別或日期認不得都丟 DataUnavailableError。
    """
    df = df.rename(columns=lambda c: str(c).strip())
    required = ["日期", "商品名稱", "身份別", _TAIFEX_LONG_OI_COL, _TAIFEX_SHORT_OI_COL]
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise DataUnavailableError(f"期交所 CSV 表頭缺少欄位：{'、'.join(missing)}")

    rows = df.loc[df["商品名稱"].astype(str).str.strip() == product]
    if rows.empty:
        raise DataUnavailableError(f"期交所 CSV 找不到「{product}」的列")

    by_date: dict[dt.date, dict[str, tuple[int | None, int | None]]] = {}
    for _, row in rows.iterrows():
        date = _parse_date_any(str(row["日期"]))
        if date is None:
            raise DataUnavailableError(f"期交所 CSV 日期無法解析：{row['日期']!r}")
        identity = str(row["身份別"]).strip()
        if identity not in _TAIFEX_IDENTITIES:
            raise DataUnavailableError(f"期交所 CSV 出現無法辨識的身份別：{identity!r}")
        by_date.setdefault(date, {})[identity] = (
            _clean_int(row[_TAIFEX_LONG_OI_COL]),
            _clean_int(row[_TAIFEX_SHORT_OI_COL]),
        )

    out: dict[dt.date, dict[str, int | None]] = {}
    for date, identities in by_date.items():
        sums: list[int | None] = []
        for side in (0, 1):
            parts = [identities.get(who, (None, None))[side] for who in _TAIFEX_IDENTITIES]
            sums.append(sum(parts) if all(p is not None for p in parts) else None)  # type: ignore[arg-type]
        out[date] = {f"{prefix}_inst_long_oi": sums[0], f"{prefix}_inst_short_oi": sums[1]}
    return out


_TAIFEX_REPORT_REQUIRED = ["交易日期", "契約", "到期月份(週別)", "未沖銷契約數", "交易時段"]


def prepare_taifex_market_oi(
    df: pd.DataFrame, commodity_id: str, prefix: str
) -> dict[dt.date, dict[str, int]]:
    """把期交所「期貨每日交易行情」CSV 轉成 {date: {prefix_market_oi}}（全市場未平倉，口）。

    只加總 `契約 == commodity_id`、`交易時段 == 一般`、到期月份不含 `/`（排除價差）的列的
    未沖銷契約數；週契約（如 202611W4）也算。盤後列與價差列沒有未平倉，不算。
    沒有任何有效列的日期不出現；只有表頭（休市）→ 空 dict。
    表頭或日期認不得丟 DataUnavailableError。
    """
    df = df.rename(columns=lambda c: str(c).strip())
    missing = [c for c in _TAIFEX_REPORT_REQUIRED if c not in df.columns]
    if missing:
        raise DataUnavailableError(f"期交所行情 CSV 表頭缺少欄位：{'、'.join(missing)}")

    out: dict[dt.date, dict[str, int]] = {}
    key = f"{prefix}_market_oi"
    for _, row in df.iterrows():
        if str(row["契約"]).strip() != commodity_id:
            continue
        if str(row["交易時段"]).strip() != "一般" or "/" in str(row["到期月份(週別)"]):
            continue
        oi = _clean_int(row["未沖銷契約數"])
        if oi is None:
            continue
        date = _parse_date_any(str(row["交易日期"]))
        if date is None:
            raise DataUnavailableError(f"期交所行情 CSV 日期無法解析：{row['交易日期']!r}")
        day = out.setdefault(date, {key: 0})
        day[key] += oi
    return out


_TAIFEX_PC_DATE_COL = "日期"
_TAIFEX_PC_OI_RATIO_COL = "買賣權未平倉量比率%"


def prepare_taifex_pc_ratio(df: pd.DataFrame) -> dict[dt.date, dict[str, float]]:
    """把期交所臺指選擇權 Put/Call 比 CSV 轉成 {date: {"txo_pc_oi_ratio": 小數}}。

    只取未平倉 P/C 比，百分比轉小數（52.61 → 0.5261）。比率解析不出來（`-`、空白）的日期
    不出現；只有表頭（休市）→ 空 dict。表頭缺欄或日期認不得丟 DataUnavailableError。
    """
    df = df.rename(columns=lambda c: str(c).strip())
    missing = [c for c in (_TAIFEX_PC_DATE_COL, _TAIFEX_PC_OI_RATIO_COL) if c not in df.columns]
    if missing:
        raise DataUnavailableError(f"期交所 Put/Call 比 CSV 表頭缺少欄位：{'、'.join(missing)}")

    out: dict[dt.date, dict[str, float]] = {}
    for _, row in df.iterrows():
        ratio = _clean_number(row[_TAIFEX_PC_OI_RATIO_COL])
        if ratio is None:
            continue
        date = _parse_date_any(str(row[_TAIFEX_PC_DATE_COL]))
        if date is None:
            raise DataUnavailableError(
                f"期交所 Put/Call 比 CSV 日期無法解析：{row[_TAIFEX_PC_DATE_COL]!r}"
            )
        out[date] = {"txo_pc_oi_ratio": round(ratio / 100, 4)}
    return out


# ---------------------------------------------------------------------------
# ETF 規模（TWSE MIS all_etf.txt）
# ---------------------------------------------------------------------------

_NAV_QUANT = Decimal("0.0001")
_AUM_QUANT = Decimal("0.01")
_HUNDRED_MILLION = Decimal(100_000_000)


def _positive_decimal(value: object) -> Decimal | None:
    """MIS 的數值（number 或字串，可能是 '-'、空字串）轉成正的 Decimal；不合理回 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        return None
    return out if out.is_finite() and out > 0 else None


def prepare_mis_etf_rows(
    entries: list[dict], symbols: list[str], trade_date: dt.date
) -> tuple[list[dict], dict[str, str]]:
    """從 MIS 快照挑出清單內的 ETF，轉成 etf_daily 的 units / nav / aum_100m。

    規模口徑同 e添富：已發行單位數 × 前一營業日淨值 ÷ 1e8（億元，四捨五入到 0.01）。
    資料日期 `i` 不是 trade_date 的不寫（休市日手動跑、快照已換日）。

    Returns:
        (rows, problems)：rows 依 symbols 順序；problems 為 {代號: 沒寫入的原因}。
    """
    by_symbol = {str(e.get("a", "")).strip(): e for e in entries}
    expected = trade_date.strftime("%Y%m%d")
    rows: list[dict] = []
    problems: dict[str, str] = {}
    for symbol in symbols:
        entry = by_symbol.get(symbol)
        if entry is None:
            problems[symbol] = "MIS 沒有此代號"
            continue
        data_date = str(entry.get("i", "")).strip()
        if data_date != expected:
            problems[symbol] = f"MIS 資料日期 {data_date or '（空）'} 不是 {expected}"
            continue
        units = _positive_decimal(entry.get("c"))
        nav = _positive_decimal(entry.get("h"))
        if units is None or nav is None or units != units.to_integral_value():
            problems[symbol] = f"單位數或淨值無效（c={entry.get('c')!r}、h={entry.get('h')!r}）"
            continue
        rows.append({
            "symbol": symbol,
            "trade_date": trade_date,
            "units": int(units),
            "nav": nav.quantize(_NAV_QUANT, rounding=ROUND_HALF_UP),
            "aum_100m": (units * nav / _HUNDRED_MILLION).quantize(_AUM_QUANT, rounding=ROUND_HALF_UP),
        })
    return rows, problems


_MONTH_ABBR = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def resolve_month_labels(labels: list[str], today: dt.date) -> list[tuple[int, int]]:
    """把 e添富月規模的英文月份標籤（依時間由舊到新、沒有年份）對應成 (year, month)。

    最後一個標籤 = 從 today 所在月份往前找、第一個名稱相符的月份；其餘逐一往前一個月，
    名稱不符（標籤不連續或不認得）→ ValueError，避免把數值掛到錯的月份。
    """
    if not labels:
        return []
    months = [(_MONTH_ABBR.index(label) + 1) if label in _MONTH_ABBR else None for label in labels]
    if None in months:
        raise ValueError(f"不認得的月份標籤：{labels}")
    year, month = today.year, today.month
    while month != months[-1]:
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    out = [(year, month)]
    for expected in reversed(months[:-1]):
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
        if month != expected:
            raise ValueError(f"月份標籤不連續：{labels}")
        out.append((year, month))
    return list(reversed(out))
