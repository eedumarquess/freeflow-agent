"""Turns the LLM's file changes into a unified diff and simulates it. Never writes to disk."""

from __future__ import annotations

import difflib
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import get_llm_config
from .errors import PatchApplyError, PathNotAllowedError, PatchBuildError
from .fs_ops import inspect_patch_limits, limits_from_cfg, reject_traversal, validate_allowed_path
from .llm.models import CodeEdit, FileChange
from .llm.service import LLMServiceError, generate_code_changes
from .unified_diff import apply_hunks, line_ending, parse_unified_diff, relpath_and_kind

_MAX_ATTEMPTS = 2
_NO_NEWLINE_MARKER = "\\ No newline at end of file\n"
# Besides control characters: invalid on Windows, or (":") a drive or alternate data stream.
_FORBIDDEN_PATH_CHARS = frozenset('<>:"|?*')


def is_secret_name(name: str) -> bool:
    """Files that may hold credentials: never sent to the provider, never written."""
    lower = name.lower()
    if lower.endswith((".example", ".sample")):
        return False
    return lower in {".env", "featureflow.yaml"} or lower.startswith(".env.") or lower.endswith((".pem", ".key"))


@dataclass(frozen=True)
class GeneratedPatch:
    patch_text: str
    files: list[str]
    attempts: int


@dataclass(frozen=True)
class _PlannedFile:
    rel: str
    kind: str  # "modify" | "add", as returned by relpath_and_kind
    original: str
    expected: str
    diff: str


def _to_lf(text: str) -> str:
    return text.replace("\r\n", "\n")


def _target(raw: str, repo_root: Path, allowed_roots: list[str], cfg: dict[str, Any]) -> tuple[str, Path]:
    """Validate a path coming from the LLM. Returns (normalized relative path, resolved path)."""
    normalized = raw.replace("\\", "/")
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    try:
        reject_traversal(raw)
        if (
            not parts
            or normalized.startswith("/")
            or any(ord(char) < 32 or char in _FORBIDDEN_PATH_CHARS for char in normalized)
            # Windows drops trailing dots and spaces, which would alias another file.
            or any(part.endswith((".", " ")) for part in parts)
            # Longer names fail only while writing, leaving the patch half applied.
            or any(len(part.encode("utf-8", errors="replace")) > 255 for part in parts)
        ):
            raise PathNotAllowedError(f"Not a valid repository-relative path: {raw!r}")
        rel = "/".join(parts)
        abs_path = (repo_root / rel).resolve(strict=False)
        validate_allowed_path(abs_path, allowed_roots, repo_root)
    except PathNotAllowedError as exc:
        raise PatchBuildError(f"Path not allowed: {raw!r} ({exc})") from exc

    # Both names: resolve() follows symlinks, so "src/.env" may point at an innocent name.
    if is_secret_name(parts[-1]) or is_secret_name(abs_path.name):
        raise PatchBuildError(f"Path may hold credentials: {raw!r}")

    # "outputs" is always writable for the system's own artifacts, never for generated code.
    outputs_dir = str((cfg.get("runs") or {}).get("outputs_dir") or "outputs/runs")
    for protected in ("outputs", outputs_dir):
        protected_abs = (repo_root / protected).resolve(strict=False)
        if abs_path.is_relative_to(protected_abs):
            raise PatchBuildError(f"Path is reserved for run outputs: {raw!r}")
    return rel, abs_path


def _read_source(abs_path: Path, rel: str, max_file_bytes: int) -> str:
    """File content as it is on disk (line endings untouched)."""
    size = abs_path.stat().st_size
    if size > max_file_bytes:
        raise PatchBuildError(f"{rel}: file is too large ({size} bytes, limit {max_file_bytes})")
    try:
        return abs_path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PatchBuildError(f"{rel}: file is not valid UTF-8") from exc


def _apply_edits(content: str, edits: list[CodeEdit], rel: str) -> str:
    for number, edit in enumerate(edits, start=1):
        old_text = _to_lf(edit.old_text)
        first = content.find(old_text)
        if first < 0:
            raise PatchBuildError(f"{rel}: old_text of edit {number} was not found in the file")
        if content.find(old_text, first + 1) >= 0:
            raise PatchBuildError(f"{rel}: old_text of edit {number} occurs more than once in the file")
        content = content[:first] + _to_lf(edit.new_text) + content[first + len(old_text) :]
    return content


def _diff_lines(text: str) -> list[str]:
    """Lines with their "\\n" terminator; unlike splitlines(), nothing else breaks a line."""
    *terminated, last = text.split("\n")
    lines = [line + "\n" for line in terminated]
    if last:
        lines.append(last)
    return lines


def _file_diff(rel: str, kind: str, original: str, new: str) -> str:
    fromfile = "/dev/null" if kind == "add" else f"a/{rel}"
    lines = difflib.unified_diff(_diff_lines(original), _diff_lines(new), fromfile, f"b/{rel}")
    diff = "".join(line if line.endswith("\n") else f"{line}\n{_NO_NEWLINE_MARKER}" for line in lines)
    # difflib prints nothing for an empty new file; the headers alone create it.
    return diff or f"--- {fromfile}\n+++ b/{rel}\n"


def _syntax_error(source: str) -> str:
    """Why ``source`` is not valid Python, or "". It is compiled, never executed."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            compile(source.removeprefix("\ufeff"), "<generated>", "exec", dont_inherit=True)
    except SyntaxError as exc:
        return f"{exc.msg} (line {exc.lineno})"
    except (ValueError, RecursionError, MemoryError) as exc:
        return type(exc).__name__
    return ""


def _check_content(rel: str, original: str, new: str) -> None:
    """Refuse content that is surely broken, so the model can retry before a human reviews it."""
    # JSON reads "\\b" as a backspace: a model that meant a regex word boundary writes it by mistake.
    if "\b" in new and "\b" not in original:
        raise PatchBuildError(
            f"{rel}: the new content has a backspace character (U+0008); "
            "inside JSON a backslash is written twice"
        )
    if rel.lower().endswith(".py"):
        error = _syntax_error(new)
        # A file that was already broken may need more than one round to be fixed.
        if error and not _syntax_error(original):
            raise PatchBuildError(f"{rel}: the new content is not valid Python: {error}")


def _plan_file(change: FileChange, rel: str, abs_path: Path, max_file_bytes: int) -> _PlannedFile:
    if change.action == "create":
        # An existing empty file has no text for an edit to match, so "create" fills it.
        is_empty_file = abs_path.is_file() and abs_path.stat().st_size == 0
        if abs_path.exists() and not is_empty_file:
            raise PatchBuildError(f'{rel}: cannot create, it already exists; use "modify" with "edits"')
        kind = "modify" if is_empty_file else "add"
        original = diff_base = ""
        new = expected = _to_lf(change.content or "")
        if is_empty_file and not new:
            raise PatchBuildError(f"{rel}: the file is already empty")
    else:
        if not abs_path.is_file():
            raise PatchBuildError(f"{rel}: cannot modify, the file does not exist")
        kind, original = "modify", _read_source(abs_path, rel, max_file_bytes)
        diff_base = _to_lf(original)
        eol = line_ending(original)
        if diff_base.replace("\n", eol) != original:
            raise PatchBuildError(f"{rel}: file mixes LF and CRLF line endings; patching would rewrite them")
        new = _apply_edits(diff_base, change.edits or [], rel)
        if new == diff_base:
            raise PatchBuildError(
                f"{rel}: the edits do not change the file (new_text is the same as old_text). "
                "To add lines, such as a missing import, repeat an existing line in new_text "
                "together with the added ones."
            )
        expected = new.replace("\n", eol)

    try:
        size = len(expected.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise PatchBuildError(f"{rel}: new content is not valid Unicode text") from exc
    if size > max_file_bytes:
        raise PatchBuildError(f"{rel}: resulting file is too large ({size} bytes, limit {max_file_bytes})")
    _check_content(rel, diff_base, new)
    return _PlannedFile(rel, kind, original, expected, _file_diff(rel, kind, diff_base, new))


def _simulate(diff: str, planned: list[_PlannedFile]) -> None:
    """Check that apply_patch's own parser turns ``diff`` into exactly the expected contents."""
    try:
        patches = parse_unified_diff(diff)
        if len(patches) != len(planned):
            raise PatchBuildError("Generated diff does not describe the requested files")
        for patch, item in zip(patches, planned):
            if relpath_and_kind(patch) != (item.rel, item.kind):
                raise PatchBuildError(f"{item.rel}: generated diff targets another file")
            if apply_hunks(item.original, patch.hunks) != item.expected:
                raise PatchBuildError(f"{item.rel}: generated diff does not reproduce the expected content")
    except PatchApplyError as exc:
        raise PatchBuildError(f"Generated diff does not apply: {exc}") from exc


def build_unified_diff(
    changes: list[FileChange],
    repo_root: str | Path,
    allowed_roots: list[str],
    cfg: dict[str, Any],
) -> str:
    """Diff that fs_ops.apply_patch accepts for ``changes``; PatchBuildError if there is none."""
    repo = Path(repo_root).resolve(strict=False)
    max_file_bytes, _, _ = limits_from_cfg(cfg)

    planned: list[_PlannedFile] = []
    targets: list[Path] = []
    for change in changes:
        rel, abs_path = _target(change.path, repo, allowed_roots, cfg)
        # Path comparisons ignore case on Windows, where "src/A.py" and "src/a.py" are one file.
        if abs_path in targets:
            raise PatchBuildError(f"{rel}: path listed more than once")
        nested = any(abs_path.is_relative_to(other) or other.is_relative_to(abs_path) for other in targets)
        if nested or any(parent.is_file() for parent in abs_path.parents):
            raise PatchBuildError(f"{rel}: a parent of this path is a file")
        targets.append(abs_path)
        planned.append(_plan_file(change, rel, abs_path, max_file_bytes))

    diff = "".join(item.diff for item in planned)
    violations = inspect_patch_limits(diff, cfg=cfg)["violations"]
    if violations:
        raise PatchBuildError(str(violations[0]["message"]))
    _simulate(diff, planned)
    return diff


def _collect_files(
    steps: list[dict[str, Any]],
    repo_root: Path,
    allowed_roots: list[str],
    cfg: dict[str, Any],
) -> dict[str, str | None]:
    """Content (LF) of the writable files named by the steps; None for files to create."""
    max_file_bytes, _, _ = limits_from_cfg(cfg)
    max_chars = get_llm_config(cfg)["max_codegen_input_chars"]
    files: dict[str, str | None] = {}
    total_chars = 0
    for step in steps:
        try:
            rel, abs_path = _target(str(step.get("file") or ""), repo_root, allowed_roots, cfg)
        except PatchBuildError:
            continue  # not writable, so neither sent to the provider nor changed
        if rel in files or abs_path.is_dir():
            continue
        content = _to_lf(_read_source(abs_path, rel, max_file_bytes)) if abs_path.is_file() else None
        files[rel] = content
        total_chars += len(content or "")
        if total_chars > max_chars:
            # Truncating would make old_text matching unreliable, so fail instead.
            raise PatchBuildError(f"Files to change exceed max_codegen_input_chars ({max_chars}) at {rel}")
    return files


def context_path(raw: str, repo_root: Path, allowed_roots: list[str], cfg: dict[str, Any]) -> str | None:
    """Repository-relative path of an existing file that may be sent as context, else None."""
    try:
        repo = repo_root.resolve(strict=False)
        _, abs_path = _target(raw, repo, allowed_roots, cfg)
        return abs_path.relative_to(repo).as_posix() if abs_path.is_file() else None
    except (PatchBuildError, OSError, ValueError):
        return None


def _add_context_files(
    files: dict[str, str | None],
    context_files: Sequence[str],
    repo_root: Path,
    allowed_roots: list[str],
    cfg: dict[str, Any],
) -> None:
    """Add to ``files`` what may be sent and still fits the budget. Best effort: never an error."""
    max_file_bytes, _, _ = limits_from_cfg(cfg)
    max_chars = get_llm_config(cfg)["max_codegen_input_chars"]
    total_chars = sum(len(content or "") for content in files.values())
    for raw in context_files:
        try:
            rel, abs_path = _target(raw, repo_root, allowed_roots, cfg)
            if rel in files or not abs_path.is_file():
                continue  # a missing file must not be sent as null, which means "create it"
            content = _to_lf(_read_source(abs_path, rel, max_file_bytes))
        except (PatchBuildError, OSError, ValueError):
            continue
        if total_chars + len(content) <= max_chars:
            files[rel] = content
            total_chars += len(content)


def _changed_paths(
    changes: list[FileChange],
    sent: dict[str, str | None],
    repo_root: Path,
    allowed_roots: list[str],
    cfg: dict[str, Any],
) -> list[str]:
    """Normalized paths of ``changes``; only a file whose content was sent can be modified."""
    paths: list[str] = []
    for change in changes:
        rel, _ = _target(change.path, repo_root, allowed_roots, cfg)
        if change.action == "modify" and sent.get(rel) is None:
            raise PatchBuildError(f"{rel}: cannot modify a file whose content was not sent")
        paths.append(rel)
    return paths


def generate_patch(
    story: str,
    change_request_md: str,
    test_plan_md: str,
    steps: list[dict[str, Any]],
    repo_root: str | Path,
    allowed_roots: list[str],
    cfg: dict[str, Any],
    context_files: Sequence[str] = (),
    failure: dict[str, Any] | None = None,
) -> GeneratedPatch:
    """Ask the LLM for code and return an applicable patch, retrying once with the error."""
    repo = Path(repo_root).resolve(strict=False)
    files = _collect_files(steps, repo, allowed_roots, cfg)
    _add_context_files(files, context_files, repo, allowed_roots, cfg)

    feedback = ""
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            output = generate_code_changes(
                story, change_request_md, test_plan_md, steps, files, cfg, feedback=feedback, failure=failure
            )
            changed = _changed_paths(output.files, files, repo, allowed_roots, cfg)
            diff = build_unified_diff(output.files, repo, allowed_roots, cfg)
            return GeneratedPatch(patch_text=diff, files=changed, attempts=attempt)
        except (LLMServiceError, PatchBuildError) as exc:
            feedback = str(exc)
            error = exc

    failure = PatchBuildError(f"Code generation failed after {_MAX_ATTEMPTS} attempts: {feedback}")
    failure.attempts = _MAX_ATTEMPTS
    raise failure from error
