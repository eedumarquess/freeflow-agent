from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from pydantic import ValidationError

from featureflow.config import SUPPORTED_LLM_PROVIDERS, get_llm_config

from .models import CodeChangesOutput, DiagnosisOutput, PlannerOutput, ProposerOutput, ReviewOutput


class LLMServiceError(RuntimeError):
    pass


def _prompts_dir() -> Path:
    return Path(__file__).resolve().parents[1] / "prompts"


def _read_prompt(prompt_name: str) -> str:
    path = _prompts_dir() / prompt_name
    if not path.exists():
        raise LLMServiceError(f"Prompt file not found: {path}")
    return path.read_text(encoding="utf-8").strip()


def _truncate_text(value: Any, max_chars: int) -> str:
    text = str(value or "")
    if len(text) <= max_chars:
        return text
    return text[:max_chars]


def _truncate_middle(value: Any, max_chars: int) -> str:
    """Cut the middle out: in an accumulated diff the latest fix is at the end."""
    text = str(value or "")
    if len(text) <= max_chars:
        return text
    marker = "\n[... truncated: middle omitted ...]\n"
    keep = max_chars - len(marker)
    if keep <= 0:
        return text[-max_chars:]
    head = keep // 2
    return text[:head] + marker + text[head - keep :]


def _build_context_payload(context_dict: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    repo_tree_raw = context_dict.get("repo_tree")
    repo_tree = repo_tree_raw if isinstance(repo_tree_raw, list) else []
    max_repo_tree_entries = int(cfg["max_repo_tree_entries"])
    max_key_file_chars = int(cfg["max_key_file_chars"])
    max_diff_chars = int(cfg["max_diff_chars"])

    key_files_raw = context_dict.get("key_files")
    key_files: dict[str, str] = {}
    if isinstance(key_files_raw, dict):
        for key, value in key_files_raw.items():
            key_files[str(key)] = _truncate_text(value, max_key_file_chars)

    return {
        "repo_tree": [str(item) for item in repo_tree[:max_repo_tree_entries]],
        "key_files": key_files,
        "current_diff": _truncate_text(context_dict.get("current_diff", ""), max_diff_chars),
        "branch": context_dict.get("branch"),
        "base_branch": context_dict.get("base_branch"),
    }


def _extract_json_from_code_fence(raw: str) -> str | None:
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", raw.strip(), flags=re.DOTALL | re.IGNORECASE)
    if not match:
        return None
    return match.group(1).strip()


def _parse_json_object(raw_text: str) -> dict[str, Any]:
    payload_text = raw_text.strip()
    if not payload_text:
        raise LLMServiceError("LLM returned empty response")

    try:
        payload = json.loads(payload_text)
    except json.JSONDecodeError:
        fenced = _extract_json_from_code_fence(payload_text)
        if not fenced:
            raise LLMServiceError("LLM response is not valid JSON")
        try:
            payload = json.loads(fenced)
        except json.JSONDecodeError as exc:
            raise LLMServiceError("LLM response inside code fence is not valid JSON") from exc

    if not isinstance(payload, dict):
        raise LLMServiceError("LLM response JSON must be an object")
    return payload


def _response_to_text(response: Any) -> str:
    content = getattr(response, "content", response)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
                continue
            if isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
                    continue
            parts.append(str(item))
        return "\n".join(parts)
    return str(content)


def _system_instruction() -> str:
    return "Return only valid JSON with no extra text."


def _build_messages(prompt: str, input_payload: dict[str, Any]) -> list:
    """Build [system, human] messages for any provider (LangChain message types)."""
    request_json = json.dumps(input_payload, ensure_ascii=False, indent=2)
    try:
        from langchain_core.messages import HumanMessage, SystemMessage
    except Exception as exc:
        raise LLMServiceError("langchain_core messages not available") from exc
    return [
        SystemMessage(content=_system_instruction()),
        HumanMessage(content=f"{prompt}\n\nInput JSON:\n{request_json}"),
    ]


def _output_cap(llm_cfg: dict[str, Any], client_kwarg: str) -> dict[str, int]:
    """Client kwargs limiting the response size; empty when the call sets no cap."""
    cap = llm_cfg.get("max_output_tokens")
    return {client_kwarg: int(cap)} if cap else {}


def _invoke_openai(prompt: str, input_payload: dict[str, Any], llm_cfg: dict[str, Any]) -> str:
    api_key = str(llm_cfg.get("api_key") or "").strip()
    if not api_key:
        raise LLMServiceError("Missing API key: set llm.api_key or OPENAI_API_KEY")

    try:
        from langchain_openai import ChatOpenAI
    except Exception as exc:
        raise LLMServiceError("langchain-openai is not available") from exc

    model_name = str(llm_cfg.get("model", "gpt-4.1-mini"))
    timeout_seconds = int(llm_cfg.get("timeout_seconds", 30))
    temperature = float(llm_cfg.get("temperature", 0.0))
    client = ChatOpenAI(
        model=model_name,
        temperature=temperature,
        timeout=timeout_seconds,
        api_key=api_key,
        **_output_cap(llm_cfg, "max_tokens"),
    )
    response = client.invoke(_build_messages(prompt, input_payload))
    return _response_to_text(response)


def _invoke_anthropic(prompt: str, input_payload: dict[str, Any], llm_cfg: dict[str, Any]) -> str:
    api_key = str(llm_cfg.get("api_key") or "").strip()
    if not api_key:
        raise LLMServiceError("Missing API key: set llm.api_key or ANTHROPIC_API_KEY")

    try:
        from langchain_anthropic import ChatAnthropic
    except Exception as exc:
        raise LLMServiceError("langchain-anthropic is not available") from exc

    model_name = str(llm_cfg.get("model", "claude-3-5-haiku-20241022"))
    timeout_seconds = int(llm_cfg.get("timeout_seconds", 30))
    temperature = float(llm_cfg.get("temperature", 0.0))
    client = ChatAnthropic(
        model=model_name,
        temperature=temperature,
        timeout=timeout_seconds,
        api_key=api_key,
        **_output_cap(llm_cfg, "max_tokens"),
    )
    response = client.invoke(_build_messages(prompt, input_payload))
    return _response_to_text(response)


def _invoke_gemini(prompt: str, input_payload: dict[str, Any], llm_cfg: dict[str, Any]) -> str:
    api_key = str(llm_cfg.get("api_key") or "").strip()
    if not api_key:
        raise LLMServiceError("Missing API key: set llm.api_key or GOOGLE_API_KEY / GEMINI_API_KEY")

    try:
        from langchain_google_genai import ChatGoogleGenerativeAI
    except Exception as exc:
        raise LLMServiceError("langchain-google-genai is not available") from exc

    model_name = str(llm_cfg.get("model", "gemini-2.0-flash"))
    timeout_seconds = int(llm_cfg.get("timeout_seconds", 30))
    temperature = float(llm_cfg.get("temperature", 0.0))
    client = ChatGoogleGenerativeAI(
        model=model_name,
        temperature=temperature,
        timeout=timeout_seconds,
        api_key=api_key,
        **_output_cap(llm_cfg, "max_output_tokens"),
    )
    response = client.invoke(_build_messages(prompt, input_payload))
    return _response_to_text(response)


def _invoke_ollama(prompt: str, input_payload: dict[str, Any], llm_cfg: dict[str, Any]) -> str:
    base_url = str(llm_cfg.get("base_url") or "").strip()
    if not base_url:
        base_url = "http://localhost:11434"

    try:
        from langchain_ollama import ChatOllama
    except Exception as exc:
        raise LLMServiceError("langchain-ollama is not available") from exc

    model_name = str(llm_cfg.get("model", "llama3.2"))
    timeout_seconds = int(llm_cfg.get("timeout_seconds", 30))
    temperature = float(llm_cfg.get("temperature", 0.0))
    codegen_kwargs: dict[str, Any] = _output_cap(llm_cfg, "num_predict")
    if codegen_kwargs:
        # ChatOllama ignores ``timeout``; its HTTP client only honours client_kwargs.
        codegen_kwargs["client_kwargs"] = {"timeout": timeout_seconds}
    client = ChatOllama(
        model=model_name,
        temperature=temperature,
        base_url=base_url,
        timeout=timeout_seconds,
        # For every call: Ollama's own default (4096 on small GPUs) silently cuts the prompt,
        # and changing the size between calls reloads the model.
        num_ctx=int(llm_cfg["ollama_num_ctx"]),
        # Every prompt asks for a JSON object; small models break the syntax otherwise.
        format="json",
        **codegen_kwargs,
    )
    response = client.invoke(_build_messages(prompt, input_payload))
    return _response_to_text(response)


_PROVIDER_INVOKERS: dict[str, Callable[..., str]] = {
    "openai": _invoke_openai,
    "anthropic": _invoke_anthropic,
    "gemini": _invoke_gemini,
    "ollama": _invoke_ollama,
}


def _invoke_llm(
    prompt_name: str,
    input_payload: dict[str, Any],
    cfg: dict[str, Any],
    *,
    codegen: bool = False,
) -> dict[str, Any]:
    llm_cfg = get_llm_config(cfg)
    if not llm_cfg["enabled"]:
        raise LLMServiceError("LLM is disabled")

    provider = str(llm_cfg.get("provider", "openai")).strip().lower()
    if provider not in SUPPORTED_LLM_PROVIDERS:
        raise LLMServiceError(f"Unsupported LLM provider: {provider}")

    invoker = _PROVIDER_INVOKERS.get(provider)
    if not invoker:
        raise LLMServiceError(f"Unsupported LLM provider: {provider}")

    if codegen:
        llm_cfg["timeout_seconds"] = llm_cfg["codegen_timeout_seconds"]
    else:
        llm_cfg["max_output_tokens"] = None

    prompt = _read_prompt(prompt_name)
    raw = invoker(prompt, input_payload, llm_cfg)
    return _parse_json_object(raw)


def generate_plan(story: str, context_dict: dict[str, Any], cfg: dict[str, Any]) -> PlannerOutput:
    input_payload = {
        "story": story,
        "context": _build_context_payload(context_dict, get_llm_config(cfg)),
    }
    raw = _invoke_llm("planner.md", input_payload, cfg)
    try:
        return PlannerOutput.model_validate(raw)
    except ValidationError as exc:
        raise LLMServiceError(f"Planner response validation failed: {exc}") from exc


def generate_proposed_steps(
    story: str,
    change_request_md: str,
    test_plan_md: str,
    context_dict: dict[str, Any],
    cfg: dict[str, Any],
) -> ProposerOutput:
    input_payload = {
        "story": story,
        "change_request_md": change_request_md,
        "test_plan_md": test_plan_md,
        "context": _build_context_payload(context_dict, get_llm_config(cfg)),
    }
    raw = _invoke_llm("proposer.md", input_payload, cfg)
    try:
        return ProposerOutput.model_validate(raw)
    except ValidationError as exc:
        raise LLMServiceError(f"Proposer response validation failed: {exc}") from exc


def generate_code_changes(
    story: str,
    change_request_md: str,
    test_plan_md: str,
    steps: list[dict[str, Any]],
    files: dict[str, str | None],
    cfg: dict[str, Any],
    feedback: str = "",
    failure: dict[str, Any] | None = None,
) -> CodeChangesOutput:
    """Ask for edits/new files. ``files`` maps path to full content (None: to be created).

    Nothing is truncated here: edits need the exact text, so the caller enforces the budget.
    """
    input_payload = {
        "story": story,
        "change_request_md": change_request_md,
        "test_plan_md": test_plan_md,
        "steps": steps,
        "files": files,
        "feedback": feedback,
        "failure": failure,
    }
    raw = _invoke_llm("coder.md", input_payload, cfg, codegen=True)
    try:
        return CodeChangesOutput.model_validate(raw)
    except ValidationError as exc:
        raise LLMServiceError(f"Code changes response validation failed: {exc}") from exc


def generate_diagnosis(
    story: str,
    failures: list[str],
    test_output: str,
    change_request_md: str,
    applied_files: list[str],
    cfg: dict[str, Any],
) -> DiagnosisOutput:
    llm_cfg = get_llm_config(cfg)
    max_chars = int(llm_cfg["max_diff_chars"])
    # Keep the tail of the output: pytest prints the failure summary last.
    tail = str(test_output or "")[-max_chars:]
    input_payload = {
        "story": story,
        "failures": [str(item) for item in failures][:50],
        "test_output": tail,
        "change_request_md": _truncate_text(change_request_md, int(llm_cfg["max_key_file_chars"])),
        "applied_files": [str(item) for item in applied_files],
    }
    raw = _invoke_llm("diagnoser.md", input_payload, cfg)
    try:
        return DiagnosisOutput.model_validate(raw)
    except ValidationError as exc:
        raise LLMServiceError(f"Diagnosis response validation failed: {exc}") from exc


def generate_review(
    story: str,
    change_request_md: str,
    diff: str,
    test_summary: str,
    cfg: dict[str, Any],
) -> ReviewOutput:
    llm_cfg = get_llm_config(cfg)
    input_payload = {
        "story": story,
        "change_request_md": _truncate_text(change_request_md, int(llm_cfg["max_key_file_chars"])),
        "diff": _truncate_middle(diff, int(llm_cfg["max_diff_chars"])),
        "test_summary": _truncate_text(test_summary, 2000),
    }
    raw = _invoke_llm("reviewer.md", input_payload, cfg)
    try:
        return ReviewOutput.model_validate(raw)
    except ValidationError as exc:
        raise LLMServiceError(f"Review response validation failed: {exc}") from exc
