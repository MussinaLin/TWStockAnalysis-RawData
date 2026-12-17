"""Unit tests: --backfill-holding-pct（回補 stock_daily_raw 的外資／法人／投信持股比例）。

每檔整段只打 1 次 MoneyDJ zcl，逐檔只 UPDATE 已存在的列、只寫這三欄。算得出來的欄
覆寫既有值（既有值可能是錯的）；算不出來的欄保留既有值，不以 NULL 覆寫；三欄都算不
出來的日期整列跳過。三欄值都沒變的列不 UPDATE（冪等、不送 no-op）。
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from types import SimpleNamespace

import pandas as pd
import pytest

from tests.conftest import FakeCursor, install_fake_pool
from tw_stock_rawdata import db_utils, run
from tw_stock_rawdata.sources import DataUnavailableError

JUL30 = dt.date(2025, 7, 30)
JUL31 = dt.date(2025, 7, 31)
CFG = SimpleNamespace(database_url="postgres://x")

HOLDING_COLS = ("foreign_holding_pct", "insti_holding_pct", "trust_holding_pct")


# ---------------------------------------------------------------------------
# db_utils.update_holding_pct_batch
# ---------------------------------------------------------------------------


def _set_clause(sql: str) -> str:
    return sql.split(" SET ", 1)[1].split(" FROM ", 1)[0]


def _where_clause(sql: str) -> str:
    return sql.split(" WHERE ", 1)[1]


class TestUpdateHoldingPctBatch:
    def test_empty_updates_returns_zero(self) -> None:
        assert db_utils.update_holding_pct_batch("postgres://x", []) == 0

    def test_updates_only_the_three_holding_columns(self, monkeypatch) -> None:
        """必須是 UPDATE 且只動這三欄：走 upsert 會 INSERT 出半套 row，多動欄位會蓋掉別的資料。"""
        cursor = FakeCursor(rowcounts=[1])
        install_fake_pool(monkeypatch, db_utils, cursor)

        db_utils.update_holding_pct_batch(
            "postgres://x", [("2330", JUL31, 0.7354, 0.7679, 0.0238)]
        )

        sql, params = cursor.executed[0]
        assert sql.startswith("UPDATE stock_daily_raw")
        assert "INSERT" not in sql
        assigned = re.findall(r"(\w+) = ", _set_clause(sql))
        assert assigned == list(HOLDING_COLS)
        assert params == ["2330", JUL31, 0.7354, 0.7679, 0.0238]

    def test_new_value_overwrites_and_missing_value_keeps_existing(self, monkeypatch) -> None:
        """算得出來就覆寫（既有值可能是錯的）；None 代表算不出來，保留既有值、不寫 NULL。"""
        cursor = FakeCursor(rowcounts=[1])
        install_fake_pool(monkeypatch, db_utils, cursor)

        db_utils.update_holding_pct_batch("postgres://x", [("2330", JUL31, 0.7354, None, None)])

        sql, params = cursor.executed[0]
        set_clause = _set_clause(sql)
        for col in HOLDING_COLS:
            assert f"{col} = COALESCE(v.{col}, t.{col})" in set_clause
        assert params == ["2330", JUL31, 0.7354, None, None]

    def test_rows_without_any_change_are_not_updated(self, monkeypatch) -> None:
        """冪等重跑不送 no-op UPDATE：三欄都 IS NOT DISTINCT 時該列不動。"""
        cursor = FakeCursor(rowcounts=[0])
        install_fake_pool(monkeypatch, db_utils, cursor)

        db_utils.update_holding_pct_batch(
            "postgres://x", [("2330", JUL31, 0.7354, 0.7679, 0.0238)]
        )

        where = _where_clause(cursor.executed[0][0])
        for col in HOLDING_COLS:
            assert f"t.{col} IS DISTINCT FROM COALESCE(v.{col}, t.{col})" in where

    def test_values_compared_at_storage_precision(self, monkeypatch) -> None:
        """prepare 給到小數 6 位、欄位只存 4 位：不先轉成欄位精度，同一個值每次都被當成有變。"""
        cursor = FakeCursor(rowcounts=[1])
        install_fake_pool(monkeypatch, db_utils, cursor)

        db_utils.update_holding_pct_batch(
            "postgres://x", [("2330", JUL31, 0.735412, 0.767901, 0.023812)]
        )

        sql = cursor.executed[0][0]
        assert (
            "(%s::varchar, %s::date, %s::numeric(8,4), %s::numeric(8,4), %s::numeric(8,4))"
            in sql
        )

    def test_chunks_to_stay_under_param_limit(self, monkeypatch) -> None:
        """一批一句（逐列 execute 是一列一次網路往返），超過 chunk 大小才分句。"""
        cursor = FakeCursor(rowcounts=[1000, 500])
        install_fake_pool(monkeypatch, db_utils, cursor)

        n_rows = db_utils._BATCH_UPDATE_CHUNK + 500
        updates = [(f"{i:05d}", JUL31, 0.5, 0.6, 0.01) for i in range(n_rows)]
        db_utils.update_holding_pct_batch("postgres://x", updates)

        assert len(cursor.executed) == 2
        assert len(cursor.executed[0][1]) == db_utils._BATCH_UPDATE_CHUNK * 5
        assert len(cursor.executed[1][1]) == 500 * 5

    def test_returns_total_rowcount_and_commits(self, monkeypatch) -> None:
        """不存在的 (symbol, trade_date) 與值沒變的列不計入 —— 由 UPDATE 的 rowcount 反映。"""
        cursor = FakeCursor(rowcounts=[1])
        conn = install_fake_pool(monkeypatch, db_utils, cursor)

        n = db_utils.update_holding_pct_batch(
            "postgres://x",
            [("2330", JUL31, 0.7354, 0.7679, 0.0238), ("9999", JUL31, 0.1, 0.2, 0.01)],
        )

        assert n == 1
        assert conn.committed is True


class TestLoadSymbolsInRange:
    def test_returns_sorted_distinct_symbols(self, monkeypatch) -> None:
        conn = install_fake_pool(
            monkeypatch, db_utils, fetchall_rows=[("2330",), ("1101",), ("2330",)]
        )

        symbols = db_utils.load_symbols_in_range("postgres://x", JUL30, JUL31)

        assert symbols == ["1101", "2330"]
        sql, params = conn.executed[0]
        assert "stock_daily_raw" in sql
        assert params == (JUL30, JUL31)


# ---------------------------------------------------------------------------
# _backfill_holding_pct_command
# ---------------------------------------------------------------------------


def _args(**overrides) -> argparse.Namespace:
    base = dict(
        date=None, backfill_start="2025-07-30", backfill_end="2025-07-31",
        backfill_stocks=None, backfill_holding_pct=True,
    )
    base.update(overrides)
    return argparse.Namespace(**base)


def _zcl_raw(*rows: tuple[str, str, str, str, str]) -> pd.DataFrame:
    """fetch_moneydj_holding_pct 的完整輸出形狀。

    每列給 (ROC 日期, 外資持股比例, 三大法人持股比例, 投信估計持股, 合計估計持股)，
    買賣超欄位填固定值。
    """
    n = len(rows)
    return pd.DataFrame({
        "date": [r[0] for r in rows],
        "foreign_net_lots": ["0"] * n,
        "trust_net_lots": ["0"] * n,
        "dealer_net_lots": ["0"] * n,
        "foreign_holding_pct": [r[1] for r in rows],
        "insti_holding_pct": [r[2] for r in rows],
        "trust_holding_lots": [r[3] for r in rows],
        "insti_holding_lots": [r[4] for r in rows],
    })


@pytest.fixture
def backfill(monkeypatch):
    """換掉 DB 與 MoneyDJ，只留指令流程與真實的 prepare／轉換。"""
    state: dict = {"symbols": ["2330"], "raw": {}, "fetched": [], "written": []}

    def fake_fetch(session, symbol, start, end):  # noqa: ANN001 - 測試替身
        state["fetched"].append((symbol, start, end))
        raw = state["raw"][symbol]
        if isinstance(raw, Exception):
            raise raw
        return raw

    monkeypatch.setattr(
        run, "load_symbols_in_range", lambda url, start, end: list(state["symbols"])
    )
    monkeypatch.setattr(run, "fetch_moneydj_holding_pct", fake_fetch)
    monkeypatch.setattr(
        run, "update_holding_pct_batch",
        lambda url, updates: (state["written"].append(list(updates)), len(updates))[1],
    )
    return state


def test_writes_all_three_holding_columns(backfill) -> None:
    backfill["raw"]["2330"] = _zcl_raw(
        ("114/07/31", "73.54%", "76.79%", "618021", "19916237"),
    )

    run._backfill_holding_pct_command(None, CFG, _args())

    assert backfill["fetched"] == [("2330", JUL30, JUL31)]
    assert backfill["written"] == [[("2330", JUL31, 0.7354, 0.7679, 0.0238)]]


def test_uncomputable_column_is_passed_as_none_and_others_still_written(backfill) -> None:
    """三大法人比例缺值 → 法人與投信（由它反推）算不出來，外資照寫；算不出來的欄交給
    DB 端保留既有值，不以 NULL 覆寫。"""
    backfill["raw"]["2330"] = _zcl_raw(
        ("114/07/31", "73.54%", "--", "618021", "19916237"),
    )

    run._backfill_holding_pct_command(None, CFG, _args())

    assert backfill["written"] == [[("2330", JUL31, 0.7354, None, None)]]


def test_dates_with_nothing_computable_are_skipped(backfill) -> None:
    backfill["raw"]["2330"] = _zcl_raw(
        ("114/07/31", "73.54%", "76.79%", "618021", "19916237"),
        ("114/07/30", "--", "--", "619314", "19907166"),
    )

    run._backfill_holding_pct_command(None, CFG, _args())

    assert backfill["written"] == [[("2330", JUL31, 0.7354, 0.7679, 0.0238)]]


def test_dates_outside_requested_range_are_not_written(backfill) -> None:
    """來源多給的日期不可順手寫進去——回補範圍以參數為準。"""
    backfill["raw"]["2330"] = _zcl_raw(
        ("114/08/01", "73.55%", "76.80%", "618000", "19916000"),
        ("114/07/31", "73.54%", "76.79%", "618021", "19916237"),
    )

    run._backfill_holding_pct_command(None, CFG, _args())

    assert backfill["written"] == [[("2330", JUL31, 0.7354, 0.7679, 0.0238)]]


def test_honours_backfill_stocks(backfill) -> None:
    backfill["symbols"] = ["2317", "2330"]
    backfill["raw"]["2317"] = _zcl_raw(("114/07/31", "5.00%", "10.00%", "25", "100"))

    run._backfill_holding_pct_command(None, CFG, _args(backfill_stocks="2317"))

    assert [f[0] for f in backfill["fetched"]] == ["2317"]
    assert backfill["written"] == [[("2317", JUL31, 0.05, 0.1, 0.025)]]


def test_moneydj_failure_skips_symbol_and_is_reported(backfill, capsys) -> None:
    """某檔失敗不中斷其他檔；收尾要列出失敗代號，操作者才知道要重跑哪幾檔。"""
    backfill["symbols"] = ["2317", "2330"]
    backfill["raw"]["2317"] = DataUnavailableError("MoneyDJ 找不到法人持股表格")
    backfill["raw"]["2330"] = _zcl_raw(
        ("114/07/31", "73.54%", "76.79%", "618021", "19916237"),
    )

    run._backfill_holding_pct_command(None, CFG, _args())

    assert backfill["written"] == [[("2330", JUL31, 0.7354, 0.7679, 0.0238)]]
    last_line = capsys.readouterr().out.strip().splitlines()[-1]
    assert "2317" in last_line


def test_no_rows_in_range_skips_moneydj_entirely(backfill) -> None:
    backfill["symbols"] = []

    run._backfill_holding_pct_command(None, CFG, _args())

    assert backfill["fetched"] == []


def test_requires_start_and_end(backfill) -> None:
    run._backfill_holding_pct_command(None, CFG, _args(backfill_end=None))

    assert backfill["fetched"] == []


def test_reversed_range_is_normalized(backfill) -> None:
    backfill["raw"]["2330"] = _zcl_raw(
        ("114/07/31", "73.54%", "76.79%", "618021", "19916237"),
    )

    run._backfill_holding_pct_command(
        None, CFG, _args(backfill_start="2025-07-31", backfill_end="2025-07-30")
    )

    assert backfill["fetched"] == [("2330", JUL30, JUL31)]


def test_date_is_ignored_with_warning(backfill, capsys) -> None:
    backfill["raw"]["2330"] = _zcl_raw(
        ("114/07/31", "73.54%", "76.79%", "618021", "19916237"),
    )

    run._backfill_holding_pct_command(None, CFG, _args(date="2025-07-31"))

    out = capsys.readouterr().out
    assert "警告" in out
    assert "--date" in out
    assert backfill["fetched"] == [("2330", JUL30, JUL31)]


def test_cli_flag_parses(monkeypatch) -> None:
    monkeypatch.setattr(sys, "argv", [
        "tw-stock-rawdata", "--backfill-holding-pct",
        "--backfill-start", "2024-01-02", "--backfill-end", "2026-09-14",
    ])

    assert run._parse_args().backfill_holding_pct is True


def test_old_flag_name_is_rejected(monkeypatch) -> None:
    """改名不留別名：舊名只回補投信一欄，名不符實。"""
    monkeypatch.setattr(sys, "argv", [
        "tw-stock-rawdata", "--backfill-trust-holding",
        "--backfill-start", "2024-01-02", "--backfill-end", "2026-09-14",
    ])

    with pytest.raises(SystemExit):
        run._parse_args()
