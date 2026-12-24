from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

REQUIRED_TOP_LEVEL = ("project", "runs", "security")
DEFAULT_LLM_CONFIG = {
    "enabled": False,
    "provider": "openai",
    "model": "gpt-4.1-mini",
    "api_key": "",
    "base_url": "",
    "timeout_seconds": 30,
    "temperature": 0.0,
    "max_repo_tree_entries": 250,
    "max_diff_chars": 12000,
    "max_key_file_chars": 6000,
    # Code generation only (other LLM calls use timeout_seconds and no output cap);
    # ollama_num_ctx is the exception and applies to every Ollama call.
    "codegen_timeout_seconds": 180,
    "max_output_tokens": 8192,
    "max_codegen_input_chars": 60000,
    "ollama_num_ctx": 32768,
    # Opt-in: PROPOSE_CHANGES asks the LLM for code and the PATCH gate applies it.
    "generate_patch": False,
}

SUPPORTED_LLM_PROVIDERS = ("openai", "anthropic", "gemini", "ollama", "opencode")
# Free Zen model that does not train on or retain the data it receives.
OPENCODE_DEFAULT_MODEL = "opencode/deepseek-v4.1-flash-free"
OPENCODE_DEFAULT_TIMEOUT_SECONDS = 180

REPO_ENV_VAR = "FEATUREFLOW_REPO"
_TOOL_ROOT = Path(__file__).resolve().parents[1]
_repo_override: str | None = None  # the CLI's --repo, for one command only


class RepoNotFoundError(Exception):
    """--repo / FEATUREFLOW_REPO is not an existing directory."""


class ConfigNotFoundError(FileNotFoundError):
    pass


def _llm_api_key_from_env(provider: str, config_api_key: str) -> str:
    """Provider-aware API key: config value or env fallback."""
    key = (config_api_key or "").strip()
    if key:
        return key
    if provider == "openai":
        return os.getenv("OPENAI_API_KEY", "").strip()
    if provider == "anthropic":
        return os.getenv("ANTHROPIC_API_KEY", "").strip()
    if provider == "gemini":
        return os.getenv("GOOGLE_API_KEY", "").strip() or os.getenv("GEMINI_API_KEY", "").strip()
    if provider == "ollama":
        return ""
    return ""


def get_tool_root() -> Path:
    """Folder of freeflow itself (directory containing featureflow package, pyproject.toml)."""
    return _TOOL_ROOT


def set_repo_override(path: str | None) -> str | None:
    """Set the --repo target and return the previous one, to restore it afterwards."""
    global _repo_override
    previous, _repo_override = _repo_override, path
    return previous


def get_target_repo() -> Path | None:
    """Repository chosen with --repo or FEATUREFLOW_REPO; None when neither is set."""
    raw = _repo_override if _repo_override is not None else os.getenv(REPO_ENV_VAR, "")
    if not raw.strip():
        return None
    target = Path(raw).resolve()
    if not target.is_dir():
        raise RepoNotFoundError(f"Repository not found (not an existing directory): {raw}")
    return target


def get_project_root() -> Path:
    """Root of the repository being worked on: the target, or the tool folder by default."""
    return get_target_repo() or _TOOL_ROOT


def cli_command() -> str:
    """How to call the CLI again for the repository being worked on, to suggest to the user."""
    target = get_target_repo()
    return "python -m cli.main" if target is None else f'python -m cli.main --repo "{target}"'


def load_config(path: str | None = None) -> dict:
    root = get_project_root()
    env_path = os.getenv("FEATUREFLOW_CONFIG_PATH")
    selected_path = path or env_path
    config_path = Path(selected_path) if selected_path else root / "featureflow.yaml"
    if not config_path.is_absolute():
        config_path = root / config_path
    if not config_path.exists():
        message = f"Config file not found: {config_path}"
        if not selected_path:
            message += f". Create it with: {cli_command()} init"
        raise ConfigNotFoundError(message)
    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    for key in REQUIRED_TOP_LEVEL:
        if key not in data:
            raise ValueError(f"Missing required config section: {key}")
    return data


def get_allowed_write_roots(cfg: dict) -> list[str]:
    roots: list[str] = []
    security = cfg.get("security", {}) if isinstance(cfg, dict) else {}
    configured = security.get("allowed_write_roots", [])
    if isinstance(configured, list):
        roots.extend(str(item) for item in configured)
    if "outputs" not in roots:
        roots.append("outputs")
    return roots


def _to_int(value: Any, default: int) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_float(value: Any, default: float) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def get_llm_config(cfg: dict[str, Any]) -> dict[str, Any]:
    llm_cfg_raw = cfg.get("llm", {}) if isinstance(cfg, dict) else {}
    if not isinstance(llm_cfg_raw, dict):
        llm_cfg_raw = {}

    merged = dict(DEFAULT_LLM_CONFIG)
    merged.update(llm_cfg_raw)
    merged["enabled"] = bool(merged.get("enabled", False))
    # Strictly the boolean: a quoted "false" must not turn code generation on.
    merged["generate_patch"] = merged.get("generate_patch") is True
    merged["provider"] = (
        str(merged.get("provider", DEFAULT_LLM_CONFIG["provider"])).strip().lower()
        or DEFAULT_LLM_CONFIG["provider"]
    )
    merged["model"] = str(merged.get("model", DEFAULT_LLM_CONFIG["model"])).strip() or DEFAULT_LLM_CONFIG["model"]
    default_timeout = DEFAULT_LLM_CONFIG["timeout_seconds"]
    if merged["provider"] == "opencode":
        default_timeout = OPENCODE_DEFAULT_TIMEOUT_SECONDS
        model = str(llm_cfg_raw.get("model") or "").strip() or OPENCODE_DEFAULT_MODEL
        merged["model"] = model if "/" in model else f"opencode/{model}"
    merged["base_url"] = str(merged.get("base_url", DEFAULT_LLM_CONFIG["base_url"]) or "").strip()
    if merged["provider"] == "ollama" and not merged["base_url"]:
        merged["base_url"] = "http://localhost:11434"
    config_key = str(merged.get("api_key", "") or "").strip()
    merged["api_key"] = _llm_api_key_from_env(merged["provider"], config_key)
    merged["timeout_seconds"] = max(1, _to_int(llm_cfg_raw.get("timeout_seconds"), default_timeout))
    merged["temperature"] = max(0.0, _to_float(merged.get("temperature"), DEFAULT_LLM_CONFIG["temperature"]))
    merged["max_repo_tree_entries"] = max(
        1,
        _to_int(merged.get("max_repo_tree_entries"), DEFAULT_LLM_CONFIG["max_repo_tree_entries"]),
    )
    merged["max_diff_chars"] = max(1, _to_int(merged.get("max_diff_chars"), DEFAULT_LLM_CONFIG["max_diff_chars"]))
    merged["max_key_file_chars"] = max(
        1,
        _to_int(merged.get("max_key_file_chars"), DEFAULT_LLM_CONFIG["max_key_file_chars"]),
    )
    for key in ("codegen_timeout_seconds", "max_output_tokens", "max_codegen_input_chars", "ollama_num_ctx"):
        value = _to_int(merged.get(key), DEFAULT_LLM_CONFIG[key])
        merged[key] = value if value > 0 else DEFAULT_LLM_CONFIG[key]
    return merged


DEFAULT_TEST_COMMAND = ["python", "-m", "pytest", "-q"]
SUPPORTED_TEST_SELECTIONS = ("all", "affected")


def _command_list(value: Any) -> list[list[str]]:
    if not isinstance(value, list):
        return []
    out: list[list[str]] = []
    for item in value:
        if isinstance(item, list) and item and all(isinstance(part, str) for part in item):
            out.append(list(item))
    return out


def get_allowed_commands(cfg: dict[str, Any]) -> list[list[str]]:
    security = cfg.get("security", {}) if isinstance(cfg, dict) else {}
    return _command_list(security.get("allowed_commands", []) if isinstance(security, dict) else [])


def get_allowed_command_prefixes(cfg: dict[str, Any]) -> list[list[str]]:
    """Prefixes that may be extended with repo-relative paths only (see shell.is_command_allowed)."""
    security = cfg.get("security", {}) if isinstance(cfg, dict) else {}
    return _command_list(security.get("allowed_command_prefixes", []) if isinstance(security, dict) else [])


def get_tests_config(cfg: dict[str, Any]) -> dict[str, Any]:
    raw = cfg.get("tests", {}) if isinstance(cfg, dict) else {}
    if not isinstance(raw, dict):
        raw = {}
    selection = str(raw.get("selection", "all") or "all").strip().lower()
    if selection not in SUPPORTED_TEST_SELECTIONS:
        selection = "all"
    command = raw.get("command")
    if not (isinstance(command, list) and command and all(isinstance(part, str) for part in command)):
        command = None
    return {"selection": selection, "command": command}
