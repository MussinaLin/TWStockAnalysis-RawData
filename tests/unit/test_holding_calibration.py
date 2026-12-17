"""Unit tests: daily 持股比例的輪流校正（`_calibrate_holding_pct`）。

daily 的投信／法人是累加估算，MoneyDJ 另有不定期校正（季後 20 號、月初）。每天只對約 1/5
的股票打 MoneyDJ，用一個請求取最近 21 天、覆寫成 MoneyDJ 的值——每檔每週校正一次，
遠低於 MoneyDJ 約 150 個請求的配額；漏掉一兩次（假日、429）也補得回來。
"""

from __future__ import annotations

import datetime as dt
import zlib

import pandas as pd
import pytest
import requests

from tw_stock_rawdata import run
from tw_stock_rawdata.config import AppConfig
from tw_stock_rawdata.sources import DataUnavailableError

CONFIG = AppConfig(database_url="postgres://x", use_db=True)
WED = dt.date(2026, 12, 16)   # weekday() == 2
SAT = dt.date(2026, 12, 19)

SYMBOLS = [
    "1303", "2330", "2317", "2454", "3008", "3105", "6488", "5347", "2603", "2882",
    "00981A", "4174", "6770", "7714", "8046", "9945",
]


def _holdings(symbols=SYMBOLS) -> pd.DataFrame:
    return pd.DataFrame([{"symbol": s, "name": "", "market_type": "twse"} for s in symbols])


def _group(date: dt.date) -> list[str]:
    return sorted(s for s in SYMBOLS if zlib.crc32(s.encode()) % 5 == date.weekday())


def _http_429() -> requests.HTTPError:
    resp = requests.Response()
    resp.status_code = 429
    return requests.HTTPError("429 Client Error: Too Many Requests", response=resp)


@pytest.fixture
def calibrate(monkeypatch):
    """換掉單檔回補，記錄呼叫；outcomes 可為個別代號安排例外或回傳列數。"""
    state: dict = {"calls": [], "outcomes": {}}

    def fake(session, database_url, symbol, start, end):  # noqa: ANN001 - 測試替身
        state["calls"].append((symbol, start, end))
        outcome = state["outcomes"].get(symbol, 3)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(run, "_backfill_holding_pct_symbol", fake)
    return state


def test_group_of_the_day_is_calibrated_over_last_21_days(calibrate) -> None:
    assert _group(WED), "測試代號裡至少要有一檔落在週三那組"

    run._calibrate_holding_pct(None, CONFIG, _holdings(), WED)

    assert calibrate["calls"] == [
        (s, WED - dt.timedelta(days=21), WED) for s in _group(WED)
    ]


def test_every_symbol_is_calibrated_once_a_week(calibrate) -> None:
    """週一到週五五組剛好不重疊、涵蓋全部股票。"""
    monday = WED - dt.timedelta(days=2)
    for offset in range(5):
        run._calibrate_holding_pct(None, CONFIG, _holdings(), monday + dt.timedelta(days=offset))

    called = [c[0] for c in calibrate["calls"]]
    assert sorted(called) == sorted(SYMBOLS)


def test_group_does_not_depend_on_the_rest_of_the_list(calibrate) -> None:
    """分組只看代號本身：DEV、PROD 啟用清單一時不同步（例如新增個股期間）時兩邊仍同一組。"""
    run._calibrate_holding_pct(None, CONFIG, _holdings(SYMBOLS[:3] + _group(WED)), WED)
    first = [c[0] for c in calibrate["calls"]]
    calibrate["calls"].clear()

    run._calibrate_holding_pct(None, CONFIG, _holdings(), WED)

    assert [c[0] for c in calibrate["calls"]] == first


def test_weekend_calibrates_nothing(calibrate) -> None:
    run._calibrate_holding_pct(None, CONFIG, _holdings(), SAT)

    assert calibrate["calls"] == []


def test_429_stops_the_round_and_reports_skipped(calibrate, capsys) -> None:
    """被限流後同一毫秒連打也全是 429——停下來，不要把剩下的請求全部浪費在封鎖期間。"""
    group = _group(WED)
    assert len(group) >= 2, "需要至少兩檔才看得出有沒有停下來"
    calibrate["outcomes"][group[0]] = _http_429()

    run._calibrate_holding_pct(None, CONFIG, _holdings(), WED)

    assert [c[0] for c in calibrate["calls"]] == [group[0]]
    out = capsys.readouterr().out
    assert "429" in out
    assert f"未執行 {len(group) - 1} 檔" in out


def test_other_failures_skip_only_that_symbol(calibrate, capsys) -> None:
    group = _group(WED)
    calibrate["outcomes"][group[0]] = DataUnavailableError("MoneyDJ 找不到法人持股表格")

    run._calibrate_holding_pct(None, CONFIG, _holdings(), WED)

    assert [c[0] for c in calibrate["calls"]] == group
    out = capsys.readouterr().out
    assert f"{group[0]} 持股比例校正失敗" in out
    assert "失敗 1 檔" in out


def test_summary_reports_rows_updated(calibrate, capsys) -> None:
    run._calibrate_holding_pct(None, CONFIG, _holdings(), WED)

    out = capsys.readouterr().out
    assert f"成功 {len(_group(WED))} 檔" in out
    assert f"更新 {3 * len(_group(WED))} 列" in out


def test_non_fetch_error_stops_the_round_without_raising(calibrate, capsys) -> None:
    """DB 錯誤等非抓取錯誤不可讓 daily 以 traceback 結束（排在後面的 ETF 規模才寫得到），
    且每檔都會再遇到同一個錯誤——停下來，不要把剩下的 MoneyDJ 請求白打。"""
    import psycopg

    group = _group(WED)
    assert len(group) >= 2, "需要至少兩檔才看得出有沒有停下來"
    calibrate["outcomes"][group[0]] = psycopg.OperationalError("connection refused")

    run._calibrate_holding_pct(None, CONFIG, _holdings(), WED)

    assert [c[0] for c in calibrate["calls"]] == [group[0]]
    out = capsys.readouterr().out
    assert f"{group[0]} 持股比例校正失敗" in out
    assert "connection refused" in out
    assert f"失敗 1 檔、未執行 {len(group) - 1} 檔" in out
