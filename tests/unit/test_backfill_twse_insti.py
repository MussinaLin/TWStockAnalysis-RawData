"""Unit tests: 一次性回補 tools/backfill_twse_insti.py 的純函式。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pandas as pd

_PATH = Path(__file__).resolve().parents[2] / "tools" / "backfill_twse_insti.py"
_spec = importlib.util.spec_from_file_location("backfill_twse_insti", _PATH)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

_FIELDS = [
    "證券代號", "證券名稱",
    "外陸資買進股數(不含外資自營商)", "外陸資賣出股數(不含外資自營商)", "外陸資買賣超股數(不含外資自營商)",
    "外資自營商買進股數", "外資自營商賣出股數", "外資自營商買賣超股數",
    "投信買進股數", "投信賣出股數", "投信買賣超股數",
    "自營商買賣超股數",
    "自營商買進股數(自行買賣)", "自營商賣出股數(自行買賣)", "自營商買賣超股數(自行買賣)",
    "自營商買進股數(避險)", "自營商賣出股數(避險)", "自營商買賣超股數(避險)",
    "三大法人買賣超股數",
]


def test_t86_lots_uses_daily_conversion():
    raw = pd.DataFrame([[
        "00981A", "x", "0", "0", "-12,658,212", "0", "0", "0", "0", "0", "0", "34,808,814",
        "0", "0", "0", "0", "0", "0", "0",
    ]], columns=_FIELDS)

    # daily 用 `// 1000`：負數往下取整（-12658.212 → -12659）
    assert script.t86_lots(raw) == {"00981A": (-12659, 0, 34808, 22149)}


def test_diff_updates_only_changed_rows_and_keeps_old_on_none():
    on_db = {
        "2330": (100, 5, 0, 105),     # dealer 錯 → 更新
        "2317": (10, 1, 2, 13),       # 相同 → 不更新
        "6488": (7, 0, 0, 7),         # 不在 T86 → 不動
        "1514": (504, 0, 0, 504),     # T86 trust 缺值 → 保留舊值
    }
    t86 = {
        "2330": (100, 5, -3, 102),
        "2317": (10, 1, 2, 13),
        "1514": (504, None, -7, 497),
        "9999": (1, 1, 1, 3),         # DB 沒有 → 不 INSERT
    }

    updates, changed = script.diff_updates(on_db, t86)

    assert updates == [("1514", 504, 0, -7, 497), ("2330", 100, 5, -3, 102)]
    assert changed == {"foreign_net": 0, "trust_net": 0, "dealer_net": 2,
                       "institutional_investors_net": 2}
