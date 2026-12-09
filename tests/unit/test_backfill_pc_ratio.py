"""Unit tests: 一次性回補 tools/backfill_pc_ratio.py。

期交所 Put/Call 比一次最多查一個月，按日曆月切段；只寫 market_daily 已有的日期（不 INSERT）。
"""

from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from tw_stock_rawdata.sources import DataUnavailableError

_PATH = Path(__file__).resolve().parents[2] / "tools" / "backfill_pc_ratio.py"
_spec = importlib.util.spec_from_file_location("backfill_pc_ratio", _PATH)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

D1, D2, D3 = date(2026, 10, 30), date(2026, 11, 2), date(2026, 11, 3)


def test_collect_updates_only_db_dates() -> None:
    fetched = {D1: {"txo_pc_oi_ratio": 0.5}, D3: {"txo_pc_oi_ratio": 0.6}}
    updates, missing, extra = script.collect_updates([D1, D2], fetched)
    assert updates == [(D1, {"txo_pc_oi_ratio": 0.5})]
    assert missing == [D2]
    assert extra == [D3]


@pytest.fixture
def main_env(monkeypatch):
    """main() 的外部依賴全換掉；回傳記錄 fetch 區間與寫入的 dict。"""
    rec = {"fetch": [], "writes": []}
    monkeypatch.setattr(script, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@example.invalid:5432/db")
    monkeypatch.setattr("sys.argv", ["backfill_pc_ratio.py"])
    monkeypatch.setattr(script, "load_missing_market_columns", lambda url, cols: [])
    monkeypatch.setattr(script, "load_market_dates_in_range", lambda url, s, e: {D1, D2})
    monkeypatch.setattr(script, "build_session", lambda: None)
    monkeypatch.setattr(script, "close_pool", lambda: None)

    def fake_fetch(session, start, end):
        rec["fetch"].append((start, end))
        rows = [{"日期": d.strftime("%Y/%m/%d"), "買賣權未平倉量比率%": "52.61"}
                for d in (D1, D2) if start <= d <= end]
        return pd.DataFrame(rows, columns=["日期", "買賣權未平倉量比率%"])

    monkeypatch.setattr(script, "fetch_taifex_pc_ratio", fake_fetch)

    def fake_write(url, updates):
        rec["writes"].append(list(updates))
        return len(updates)

    monkeypatch.setattr(script, "update_market_pc_ratio_batch", fake_write)
    return rec


def test_main_stops_before_fetching_when_column_missing(monkeypatch, main_env) -> None:
    """還沒跑過新版 init_schema 的 DB：模擬不能假綠燈、--apply 不能打完請求才炸。"""

    def boom(*a, **k):
        raise AssertionError("欄位不存在時不該讀 DB 日期或打期交所")

    monkeypatch.setattr(script, "load_missing_market_columns", lambda url, cols: ["txo_pc_oi_ratio"])
    monkeypatch.setattr(script, "load_market_dates_in_range", boom)
    monkeypatch.setattr(script, "build_session", boom)
    with pytest.raises(SystemExit, match="txo_pc_oi_ratio.*tw-stock-rawdata"):
        script.main()


def test_main_dry_run_does_not_write(main_env, capsys) -> None:
    script.main()
    assert main_env["fetch"] == [(D1, date(2026, 10, 31)), (date(2026, 11, 1), D2)]
    assert main_env["writes"] == []
    assert "模擬結束" in capsys.readouterr().out


def test_main_apply_writes_db_dates(monkeypatch, main_env) -> None:
    monkeypatch.setattr("sys.argv", ["backfill_pc_ratio.py", "--apply"])
    script.main()
    assert main_env["writes"] == [[(D1, {"txo_pc_oi_ratio": 0.5261}),
                                   (D2, {"txo_pc_oi_ratio": 0.5261})]]


def test_main_start_end_narrow_range(monkeypatch, main_env) -> None:
    monkeypatch.setattr(
        "sys.argv", ["backfill_pc_ratio.py", "--start", "2026-11-01", "--end", "2026-11-30"]
    )
    script.main()
    assert main_env["fetch"] == [(D2, D2)]  # 範圍從區間內第一個 DB 日期起算


def test_main_chunk_failure_continues(monkeypatch, main_env, capsys) -> None:
    calls = []

    def flaky(session, start, end):
        calls.append((start, end))
        if len(calls) == 1:
            raise DataUnavailableError("boom")
        return pd.DataFrame([{"日期": "2026/11/02", "買賣權未平倉量比率%": "52.61"}])

    monkeypatch.setattr(script, "fetch_taifex_pc_ratio", flaky)
    script.main()
    out = capsys.readouterr().out
    assert len(calls) == 2
    assert "2026-10-30 ~ 2026-10-31" in out
    assert "boom" in out
