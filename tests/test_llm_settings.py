"""Phase 2, item 4 (docs/plano_interface_web.md, 4.4): changing the AI settings of a project."""

from __future__ import annotations

import importlib
import os
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from project_api_support import Workspace, assert_error, isolate, project_config
from web.api import app

HEAD = """# Project settings written by hand.
project:
  base_branch: "main"   # keep me
runs:
  outputs_dir: "outputs/runs"
security:
  allowed_write_roots:
    - "src"   # only this one

"""
LLM = """llm:
  enabled: false
  provider: "ollama"
  model: "old-model"
  temperature: 0.2
  mode: "cheap"

"""
TAIL = """# Comment after the AI section.
quality:
  plugins: []   # none
"""
SECRET = "sk-test-DO-NOT-LEAK-12345"


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    return isolate(monkeypatch, tmp_path)


def _module() -> Any:
    return importlib.import_module("featureflow.llm_settings")


def _repo_with(ws: Workspace, text: str) -> Path:
    repo = ws.base / "repo"
    repo.mkdir()
    (repo / "featureflow.yaml").write_bytes(text.encode("utf-8"))
    return repo


def _save(repo: Path, *, enabled: bool = True, provider: str = "ollama", model: str = "new-model") -> None:
    _module().write_llm_settings(repo, enabled=enabled, provider=provider, model=model)


def _raw(repo: Path) -> bytes:
    return (repo / "featureflow.yaml").read_bytes()


def _llm(repo: Path) -> dict[str, Any]:
    return yaml.safe_load(_raw(repo))["llm"]


def _files(repo: Path) -> list[str]:
    return sorted(path.name for path in repo.iterdir())


# --- the file -----------------------------------------------------------------


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_only_the_llm_section_changes(ws: Workspace, newline: str) -> None:
    head, llm, tail = (part.replace("\n", newline) for part in (HEAD, LLM, TAIL))
    repo = _repo_with(ws, head + llm + tail)

    _save(repo)

    written = _raw(repo)
    assert written.startswith(head.encode("utf-8"))
    assert written.endswith(tail.encode("utf-8"))
    assert _llm(repo)["model"] == "new-model"
    assert _files(repo) == ["featureflow.yaml"]


def test_turning_on_keeps_the_other_keys_and_enables_patch_generation(ws: Workspace) -> None:
    repo = _repo_with(ws, HEAD + LLM + TAIL)

    _save(repo)

    llm = _llm(repo)
    assert llm["enabled"] is True
    assert llm["generate_patch"] is True
    assert llm["provider"] == "ollama"
    assert llm["model"] == "new-model"
    assert llm["temperature"] == 0.2
    assert llm["mode"] == "cheap"


@pytest.mark.parametrize("generate_patch", [True, False])
def test_turning_off_leaves_patch_generation_as_it_was(ws: Workspace, generate_patch: bool) -> None:
    section = f"llm:\n  enabled: true\n  provider: ollama\n  model: m\n  generate_patch: {str(generate_patch).lower()}\n"
    repo = _repo_with(ws, HEAD + section)

    _save(repo, enabled=False, model="m")

    assert _llm(repo)["enabled"] is False
    assert _llm(repo)["generate_patch"] is generate_patch


@pytest.mark.parametrize("ending", ["\n", ""], ids=["newline", "no-newline"])
def test_a_missing_section_is_added_at_the_end(ws: Workspace, ending: str) -> None:
    original = HEAD + TAIL.rstrip("\n") + ending
    repo = _repo_with(ws, original)

    _save(repo)

    assert _raw(repo).startswith(original.encode("utf-8"))
    data = yaml.safe_load(_raw(repo))
    assert data["llm"]["model"] == "new-model"
    assert data["llm"]["enabled"] is True
    assert data["quality"] == {"plugins": []}


def test_a_section_at_the_end_without_newline_is_replaced(ws: Workspace) -> None:
    repo = _repo_with(ws, HEAD + LLM.rstrip("\n"))

    _save(repo)

    assert _raw(repo).startswith(HEAD.encode("utf-8"))
    assert _llm(repo)["model"] == "new-model"


@pytest.mark.parametrize(
    ("provider", "existing", "expected"),
    [("ollama", None, 180), ("ollama", 45, 45), ("opencode", None, None)],
    ids=["ollama-gets-180", "ollama-keeps-its-own", "others-get-none"],
)
def test_ollama_gets_a_longer_timeout(ws: Workspace, provider: str, existing: int | None, expected: int | None) -> None:
    section = f"llm:\n  provider: {provider}\n  model: m\n"
    if existing is not None:
        section += f"  timeout_seconds: {existing}\n"
    repo = _repo_with(ws, HEAD + section)

    _save(repo, provider=provider, model="m")

    assert _llm(repo).get("timeout_seconds") == expected


def test_nothing_is_written_when_another_section_would_change(ws: Workspace) -> None:
    text = 'llm:\n  provider: ollama\n  model: &name "shared"\n\nproject:\n  name: *name\n'
    repo = _repo_with(ws, text)
    error = _module().LLMSettingsError

    with pytest.raises(error):
        _save(repo)

    assert _raw(repo) == text.encode("utf-8")
    assert _files(repo) == ["featureflow.yaml"]


def test_a_comment_in_the_first_column_never_keeps_the_old_values_silently(ws: Workspace) -> None:
    text = HEAD + "llm:\n  enabled: false\n# a note\n  provider: ollama\n  model: old-model\n"
    repo = _repo_with(ws, text)
    error = _module().LLMSettingsError

    try:
        _save(repo)
    except error:
        assert _raw(repo) == text.encode("utf-8")
    else:
        assert _llm(repo)["enabled"] is True
        assert _llm(repo)["model"] == "new-model"


def test_a_failed_replace_leaves_the_original_file(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo_with(ws, HEAD + LLM + TAIL)
    _module()

    def _fail(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk says no")

    monkeypatch.setattr(os, "replace", _fail)
    monkeypatch.setattr(Path, "replace", _fail)

    with pytest.raises(Exception):
        _save(repo)

    assert _raw(repo) == (HEAD + LLM + TAIL).encode("utf-8")


# --- PUT /projects/llm --------------------------------------------------------


def _put(*, enabled: bool = True, provider: str, model: str = "some-model", project: str = "target") -> Any:
    return TestClient(app).put(
        "/projects/llm",
        params={"project": project},
        json={"enabled": enabled, "provider": provider, "model": model},
    )


def test_put_saves_the_settings_and_returns_the_status(ws: Workspace) -> None:
    repo = ws.add("target", config=project_config({"enabled": False, "provider": "ollama", "model": "old"}))

    response = _put(provider="ollama", model="qwen2.5:14b")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == "target"
    assert body["llm"]["enabled"] is True
    assert body["llm"]["provider"] == "ollama"
    assert body["llm"]["model"] == "qwen2.5:14b"
    assert body["llm"]["has_api_key"] is False
    assert body["blockers"] == []
    assert _llm(repo)["generate_patch"] is True


@pytest.mark.parametrize(
    ("provider", "model"),
    [("mystery", "m"), ("ollama", ""), ("ollama", "   ")],
    ids=["unknown-provider", "empty-model", "blank-model"],
)
def test_put_validates_provider_and_model(ws: Workspace, provider: str, model: str) -> None:
    repo = ws.add("target", config=project_config())
    before = _raw(repo)

    response = _put(provider=provider, model=model)

    assert response.status_code == 422, response.text
    assert isinstance(response.json()["detail"], str)
    assert _raw(repo) == before


@pytest.mark.parametrize(
    ("provider", "variables"),
    [
        ("openai", ["OPENAI_API_KEY"]),
        ("anthropic", ["ANTHROPIC_API_KEY"]),
        ("gemini", ["GOOGLE_API_KEY", "GEMINI_API_KEY"]),
    ],
)
def test_turning_on_without_a_key_names_the_variable(ws: Workspace, provider: str, variables: list[str]) -> None:
    repo = ws.add("target", config=project_config({"enabled": False, "provider": provider, "model": "m"}))
    before = _raw(repo)

    response = _put(provider=provider)

    body = assert_error(response, 409, "missing_api_key")
    assert any(name in body["detail"] for name in variables), body
    assert _raw(repo) == before


@pytest.mark.parametrize(
    ("provider", "variable"),
    [
        ("openai", "OPENAI_API_KEY"),
        ("anthropic", "ANTHROPIC_API_KEY"),
        ("gemini", "GOOGLE_API_KEY"),
        ("gemini", "GEMINI_API_KEY"),
    ],
)
def test_a_key_from_the_environment_is_enough_and_is_never_exposed(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch, provider: str, variable: str
) -> None:
    repo = ws.add("target", config=project_config())
    monkeypatch.setenv(variable, SECRET)

    response = _put(provider=provider)

    assert response.status_code == 200, response.text
    assert response.json()["llm"]["has_api_key"] is True
    assert SECRET not in response.text
    assert SECRET.encode() not in _raw(repo)


def test_a_key_in_the_file_is_enough_stays_there_and_is_never_exposed(ws: Workspace) -> None:
    repo = ws.add(
        "target", config=project_config({"enabled": False, "provider": "openai", "model": "m", "api_key": SECRET})
    )
    client = TestClient(app)

    saved = _put(provider="openai", model="other")
    status = client.get("/projects/status", params={"project": "target"})
    listing = client.get("/projects")

    assert saved.status_code == 200, saved.text
    assert status.status_code == 200, status.text
    assert status.json()["llm"]["has_api_key"] is True
    assert "api_key" not in status.json()["llm"]
    for response in (saved, status, listing):
        assert SECRET not in response.text
    assert _llm(repo)["api_key"] == SECRET


def test_turning_off_needs_no_key(ws: Workspace) -> None:
    ws.add("target", config=project_config({"enabled": True, "provider": "openai", "model": "m"}))

    response = _put(enabled=False, provider="openai")

    assert response.status_code == 200, response.text
    assert response.json()["llm"]["enabled"] is False


@pytest.mark.parametrize("provider", ["ollama", "opencode"])
def test_providers_that_need_no_key(ws: Workspace, provider: str) -> None:
    ws.add("target", config=project_config({"enabled": False, "provider": provider, "model": "m"}))

    response = _put(provider=provider, model="opencode/x" if provider == "opencode" else "m")

    assert response.status_code == 200, response.text


@pytest.mark.parametrize("enabled", [True, False], ids=["turning-on", "turning-off"])
@pytest.mark.parametrize("field", ["api_key", "base_url", "cheap_model", "premium_model"])
def test_changing_provider_with_its_settings_filled_is_a_conflict(ws: Workspace, field: str, enabled: bool) -> None:
    value = f"value-of-{SECRET}"
    repo = ws.add(
        "target", config=project_config({"enabled": True, "provider": "openai", "model": "m", field: value})
    )
    before = _raw(repo)

    response = _put(enabled=enabled, provider="ollama")

    body = assert_error(response, 409, "provider_settings_conflict")
    assert body["fields"] == [field]
    assert value not in response.text
    assert _raw(repo) == before


def test_the_conflict_lists_every_filled_field(ws: Workspace) -> None:
    ws.add(
        "target",
        config=project_config(
            {"provider": "openai", "model": "m", "api_key": SECRET, "base_url": "", "premium_model": "big"}
        ),
    )

    response = _put(provider="ollama")

    body = assert_error(response, 409, "provider_settings_conflict")
    assert sorted(body["fields"]) == ["api_key", "premium_model"]


def test_a_key_without_a_provider_belongs_to_the_default_one(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = ws.add("target", config=project_config({"model": "m", "api_key": SECRET}))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "another-key")
    before = _raw(repo)

    response = _put(provider="anthropic")

    assert_error(response, 409, "provider_settings_conflict")
    assert _raw(repo) == before


def test_empty_provider_settings_do_not_block_a_change(ws: Workspace) -> None:
    ws.add(
        "target",
        config=project_config(
            {"provider": "openai", "model": "m", "api_key": "", "base_url": "", "cheap_model": "", "premium_model": ""}
        ),
    )

    response = _put(provider="ollama")

    assert response.status_code == 200, response.text


def test_the_same_provider_keeps_its_settings(ws: Workspace) -> None:
    repo = ws.add(
        "target",
        config=project_config({"provider": "ollama", "model": "m", "base_url": "http://localhost:11435"}),
    )

    response = _put(provider="ollama", model="other")

    assert response.status_code == 200, response.text
    assert _llm(repo)["base_url"] == "http://localhost:11435"


def test_put_does_not_create_a_config(ws: Workspace) -> None:
    repo = ws.add("target")

    response = _put(provider="ollama")

    assert_error(response, 409, "not_configured")
    assert not (repo / "featureflow.yaml").exists()


def test_a_value_the_parser_cannot_build_is_an_invalid_config(ws: Workspace) -> None:
    text = HEAD + LLM + "when: 2020-13-45\n"
    repo = _repo_with(ws, text)

    with pytest.raises(_module().LLMSettingsError) as refusal:
        _save(repo)

    assert refusal.value.code == "invalid_config"
    assert _raw(repo) == text.encode("utf-8")
