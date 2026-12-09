"""Unit tests: 期交所臺指選擇權 Put/Call 比（pcRatioDown）的抓取與解析。

- 一次最多查一個月，超過回「日期時間錯誤」alert（HTTP 200 + HTML）。
- 休市日回只有表頭的 CSV（不是 alert）。
- 每列比表頭多一個尾逗號，讀檔沒設 index_col=False 會整列錯位。
- 比率是百分比（52.61），存小數（0.5261）。

fixture 是 2026-12-09 實抓的 2026/11/09 ~ 2026/12/09 原檔（cp950，23 個交易日）。
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pandas as pd
import pytest

from tw_stock_rawdata import sources
from tw_stock_rawdata.prepare import prepare_taifex_pc_ratio
from tw_stock_rawdata.sources import DataUnavailableError, fetch_taifex_pc_ratio

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PC_CSV = (FIXTURES / "taifex_pcratio_20261109_20261209.csv").read_bytes()
HEADER_ONLY = PC_CSV.split(b"\r\n", 1)[0] + b"\r\n"
START, END = dt.date(2026, 11, 9), dt.date(2026, 12, 9)
OI_COL = "買賣權未平倉量比率%"


def _alert_page(message: str) -> bytes:
    return (
        '<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.01//EN">\n<html><head></head>'
        f'<body><script>\n\talert("{message}");\n</script></body></html>\n'
    ).encode("utf-8")


class _Resp:
    def __init__(self, content: bytes) -> None:
        self.content = content

    def raise_for_status(self) -> None:
        return None


class _PostSession:
    def __init__(self, content: bytes) -> None:
        self._content = content
        self.calls: list[tuple[str, dict]] = []

    def post(self, url, data=None, timeout=None, **kwargs):
        self.calls.append((url, dict(data or {})))
        return _Resp(self._content)


def _df(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows, dtype=str)


# ---------------------------------------------------------------------------
# 抓取
# ---------------------------------------------------------------------------


def test_fetch_posts_form() -> None:
    session = _PostSession(PC_CSV)
    fetch_taifex_pc_ratio(session, START, END)
    assert session.calls == [(
        sources.TAIFEX_PC_RATIO_DOWN_URL,
        {"down_type": "", "queryStartDate": "2026/11/09", "queryEndDate": "2026/12/09"},
    )]


def test_fetch_columns_not_shifted_by_trailing_comma() -> None:
    df = fetch_taifex_pc_ratio(_PostSession(PC_CSV), START, END)
    assert len(df) == 23
    assert df["日期"].iloc[0] == "2026/12/09"
    assert df[OI_COL].iloc[0] == "52.61"
    assert df["買賣權成交量比率%"].iloc[0] == "90.92"


def test_fetch_range_alert_explains_one_month_limit() -> None:
    session = _PostSession(_alert_page("日期時間錯誤 DateTime error"))
    with pytest.raises(DataUnavailableError, match="一個月"):
        fetch_taifex_pc_ratio(session, dt.date(2026, 11, 1), dt.date(2026, 12, 2))


def test_fetch_header_only_returns_empty() -> None:
    df = fetch_taifex_pc_ratio(_PostSession(HEADER_ONLY), END, END)
    assert df.empty


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------


def test_prepare_fixture() -> None:
    out = prepare_taifex_pc_ratio(fetch_taifex_pc_ratio(_PostSession(PC_CSV), START, END))
    assert len(out) == 23
    assert out[dt.date(2026, 12, 9)] == {"txo_pc_oi_ratio": 0.5261}
    assert out[dt.date(2026, 12, 8)] == {"txo_pc_oi_ratio": 0.5057}
    assert out[dt.date(2026, 11, 9)] == {"txo_pc_oi_ratio": 0.5119}


def test_prepare_empty_df_is_empty_dict() -> None:
    df = fetch_taifex_pc_ratio(_PostSession(HEADER_ONLY), END, END)
    assert prepare_taifex_pc_ratio(df) == {}


def test_prepare_missing_column_raises() -> None:
    with pytest.raises(DataUnavailableError, match=OI_COL):
        prepare_taifex_pc_ratio(_df([{"日期": "2026/12/09", "買賣權成交量比率%": "90.92"}]))


def test_prepare_unparseable_ratio_skips_day() -> None:
    out = prepare_taifex_pc_ratio(_df([
        {"日期": "2026/12/09", OI_COL: "-"},
        {"日期": "2026/12/08", OI_COL: "50.57"},
    ]))
    assert out == {dt.date(2026, 12, 8): {"txo_pc_oi_ratio": 0.5057}}


def test_prepare_unparseable_date_raises() -> None:
    with pytest.raises(DataUnavailableError, match="abc"):
        prepare_taifex_pc_ratio(_df([{"日期": "abc", OI_COL: "50.57"}]))
