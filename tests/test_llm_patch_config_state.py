"""S1/S2 (config and state) and the PatchBuildError.attempts part of S6."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import featureflow.patch_builder as patch_builder
from featureflow.config import get_llm_config
from featureflow.errors import PatchBuildError
from featureflow.llm.service import LLMServiceError
from featureflow.workflow.state import EditsState, build_graph_state, merge_state_into_run_data


# --- S1: llm.generate_patch -------------------------------------------------


@pytest.mark.parametrize("cfg", [{}, {"llm": {}}, {"llm": {"enabled": True}}, {"llm": "nonsense"}])
def test_generate_patch_defaults_to_false(cfg: dict) -> None:
    assert get_llm_config(cfg)["generate_patch"] is False


def test_generate_patch_boolean_true_enables_it() -> None:
    assert get_llm_config({"llm": {"generate_patch": True}})["generate_patch"] is True


@pytest.mark.parametrize("value", [False, "true", "false", "yes", 1, 0, None, ["true"]])
def test_only_the_boolean_true_enables_generate_patch(value: Any) -> None:
    assert get_llm_config({"llm": {"generate_patch": value}})["generate_patch"] is False


# --- S2: EditsState.patch_note ----------------------------------------------


def test_patch_note_defaults_to_empty() -> None:
    assert EditsState().patch_note == ""


def test_old_run_json_without_patch_note_still_loads(tmp_path: Path) -> None:
    old = {"run_id": "r", "status": "APPROVED_PLAN", "edits": {"patch_text": "", "applied_files": ["src/a.py"]}}

    state = build_graph_state(old, {}, tmp_path, str(tmp_path / "outputs"))

    assert state.edits.applied_files == ["src/a.py"]
    assert state.edits.patch_note == ""


def test_patch_note_survives_the_run_json_round_trip(tmp_path: Path) -> None:
    data = {"run_id": "r", "status": "APPROVED_PLAN", "edits": {"patch_note": "No patch was generated: boom"}}

    state = build_graph_state(data, {}, tmp_path, str(tmp_path / "outputs"))
    merged = merge_state_into_run_data(state, data)

    assert merged["edits"]["patch_note"] == "No patch was generated: boom"


# --- S6: PatchBuildError.attempts -------------------------------------------


def _generate(repo: Path, **llm: Any) -> Any:
    return patch_builder.generate_patch(
        story="s",
        change_request_md="cr",
        test_plan_md="tp",
        steps=[{"id": "1", "file": "src/a.py", "intent": "i", "reason": "r"}],
        repo_root=repo,
        allowed_roots=["src"],
        cfg={"runs": {"outputs_dir": "outputs/runs"}, "llm": llm},
    )


@pytest.fixture
def source_repo(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("value = 1\n", encoding="utf-8")
    return tmp_path


def test_failed_generation_reports_how_many_llm_calls_were_made(
    source_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def _fail(*_args: Any, **_kwargs: Any) -> Any:
        calls.append(1)
        raise LLMServiceError("provider down")

    monkeypatch.setattr(patch_builder, "generate_code_changes", _fail)

    with pytest.raises(PatchBuildError) as excinfo:
        _generate(source_repo)

    assert len(calls) == 2
    assert excinfo.value.attempts == 2


def test_failure_before_any_llm_call_reports_zero_attempts(
    source_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []
    monkeypatch.setattr(patch_builder, "generate_code_changes", lambda *a, **k: calls.append(1))

    with pytest.raises(PatchBuildError) as excinfo:
        _generate(source_repo, max_codegen_input_chars=3)

    assert calls == []
    assert excinfo.value.attempts == 0
