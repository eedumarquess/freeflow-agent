"""Cheap / standard / premium LLM modes.

The mode decides how many workflow nodes call the LLM, which model they use and how
much repository context goes into each prompt:

- cheap: only PLAN calls the LLM (proposals come from the plan's "Likely Files"),
  apart from code generation (see below), with a smaller context and ``llm.cheap_model`` when set.
- standard: PLAN + PROPOSE_CHANGES (the original MVP behavior).
- premium: also DIAGNOSE (failure analysis) and REVIEW (diff review), with
  ``llm.premium_model`` when set.

Code generation is not gated by mode: with ``llm.generate_patch``, PROPOSE_CHANGES
asks for a patch in every mode (cheap included), using that mode's model.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from featureflow.config import get_llm_config

MODES = ("cheap", "standard", "premium")
DEFAULT_MODE = "standard"

_LLM_NODES = {
    "cheap": frozenset({"PLAN"}),
    "standard": frozenset({"PLAN", "PROPOSE_CHANGES"}),
    "premium": frozenset({"PLAN", "PROPOSE_CHANGES", "DIAGNOSE", "REVIEW"}),
}

_CHEAP_CONTEXT_CAPS = {
    "max_repo_tree_entries": 80,
    "max_diff_chars": 4000,
    "max_key_file_chars": 2000,
}


@dataclass(frozen=True)
class ModeProfile:
    name: str
    llm_nodes: frozenset[str]
    model: str


def _normalize(value: Any) -> str | None:
    text = str(value or "").strip().lower()
    return text if text in MODES else None


def resolve_mode(cfg: dict[str, Any], run_inputs: dict[str, Any] | None) -> str:
    """Run input (``inputs.mode``) wins over ``llm.mode``; anything invalid means standard."""
    inputs = run_inputs if isinstance(run_inputs, dict) else {}
    llm_raw = cfg.get("llm", {}) if isinstance(cfg, dict) else {}
    llm_raw = llm_raw if isinstance(llm_raw, dict) else {}
    return _normalize(inputs.get("mode")) or _normalize(llm_raw.get("mode")) or DEFAULT_MODE


def get_mode_profile(cfg: dict[str, Any], mode: str) -> ModeProfile:
    name = _normalize(mode) or DEFAULT_MODE
    llm_raw = cfg.get("llm", {}) if isinstance(cfg, dict) else {}
    llm_raw = llm_raw if isinstance(llm_raw, dict) else {}
    base_model = get_llm_config(cfg)["model"]
    override = str(llm_raw.get(f"{name}_model", "") or "").strip() if name != "standard" else ""
    return ModeProfile(name=name, llm_nodes=_LLM_NODES[name], model=override or base_model)


def cfg_for_mode(cfg: dict[str, Any], mode: str) -> dict[str, Any]:
    """Copy of cfg whose ``llm`` section reflects the mode (model and context limits)."""
    profile = get_mode_profile(cfg, mode)
    out = copy.deepcopy(cfg)
    llm = out.get("llm") if isinstance(out.get("llm"), dict) else {}
    llm = dict(llm)
    llm["model"] = profile.model
    if profile.name == "cheap":
        current = get_llm_config(out)
        for key, cap in _CHEAP_CONTEXT_CAPS.items():
            llm[key] = min(int(current[key]), cap)
    out["llm"] = llm
    return out


def uses_llm(cfg: dict[str, Any], mode: str, node: str) -> bool:
    return bool(get_llm_config(cfg)["enabled"]) and node in get_mode_profile(cfg, mode).llm_nodes
