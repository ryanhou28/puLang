"""
The browser's sketch player (pypulang/web/sketch.js): its timing, run under Node with a
clock moved by hand. The tests themselves are in tests/js.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

TESTS = Path(__file__).parent / "js"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
def test_the_sketch_player_keeps_time():
    files = sorted(str(f) for f in TESTS.glob("*.test.js"))
    run = subprocess.run(["node", "--test", *files], capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr
