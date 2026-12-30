"""Quality plugins (ruff, mypy) run after tests pass.

Each plugin is a base command plus a findings parser. Commands go through the same
allowlist as everything else: the base command must be listed in
``security.allowed_command_prefixes`` and is only extended with repo-relative paths.
A missing tool is reported as ``skipped`` instead of failing the run.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .config import get_allowed_command_prefixes, get_allowed_commands
from .shell import is_command_allowed, run_command

Runner = Callable[..., dict[str, Any]]

_FINDING_LINE = re.compile(r"^[^\s:][^:]*:\d+(?::\d+)?:\s")


@dataclass(frozen=True)
class QualityPlugin:
    name: str
    command: tuple[str, ...]
    description: str


BUILTIN_PLUGINS: dict[str, QualityPlugin] = {
    "ruff": QualityPlugin("ruff", ("ruff", "check", "--output-format=concise"), "Lint (ruff)"),
    "mypy": QualityPlugin("mypy", ("python", "-m", "mypy", "--follow-imports=silent"), "Type check (mypy)"),
}

DEFAULT_MAX_FINDINGS = 50


@dataclass
class PluginResult:
    plugin: str
    status: str  # "passed" | "failed" | "skipped"
    command: list[str] = field(default_factory=list)
    exit_code: int | None = None
    findings: list[str] = field(default_factory=list)
    total_findings: int = 0
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugin": self.plugin,
            "status": self.status,
            "command": list(self.command),
            "exit_code": self.exit_code,
            "findings": list(self.findings),
            "total_findings": self.total_findings,
            "reason": self.reason,
        }


@dataclass
class QualityReport:
    results: list[PluginResult] = field(default_factory=list)
    blocking: bool = False

    @property
    def ok(self) -> bool:
        return all(result.status != "failed" for result in self.results)

    @property
    def blocking_failed(self) -> bool:
        return self.blocking and not self.ok

    def failure_lines(self) -> list[str]:
        lines: list[str] = []
        for result in self.results:
            if result.status == "failed":
                lines.extend(f"[{result.plugin}] {finding}" for finding in result.findings)
        return lines

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "blocking": self.blocking,
            "blocking_failed": self.blocking_failed,
            "results": [result.to_dict() for result in self.results],
        }

    def to_markdown(self) -> str:
        if not self.results:
            return "- No quality plugins configured."
        lines = [f"- Blocking: `{self.blocking}` · Overall: `{'ok' if self.ok else 'issues found'}`"]
        for result in self.results:
            summary = f"- `{result.plugin}`: **{result.status}**"
            if result.status == "failed":
                summary += f" ({result.total_findings} finding(s))"
            if result.reason:
                summary += f" — {result.reason}"
            lines.append(summary)
            lines.extend(f"  - `{finding}`" for finding in result.findings)
            hidden = result.total_findings - len(result.findings)
            if hidden > 0:
                lines.append(f"  - ... {hidden} more")
        return "\n".join(lines)


def get_quality_config(cfg: dict[str, Any]) -> dict[str, Any]:
    raw = cfg.get("quality", {}) if isinstance(cfg, dict) else {}
    if not isinstance(raw, dict):
        raw = {}
    requested = raw.get("plugins", [])
    if not isinstance(requested, list):
        requested = []
    names = [str(name).strip().lower() for name in requested if str(name).strip()]
    plugins = [name for name in dict.fromkeys(names) if name in BUILTIN_PLUGINS]
    unknown = [name for name in dict.fromkeys(names) if name not in BUILTIN_PLUGINS]
    scope = str(raw.get("scope", "changed") or "changed").strip().lower()
    if scope not in ("changed", "all"):
        scope = "changed"
    commands_raw = raw.get("commands", {})
    commands: dict[str, list[str]] = {}
    if isinstance(commands_raw, dict):
        for name, command in commands_raw.items():
            if isinstance(command, list) and command and all(isinstance(part, str) for part in command):
                commands[str(name).lower()] = list(command)
    try:
        max_findings = max(1, int(raw.get("max_findings", DEFAULT_MAX_FINDINGS)))
    except (TypeError, ValueError):
        max_findings = DEFAULT_MAX_FINDINGS
    return {
        "plugins": plugins,
        "unknown_plugins": unknown,
        "blocking": bool(raw.get("blocking", False)),
        "scope": scope,
        "commands": commands,
        "max_findings": max_findings,
    }


def _default_runner(cfg: dict[str, Any]) -> Runner:
    def _run(cmd: list[str], cwd: Path, timeout_seconds: int) -> dict[str, Any]:
        return run_command(
            cmd,
            get_allowed_commands(cfg),
            None,
            "",
            timeout_seconds,
            cwd=cwd,
            allowed_prefixes=get_allowed_command_prefixes(cfg),
        )

    return _run


def _parse_findings(stdout: str, stderr: str) -> list[str]:
    findings = [
        line.rstrip()
        for line in stdout.splitlines()
        if _FINDING_LINE.match(line) and ": note:" not in line
    ]
    if findings:
        return findings
    fallback = [line.rstrip() for line in (stdout or stderr).splitlines() if line.strip()]
    return fallback[:20]


def _looks_not_installed(stderr: str) -> bool:
    text = stderr.lower()
    return "no module named" in text or "not recognized as an internal or external command" in text


def run_quality_checks(
    repo_root: Path | str,
    changed_files: list[str],
    cfg: dict[str, Any],
    runner: Runner | None = None,
    timeout_seconds: int = 300,
) -> QualityReport:
    qcfg = get_quality_config(cfg)
    report = QualityReport(blocking=qcfg["blocking"])
    if not qcfg["plugins"]:
        return report

    run = runner or _default_runner(cfg)
    allowed_commands = get_allowed_commands(cfg)
    allowed_prefixes = get_allowed_command_prefixes(cfg)
    python_files = sorted({p.replace("\\", "/") for p in changed_files if p.replace("\\", "/").endswith(".py")})
    targets = ["."] if qcfg["scope"] == "all" else python_files

    for name in qcfg["plugins"]:
        base = qcfg["commands"].get(name) or list(BUILTIN_PLUGINS[name].command)
        if not targets:
            report.results.append(PluginResult(name, "skipped", reason="No changed Python files."))
            continue
        cmd = [*base, *targets]
        if not is_command_allowed(cmd, allowed_commands, allowed_prefixes):
            report.results.append(
                PluginResult(
                    name,
                    "skipped",
                    command=cmd,
                    reason=f"{base} is not in security.allowed_command_prefixes (allowlist).",
                )
            )
            continue
        try:
            raw = run(cmd, cwd=Path(repo_root), timeout_seconds=timeout_seconds)
        except FileNotFoundError:
            report.results.append(PluginResult(name, "skipped", command=cmd, reason=f"{name} is not installed."))
            continue

        exit_code = raw.get("exit_code")
        stdout = str(raw.get("stdout") or "")
        stderr = str(raw.get("stderr") or "")
        if exit_code == 0:
            report.results.append(PluginResult(name, "passed", command=cmd, exit_code=0))
            continue
        # 127: run_command did not find the executable.
        if exit_code == 127 or _looks_not_installed(stderr):
            report.results.append(
                PluginResult(name, "skipped", command=cmd, exit_code=exit_code, reason=f"{name} is not installed.")
            )
            continue
        if exit_code is None:
            report.results.append(
                PluginResult(name, "failed", command=cmd, reason="Timed out.", findings=[stderr.strip()][:1])
            )
            continue
        findings = _parse_findings(stdout, stderr)
        report.results.append(
            PluginResult(
                name,
                "failed",
                command=cmd,
                exit_code=exit_code,
                findings=findings[: qcfg["max_findings"]],
                total_findings=len(findings),
            )
        )
    return report
