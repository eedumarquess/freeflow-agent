from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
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


def _user_message(prompt: str, input_payload: dict[str, Any]) -> str:
    request_json = json.dumps(input_payload, ensure_ascii=False, indent=2)
    return f"{prompt}\n\nInput JSON:\n{request_json}"


def _build_messages(prompt: str, input_payload: dict[str, Any]) -> list:
    """Build [system, human] messages for any provider (LangChain message types)."""
    try:
        from langchain_core.messages import HumanMessage, SystemMessage
    except Exception as exc:
        raise LLMServiceError("langchain_core messages not available") from exc
    return [
        SystemMessage(content=_system_instruction()),
        HumanMessage(content=_user_message(prompt, input_payload)),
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


# opencode is an agent CLI: here it must behave as a plain model, with no tools and no local context.
_SAFE_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]*")  # never starts like a flag
# Not a config key: with --repo the config belongs to the target, and this runs before any gate.
_OPENCODE_PATH_ENV_VAR = "FEATUREFLOW_OPENCODE_PATH"
_MAX_ERROR_CHARS = 300


def _opencode_executable() -> str:
    configured = os.getenv(_OPENCODE_PATH_ENV_VAR, "").strip()
    if configured:
        path = Path(configured)
        if not path.is_absolute():
            raise LLMServiceError(f"{_OPENCODE_PATH_ENV_VAR} must be an absolute path to the opencode executable")
    else:
        found = shutil.which("opencode")
        # A relative hit comes from the current directory (Windows looks there first),
        # which may be the repository being worked on.
        if not found or not os.path.isabs(found):
            raise LLMServiceError(
                f"opencode executable not found on PATH: install it or set {_OPENCODE_PATH_ENV_VAR}"
            )
        path = Path(found)
    # The npm shim runs through cmd.exe, which would reinterpret the arguments.
    if path.suffix.lower() in (".cmd", ".bat"):
        path = path.parent / "node_modules" / "opencode-ai" / "bin" / "opencode.exe"
    if not path.is_file():
        raise LLMServiceError(f"opencode executable not found: {path}")
    return str(path)


def _opencode_env(model: str, work_dir: Path, config_dir: Path) -> dict[str, str]:
    """Parent environment without its opencode settings. XDG_DATA_HOME stays: the Zen key is there."""
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("OPENCODE_")}
    deny_all: dict[str, Any] = {"permission": {"*": "deny"}, "tools": {"*": False}}
    inline_config = {
        "autoupdate": False,
        "share": "disabled",
        "enabled_providers": [model.split("/", 1)[0]],
        **deny_all,
        "agent": {"freeflow": {"mode": "primary", "prompt": _system_instruction(), **deny_all}},
    }
    env.update(
        PWD=str(work_dir),  # without it (and --dir) opencode reads the parent's project
        XDG_CONFIG_HOME=str(config_dir),
        OPENCODE_DISABLE_PROJECT_CONFIG="1",
        OPENCODE_DISABLE_CLAUDE_CODE="1",
        OPENCODE_CONFIG_CONTENT=json.dumps(inline_config),
    )
    return env


def _opencode_answer(returncode: int, stdout: str, stderr: str) -> str:
    """Text of the answer from the JSON events, one per line."""
    events: list[tuple[str, dict[str, Any]]] = []
    failure = ""
    # Only "\n": JSON strings may hold U+2028, which splitlines() would break on.
    for line in stdout.split("\n"):
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        part = event.get("part") if isinstance(event.get("part"), dict) else {}
        kind = str(event.get("type"))
        if kind == "tool_use" or part.get("type") == "tool":
            raise LLMServiceError("opencode tried to use a tool; the answer was discarded")
        if kind == "error" and not failure:
            error = event.get("error") if isinstance(event.get("error"), dict) else {}
            data = error.get("data") if isinstance(error.get("data"), dict) else {}
            failure = str(data.get("message") or error.get("name") or "unknown error")
        events.append((kind, part))

    if failure:
        raise LLMServiceError(f"opencode error: {failure[:_MAX_ERROR_CHARS]}")
    if returncode != 0:
        raise LLMServiceError(f"opencode exited with code {returncode}: {stderr.strip()[-_MAX_ERROR_CHARS:]}")
    text = "".join(str(part.get("text") or "") for kind, part in events if kind == "text")
    if not text:
        raise LLMServiceError("opencode returned no text")
    return text


def _invoke_opencode(prompt: str, input_payload: dict[str, Any], llm_cfg: dict[str, Any]) -> str:
    model = str(llm_cfg.get("model") or "")
    if not _SAFE_MODEL_NAME.fullmatch(model):
        raise LLMServiceError(f"Invalid opencode model name: {model[:_MAX_ERROR_CHARS]!r}")
    executable = _opencode_executable()
    timeout_seconds = int(llm_cfg["timeout_seconds"])
    message = _user_message(prompt, input_payload)

    try:
        # Files, not pipes: a child that does not read, or a process it leaves behind holding
        # the output, would keep subprocess.run waiting past the timeout.
        with (
            tempfile.TemporaryDirectory(prefix="freeflow-opencode-", ignore_cleanup_errors=True) as tmp,
            tempfile.TemporaryFile() as stdin,
            tempfile.TemporaryFile() as stdout,
            tempfile.TemporaryFile() as stderr,
        ):
            work_dir, config_dir = Path(tmp) / "work", Path(tmp) / "config"
            work_dir.mkdir()
            config_dir.mkdir()
            stdin.write(message.encode("utf-8", errors="replace"))
            stdin.seek(0)
            command = [executable, "run", "-m", model, "--format", "json", "--pure"]
            command += ["--agent", "freeflow", "--title", "freeflow", "--dir", str(work_dir)]
            result = subprocess.run(
                command,
                stdin=stdin,
                stdout=stdout,
                stderr=stderr,
                cwd=work_dir,
                env=_opencode_env(model, work_dir, config_dir),
                timeout=timeout_seconds,
                check=False,
            )
            stdout.seek(0)
            stderr.seek(0)
            answer, errors = (stream.read().decode("utf-8", errors="replace") for stream in (stdout, stderr))
    except subprocess.TimeoutExpired as exc:
        raise LLMServiceError(
            f"opencode timed out after {timeout_seconds}s. Free models have a usage limit, "
            "and opencode retries silently when it is reached."
        ) from exc
    except OSError as exc:
        raise LLMServiceError(f"opencode could not run: {exc}") from exc

    return _opencode_answer(result.returncode, answer, errors)


_PROVIDER_INVOKERS: dict[str, Callable[..., str]] = {
    "openai": _invoke_openai,
    "anthropic": _invoke_anthropic,
    "gemini": _invoke_gemini,
    "ollama": _invoke_ollama,
    "opencode": _invoke_opencode,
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
