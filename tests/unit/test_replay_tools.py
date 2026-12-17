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


def _capture(tmp_path: Path, mode: str, *extra: str) -> dict:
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
    return json.loads(out.read_text(encoding="utf-8"))


def test_backfill_stocks_mode_builds_args_matching_current_cli(tmp_path) -> None:
    """capture 自組的參數要涵蓋 run 現行的所有 CLI 旗標，否則 _main_inner 一讀就 AttributeError。"""
    result = _capture(tmp_path, "backfill-stocks", "--start", "2025-07-01", "--end", "2025-07-31")
    assert result["error"] is None
