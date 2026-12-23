"""S5: context files and failure in patch_builder, the LLM service and the coder prompt."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import featureflow.llm.service as llm_service
import featureflow.patch_builder as patch_builder
from featureflow.errors import PatchBuildError
from featureflow.llm.models import CodeChangesOutput

ROOTS = ["src", "tests"]
STEPS = [{"id": "s1", "file": "src/calc.py", "intent": "fix-test-failure", "reason": "tests fail"}]
CALC = "a = 1\n"
FAILURE = {"failures": ["FAILED tests/test_calc.py::test_a"], "test_output": "boom", "diagnosis": {}}


def _cfg(outputs_dir: str = "outputs/runs", llm: dict | None = None, **fs_ops: int) -> dict:
    return {
        "project": {"base_branch": "main"},
        "runs": {"outputs_dir": outputs_dir},
        "security": {"allowed_write_roots": list(ROOTS), "fs_ops": fs_ops},
        "llm": {"enabled": True, **(llm or {})},
    }


def _write(repo: Path, rel: str, data: bytes) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    _write(root, "src/calc.py", CALC.encode())
    return root


class Coder:
    """Stands in for generate_code_changes and records what would be sent."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, path: str = "src/calc.py", old: str = "a = 1") -> None:
        self.files: list[dict[str, str | None]] = []
        self.kwargs: list[dict[str, Any]] = []
        self.change = {"path": path, "action": "modify", "edits": [{"old_text": old, "new_text": "changed = True"}]}
        monkeypatch.setattr(patch_builder, "generate_code_changes", self)

    def __call__(self, *args: Any, **kwargs: Any) -> CodeChangesOutput:
        self.files.append(dict(args[4]))
        self.kwargs.append(kwargs)
        return CodeChangesOutput.model_validate({"files": [self.change]})


def _generate(
    repo: Path, context_files: list[str], *, roots: list[str] | None = None, cfg: dict | None = None, **kwargs: Any
) -> patch_builder.GeneratedPatch:
    return patch_builder.generate_patch(
        story="s",
        change_request_md="c",
        test_plan_md="t",
        steps=STEPS,
        repo_root=repo,
        allowed_roots=roots or list(ROOTS),
        cfg=cfg or _cfg(),
        context_files=context_files,
        **kwargs,
    )


def test_context_files_are_sent_with_lf_line_endings(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(repo, "tests/test_calc.py", b"one\r\ntwo\r\n")
    coder = Coder(monkeypatch)

    _generate(repo, ["tests\\test_calc.py"])

    assert coder.files[0] == {"src/calc.py": CALC, "tests/test_calc.py": "one\ntwo\n"}


@pytest.mark.parametrize(
    "name",
    [
        "src/.env",
        "src/.env.py",
        "src/server.pem",
        "src/private.key",
        "src/featureflow.yaml",
        "docs/outside_roots.py",
        "../outside_repo.py",
        "src/missing.py",
        "src/a_directory.py",
    ],
)
def test_unsafe_or_missing_context_files_are_skipped(
    repo: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    if name == "src/a_directory.py":
        (repo / name).mkdir()
    elif name != "src/missing.py":
        _write(repo, name, b"secret = 1\n")
    _write(repo, "src/ok.py", b"ok = 1\n")
    coder = Coder(monkeypatch)

    _generate(repo, [name, "src/ok.py"])

    # A missing file must not show up as null either: that means "create this file".
    assert coder.files[0] == {"src/calc.py": CALC, "src/ok.py": "ok = 1\n"}


def test_an_absolute_context_path_is_skipped(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(repo.parent, "outside.py", b"secret = 1\n")
    coder = Coder(monkeypatch)

    _generate(repo, [(repo.parent / "outside.py").as_posix()])

    assert coder.files[0] == {"src/calc.py": CALC}


@pytest.mark.parametrize(
    ("name", "outputs_dir"),
    [("outputs/runs/r1/leak.py", "outputs/runs"), ("outputs/leak.py", "outputs/runs"), ("src/runs/leak.py", "src/runs")],
)
def test_run_outputs_are_never_sent_as_context(
    repo: Path, monkeypatch: pytest.MonkeyPatch, name: str, outputs_dir: str
) -> None:
    _write(repo, name, b"secret = 1\n")
    coder = Coder(monkeypatch)

    _generate(repo, [name], roots=["."], cfg=_cfg(outputs_dir))

    assert coder.files[0] == {"src/calc.py": CALC}


@pytest.mark.parametrize("content", [b"x" * 101, b"\xff\xfe\x00bad"], ids=["too-large", "not-utf8"])
def test_unreadable_context_files_are_skipped_not_an_error(
    repo: Path, monkeypatch: pytest.MonkeyPatch, content: bytes
) -> None:
    _write(repo, "src/bad.py", content)
    coder = Coder(monkeypatch)

    patch = _generate(repo, ["src/bad.py"], cfg=_cfg(max_file_bytes=100))

    assert coder.files[0] == {"src/calc.py": CALC}
    assert patch.files == ["src/calc.py"]


def test_context_files_over_the_budget_are_skipped_and_step_files_come_first(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(repo, "src/big.py", b"b" * 45)
    _write(repo, "src/small.py", b"s" * 10)
    coder = Coder(monkeypatch)

    _generate(repo, ["src/big.py", "src/small.py"], cfg=_cfg(llm={"max_codegen_input_chars": 50}))

    assert set(coder.files[0]) == {"src/calc.py", "src/small.py"}


def test_step_files_over_the_budget_are_still_an_error(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(repo, "src/small.py", b"s")
    coder = Coder(monkeypatch)

    with pytest.raises(PatchBuildError, match="max_codegen_input_chars"):
        _generate(repo, ["src/small.py"], cfg=_cfg(llm={"max_codegen_input_chars": 3}))

    assert coder.files == []


def test_the_llm_may_modify_a_context_file_it_was_sent(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(repo, "src/helper.py", b"h = 1\n")
    Coder(monkeypatch, path="src/helper.py", old="h = 1")

    patch = _generate(repo, ["src/helper.py"])

    assert patch.files == ["src/helper.py"]
    assert "+++ b/src/helper.py" in patch.patch_text


def test_the_llm_may_not_modify_a_skipped_context_file(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(repo, "src/big.py", b"b = 1\n" + b"#" * 100)
    Coder(monkeypatch, path="src/big.py", old="b = 1")

    with pytest.raises(PatchBuildError, match="content was not sent"):
        _generate(repo, ["src/big.py"], cfg=_cfg(llm={"max_codegen_input_chars": 50}))


def test_failure_is_passed_to_every_code_generation_attempt(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    coder = Coder(monkeypatch, old="not in the file")

    with pytest.raises(PatchBuildError):
        _generate(repo, [], failure=FAILURE)

    assert [kwargs["failure"] for kwargs in coder.kwargs] == [FAILURE, FAILURE]


# --- service and prompt -----------------------------------------------------


@pytest.mark.parametrize("failure", [None, FAILURE], ids=["first-pass", "fix-round"])
def test_code_generation_payload_has_the_failure(
    monkeypatch: pytest.MonkeyPatch, failure: dict | None
) -> None:
    payloads: list[dict[str, Any]] = []

    def _invoke(_prompt: str, payload: dict[str, Any], _cfg_: dict, **_kwargs: Any) -> dict:
        payloads.append(payload)
        return {"files": [{"path": "src/a.py", "action": "create", "content": "a = 1\n"}]}

    monkeypatch.setattr(llm_service, "_invoke_llm", _invoke)
    kwargs = {} if failure is None else {"failure": failure}

    llm_service.generate_code_changes("s", "c", "t", [], {}, _cfg(), **kwargs)

    assert "failure" in payloads[0]
    assert payloads[0]["failure"] == failure


def test_the_coder_prompt_explains_failure() -> None:
    prompt = (Path(patch_builder.__file__).parent / "prompts" / "coder.md").read_text(encoding="utf-8").lower()

    assert '"failure"' in prompt
    assert "already applied" in prompt
    assert "weaken" in prompt
