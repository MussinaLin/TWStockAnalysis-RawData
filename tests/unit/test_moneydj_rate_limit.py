"""Unit tests: MoneyDJ 限流對策（無網路）。

根因（2026-12-14 起）：concords.moneydj.com 對同 IP 高頻請求回 HTTP 429。daily 逐檔抓
外資／法人持股佔比，272 檔連續發送、不間隔也不重試 → 約 140～240 檔後全數 429，名單尾段
三欄寫成 NULL，且事後沒有任何路徑會補回。對策兩層：
- MoneyDJ host 加最小請求間隔，從源頭避免觸發（同 www.twse.com.tw 的做法）；
- 持股佔比 fetch 遇 429 等暫時性錯誤以 per-symbol 短窗口重試（同 fetch_moneydj_margin）。
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
import requests

from tests.conftest import FakeResponse, FakeSession
from tw_stock_rawdata import sources
from tw_stock_rawdata.sources import PER_SYMBOL_RETRY_ATTEMPTS

MONEYDJ_ZCL = "https://concords.moneydj.com/z/zc/zcl/zcl.djhtm"
MONEYDJ_ZCN = "https://concords.moneydj.com/z/zc/zcn/zcn.djhtm"
TWSE_WWW = "https://www.twse.com.tw/fund/T86"

# 真實擷取的 zcl 頁面（2330、2025-07-01 ~ 2025-07-31，cp950/big5 編碼）。
_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "moneydj_zcl_2330_202507.html"


def _too_many_requests() -> FakeResponse:
    return FakeResponse(
        status_error=requests.HTTPError(
            f"429 Client Error: Too Many Requests for url: {MONEYDJ_ZCL}"
        )
    )


# ---------------------------------------------------------------------------
# pacing：MoneyDJ host 的最小請求間隔
# ---------------------------------------------------------------------------


def test_build_session_paces_moneydj_with_default_interval(monkeypatch):
    monkeypatch.delenv("MONEYDJ_MIN_INTERVAL", raising=False)

    session = sources.build_session()

    paced = session.get_adapter(MONEYDJ_ZCL)
    assert isinstance(paced, sources._MinIntervalAdapter)
    assert paced._min_interval == 0.5
    # 持股（zcl）與融資融券（zcn）同一個 host，共用同一個間隔
    assert session.get_adapter(MONEYDJ_ZCN) is paced


def test_moneydj_interval_overridable_by_env(monkeypatch):
    monkeypatch.setenv("MONEYDJ_MIN_INTERVAL", "1.5")

    session = sources.build_session()

    assert session.get_adapter(MONEYDJ_ZCL)._min_interval == 1.5


def test_moneydj_invalid_env_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("MONEYDJ_MIN_INTERVAL", "not-a-number")

    session = sources.build_session()

    assert session.get_adapter(MONEYDJ_ZCL)._min_interval == 0.5


def test_moneydj_and_twse_are_paced_independently(monkeypatch):
    """兩個 host 若共用一個 adapter，打 TWSE 也要等 MoneyDJ 的間隔（反之亦然）。"""
    monkeypatch.delenv("MONEYDJ_MIN_INTERVAL", raising=False)

    session = sources.build_session(min_interval=1.0)

    twse = session.get_adapter(TWSE_WWW)
    moneydj = session.get_adapter(MONEYDJ_ZCL)
    assert twse is not moneydj
    assert twse._min_interval == 1.0
    assert moneydj._min_interval == 0.5


# ---------------------------------------------------------------------------
# retry：持股佔比 fetch 遇 429 以短窗口重試
# ---------------------------------------------------------------------------


@pytest.fixture
def _no_sleep(monkeypatch):
    monkeypatch.setattr(sources.time, "sleep", lambda *_: None)


@pytest.mark.usefixtures("_no_sleep")
def test_fetch_holding_pct_recovers_after_429():
    html = _FIXTURE.read_bytes().decode("cp950")
    session = FakeSession(responses=[_too_many_requests(), FakeResponse(text=html)])

    raw = sources.fetch_moneydj_holding_pct(
        session, "2330", dt.date(2025, 7, 1), dt.date(2025, 7, 31)
    )

    assert len(session.calls) == 2
    assert not raw.empty


@pytest.mark.usefixtures("_no_sleep")
def test_fetch_holding_pct_gives_up_after_short_window_on_persistent_429():
    """per-symbol，必須用短窗口：長窗口會讓持續限流乘上數百檔 stall。"""
    session = FakeSession(responses=[_too_many_requests()])

    with pytest.raises(requests.HTTPError):
        sources.fetch_moneydj_holding_pct(
            session, "6770", dt.date(2026, 12, 16), dt.date(2026, 12, 16)
        )

    assert len(session.calls) == PER_SYMBOL_RETRY_ATTEMPTS


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
