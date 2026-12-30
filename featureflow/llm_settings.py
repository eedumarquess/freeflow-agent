"""AI settings of a project: changes only the ``llm`` section of its featureflow.yaml."""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

import yaml

from .config import SUPPORTED_LLM_PROVIDERS, get_llm_config
from .errors import CodedError
from .repo_init import CONFIG_FILENAME

OLLAMA_TAGS_URL = "http://localhost:11434/api/tags"
_OLLAMA_TIMEOUT_SECONDS = 180  # the 30 s default is short to load a local model
# Settings that belong to one provider: kept across a change, they would reach the other one.
_PROVIDER_FIELDS = ("api_key", "base_url", "cheap_model", "premium_model")
_KEY_VARIABLES = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GOOGLE_API_KEY or GEMINI_API_KEY",
}


class LLMSettingsError(CodedError):
    """The AI settings were refused; nothing was written."""


def updated_llm_section(current: dict[str, Any], *, enabled: bool, provider: str, model: str) -> dict[str, Any]:
    """The ``llm`` section after the change; raises when the change is not acceptable."""
    provider, model = provider.strip().lower(), model.strip()
    if provider not in SUPPORTED_LLM_PROVIDERS:
        supported = ", ".join(SUPPORTED_LLM_PROVIDERS)
        raise LLMSettingsError("invalid_llm_settings", f"Unknown provider. Expected one of: {supported}", status=422)
    if not model:
        raise LLMSettingsError("invalid_llm_settings", "A model is required", status=422)

    if provider != get_llm_config({"llm": current})["provider"]:
        filled = [name for name in _PROVIDER_FIELDS if str(current.get(name) or "").strip()]
        if filled:
            raise LLMSettingsError(
                "provider_settings_conflict",
                f"Remove these llm settings before changing the provider: {', '.join(filled)}",
                fields=filled,
            )

    section = {**current, "enabled": enabled, "provider": provider, "model": model}
    if enabled:
        section["generate_patch"] = True
        if provider in _KEY_VARIABLES and not get_llm_config({"llm": section})["api_key"]:
            raise LLMSettingsError(
                "missing_api_key",
                f"Missing API key: set {_KEY_VARIABLES[provider]} in the environment",
            )
    if provider == "ollama" and section.get("timeout_seconds") is None:
        section["timeout_seconds"] = _OLLAMA_TIMEOUT_SECONDS
    return section


def _invalid_config() -> LLMSettingsError:
    # No parser message: it quotes lines of the file, which may hold an API key.
    return LLMSettingsError("invalid_config", f"{CONFIG_FILENAME} is not valid")


def _not_editable() -> LLMSettingsError:
    return LLMSettingsError(
        "config_not_editable",
        f"The llm section of {CONFIG_FILENAME} cannot be changed safely; edit the file by hand",
    )


def _replace_llm_section(text: str, section: dict[str, Any], *, has_section: bool) -> str:
    newline = "\r\n" if "\r\n" in text else "\n"
    block = yaml.safe_dump({"llm": section}, sort_keys=False, allow_unicode=True).replace("\n", newline)
    lines = text.splitlines(keepends=True)
    start = next((index for index, line in enumerate(lines) if line.startswith("llm:")), None)
    if start is None:
        if has_section:  # written some other way: appending would leave two sections
            raise _not_editable()
        separator = "" if not text or text.endswith("\n") else newline
        return text + separator + block
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or lines[end].startswith((" ", "\t", "#"))):
        end += 1
    # Blank and comment lines at the end belong to what comes next: keep them.
    while not lines[end - 1].strip() or lines[end - 1].lstrip().startswith("#"):
        end -= 1
    return "".join(lines[:start]) + block + "".join(lines[end:])


def write_llm_settings(repo: Path, *, enabled: bool, provider: str, model: str) -> None:
    path = repo / CONFIG_FILENAME
    try:
        raw = path.read_bytes()
    except FileNotFoundError as exc:
        raise LLMSettingsError("not_configured", f"The project has no {CONFIG_FILENAME}") from exc
    try:
        text = raw.decode("utf-8")
        bom = "\ufeff" if text.startswith("\ufeff") else ""
        text = text[len(bom) :]
        data = yaml.safe_load(text) or {}
    except (ValueError, yaml.YAMLError) as exc:  # ValueError: bad UTF-8 or an impossible date
        raise _invalid_config() from exc
    if not isinstance(data, dict) or not isinstance(data.get("llm") or {}, dict):
        raise _invalid_config()

    section = updated_llm_section(data.get("llm") or {}, enabled=enabled, provider=provider, model=model)
    result = _replace_llm_section(text, section, has_section="llm" in data)
    try:
        reread = yaml.safe_load(result)
    except yaml.YAMLError as exc:
        raise _not_editable() from exc
    # Every other section as before, and the llm one exactly as intended.
    if reread != {**data, "llm": section}:
        raise _not_editable()

    handle, temporary = tempfile.mkstemp(prefix=f"{CONFIG_FILENAME}.", suffix=".tmp", dir=repo)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write((bom + result).encode("utf-8"))
        Path(temporary).replace(path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def list_ollama_models() -> dict[str, Any]:
    """Models of the local Ollama. The address is fixed: nothing from a request reaches it."""
    try:
        with urllib.request.urlopen(OLLAMA_TAGS_URL, timeout=2) as response:
            names = [str(item["name"]) for item in json.load(response)["models"]]
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return {"running": False, "models": []}
    return {"running": True, "models": names}
