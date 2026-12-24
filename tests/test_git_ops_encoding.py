from __future__ import annotations

import subprocess
from pathlib import Path

from featureflow.git_ops import get_current_diff


def test_current_diff_is_decoded_as_utf8(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    target = tmp_path / "x.py"
    target.write_text("a = 1\n", encoding="utf-8")
    git("add", "x.py")
    target.write_text("a = 'ação → “ok” Á'\n", encoding="utf-8")

    assert "+a = 'ação → “ok” Á'" in get_current_diff(tmp_path)
