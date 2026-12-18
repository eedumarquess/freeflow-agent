from __future__ import annotations

from typing import Any

from featureflow.config import get_llm_config
from featureflow.llm.modes import cfg_for_mode, get_mode_profile, resolve_mode, uses_llm


def _cfg(**llm: Any) -> dict[str, Any]:
    base = {"enabled": True, "provider": "openai", "model": "gpt-4.1-mini", "api_key": "k"}
    base.update(llm)
    return {"project": {}, "runs": {}, "security": {}, "llm": base}


def test_default_mode_is_standard() -> None:
    assert resolve_mode(_cfg(), {}) == "standard"


def test_config_mode_is_used() -> None:
    assert resolve_mode(_cfg(mode="cheap"), {}) == "cheap"


def test_run_input_overrides_config() -> None:
    assert resolve_mode(_cfg(mode="cheap"), {"mode": "premium"}) == "premium"


def test_invalid_mode_falls_back_to_standard() -> None:
    assert resolve_mode(_cfg(mode="turbo"), {"mode": "  "}) == "standard"


def test_mode_is_case_insensitive() -> None:
    assert resolve_mode(_cfg(), {"mode": "PREMIUM"}) == "premium"


def test_llm_nodes_per_mode() -> None:
    assert get_mode_profile(_cfg(), "cheap").llm_nodes == frozenset({"PLAN"})
    assert get_mode_profile(_cfg(), "standard").llm_nodes == frozenset({"PLAN", "PROPOSE_CHANGES"})
    assert get_mode_profile(_cfg(), "premium").llm_nodes == frozenset(
        {"PLAN", "PROPOSE_CHANGES", "DIAGNOSE", "REVIEW"}
    )


def test_mode_specific_models() -> None:
    cfg = _cfg(cheap_model="mini", premium_model="big")
    assert get_mode_profile(cfg, "cheap").model == "mini"
    assert get_mode_profile(cfg, "standard").model == "gpt-4.1-mini"
    assert get_mode_profile(cfg, "premium").model == "big"


def test_mode_models_default_to_base_model() -> None:
    assert get_mode_profile(_cfg(), "premium").model == "gpt-4.1-mini"


def test_cheap_mode_shrinks_context() -> None:
    cfg = _cfg(max_repo_tree_entries=250, max_diff_chars=12000, max_key_file_chars=6000)
    cheap = get_llm_config(cfg_for_mode(cfg, "cheap"))
    assert cheap["max_repo_tree_entries"] == 80
    assert cheap["max_diff_chars"] == 4000
    assert cheap["max_key_file_chars"] == 2000


def test_cheap_mode_keeps_smaller_user_limits() -> None:
    cfg = _cfg(max_repo_tree_entries=10)
    assert get_llm_config(cfg_for_mode(cfg, "cheap"))["max_repo_tree_entries"] == 10


def test_cfg_for_mode_does_not_mutate_input_and_sets_model() -> None:
    cfg = _cfg(premium_model="big")
    out = cfg_for_mode(cfg, "premium")
    assert get_llm_config(out)["model"] == "big"
    assert cfg["llm"]["model"] == "gpt-4.1-mini"


def test_uses_llm_requires_enabled() -> None:
    assert uses_llm(_cfg(), "premium", "DIAGNOSE")
    assert not uses_llm(_cfg(), "standard", "DIAGNOSE")
    assert not uses_llm(_cfg(enabled=False), "premium", "PLAN")
