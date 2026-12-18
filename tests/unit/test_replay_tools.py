"""tools/replay 的離線冒煙測試。

用空的 tape 重放：每個 HTTP 請求都是 tape miss（ReplaySession 丟 ConnectionError），
不連網；DB 讀寫由 capture.py 攔掉，不連 DB。只驗證工具本身跑得起來、錯誤會被看見，
不驗證抓取結果。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CAPTURE = ROOT / "tools" / "replay" / "capture.py"
COMPARE = ROOT / "tools" / "replay" / "compare.py"


def _run_capture(tmp_path: Path, mode: str, *extra: str) -> tuple[dict, str]:
    tape = tmp_path / "tape.json"
    tape.write_text("{}", encoding="utf-8")
    out = tmp_path / f"{mode}.json"
    proc = subprocess.run(
        [
            sys.executable, str(CAPTURE), "--src", str(ROOT / "src"), "--mode", mode,
            "--tape", str(tape), "--out", str(out), "--today", "2026-12-16", *extra,
        ],
        capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads(out.read_text(encoding="utf-8")), proc.stdout


def _capture(tmp_path: Path, mode: str, *extra: str) -> dict:
    return _run_capture(tmp_path, mode, *extra)[0]


def test_backfill_stocks_mode_builds_args_matching_current_cli(tmp_path) -> None:
    """capture 自組的參數要涵蓋 run 現行的所有 CLI 旗標，否則 _main_inner 一讀就 AttributeError。"""
    result = _capture(tmp_path, "backfill-stocks", "--start", "2025-07-01", "--end", "2025-07-31")
    assert result["error"] is None


def test_dahu_mode_does_not_touch_the_db(tmp_path) -> None:
    """_dahu_command 會讀 etfs 清單、寫 etf_daily；capture 沒攔就會拿假 URL 去連 DB。"""
    result = _capture(tmp_path, "dahu", "--start", "2026-11-01", "--end", "2026-12-16")
    assert result["error"] is None


def test_dahu_default_range_is_recent_weeks(tmp_path) -> None:
    """TDCC 只能查最近約 51 週；dahu 沒給區間時預設 --today 往前 8 週，而不是固定的舊日期。"""
    _, stdout = _run_capture(tmp_path, "dahu")
    assert "區間 2026-10-21 ~ 2026-12-16" in stdout


def _compare(tmp_path: Path, a: dict, b: dict) -> subprocess.CompletedProcess:
    pa, pb = tmp_path / "a.json", tmp_path / "b.json"
    pa.write_text(json.dumps(a), encoding="utf-8")
    pb.write_text(json.dumps(b), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(COMPARE), str(pa), str(pb), "base", "dev"],
        capture_output=True, text=True, timeout=60,
    )


def test_compare_fails_when_both_sides_raised_the_same_error(tmp_path) -> None:
    """兩邊都在同一處炸掉＝兩邊都沒跑，不可判定為「完全相同」。"""
    side = {"mode": "dahu", "per_day": {}, "error": "PoolTimeout: couldn't get a connection",
            "tape_misses": []}
    proc = _compare(tmp_path, side, dict(side))
    assert proc.returncode == 1
    assert "PoolTimeout" in proc.stdout


def test_compare_passes_identical_clean_runs(tmp_path) -> None:
    side = {"mode": "dahu", "per_day": {}, "error": None, "tape_misses": []}
    proc = _compare(tmp_path, side, dict(side))
    assert proc.returncode == 0


def test_compare_fails_when_daily_mode_days_raised(tmp_path) -> None:
    """daily 模式的例外記在各日的 <TOP-LEVEL> 呼叫、頂層 error 是 null；兩邊每天都炸在同一處也要判失敗。"""
    side = {
        "mode": "daily", "error": None, "tape_misses": [],
        "per_day": {"2025-07-01": {
            "calls": [{"fn": "<TOP-LEVEL>", "raised": "PoolTimeout: couldn't get a connection"}],
            "writes": [],
        }},
    }
    proc = _compare(tmp_path, side, json.loads(json.dumps(side)))
    assert proc.returncode == 1
    assert "2025-07-01" in proc.stdout
    assert "PoolTimeout" in proc.stdout


def test_daily_mode_calls_run_for_date_with_matching_signature(tmp_path) -> None:
    """capture 的 daily 模式直接呼叫 _run_for_date，參數要跟受測版本的簽名對得上（空 tape 下
    抓取一定失敗，但不可是呼叫本身的 TypeError）。"""
    days = tmp_path / "days.json"
    days.write_text('["2025-07-16"]', encoding="utf-8")
    result = _capture(tmp_path, "daily", "--days", str(days))
    raised = [c.get("raised", "") for rec in result["per_day"].values() for c in rec["calls"]
              if c["fn"] == "<TOP-LEVEL>"]
    assert not [r for r in raised if r.startswith("TypeError")], raised
    assert result["per_day"]["2025-07-16"]["calls"], "應至少有一次被側錄的呼叫"
