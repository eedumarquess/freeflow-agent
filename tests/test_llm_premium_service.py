from __future__ import annotations

import json
from typing import Any

import pytest

import featureflow.llm.service as llm_service


def _cfg() -> dict:
    return {
        "llm": {
            "enabled": True,
            "provider": "openai",
            "model": "m",
            "api_key": "k",
            "max_repo_tree_entries": 10,
            "max_diff_chars": 30,
            "max_key_file_chars": 20,
        }
    }


def _capture(monkeypatch: pytest.MonkeyPatch, raw: str) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def _invoker(prompt: str, payload: dict, _cfg: dict) -> str:
        seen["prompt"] = prompt
        seen["payload"] = payload
        return raw

    monkeypatch.setattr(llm_service, "_PROVIDER_INVOKERS", {**llm_service._PROVIDER_INVOKERS, "openai": _invoker})
    return seen


def test_generate_diagnosis_validates_and_truncates(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = json.dumps(
        {
            "summary": "assertion fails in cart total",
            "likely_cause": "rounding",
            "suggested_fix": "use Decimal",
            "fix_target": "code",
        }
    )
    seen = _capture(monkeypatch, raw)
    out = llm_service.generate_diagnosis(
        story="s",
        failures=["FAILED tests/test_cart.py::test_total"],
        test_output="x" * 500,
        change_request_md="cr",
        applied_files=["app/cart.py"],
        cfg=_cfg(),
    )
    assert out.fix_target == "code"
    assert "diagnos" in seen["prompt"].lower()
    assert len(seen["payload"]["test_output"]) <= 30


def test_generate_diagnosis_rejects_bad_fix_target(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = json.dumps({"summary": "a", "likely_cause": "b", "suggested_fix": "c", "fix_target": "deploy"})
    _capture(monkeypatch, raw)
    with pytest.raises(llm_service.LLMServiceError, match="Diagnosis"):
        llm_service.generate_diagnosis("s", [], "", "", [], _cfg())


def test_generate_review(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = json.dumps({"verdict": "concerns", "issues": ["missing edge case test"]})
    seen = _capture(monkeypatch, raw)
    out = llm_service.generate_review(
        story="s", change_request_md="cr", diff="+a\n" * 100, test_summary="1 passed", cfg=_cfg()
    )
    assert out.verdict == "concerns"
    assert out.issues == ["missing edge case test"]
    assert "review" in seen["prompt"].lower()
    assert len(seen["payload"]["diff"]) <= 30
