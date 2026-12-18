from __future__ import annotations

from pathlib import Path
from typing import Any

from featureflow.quality import get_quality_config, run_quality_checks

RUFF = ["ruff", "check", "--output-format=concise"]
MYPY = ["python", "-m", "mypy", "--follow-imports=silent"]


def _cfg(**quality: Any) -> dict[str, Any]:
    return {
        "quality": quality,
        "security": {"allowed_commands": [], "allowed_command_prefixes": [RUFF, MYPY]},
    }


class FakeRunner:
    def __init__(self, results: dict[str, dict[str, Any]] | None = None, missing: set[str] | None = None):
        self.calls: list[list[str]] = []
        self.results = results or {}
        self.missing = missing or set()

    def __call__(self, cmd: list[str], **_kwargs: Any) -> dict[str, Any]:
        self.calls.append(cmd)
        tool = cmd[0] if cmd[0] != "python" else cmd[2]
        if tool in self.missing:
            raise FileNotFoundError(tool)
        res = self.results.get(tool, {"exit_code": 0, "stdout": "", "stderr": ""})
        return {"command": cmd, **res}


def test_config_defaults_to_disabled() -> None:
    cfg = get_quality_config({})
    assert cfg["plugins"] == []
    assert cfg["blocking"] is False
    assert cfg["scope"] == "changed"


def test_unknown_plugin_names_are_reported() -> None:
    cfg = get_quality_config({"quality": {"plugins": ["ruff", "pylint"]}})
    assert cfg["plugins"] == ["ruff"]
    assert cfg["unknown_plugins"] == ["pylint"]


def test_no_plugins_means_ok_and_no_calls(tmp_path: Path) -> None:
    runner = FakeRunner()
    report = run_quality_checks(tmp_path, ["a.py"], _cfg(), runner=runner)
    assert report.ok
    assert report.results == []
    assert runner.calls == []


def test_changed_scope_passes_only_python_files(tmp_path: Path) -> None:
    runner = FakeRunner()
    report = run_quality_checks(
        tmp_path, ["app/a.py", "README.md", "app\\b.py"], _cfg(plugins=["ruff", "mypy"]), runner=runner
    )
    assert report.ok
    assert runner.calls == [[*RUFF, "app/a.py", "app/b.py"], [*MYPY, "app/a.py", "app/b.py"]]


def test_changed_scope_without_python_changes_skips(tmp_path: Path) -> None:
    runner = FakeRunner()
    report = run_quality_checks(tmp_path, ["README.md"], _cfg(plugins=["ruff"]), runner=runner)
    assert report.ok
    assert runner.calls == []
    assert report.results[0].status == "skipped"


def test_all_scope_runs_on_repo_root(tmp_path: Path) -> None:
    runner = FakeRunner()
    run_quality_checks(tmp_path, [], _cfg(plugins=["ruff"], scope="all"), runner=runner)
    assert runner.calls == [[*RUFF, "."]]


def test_failing_plugin_collects_findings(tmp_path: Path) -> None:
    out = "app/a.py:1:1: F401 `os` imported but unused\napp/a.py:3:5: E711 comparison\nFound 2 errors.\n"
    runner = FakeRunner(results={"ruff": {"exit_code": 1, "stdout": out, "stderr": ""}})
    report = run_quality_checks(tmp_path, ["app/a.py"], _cfg(plugins=["ruff"]), runner=runner)
    assert not report.ok
    result = report.results[0]
    assert result.status == "failed"
    assert result.findings == [
        "app/a.py:1:1: F401 `os` imported but unused",
        "app/a.py:3:5: E711 comparison",
    ]


def test_mypy_summary_line_is_not_a_finding(tmp_path: Path) -> None:
    out = "app/a.py:2: error: Incompatible types  [assignment]\nFound 1 error in 1 file (checked 1 source file)\n"
    runner = FakeRunner(results={"mypy": {"exit_code": 1, "stdout": out, "stderr": ""}})
    report = run_quality_checks(tmp_path, ["app/a.py"], _cfg(plugins=["mypy"]), runner=runner)
    assert report.results[0].findings == ["app/a.py:2: error: Incompatible types  [assignment]"]


def test_missing_tool_is_skipped_not_failed(tmp_path: Path) -> None:
    runner = FakeRunner(missing={"ruff"})
    report = run_quality_checks(tmp_path, ["a.py"], _cfg(plugins=["ruff"]), runner=runner)
    assert report.ok
    assert report.results[0].status == "skipped"
    assert "not installed" in report.results[0].reason


def test_tool_reported_missing_by_python_module_is_skipped(tmp_path: Path) -> None:
    runner = FakeRunner(
        results={"mypy": {"exit_code": 1, "stdout": "", "stderr": "No module named mypy"}}
    )
    report = run_quality_checks(tmp_path, ["a.py"], _cfg(plugins=["mypy"]), runner=runner)
    assert report.ok
    assert report.results[0].status == "skipped"


def test_command_outside_allowlist_is_skipped(tmp_path: Path) -> None:
    cfg = _cfg(plugins=["ruff"])
    cfg["security"]["allowed_command_prefixes"] = []
    runner = FakeRunner()
    report = run_quality_checks(tmp_path, ["a.py"], cfg, runner=runner)
    assert runner.calls == []
    assert report.results[0].status == "skipped"
    assert "allowlist" in report.results[0].reason


def test_command_override_is_used(tmp_path: Path) -> None:
    cfg = _cfg(plugins=["ruff"], commands={"ruff": ["python", "-m", "ruff", "check"]})
    cfg["security"]["allowed_command_prefixes"].append(["python", "-m", "ruff", "check"])
    runner = FakeRunner()
    run_quality_checks(tmp_path, ["a.py"], cfg, runner=runner)
    assert runner.calls == [["python", "-m", "ruff", "check", "a.py"]]


def test_findings_are_capped(tmp_path: Path) -> None:
    out = "\n".join(f"a.py:{i}:1: F401 unused" for i in range(1, 200))
    runner = FakeRunner(results={"ruff": {"exit_code": 1, "stdout": out, "stderr": ""}})
    report = run_quality_checks(tmp_path, ["a.py"], _cfg(plugins=["ruff"], max_findings=5), runner=runner)
    assert len(report.results[0].findings) == 5
    assert report.results[0].total_findings == 199


def test_report_markdown_lists_each_plugin(tmp_path: Path) -> None:
    runner = FakeRunner(results={"ruff": {"exit_code": 1, "stdout": "a.py:1:1: F401 x\n", "stderr": ""}})
    report = run_quality_checks(tmp_path, ["a.py"], _cfg(plugins=["ruff", "mypy"]), runner=runner)
    md = report.to_markdown()
    assert "ruff" in md and "mypy" in md
    assert "F401" in md


def test_mypy_note_lines_are_not_findings(tmp_path: Path) -> None:
    out = (
        "app/a.py:7: error: Library stubs not installed  [import-untyped]\n"
        "app/a.py:7: note: Hint: pip install types-x\n"
    )
    runner = FakeRunner(results={"mypy": {"exit_code": 1, "stdout": out, "stderr": ""}})
    report = run_quality_checks(tmp_path, ["app/a.py"], _cfg(plugins=["mypy"]), runner=runner)
    assert report.results[0].findings == ["app/a.py:7: error: Library stubs not installed  [import-untyped]"]
