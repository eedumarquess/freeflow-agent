"""A quality tool that is not on PATH stays "skipped" with the real command runner.

run_command records a missing executable as exit 127 instead of raising.
"""

from __future__ import annotations

from pathlib import Path

from featureflow.quality import run_quality_checks

MISSING = ["freeflow-no-such-linter", "check"]


def test_missing_quality_tool_is_skipped_not_failed(tmp_path: Path) -> None:
    cfg = {
        "security": {"allowed_commands": [], "allowed_command_prefixes": [MISSING]},
        "quality": {"plugins": ["ruff"], "commands": {"ruff": MISSING}, "blocking": True},
    }

    report = run_quality_checks(tmp_path, ["src/calc.py"], cfg)

    assert [result.status for result in report.results] == ["skipped"]
    assert not report.blocking_failed
