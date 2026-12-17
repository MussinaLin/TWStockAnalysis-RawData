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


# ---------------------------------------------------------------------------
# run._estimate_holding_pct
# ---------------------------------------------------------------------------

# 2330 真實資料：12-10 的三欄（MoneyDJ）為起點，12-11 投信 +69 張、自營 −251 張、
# 官方外資 67.45%、發行股數 25,932,364,970 → MoneyDJ 12-11 的值是 0.7320 / 0.0403。
TSMC_BASE = HoldingBase(dt.date(2026, 12, 10), 0.6749, 0.7324, 0.0403, 0, 0)
TSMC_SHARES = 25_932_364_970


def _estimate(base=TSMC_BASE, trust_net=69, dealer_net=-251, foreign_pct=0.6745,
              shares=TSMC_SHARES):
    from tw_stock_rawdata import run

    return run._estimate_holding_pct(
        base, trust_net=trust_net, dealer_net=dealer_net, foreign_pct=foreign_pct,
        shares=shares,
    )


class TestEstimateHoldingPct:
    def test_reproduces_moneydj_for_a_normal_day(self) -> None:
        assert _estimate() == {
            "foreign_holding_pct": 0.6745,
            "insti_holding_pct": 0.7320,
            "trust_holding_pct": 0.0403,
        }

    def test_nets_since_base_are_added(self) -> None:
        """起點不是前一天時（中間幾天被寫成 NULL），中間那幾天的買賣超合計也要加進來。"""
        base = HoldingBase(dt.date(2026, 12, 4), 0.6756, 0.7330, 0.0400, 259_300, 0)

        result = _estimate(base=base, trust_net=0, dealer_net=0)

        # 0.0400 + 259,300 張 × 1000 ÷ 25,932,364,970 = 0.0400 + 0.0099991
        assert result["trust_holding_pct"] == 0.0500

    def test_dealer_part_comes_from_base_insti_minus_foreign_minus_trust(self) -> None:
        """法人 = 當天外資 + 投信 + 自營；自營的起點只能由起點三欄反推。"""
        base = HoldingBase(dt.date(2026, 12, 10), 0.5000, 0.6000, 0.0500, 0, 0)

        result = _estimate(base=base, trust_net=0, dealer_net=0, foreign_pct=0.5100)

        assert result["insti_holding_pct"] == 0.6100   # 0.51 + 0.05 + 0.05

    def test_trust_does_not_go_negative(self) -> None:
        """投信估計持股有下限 0：DEV 前一天投信 0、當天又賣超的 266 列，MoneyDJ 有 262 列仍是 0。"""
        base = HoldingBase(dt.date(2026, 12, 10), 0.5000, 0.5001, 0.0001, 0, 0)

        result = _estimate(base=base, trust_net=-1_000_000, dealer_net=0, foreign_pct=0.5000)

        assert result["trust_holding_pct"] == 0.0

    def test_negative_dealer_part_is_carried(self) -> None:
        """自營估計持股可以是負的（DEV 2026 有 18 檔、668 列，最低 −4.2pp），不可截成 0，
        否則這些股票的法人會被高估（2351 單日就差 0.19pp）。"""
        base = HoldingBase(dt.date(2026, 12, 10), 0.5000, 0.5100, 0.0200, 0, 0)  # 自營 −0.01

        result = _estimate(base=base, trust_net=0, dealer_net=0, foreign_pct=0.5000)

        assert result["insti_holding_pct"] == 0.5100

    def test_dealer_crossing_zero_is_floored_at_zero(self) -> None:
        """自營由正轉負時 MoneyDJ 多半截在 0（DEV：前一天 ≥ 0 卻會跨到負的 98 列有 69 列是 0；
        前一天 0 又賣超的 334 列有 297 列維持 0。例：7765 12-16 自營賣超 65 張仍是 0）。"""
        base = HoldingBase(dt.date(2026, 12, 10), 0.5000, 0.5300, 0.0200, 0, 0)  # 自營 +0.01

        result = _estimate(base=base, trust_net=0, dealer_net=-1_000_000, foreign_pct=0.5000)

        assert result["insti_holding_pct"] == 0.5200   # 0.50 + 0.02 + 0

    def test_negative_dealer_moves_up_with_buys(self) -> None:
        """已經是負的自營照買超往上（DEV 前一天為負且買超的 140 列，126 列照買超走）。"""
        base = HoldingBase(dt.date(2026, 12, 10), 0.5000, 0.5100, 0.0200, 0, 0)  # 自營 −0.01

        # 買超 129,661 張 ≈ 發行股數的 0.0050
        result = _estimate(base=base, trust_net=0, dealer_net=129_662, foreign_pct=0.5000)

        assert result["insti_holding_pct"] == 0.5150   # 0.50 + 0.02 − 0.005

    def test_negative_dealer_does_not_go_lower_on_sells(self) -> None:
        """已經是負的自營再賣超：DEV 224 列裡 115 列更負、102 列不變，沒有簡單規則能完全重現。
        採「下限 = min(前一天, 0)」：三種簡單規則（不設限／下限 0／此規則）用 DEV 2026-05～12
        一步預測與每週校正模擬比較，此規則誤差最小（自營一步 >0.1pp：115 列 vs 156／308 列）。"""
        base = HoldingBase(dt.date(2026, 12, 10), 0.5000, 0.5100, 0.0200, 0, 0)  # 自營 −0.01

        result = _estimate(base=base, trust_net=0, dealer_net=-129_662, foreign_pct=0.5000)

        assert result["insti_holding_pct"] == 0.5100

    def test_insti_does_not_fall_below_foreign(self) -> None:
        """MoneyDJ 的法人從不低於外資（DEV 2026 共 62,731 列，0 列例外；等於外資的 173 列投信全是 0）。"""
        base = HoldingBase(dt.date(2026, 12, 10), 0.5000, 0.5000, 0.0, 0, 0)

        result = _estimate(base=base, trust_net=0, dealer_net=-1_000_000, foreign_pct=0.5000)

        assert result["insti_holding_pct"] == 0.5000

    def test_no_base_keeps_foreign_only(self) -> None:
        """沒有起點（新股、30 天內沒有完整的列、中間買賣超缺漏）→ 投信與法人寫 NULL 等校正。"""
        assert _estimate(base=None) == {
            "foreign_holding_pct": 0.6745,
            "insti_holding_pct": None,
            "trust_holding_pct": None,
        }

    def test_missing_today_net_keeps_foreign_only(self) -> None:
        result = _estimate(trust_net=None)

        assert result["trust_holding_pct"] is None
        assert result["insti_holding_pct"] is None

    def test_nan_today_net_is_treated_as_missing(self) -> None:
        result = _estimate(dealer_net=float("nan"))

        assert result["trust_holding_pct"] is None

    def test_missing_shares_keeps_foreign_only(self) -> None:
        result = _estimate(shares=None)

        assert result["trust_holding_pct"] is None
        assert result["insti_holding_pct"] is None

    def test_missing_foreign_still_estimates_trust(self) -> None:
        """官方外資表抓失敗時法人算不出來（要用當天外資），投信照算。"""
        result = _estimate(foreign_pct=None)

        assert result == {
            "foreign_holding_pct": None,
            "insti_holding_pct": None,
            "trust_holding_pct": 0.0403,
        }
