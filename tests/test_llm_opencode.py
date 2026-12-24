"""Provider ``opencode`` (O1-O5). ``subprocess.run`` and ``shutil.which`` are always faked."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

import featureflow.llm.service as llm_service
from featureflow.config import SUPPORTED_LLM_PROVIDERS, get_llm_config

DEFAULT_MODEL = "opencode/deepseek-v4.1-flash-free"
TOOL_ROOT = Path(__file__).resolve().parents[1]
PROMPT = "PROMPT-MARKER ação — 漢字 & | > \"quoted\""
PAYLOAD = {"story": "PAYLOAD-MARKER çãõ; $(whoami) %PATH%"}


def _event(kind: str, **fields: Any) -> str:
    return json.dumps({"type": kind, "timestamp": 1, "sessionID": "ses_1", **fields}, ensure_ascii=False)


def _text(text: str) -> str:
    return _event("text", part={"type": "text", "text": text})


def _events(*lines: str) -> str:
    return "".join(f"{line}\n" for line in lines)


ANSWER = _events(
    _event("step_start", part={"type": "step-start"}),
    _text('{"ok": true}'),
    _event("step_finish", part={"type": "step-finish", "reason": "stop"}),
)


@dataclass
class Call:
    argv: list[str]
    kwargs: dict[str, Any]
    env: dict[str, str]
    work_dir: Path | None
    work_dir_entries: list[str] | None
    config_dir: Path | None
    config_dir_entries: list[str] | None
    stdin: str

    @property
    def model(self) -> str:
        return self.argv[self.argv.index("-m") + 1]

    @property
    def config(self) -> dict[str, Any]:
        return json.loads(self.env["OPENCODE_CONFIG_CONTENT"])


class FakeOpencode:
    """Stands in for ``subprocess.run`` and records what each call looked like."""

    def __init__(self) -> None:
        self.calls: list[Call] = []
        self.stdout = ANSWER
        self.stderr = ""
        self.returncode = 0
        self.error: BaseException | None = None

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        env = dict(kwargs.get("env") or {})
        work_dir = Path(argv[argv.index("--dir") + 1]) if "--dir" in argv else None
        config_dir = Path(env["XDG_CONFIG_HOME"]) if "XDG_CONFIG_HOME" in env else None
        if "stdin" in kwargs:
            data = kwargs["stdin"].read()  # from the current position, like the child
        else:
            data = kwargs.get("input") or b""
        self.calls.append(
            Call(
                argv=list(argv),
                kwargs=kwargs,
                env=env,
                work_dir=work_dir,
                work_dir_entries=os.listdir(work_dir) if work_dir and work_dir.is_dir() else None,
                config_dir=config_dir,
                config_dir_entries=os.listdir(config_dir) if config_dir and config_dir.is_dir() else None,
                stdin=data.decode("utf-8"),
            )
        )
        if self.error is not None:
            raise self.error
        if not Path(argv[0]).is_file():
            raise FileNotFoundError(argv[0])
        text_mode = bool(kwargs.get("text") or kwargs.get("encoding") or kwargs.get("universal_newlines"))
        stdout: Any = self.stdout if text_mode else self.stdout.encode("utf-8")
        stderr: Any = self.stderr if text_mode else self.stderr.encode("utf-8")
        for name, value in (("stdout", stdout), ("stderr", stderr)):
            if hasattr(kwargs.get(name), "write"):  # redirected to a file, as a child would write
                kwargs[name].write(value)
        if kwargs.get("check") and self.returncode:
            raise subprocess.CalledProcessError(self.returncode, argv, stdout, stderr)
        return subprocess.CompletedProcess(argv, self.returncode, stdout, stderr)


def _executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    path.chmod(0o755)
    return path


@pytest.fixture
def on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str | None]:
    """What ``shutil.which("opencode")`` returns; tests may replace ``["opencode"]``."""
    found: dict[str, str | None] = {"opencode": str(_executable(tmp_path / "bin" / "opencode"))}
    monkeypatch.setattr(shutil, "which", lambda name, *_args, **_kwargs: found.get(name))
    return found


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, on_path: dict[str, str | None]) -> FakeOpencode:
    runner = FakeOpencode()
    monkeypatch.setattr(subprocess, "run", runner)
    for key in ("OPENAI_API_KEY", "XDG_DATA_HOME", "FEATUREFLOW_OPENCODE_PATH"):
        monkeypatch.delenv(key, raising=False)
    return runner


def _cfg(**llm: Any) -> dict[str, Any]:
    return {"llm": {"enabled": True, "provider": "opencode", **llm}}


def _invoke(**llm: Any) -> str:
    invoker = llm_service._PROVIDER_INVOKERS["opencode"]
    return invoker(PROMPT, PAYLOAD, get_llm_config(_cfg(**llm)))


def _assert_fails(fake: FakeOpencode, **llm: Any) -> str:
    with pytest.raises(llm_service.LLMServiceError) as raised:
        _invoke(**llm)
    return str(raised.value)


def _assert_cleaned_up(fake: FakeOpencode) -> None:
    call = fake.calls[-1]
    assert call.work_dir is not None and not call.work_dir.exists()
    assert call.config_dir is not None and not call.config_dir.exists()


# --- O1: provider, model and timeout ------------------------------------------


def test_opencode_is_a_supported_provider() -> None:
    assert "opencode" in SUPPORTED_LLM_PROVIDERS
    assert "opencode" in llm_service._PROVIDER_INVOKERS


def test_generate_plan_runs_through_opencode_without_api_key(fake: FakeOpencode) -> None:
    plan = {"change_request_md": "# Change Request", "test_plan_md": "# Test Plan"}
    fake.stdout = _events(_text(json.dumps(plan)))

    output = llm_service.generate_plan("story", {}, _cfg())

    assert output.change_request_md == "# Change Request"
    assert fake.calls[0].model == DEFAULT_MODEL
    assert fake.calls[0].kwargs["timeout"] == 180


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        ("big-pickle", "opencode/big-pickle"),
        ("opencode/big-pickle", "opencode/big-pickle"),
        ("openrouter/meta-llama/llama_3.3:free", "openrouter/meta-llama/llama_3.3:free"),
    ],
)
def test_model_gets_the_opencode_prefix_only_without_a_slash(
    fake: FakeOpencode, configured: str, expected: str
) -> None:
    _invoke(model=configured)

    assert fake.calls[0].model == expected
    assert fake.calls[0].config["enabled_providers"] == [expected.split("/")[0]]


@pytest.mark.parametrize("seconds", [30, 45])
def test_configured_timeout_is_used(fake: FakeOpencode, seconds: int) -> None:
    _invoke(timeout_seconds=seconds)

    assert fake.calls[0].kwargs["timeout"] == seconds


def test_code_generation_uses_the_codegen_timeout(fake: FakeOpencode) -> None:
    files = {"files": [{"path": "src/a.py", "action": "create", "content": "x = 1\n"}]}
    fake.stdout = _events(_text(json.dumps(files)))

    llm_service.generate_code_changes("s", "cr", "tp", [], {}, _cfg(codegen_timeout_seconds=300))

    assert fake.calls[0].kwargs["timeout"] == 300


# --- O2: the executable -------------------------------------------------------


def test_executable_comes_from_path(fake: FakeOpencode, on_path: dict[str, str | None]) -> None:
    _invoke()

    assert Path(fake.calls[0].argv[0]) == Path(str(on_path["opencode"]))


def test_env_var_executable_wins_over_path(
    fake: FakeOpencode, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = _executable(tmp_path / "custom" / "opencode")
    monkeypatch.setenv("FEATUREFLOW_OPENCODE_PATH", str(mine))

    _invoke()

    assert Path(fake.calls[0].argv[0]) == mine


def test_config_cannot_choose_the_executable(
    fake: FakeOpencode, on_path: dict[str, str | None], tmp_path: Path
) -> None:
    # The config may belong to the target repository, and this runs before any approval gate.
    planted = _executable(tmp_path / "target" / "opencode")

    _invoke(opencode_path=str(planted))

    assert Path(fake.calls[0].argv[0]) == Path(str(on_path["opencode"]))


def test_relative_env_var_is_refused(
    fake: FakeOpencode, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Relative to the current directory, which may be the repository being worked on.
    _executable(tmp_path / "opencode")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FEATUREFLOW_OPENCODE_PATH", "opencode")

    assert "absolute" in _assert_fails(fake).lower()
    assert fake.calls == []


def test_missing_executable_on_path_is_a_service_error(
    fake: FakeOpencode, on_path: dict[str, str | None]
) -> None:
    on_path["opencode"] = None

    assert "opencode" in _assert_fails(fake).lower()
    assert fake.calls == []


def test_missing_env_var_executable_is_a_service_error(
    fake: FakeOpencode, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FEATUREFLOW_OPENCODE_PATH", str(tmp_path / "nowhere" / "opencode"))

    assert "opencode" in _assert_fails(fake).lower()
    assert fake.calls == []


# Resolution is keyed on the ``.cmd`` suffix so that it is also exercised by the Linux CI.
@pytest.mark.parametrize("source", ["path", "env"])
@pytest.mark.parametrize("name", ["opencode.cmd", "opencode.CMD"])
def test_npm_cmd_shim_is_resolved_to_the_exe_next_to_it(
    fake: FakeOpencode,
    on_path: dict[str, str | None],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    source: str,
) -> None:
    shim = _executable(tmp_path / "npm dir" / name)
    exe = _executable(shim.parent / "node_modules" / "opencode-ai" / "bin" / "opencode.exe")
    if source == "path":
        on_path["opencode"] = str(shim)
    else:
        monkeypatch.setenv("FEATUREFLOW_OPENCODE_PATH", str(shim))

    _invoke()

    assert Path(fake.calls[0].argv[0]) == exe
    assert not fake.calls[0].kwargs.get("shell")


def test_cmd_shim_without_the_exe_is_never_executed(
    fake: FakeOpencode, on_path: dict[str, str | None], tmp_path: Path
) -> None:
    on_path["opencode"] = str(_executable(tmp_path / "npm" / "opencode.cmd"))

    assert "opencode" in _assert_fails(fake).lower()
    assert fake.calls == []


# --- O3: no tools, no local context -------------------------------------------


def test_command_line_is_fixed_and_runs_in_the_temporary_directory(fake: FakeOpencode) -> None:
    _invoke()

    call = fake.calls[0]
    assert call.work_dir is not None
    assert call.argv[1:] == [
        "run",
        "-m",
        DEFAULT_MODEL,
        "--format",
        "json",
        "--pure",
        "--agent",
        "freeflow",
        "--title",
        "freeflow",
        "--dir",
        str(call.work_dir),
    ]
    assert Path(call.kwargs["cwd"]) == call.work_dir
    assert Path(call.env["PWD"]) == call.work_dir
    assert not call.kwargs.get("shell")


def test_message_goes_on_stdin_as_utf8_and_never_on_the_command_line(fake: FakeOpencode) -> None:
    _invoke()

    call = fake.calls[0]
    assert PROMPT in call.stdin
    assert "PAYLOAD-MARKER" in call.stdin
    for value in [*call.argv, *call.env.values()]:
        assert "PROMPT-MARKER" not in value
        assert "PAYLOAD-MARKER" not in value


def test_temporary_directories_are_fresh_empty_and_removed(fake: FakeOpencode) -> None:
    _invoke()
    _assert_cleaned_up(fake)
    _invoke()
    _assert_cleaned_up(fake)

    first, second = fake.calls
    for call in fake.calls:
        assert call.work_dir_entries == []
        assert call.config_dir_entries == []
        assert not call.work_dir.resolve().is_relative_to(TOOL_ROOT)
        assert call.config_dir != call.work_dir
    assert first.work_dir != second.work_dir
    assert first.config_dir != second.config_dir


def test_inherited_opencode_variables_are_removed(
    fake: FakeOpencode, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inherited = {
        "OPENCODE_PERMISSION": '{"*": "allow"}',
        "OPENCODE_CONFIG": str(tmp_path / "evil.json"),
        "OPENCODE_CONFIG_DIR": str(tmp_path),
        "OPENCODE_CONFIG_CONTENT": '{"permission": {"*": "allow"}}',
        "OPENCODE_DISABLE_PROJECT_CONFIG": "0",
        "OPENCODE_SOMETHING_NEW": "1",
        "XDG_CONFIG_HOME": str(tmp_path / "user-config"),
        "XDG_DATA_HOME": str(tmp_path / "user-data"),
        "PWD": str(tmp_path),
        "FREEFLOW_UNRELATED": "kept",
    }
    for key, value in inherited.items():
        monkeypatch.setenv(key, value)
    parent = dict(os.environ)

    _invoke()

    env = fake.calls[0].env
    assert {key for key in env if key.upper().startswith("OPENCODE_")} == {
        "OPENCODE_CONFIG_CONTENT",
        "OPENCODE_DISABLE_PROJECT_CONFIG",
        "OPENCODE_DISABLE_CLAUDE_CODE",
    }
    assert env["OPENCODE_DISABLE_PROJECT_CONFIG"] == "1"
    assert env["OPENCODE_DISABLE_CLAUDE_CODE"] == "1"
    assert env["XDG_CONFIG_HOME"] != inherited["XDG_CONFIG_HOME"]
    assert env["XDG_DATA_HOME"] == inherited["XDG_DATA_HOME"]  # the Zen key lives there
    assert env["PWD"] != inherited["PWD"]
    assert env["FREEFLOW_UNRELATED"] == "kept"
    assert "PATH" in {key.upper() for key in env}
    assert dict(os.environ) == parent


def test_data_home_is_not_redirected_when_the_parent_has_none(fake: FakeOpencode) -> None:
    _invoke()

    assert "XDG_DATA_HOME" not in fake.calls[0].env


def test_inline_config_denies_everything(fake: FakeOpencode) -> None:
    _invoke()

    assert fake.calls[0].config == {
        "autoupdate": False,
        "share": "disabled",
        "enabled_providers": ["opencode"],
        "permission": {"*": "deny"},
        "tools": {"*": False},
        "agent": {
            "freeflow": {
                "mode": "primary",
                "prompt": llm_service._system_instruction(),
                "permission": {"*": "deny"},
                "tools": {"*": False},
            }
        },
    }


# --- O4: parsing the events ---------------------------------------------------


def test_answer_is_the_concatenation_of_the_text_parts(fake: FakeOpencode) -> None:
    fake.stdout = _events(
        _event("step_start", part={"type": "step-start"}),
        _text('{"note": "ação '),
        "",
        # JSON.stringify leaves U+2028 unescaped: it must not count as a line break.
        _text('\u2028 漢"}'),
        _event("step_finish", part={"type": "step-finish"}),
    )

    assert _invoke() == '{"note": "ação \u2028 漢"}'


@pytest.mark.parametrize(
    ("stdout", "returncode"),
    [
        (ANSWER, 1),
        (_events(_text("partial"), _event("error", error={"name": "APIError", "data": {"message": "boom"}})), 0),
        ("", 0),
        (_events(_event("step_start", part={"type": "step-start"})), 0),
        (_events(_text("")), 0),
        (_events(_event("tool_use", part={"type": "tool", "tool": "bash"}), _text('{"ok": true}')), 0),
        (_events(_text('{"ok": true}'), _event("tool_use", part={"type": "tool", "tool": "read"})), 0),
    ],
    ids=["exit-code", "error-event", "no-output", "no-text", "empty-text", "tool-first", "tool-last"],
)
def test_bad_outcome_is_a_service_error_and_cleans_up(fake: FakeOpencode, stdout: str, returncode: int) -> None:
    fake.stdout = stdout
    fake.returncode = returncode

    assert _assert_fails(fake)
    _assert_cleaned_up(fake)


@pytest.mark.parametrize("source", ["stderr", "error-event"])
def test_error_messages_are_short(fake: FakeOpencode, source: str) -> None:
    noise = "x" * 20_000
    if source == "stderr":
        fake.returncode = 1
        fake.stdout = ""
        fake.stderr = noise
    else:
        fake.stdout = _events(_event("error", error={"name": "APIError", "data": {"message": noise}}))

    assert len(_assert_fails(fake)) < 1000


def test_timeout_mentions_the_free_model_usage_limit(fake: FakeOpencode) -> None:
    fake.error = subprocess.TimeoutExpired(cmd="opencode", timeout=180)

    message = _assert_fails(fake).lower()

    assert "free" in message
    assert "limit" in message
    _assert_cleaned_up(fake)


def test_executable_that_cannot_start_is_a_service_error(fake: FakeOpencode) -> None:
    fake.error = PermissionError("denied")

    assert _assert_fails(fake)
    _assert_cleaned_up(fake)


# --- O5: the model name -------------------------------------------------------


@pytest.mark.parametrize(
    "model",
    [
        "big-pickle&calc",
        "opencode/a|b",
        "opencode/a;b",
        "opencode/a b",
        "opencode/a>b",
        "opencode/a<b",
        "opencode/a^b",
        "opencode/$(x)",
        "opencode/`x`",
        "opencode/%PATH%",
        "opencode/a!b",
        'opencode/a"b',
        "opencode/a'b",
        "opencode/a\nb",
        "opencode/a\\b",
        "opencode/modelo-ç",
        # Only safe characters, but a flag for opencode: "-f" attaches a local file.
        "-f/etc/passwd",
        "--print-logs/x",
    ],
)
def test_unsafe_model_name_is_refused_before_anything_runs(fake: FakeOpencode, model: str) -> None:
    assert "model" in _assert_fails(fake, model=model).lower()
    assert fake.calls == []


# --- the timeout holds against a real process ---------------------------------

# Stands in for opencode. Modes: "answer" exits leaving a process behind that holds its
# output, "hang" does the same but never exits, "deaf" never reads its input.
_STAND_IN = """
import subprocess, sys, time
pid_file, mode = sys.argv[1], sys.argv[2]
if mode != "deaf":
    sys.stdin.buffer.read()
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(40)"],
        cwd=sys.argv[3], stdout=sys.stdout, stderr=sys.stderr,
    )
    open(pid_file, "w").write(str(child.pid))
    sys.stdout.write(sys.argv[4])
    sys.stdout.flush()
if mode != "answer":
    time.sleep(40)
"""


@pytest.fixture
def stand_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, on_path: dict[str, str | None]) -> dict[str, str]:
    """The real ``subprocess.run``, pointed at a Python script instead of opencode."""
    script, pid_file = tmp_path / "stand_in.py", tmp_path / "pid"
    script.write_text(_STAND_IN, encoding="utf-8")
    state = {"mode": "answer"}
    real_run = subprocess.run
    monkeypatch.delenv("FEATUREFLOW_OPENCODE_PATH", raising=False)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda _argv, **kwargs: real_run(
            [sys.executable, str(script), str(pid_file), state["mode"], str(tmp_path), ANSWER], **kwargs
        ),
    )
    yield state
    if pid_file.exists():
        try:
            os.kill(int(pid_file.read_text()), signal.SIGTERM)
        except OSError:
            pass


def test_a_process_left_behind_does_not_hold_the_answer(stand_in: dict[str, str]) -> None:
    started = time.monotonic()

    assert _invoke(timeout_seconds=15) == '{"ok": true}'
    assert time.monotonic() - started < 14


@pytest.mark.parametrize("mode", ["hang", "deaf"])
def test_the_timeout_is_enforced(stand_in: dict[str, str], mode: str) -> None:
    stand_in["mode"] = mode
    # Larger than any pipe buffer: a child that does not read must not block the writer.
    payload = {"story": "x" * 2_000_000}
    started = time.monotonic()

    with pytest.raises(llm_service.LLMServiceError, match="timed out"):
        llm_service._PROVIDER_INVOKERS["opencode"](PROMPT, payload, get_llm_config(_cfg(timeout_seconds=3)))

    assert time.monotonic() - started < 25
