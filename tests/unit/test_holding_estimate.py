"""Unit tests: daily 投信／法人持股比例的累加估算。

MoneyDJ 持股頁逐檔請求約 150 個就 429，daily 272 檔必定被切斷。投信、自營的「估計持股」
本來就是 MoneyDJ 用「前一天＋當天買賣超」推出來的（另有不定期校正），daily 改成自己累加：

    投信 = 起點投信 + Σ投信買賣超 × 1000 ÷ 發行股數（下限 0）
    自營 = 起點法人 − 起點外資 − 起點投信 + Σ自營買賣超 × 1000 ÷ 發行股數（下限 0）
    法人 = 當天官方外資 + 投信 + 自營

起點＝D 之前最近一筆三欄都有值的列；起點之後到 D 之前的買賣超一併加進來，前幾天是
NULL（被限流、官方表抓失敗）也能自己接上。
"""

from __future__ import annotations

import datetime as dt

from tests.conftest import FakeCursor, install_fake_pool
from tw_stock_rawdata import db_utils
from tw_stock_rawdata.db_utils import HoldingBase

URL = "postgres://x"
DEC11 = dt.date(2026, 12, 11)
DEC17 = dt.date(2026, 12, 17)


# ---------------------------------------------------------------------------
# db_utils.load_holding_pct_base
# ---------------------------------------------------------------------------


class TestLoadHoldingPctBase:
    def _load(self, monkeypatch, rows):
        cur = FakeCursor(fetchall_rows=rows)
        install_fake_pool(monkeypatch, db_utils, cur)
        result = db_utils.load_holding_pct_base(URL, DEC17)
        return result, cur.executed[0]

    def test_returns_base_and_net_sums_per_symbol(self, monkeypatch) -> None:
        from decimal import Decimal

        result, _ = self._load(monkeypatch, [
            ("2330", DEC11, Decimal("0.6745"), Decimal("0.7320"), Decimal("0.0403"), -3045, 910),
        ])

        assert result == {
            "2330": HoldingBase(DEC11, 0.6745, 0.7320, 0.0403, -3045, 910),
        }

    def test_base_is_latest_row_before_date_with_all_three_values(self, monkeypatch) -> None:
        """起點只看 D 之前、三欄都有值的列：當天的列是要寫的對象，半套的列不能當起點。"""
        _, (sql, params) = self._load(monkeypatch, [])

        assert "trade_date < %(date)s" in sql
        for col in ("foreign_holding_pct", "insti_holding_pct", "trust_holding_pct"):
            assert f"{col} IS NOT NULL" in sql
        assert "ORDER BY symbol, trade_date DESC" in sql
        assert params["date"] == DEC17

    def test_lookback_is_bounded(self, monkeypatch) -> None:
        """太久以前的起點不用：累加越久誤差越大，交給輪流校正補值。"""
        _, (sql, params) = self._load(monkeypatch, [])

        assert "trade_date >= %(since)s" in sql
        assert params["since"] == DEC17 - dt.timedelta(days=30)

    def test_nets_are_summed_strictly_between_base_and_date(self, monkeypatch) -> None:
        _, (sql, _) = self._load(monkeypatch, [])

        assert "r.trade_date > b.base_date" in sql
        assert "r.trade_date < %(date)s" in sql

    def test_symbol_with_missing_net_in_between_is_excluded(self, monkeypatch) -> None:
        """中間任一天買賣超是 NULL 就加不出來，該檔不給起點（寫 NULL，等校正）。"""
        _, (sql, _) = self._load(monkeypatch, [])

        having = sql.split("HAVING", 1)[1]
        assert "COUNT(r.trade_date) = COUNT(r.trust_net)" in having
        assert "COUNT(r.trade_date) = COUNT(r.dealer_net)" in having

    def test_no_rows_in_between_sums_to_zero(self, monkeypatch) -> None:
        """起點就是前一個交易日時中間沒有列：SUM 是 NULL，要當 0。"""
        _, (sql, _) = self._load(monkeypatch, [])

        assert "COALESCE(SUM(r.trust_net), 0)" in sql
        assert "COALESCE(SUM(r.dealer_net), 0)" in sql
