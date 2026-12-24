"""``--repo <path> init`` (R5) and the shipped example config / README (O6)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

import cli.main as cli_main
import featureflow.config as config
from llm_patch_support import git
from repo_option_support import (
    TOOL_ROOT,
    commit_all,
    flat,
    init_git,
    make_tool_copy,
    write_files,
)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FEATUREFLOW_REPO", raising=False)
    monkeypatch.delenv("FEATUREFLOW_CONFIG_PATH", raising=False)


def _init(target: Path) -> str:
    result = CliRunner().invoke(cli_main.app, ["--repo", str(target), "init"])
    assert result.exit_code == 0, f"{result.output}\n{result.exception!r}"
    return result.output


def _generated(target: Path) -> dict[str, Any]:
    return yaml.safe_load((target / "featureflow.yaml").read_text(encoding="utf-8"))


def _write_roots(target: Path) -> list[str]:
    return sorted(str(item).rstrip("/") for item in _generated(target)["security"]["allowed_write_roots"])


def _git_target(path: Path, branch: str = "main") -> Path:
    write_files(path, {"appcode/main.py": "x = 1\n"})
    init_git(path, branch)
    commit_all(path)
    return path


def _exclude_lines(target: Path) -> list[str]:
    return (target / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()


def test_init_allows_the_top_level_folders_that_contain_python_files(tmp_path: Path) -> None:
    target = tmp_path / "target"
    write_files(
        target,
        {
            "setup.py": "",
            "appcode/main.py": "",
            "libcode/deep/er/mod.py": "",
            "docs/readme.md": "",
            ".hidden/a.py": "",
            ".venv/lib/a.py": "",
            "venv/pyvenv.cfg": "",
            "venv/lib/a.py": "",
            "myenv/pyvenv.cfg": "",
            "myenv/lib/a.py": "",
            "node_modules/pkg/a.py": "",
            "outputs/a.py": "",
            "build/a.py": "",
            "dist/a.py": "",
            "__pycache__/a.py": "",
        },
    )

    output = _init(target)

    assert _write_roots(target) == ["appcode", "libcode", "tests"]
    assert "appcode" in flat(output)
    assert "libcode" in flat(output)


def test_init_falls_back_to_src_and_tests(tmp_path: Path) -> None:
    target = tmp_path / "target"
    write_files(target, {"docs/readme.md": ""})

    output = _init(target)

    assert _write_roots(target) == ["src", "tests"]
    assert "src" in flat(output)


def test_init_builds_the_config_from_the_tool_example(tmp_path: Path) -> None:
    target = tmp_path / "target"
    write_files(target, {"featureflow.yaml.example": "project: {base_branch: from-the-target}\n"})

    _init(target)

    example = yaml.safe_load((TOOL_ROOT / "featureflow.yaml.example").read_text(encoding="utf-8"))
    generated = _generated(target)
    assert generated["security"]["allowed_commands"] == example["security"]["allowed_commands"]
    assert generated["runs"] == example["runs"]
    assert generated["project"]["base_branch"] != "from-the-target"


def test_init_uses_the_current_branch_of_the_target(tmp_path: Path) -> None:
    target = _git_target(tmp_path / "target", "trunk-x")

    _init(target)

    assert _generated(target)["project"]["base_branch"] == "trunk-x"


def test_init_with_detached_head_does_not_record_head_as_base_branch(tmp_path: Path) -> None:
    target = _git_target(tmp_path / "target")
    git(target, "checkout", "-q", "--detach")

    _init(target)

    assert _generated(target)["project"]["base_branch"] not in ("HEAD", "", None)


def test_init_works_outside_a_git_repository(tmp_path: Path) -> None:
    target = tmp_path / "target"
    write_files(target, {"appcode/main.py": ""})

    _init(target)

    assert _write_roots(target) == ["appcode", "tests"]
    assert not (target / ".git").exists()


def test_init_never_overwrites_an_existing_config(tmp_path: Path) -> None:
    target = _git_target(tmp_path / "target")
    mine = b"# mine\nproject: {}\n"
    (target / "featureflow.yaml").write_bytes(mine)

    _init(target)

    assert (target / "featureflow.yaml").read_bytes() == mine


def test_init_excludes_outputs_and_config_locally_and_only_once(tmp_path: Path) -> None:
    target = _git_target(tmp_path / "target")
    exclude = target / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_bytes(b"*.keepme")  # no trailing newline
    gitignore = b"__pycache__/\n"
    (target / ".gitignore").write_bytes(gitignore)

    _init(target)
    _init(target)
    (target / "featureflow.yaml").unlink()
    _init(target)

    lines = _exclude_lines(target)
    assert lines.count("outputs/") == 1
    assert lines.count("featureflow.yaml") == 1
    assert "*.keepme" in lines
    assert (target / ".gitignore").read_bytes() == gitignore
    write_files(target, {"outputs/runs/x/run.json": "{}"})
    status = git(target, "status", "--porcelain", "--untracked-files=all")
    assert "featureflow.yaml" not in status
    assert "outputs/" not in status


def test_init_excludes_in_a_linked_worktree(tmp_path: Path) -> None:
    main_repo = _git_target(tmp_path / "main")
    target = tmp_path / "linked"
    git(main_repo, "worktree", "add", "-q", "-b", "side", str(target))

    _init(target)

    assert "featureflow.yaml" not in git(target, "status", "--porcelain", "--untracked-files=all")
    assert _generated(target)["project"]["base_branch"] == "side"


def test_init_does_not_touch_the_tool_folder(tmp_path: Path) -> None:
    tool = make_tool_copy(tmp_path / "tool")
    target = _git_target(tmp_path / "target")
    exclude = tool.root / ".git" / "info" / "exclude"
    exclude_before = exclude.read_bytes() if exclude.exists() else None

    result = tool.run("--repo", str(target), "init")

    assert result.returncode == 0, result.stderr
    assert (target / "featureflow.yaml").is_file()
    assert not (tool.root / "featureflow.yaml").exists()
    assert not (tool.root / "outputs").exists()
    assert (exclude.read_bytes() if exclude.exists() else None) == exclude_before


def test_init_without_repo_behaves_as_before(tmp_path: Path) -> None:
    tool = make_tool_copy(tmp_path / "tool")
    exclude = tool.root / ".git" / "info" / "exclude"
    exclude_before = exclude.read_bytes() if exclude.exists() else None

    result = tool.run("init")

    assert result.returncode == 0, result.stderr
    example = (tool.root / "featureflow.yaml.example").read_text(encoding="utf-8")
    assert (tool.root / "featureflow.yaml").read_text(encoding="utf-8") == example
    assert (tool.root / "outputs" / "runs").is_dir()
    assert (exclude.read_bytes() if exclude.exists() else None) == exclude_before


# --- O6: example config and README --------------------------------------------


def _assert_selects_opencode(data: dict[str, Any]) -> None:
    assert data["llm"]["provider"] == "opencode"
    assert data["llm"]["enabled"] is False
    assert data["llm"]["generate_patch"] is False
    llm = config.get_llm_config(data)
    assert llm["model"] == "opencode/deepseek-v4.1-flash-free"
    assert llm["timeout_seconds"] == 180


def test_example_config_selects_opencode_turned_off() -> None:
    _assert_selects_opencode(yaml.safe_load((TOOL_ROOT / "featureflow.yaml.example").read_text(encoding="utf-8")))


def test_config_written_by_init_selects_opencode(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()

    _init(target)

    _assert_selects_opencode(_generated(target))


@pytest.mark.parametrize("term", ["opencode", "--repo", "big-pickle", "flint", "iceman", "tidepool"])
def test_readme_documents_the_provider_the_option_and_the_privacy_note(term: str) -> None:
    assert term in (TOOL_ROOT / "README.md").read_text(encoding="utf-8")


def test_init_reports_a_filesystem_error_without_a_traceback(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    (target / "outputs").write_text("a file where the runs folder goes", encoding="utf-8")

    result = CliRunner().invoke(cli_main.app, ["--repo", str(target), "init"])

    assert result.exit_code != 0
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "Couldnotinitialize" in flat(result.output)


@pytest.mark.parametrize("term", ["you trust", "virtualenv", "root-level", "FEATUREFLOW_OPENCODE_PATH"])
def test_readme_warns_about_the_target(term: str) -> None:
    assert term in (TOOL_ROOT / "README.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["README.md", "featureflow.yaml.example"])
def test_docs_do_not_offer_a_config_key_for_the_executable(name: str) -> None:
    assert "opencode_path" not in (TOOL_ROOT / name).read_text(encoding="utf-8")
