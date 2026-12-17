"""Unit tests: 官方外資持股整批來源（TWSE MI_QFIIS／TPEX insti/qfii）與 normalize。

daily 的外資持股比例原本逐檔打 MoneyDJ zcl，2026-12 起被限流（約 150 個請求就 429）。
MoneyDJ 的外資持股比例本來就是這兩張官方表的數字（2026-12-11 比對 271/271 相同），
改成各打 1 次整批表。

測試資料取自 2026-12-11 兩支端點的真實回應（截幾列），期望值是同日 DB 裡由 MoneyDJ
寫入的 foreign_holding_pct——兩邊必須完全相同，換來源才不會讓歷史斷層。
"""

from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest

from tests.conftest import FakeSession
from tw_stock_rawdata import sources
from tw_stock_rawdata.prepare import prepare_foreign_holding
from tw_stock_rawdata.sources import (
    DataUnavailableError,
    fetch_tpex_foreign_holding,
    fetch_twse_foreign_holding,
)

DEC11 = dt.date(2026, 12, 11)

TWSE_FIELDS = [
    "證券代號", "證券名稱", "國際證券編碼", "發行股數", "外資及陸資尚可投資股數",
    "全體外資及陸資持有股數", "外資及陸資尚可投資比率", "全體外資及陸資持股比率",
    "外資及陸資共用法令投資上限比率", "陸資法令投資上限比率", "與前日異動原因(註)",
    "最近一次上市公司申報外資及陸資持股異動日期",
]
TWSE_ROWS = [
    ["2330", "台積電", "TW0002330008", "25,932,364,970", "8,438,562,055", "17,493,802,915",
     32.54, 67.45, "100.00", "100.00", "", "115/11/27"],
    ["2317", "鴻海", "TW0002317005", "14,028,648,626", "8,484,898,309", "5,543,750,317",
     60.48, 39.51, "100.00", "100.00", "", "115/05/26"],
]
TPEX_FIELDS = [
    "排行", "代號", "名稱", "發行股數(A)", "僑外資及陸資尚可投資股數B=A*F-C",
    "僑外資及陸資持有股數(C)", "僑外資及陸資尚可投資比率(D=B/A)",
    "僑外資及陸資持股比率(E=C/A)", "法令投資上限比率(F)", "備註",
]
TPEX_ROWS = [
    ["31", "3105", "穩懋", "423,940,384", "238,139,394", "185,800,990", "56.17%", "43.82%",
     "100%", ""],
    ["58", "6488", "環球晶", "528,113,725", "367,233,713", "160,880,012", "69.54%", "30.46%",
     "100%", ""],
]


def _twse_payload(stat="OK", date="20261211", data=None):
    return {
        "stat": stat, "date": date, "selectType": "ALLBUT0999",
        "title": "115年12月11日 外資及陸資投資持股統計",
        "fields": TWSE_FIELDS, "data": TWSE_ROWS if data is None else data,
    }


def _tpex_payload(date="20261211", data=None):
    return {
        "stat": "ok", "date": date,
        "tables": [{
            "title": "櫃檯買賣股票僑外資及陸資持股比例排行表", "date": "115/12/11",
            "fields": TPEX_FIELDS, "data": TPEX_ROWS if data is None else data,
        }],
    }


# ---------------------------------------------------------------------------
# fetch_twse_foreign_holding
# ---------------------------------------------------------------------------


class TestFetchTwseForeignHolding:
    def test_requests_all_stocks_for_the_date(self) -> None:
        session = FakeSession(payload=_twse_payload())

        fetch_twse_foreign_holding(session, DEC11)

        url, params = session.calls[0]
        assert url == sources.TWSE_QFIIS_URL
        assert params == {"date": "20261211", "selectType": "ALLBUT0999", "response": "json"}

    def test_returns_table_with_source_fields(self) -> None:
        df = fetch_twse_foreign_holding(FakeSession(payload=_twse_payload()), DEC11)

        assert list(df.columns) == TWSE_FIELDS
        assert list(df["證券代號"]) == ["2330", "2317"]

    def test_not_yet_published_raises_without_retry(self) -> None:
        """收盤後到公布前查當天，TWSE 回 stat 錯誤訊息——是「沒資料」不是偶發錯誤，不重試。"""
        session = FakeSession(payload={"stat": "查詢日期大於可查詢最大日期，請重新查詢!"})

        with pytest.raises(DataUnavailableError, match="查詢日期大於"):
            fetch_twse_foreign_holding(session, DEC11)
        assert len(session.calls) == 1

    def test_holiday_with_empty_data_raises(self) -> None:
        """休市日 TWSE 回 stat OK 但 0 列，不能當成「全部個股都沒有外資」。"""
        session = FakeSession(payload=_twse_payload(date="20261213", data=[]))

        with pytest.raises(DataUnavailableError):
            fetch_twse_foreign_holding(session, dt.date(2026, 12, 13))

    def test_other_date_in_response_raises(self) -> None:
        """回應的資料日期不是查詢日就不能用：寫進去會是別天的外資持股，而且看不出來。"""
        session = FakeSession(payload=_twse_payload(date="20261210"))

        with pytest.raises(DataUnavailableError, match="2026-12-10"):
            fetch_twse_foreign_holding(session, DEC11)


# ---------------------------------------------------------------------------
# fetch_tpex_foreign_holding
# ---------------------------------------------------------------------------


class TestFetchTpexForeignHolding:
    def test_requests_with_roc_date(self) -> None:
        session = FakeSession(payload=_tpex_payload())

        fetch_tpex_foreign_holding(session, DEC11)

        url, params = session.calls[0]
        assert url == sources.TPEX_QFII_V2_URL
        assert params == {"date": "115/12/11", "response": "json"}

    def test_returns_table_with_source_fields(self) -> None:
        df = fetch_tpex_foreign_holding(FakeSession(payload=_tpex_payload()), DEC11)

        assert list(df.columns) == TPEX_FIELDS
        assert list(df["代號"]) == ["3105", "6488"]

    def test_empty_table_raises(self) -> None:
        """休市日與尚未公布時 TPEX 都回 stat ok＋空表。"""
        session = FakeSession(payload=_tpex_payload(data=[]))

        with pytest.raises(DataUnavailableError):
            fetch_tpex_foreign_holding(session, DEC11)

    def test_other_date_in_response_raises(self) -> None:
        session = FakeSession(payload=_tpex_payload(date="20261210"))

        with pytest.raises(DataUnavailableError, match="2026-12-10"):
            fetch_tpex_foreign_holding(session, DEC11)


# ---------------------------------------------------------------------------
# prepare_foreign_holding
# ---------------------------------------------------------------------------


def _rows(df: pd.DataFrame) -> dict[str, tuple]:
    return {
        r.symbol: (r.foreign_holding_pct, r.issued_shares) for r in df.itertuples(index=False)
    }


class TestPrepareForeignHolding:
    def test_twse_matches_values_moneydj_wrote(self) -> None:
        """TWSE 比例是數字（67.45 代表 67.45%）。期望值＝同日 DB 由 MoneyDJ 寫入的值。"""
        df = prepare_foreign_holding(pd.DataFrame(TWSE_ROWS, columns=TWSE_FIELDS))

        assert _rows(df) == {
            "2330": (0.6745, 25_932_364_970),
            "2317": (0.3951, 14_028_648_626),
        }

    def test_tpex_matches_values_moneydj_wrote(self) -> None:
        """TPEX 比例是帶 % 的字串。"""
        df = prepare_foreign_holding(pd.DataFrame(TPEX_ROWS, columns=TPEX_FIELDS))

        assert _rows(df) == {
            "3105": (0.4382, 423_940_384),
            "6488": (0.3046, 528_113_725),
        }

    def test_columns_are_located_by_name_not_position(self) -> None:
        """欄位順序變動時不能錯拿「尚可投資比率」當持股比率——兩者數量級相同，錯了看不出來。"""
        shuffled = pd.DataFrame(TWSE_ROWS, columns=TWSE_FIELDS)
        shuffled = shuffled[list(reversed(TWSE_FIELDS))]

        assert _rows(prepare_foreign_holding(shuffled))["2330"] == (0.6745, 25_932_364_970)

    def test_rounds_to_storage_precision(self) -> None:
        """DB 欄位是 NUMERIC(8,4)；67.56 / 100 在浮點數是 0.6756000000000001。"""
        row = list(TWSE_ROWS[0])
        row[7] = 67.56

        df = prepare_foreign_holding(pd.DataFrame([row], columns=TWSE_FIELDS))

        assert df.loc[0, "foreign_holding_pct"] == 0.6756

    def test_unparseable_pct_is_none_but_shares_kept(self) -> None:
        row = list(TPEX_ROWS[0])
        row[7] = "--"

        df = prepare_foreign_holding(pd.DataFrame([row], columns=TPEX_FIELDS))

        assert _rows(df) == {"3105": (None, 423_940_384)}

    def test_missing_pct_column_raises(self) -> None:
        df = pd.DataFrame(TWSE_ROWS, columns=TWSE_FIELDS).drop(columns=["全體外資及陸資持股比率"])

        with pytest.raises(DataUnavailableError, match="持股比率"):
            prepare_foreign_holding(df)
