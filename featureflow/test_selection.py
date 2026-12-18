"""Impact-based test selection.

Builds a static import map of the repository (``ast``, no code execution) and selects
only the test files that depend, directly or transitively, on the changed files.
Whenever the selection would be unsafe (build/test config changed, nothing mapped,
no Python change), it falls back to the full suite with an explicit reason.
"""

from __future__ import annotations

import ast
import os
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

IGNORED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "outputs",
    "build",
    "dist",
}

# Files whose change can affect any test: always run the full suite.
FULL_SUITE_TRIGGERS = {
    "conftest.py",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "pytest.ini",
    "tox.ini",
    "featureflow.yaml",
}

SOURCE_ROOT_PREFIXES = ("src/",)


@dataclass
class SelectionResult:
    mode: str  # "affected" | "all"
    tests: list[str] = field(default_factory=list)
    reason: str = ""

    def to_dict(self) -> dict[str, object]:
        return {"mode": self.mode, "tests": list(self.tests), "reason": self.reason}


def _normalize(rel_path: str) -> str:
    parts = [p for p in str(rel_path).replace("\\", "/").split("/") if p not in ("", ".")]
    return "/".join(parts)


def _module_name(rel_path: str) -> str | None:
    if not rel_path.endswith(".py"):
        return None
    for prefix in SOURCE_ROOT_PREFIXES:
        if rel_path.startswith(prefix):
            rel_path = rel_path[len(prefix) :]
            break
    parts = rel_path[: -len(".py")].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts or not all(part.isidentifier() for part in parts):
        return None
    return ".".join(parts)


def _is_test_file(rel_path: str) -> bool:
    name = rel_path.rsplit("/", 1)[-1]
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def _is_full_suite_trigger(rel_path: str) -> bool:
    name = rel_path.rsplit("/", 1)[-1]
    if name in FULL_SUITE_TRIGGERS:
        return True
    return name.startswith("requirements") and name.endswith(".txt")


def _index_python_files(repo_root: Path) -> dict[str, str]:
    """Map dotted module name -> repo-relative posix path."""
    index: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS and not d.startswith(".")]
        for filename in filenames:
            if not filename.endswith(".py"):
                continue
            rel = (Path(dirpath) / filename).relative_to(repo_root).as_posix()
            module = _module_name(rel)
            if module and module not in index:
                index[module] = rel
    return index


def _package_of(module: str, rel_path: str) -> str:
    if rel_path.endswith("__init__.py"):
        return module
    return module.rpartition(".")[0]


def _imported_candidates(tree: ast.AST, module: str, rel_path: str) -> set[str]:
    candidates: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                for i in range(1, len(parts) + 1):
                    candidates.add(".".join(parts[:i]))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base_parts = _package_of(module, rel_path).split(".") if module else []
                drop = node.level - 1
                if drop > len(base_parts):
                    continue
                base_parts = base_parts[: len(base_parts) - drop] if drop else base_parts
                base = ".".join(p for p in base_parts if p)
                target = ".".join(p for p in (base, node.module or "") if p)
            else:
                target = node.module or ""
            if target:
                candidates.add(target)
            for alias in node.names:
                if alias.name != "*":
                    candidates.add(".".join(p for p in (target, alias.name) if p))
    return candidates


def _reverse_dependencies(repo_root: Path, index: dict[str, str], known: set[str]) -> dict[str, set[str]]:
    dependents: dict[str, set[str]] = {}
    for module, rel_path in index.items():
        try:
            source = (repo_root / rel_path).read_text(encoding="utf-8")
            tree = ast.parse(source, filename=rel_path)
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
            continue
        for imported in _imported_candidates(tree, module, rel_path):
            if imported in known and imported != module:
                dependents.setdefault(imported, set()).add(module)
    return dependents


def select_affected_tests(repo_root: Path | str, changed_files: list[str]) -> SelectionResult:
    root = Path(repo_root)
    changed = sorted({_normalize(path) for path in changed_files if _normalize(path)})
    if not changed:
        return SelectionResult(mode="all", reason="No changed files detected; running the full suite.")

    triggers = [path for path in changed if _is_full_suite_trigger(path)]
    if triggers:
        return SelectionResult(
            mode="all",
            reason=f"Test/build configuration changed ({', '.join(triggers)}); running the full suite.",
        )

    python_changes = [path for path in changed if path.endswith(".py")]
    if not python_changes:
        return SelectionResult(mode="all", reason="No Python files changed; running the full suite.")

    index = _index_python_files(root)
    changed_modules = {m for m in (_module_name(path) for path in python_changes) if m}
    known = set(index) | changed_modules
    dependents = _reverse_dependencies(root, index, known)

    visited: set[str] = set(changed_modules)
    queue = deque(changed_modules)
    while queue:
        current = queue.popleft()
        for dependent in dependents.get(current, ()):
            if dependent not in visited:
                visited.add(dependent)
                queue.append(dependent)

    selected = {index[m] for m in visited if m in index and _is_test_file(index[m])}
    selected.update(path for path in python_changes if _is_test_file(path) and (root / path).exists())
    if not selected:
        return SelectionResult(
            mode="all",
            reason="No test depends on the changed Python files; running the full suite.",
        )
    return SelectionResult(
        mode="affected",
        tests=sorted(selected),
        reason=f"{len(selected)} test file(s) depend on {len(python_changes)} changed Python file(s).",
    )
