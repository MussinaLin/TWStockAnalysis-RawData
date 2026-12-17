"""Unit tests: 一次性回補 tools/backfill_vix_history.py 的模擬輸出。"""

from __future__ import annotations

import importlib.util
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

_PATH = Path(__file__).resolve().parents[2] / "tools" / "backfill_vix_history.py"
_spec = importlib.util.spec_from_file_location("backfill_vix_history", _PATH)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

D1, D2, D3 = date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 4)


def _run(monkeypatch, db: dict, src: dict) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@dev-host:5432/twstock")
    # 不讀本機 .env：load_dotenv 寫進 os.environ 的變數 monkeypatch 不會還原，會漏到後面的測試。
    monkeypatch.setattr(script, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(script, "load_market_vix", lambda url, s, e: dict(db))
    monkeypatch.setattr(script, "fetch_index_zone_vix", lambda s, e: dict(src))
    monkeypatch.setattr(sys, "argv", ["x", "--start", "2026-03-01", "--end", "2026-03-31"])
    script.main()


def test_repeat_warning_lists_only_dates_that_will_be_written(monkeypatch, capsys) -> None:
    """⚠ 同值清單掛在「將寫入」底下：不在 market_daily 的日期不會寫，不可列進去。"""
    v = Decimal("20.00")
    _run(monkeypatch, db={D1: Decimal("19.00"), D2: None}, src={D1: Decimal("19.00"), D2: v, D3: v})

    out = capsys.readouterr().out
    assert "與前一交易日同值、無法查證" not in out
    assert f"指數專區有、market_daily 沒有（不 INSERT）：{D3}" in out


def test_repeat_warning_lists_null_dates_with_same_value(monkeypatch, capsys) -> None:
    v = Decimal("20.00")
    _run(monkeypatch, db={D1: v, D2: None}, src={D1: v, D2: v})

    out = capsys.readouterr().out
    assert f"與前一交易日同值、無法查證：{D2}" in out
