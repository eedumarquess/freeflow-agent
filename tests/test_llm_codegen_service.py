"""Code generation through the LLM: response models, service call, limits and provider clients."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import featureflow.llm.models as llm_models
import featureflow.llm.service as llm_service
from featureflow.config import get_llm_config

_VALID_RESPONSE = {"files": [{"path": "src/a.py", "action": "create", "content": "x = 1\n"}]}
_PLAN_RESPONSE = {"change_request_md": "# Change Request", "test_plan_md": "# Test Plan"}

_CODEGEN_DEFAULTS = {
    "codegen_timeout_seconds": 180,
    "max_output_tokens": 8192,
    "max_codegen_input_chars": 60000,
    "ollama_num_ctx": 32768,
}

_CLIENTS = {
    "openai": ("langchain_openai.ChatOpenAI", "max_tokens"),
    "anthropic": ("langchain_anthropic.ChatAnthropic", "max_tokens"),
    "gemini": ("langchain_google_genai.ChatGoogleGenerativeAI", "max_output_tokens"),
    "ollama": ("langchain_ollama.ChatOllama", "num_predict"),
}


def _cfg(provider: str = "openai", **overrides: object) -> dict:
    llm = {
        "enabled": True,
        "provider": provider,
        "model": "some-model",
        "api_key": "test-key",
        "timeout_seconds": 30,
        "max_diff_chars": 50,
        "max_key_file_chars": 20,
    }
    llm.update(overrides)
    return {"llm": llm}


def _capture_invoker(monkeypatch: pytest.MonkeyPatch, raw: str) -> dict:
    seen: dict = {}

    def _invoker(prompt: str, payload: dict, llm_cfg: dict) -> str:
        seen.update(prompt=prompt, payload=payload, llm_cfg=llm_cfg)
        return raw

    monkeypatch.setattr(
        llm_service,
        "_PROVIDER_INVOKERS",
        {**llm_service._PROVIDER_INVOKERS, "openai": _invoker},
    )
    return seen


def _fake_client(monkeypatch: pytest.MonkeyPatch, provider: str, raw: str = "{}") -> dict:
    """Replace the provider client class; returns the constructor kwargs it receives."""
    kwargs_seen: dict = {}

    class _FakeClient:
        def __init__(self, **kwargs: object) -> None:
            kwargs_seen.update(kwargs)

        def invoke(self, _messages: list) -> SimpleNamespace:
            return SimpleNamespace(content=raw)

    monkeypatch.setattr(_CLIENTS[provider][0], _FakeClient)
    return kwargs_seen


def _generate(cfg: dict, **overrides: object):
    arguments = {
        "story": "story",
        "change_request_md": "cr",
        "test_plan_md": "tp",
        "steps": [{"id": "step-1", "file": "src/a.py", "intent": "i", "reason": "r"}],
        "files": {"src/a.py": None},
    }
    arguments.update(overrides)
    return llm_service.generate_code_changes(cfg=cfg, **arguments)


# --- response models ---------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"path": "a.py", "action": "modify", "edits": [{"old_text": "a", "new_text": ""}]},
        {"path": "a.py", "action": "create", "content": "x = 1\n"},
        {"path": "a.py", "action": "create", "content": ""},
    ],
)
def test_file_change_accepts_valid_shapes(change: dict) -> None:
    parsed = llm_models.FileChange.model_validate(change)

    assert parsed.path == "a.py"
    assert parsed.action == change["action"]


@pytest.mark.parametrize(
    "change",
    [
        {"path": "a.py", "action": "modify"},
        {"path": "a.py", "action": "modify", "edits": []},
        {"path": "a.py", "action": "modify", "edits": [{"old_text": "a", "new_text": "b"}], "content": "x"},
        {"path": "a.py", "action": "modify", "edits": [{"old_text": "", "new_text": "b"}]},
        {"path": "a.py", "action": "modify", "edits": [{"old_text": "a", "new_text": "b", "line": 1}]},
        {"path": "a.py", "action": "create"},
        {"path": "a.py", "action": "create", "content": "x", "edits": [{"old_text": "a", "new_text": "b"}]},
        {"path": "a.py", "action": "delete"},
        {"path": "a.py", "action": "create", "content": "x", "diff": "@@"},
    ],
)
def test_file_change_rejects_invalid_shapes(change: dict) -> None:
    model = llm_models.FileChange

    with pytest.raises(ValidationError):
        model.model_validate(change)


@pytest.mark.parametrize("payload", [{}, {"files": []}, {**_VALID_RESPONSE, "notes": "x"}])
def test_code_changes_output_requires_at_least_one_file_and_no_extras(payload: dict) -> None:
    model = llm_models.CodeChangesOutput

    with pytest.raises(ValidationError):
        model.model_validate(payload)


# --- generate_code_changes ---------------------------------------------------


def test_generate_code_changes_returns_validated_output(monkeypatch: pytest.MonkeyPatch) -> None:
    _capture_invoker(monkeypatch, json.dumps(_VALID_RESPONSE))

    output = _generate(_cfg())

    assert isinstance(output, llm_models.CodeChangesOutput)
    assert [(item.path, item.action, item.content) for item in output.files] == [("src/a.py", "create", "x = 1\n")]


def test_generate_code_changes_sends_coder_prompt_and_untruncated_files(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture_invoker(monkeypatch, json.dumps(_VALID_RESPONSE))
    big_content = "linha de código\n" * 100  # far above max_key_file_chars and max_diff_chars
    steps = [{"id": "step-1", "file": "src/a.py", "intent": "i", "reason": "r"}]

    _generate(
        _cfg(),
        story="história",
        steps=steps,
        files={"src/a.py": big_content, "src/new.py": None},
        feedback="old_text not found",
    )

    coder_prompt = (Path(llm_service.__file__).resolve().parents[1] / "prompts" / "coder.md").read_text(
        encoding="utf-8"
    )
    assert seen["prompt"] == coder_prompt.strip()
    assert "old_text" in seen["prompt"]
    assert seen["payload"] == {
        "story": "história",
        "change_request_md": "cr",
        "test_plan_md": "tp",
        "steps": steps,
        "files": {"src/a.py": big_content, "src/new.py": None},
        "feedback": "old_text not found",
        "failure": None,
    }


def test_generate_code_changes_feedback_defaults_to_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture_invoker(monkeypatch, json.dumps(_VALID_RESPONSE))

    _generate(_cfg())

    assert seen["payload"]["feedback"] == ""


@pytest.mark.parametrize(
    "overrides,timeout,max_tokens",
    [
        ({}, 180, 8192),
        ({"codegen_timeout_seconds": 99, "max_output_tokens": 1234}, 99, 1234),
    ],
)
def test_generate_code_changes_uses_codegen_limits(
    monkeypatch: pytest.MonkeyPatch, overrides: dict, timeout: int, max_tokens: int
) -> None:
    seen = _capture_invoker(monkeypatch, json.dumps(_VALID_RESPONSE))

    _generate(_cfg(**overrides))

    assert seen["llm_cfg"]["timeout_seconds"] == timeout
    assert seen["llm_cfg"]["max_output_tokens"] == max_tokens


@pytest.mark.parametrize(
    "raw",
    [
        "not-json",
        '{"files": []}',
        '{"files": [{"path": "a.py", "action": "delete"}]}',
        '{"diff": "--- a/x"}',
    ],
)
def test_generate_code_changes_invalid_response_is_llm_service_error(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    _capture_invoker(monkeypatch, raw)

    with pytest.raises(llm_service.LLMServiceError):
        _generate(_cfg())


@pytest.mark.parametrize(
    "call",
    [
        lambda cfg: llm_service.generate_plan("s", {}, cfg),
        lambda cfg: llm_service.generate_proposed_steps("s", "cr", "tp", {}, cfg),
        lambda cfg: llm_service.generate_diagnosis("s", [], "out", "cr", [], cfg),
        lambda cfg: llm_service.generate_review("s", "cr", "diff", "ok", cfg),
    ],
    ids=["plan", "proposer", "diagnosis", "review"],
)
def test_other_calls_keep_normal_timeout_and_no_output_cap(monkeypatch: pytest.MonkeyPatch, call) -> None:
    seen = _capture_invoker(monkeypatch, "{}")

    try:
        call(_cfg(max_output_tokens=1234, codegen_timeout_seconds=99))
    except llm_service.LLMServiceError:
        pass  # "{}" does not satisfy every schema; only the invoker config matters here

    assert seen["llm_cfg"]["timeout_seconds"] == 30
    assert seen["llm_cfg"].get("max_output_tokens") is None


def test_build_messages_keeps_accents_literal() -> None:
    messages = llm_service._build_messages("prompt", {"story": "ação não é opção"})

    assert "ação não é opção" in messages[1].content


# --- configuration -----------------------------------------------------------


@pytest.mark.parametrize("key,default", _CODEGEN_DEFAULTS.items())
def test_codegen_config_default_and_override(key: str, default: int) -> None:
    assert get_llm_config({}).get(key) == default
    assert get_llm_config({"llm": {key: 77}}).get(key) == 77


@pytest.mark.parametrize("invalid", ["abc", None, 0, -5])
@pytest.mark.parametrize("key,default", _CODEGEN_DEFAULTS.items())
def test_codegen_config_invalid_values_fall_back_to_default(key: str, default: int, invalid: object) -> None:
    assert get_llm_config({"llm": {key: invalid}}).get(key) == default


# --- provider clients --------------------------------------------------------


def _client_cfg(provider: str, **extra: object) -> dict:
    llm_cfg = {
        "api_key": "test-key",
        "model": "some-model",
        "timeout_seconds": 30,
        "temperature": 0.0,
        "base_url": "http://localhost:11434",
        "ollama_num_ctx": 4096,
    }
    llm_cfg.update(extra)
    return llm_cfg


@pytest.mark.parametrize("provider", list(_CLIENTS))
def test_invoker_passes_output_cap_to_client(monkeypatch: pytest.MonkeyPatch, provider: str) -> None:
    kwargs = _fake_client(monkeypatch, provider)

    llm_service._PROVIDER_INVOKERS[provider]("prompt", {}, _client_cfg(provider, max_output_tokens=1234))

    assert kwargs.get(_CLIENTS[provider][1]) == 1234
    assert kwargs.get("num_ctx") == (4096 if provider == "ollama" else None)


@pytest.mark.parametrize("provider", list(_CLIENTS))
def test_invoker_without_output_cap_builds_client_as_before(
    monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    kwargs = _fake_client(monkeypatch, provider)

    llm_service._PROVIDER_INVOKERS[provider]("prompt", {}, _client_cfg(provider))

    # Ollama always gets num_ctx: its default (4096 on small GPUs) silently cuts the prompt.
    connection = {"base_url", "num_ctx", "format"} if provider == "ollama" else {"api_key"}
    assert set(kwargs) == {"model", "temperature", "timeout", *connection}


def test_codegen_limits_reach_the_real_client(monkeypatch: pytest.MonkeyPatch) -> None:
    kwargs = _fake_client(monkeypatch, "ollama", json.dumps(_VALID_RESPONSE))

    _generate(_cfg(provider="ollama"))

    assert kwargs["timeout"] == 180
    assert kwargs.get("num_predict") == 8192
    assert kwargs.get("num_ctx") == 32768


def test_plan_call_does_not_cap_the_real_client(monkeypatch: pytest.MonkeyPatch) -> None:
    kwargs = _fake_client(monkeypatch, "ollama", json.dumps(_PLAN_RESPONSE))

    llm_service.generate_plan("story", {}, _cfg(provider="ollama", max_output_tokens=1234))

    assert set(kwargs) == {"model", "temperature", "timeout", "base_url", "num_ctx", "format"}
    assert kwargs["timeout"] == 30
    assert kwargs["num_ctx"] == 32768
    # Small models often emit invalid JSON (unescaped backslashes) unless constrained.
    assert kwargs["format"] == "json"
