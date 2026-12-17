"""Unit tests: 一次性回補 tools/backfill_market_nulls.py 的組間限流處理。"""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from pathlib import Path

import pytest

from tw_stock_rawdata.sources import DataUnavailableError

_PATH = Path(__file__).resolve().parents[2] / "tools" / "backfill_market_nulls.py"
_spec = importlib.util.spec_from_file_location("backfill_market_nulls", _PATH)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

DATES = [dt.date(2026, 3, d) for d in (2, 3, 4, 5, 6)]


def _null_rows() -> dict[dt.date, dict]:
    """foreign_net 與當沖 6 欄全是 NULL、txf 有值的列。"""
    return {
        d: {"trade_date": d, **{c: None for c in script.FOREIGN_NET_COLS + script.DAY_TRADE_COLS},
            **{c: 1 for c in script.TXF_COLS}}
        for d in DATES
    }


@pytest.fixture
def wiring(monkeypatch):
    calls: dict = {"day_trade": [], "txf": 0}
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@dev-host:5432/twstock")
    # 不讀本機 .env：load_dotenv 寫進 os.environ 的變數 monkeypatch 不會還原，會漏到後面的測試。
    monkeypatch.setattr(script, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(script, "load_rows", lambda url, s, e: _null_rows())
    monkeypatch.setattr(script, "build_session", lambda **k: None)
    monkeypatch.setattr(script, "close_pool", lambda: None)
    monkeypatch.setattr(script, "upsert_market_daily", lambda url, d, v: None)
    monkeypatch.setattr(script, "update_market_day_trade_batch", lambda url, u: len(u))

    def rate_limited(session, d):  # noqa: ANN001 - 測試替身
        raise DataUnavailableError("很抱歉，沒有符合條件的資料!")

    def day_trade(session, d):  # noqa: ANN001 - 測試替身
        calls["day_trade"].append(d)
        return {c: 0 for c in script.DAY_TRADE_COLS}

    def run_txf(database_url, rows, apply):  # noqa: ANN001 - 測試替身
        calls["txf"] += 1

    monkeypatch.setattr(script, "_fetch_foreign_net", rate_limited)
    monkeypatch.setattr(script, "fetch_twse_day_trade", day_trade)
    monkeypatch.setattr(script, "run_txf", run_txf)
    monkeypatch.setattr(sys, "argv", ["x", "--apply", "--min-interval", "0"])
    return calls


def test_twse_rate_limit_skips_later_twse_groups(wiring, capsys) -> None:
    """限流以 IP 計：foreign-net 被擋下後，day-trade 不可馬上再打 TWSE；txf 走 FinMind 照跑。"""
    script.main()

    assert wiring["day_trade"] == []
    assert wiring["txf"] == 1
    assert "[day-trade] 略過" in capsys.readouterr().out


def test_without_rate_limit_all_groups_run(wiring, monkeypatch) -> None:
    monkeypatch.setattr(script, "_fetch_foreign_net", lambda s, d: {"foreign_net": 1})

    script.main()

    assert wiring["day_trade"] == DATES
    assert wiring["txf"] == 1
