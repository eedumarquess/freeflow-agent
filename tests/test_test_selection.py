from __future__ import annotations

from pathlib import Path

from featureflow.test_selection import select_affected_tests


def _write(root: Path, rel: str, content: str = "") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _repo(tmp_path: Path) -> Path:
    _write(tmp_path, "app/__init__.py")
    _write(tmp_path, "app/money.py", "def add(a, b):\n    return a + b\n")
    _write(tmp_path, "app/cart.py", "from app.money import add\n")
    _write(tmp_path, "app/report.py", "from . import cart\n")
    _write(tmp_path, "app/unrelated.py", "X = 1\n")
    _write(tmp_path, "tests/test_money.py", "from app.money import add\n")
    _write(tmp_path, "tests/test_cart.py", "import app.cart\n")
    _write(tmp_path, "tests/test_report.py", "from app import report\n")
    _write(tmp_path, "tests/test_unrelated.py", "from app.unrelated import X\n")
    return tmp_path


def test_direct_and_transitive_dependents_are_selected(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    result = select_affected_tests(root, ["app/money.py"])
    assert result.mode == "affected"
    assert result.tests == ["tests/test_cart.py", "tests/test_money.py", "tests/test_report.py"]


def test_relative_import_is_followed(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    result = select_affected_tests(root, ["app/cart.py"])
    assert result.tests == ["tests/test_cart.py", "tests/test_report.py"]


def test_changed_test_file_is_always_selected(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    result = select_affected_tests(root, ["tests/test_unrelated.py"])
    assert result.mode == "affected"
    assert result.tests == ["tests/test_unrelated.py"]


def test_windows_separators_are_normalized(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    result = select_affected_tests(root, ["app\\unrelated.py"])
    assert result.tests == ["tests/test_unrelated.py"]


def test_conftest_change_falls_back_to_full_suite(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _write(root, "tests/conftest.py")
    result = select_affected_tests(root, ["tests/conftest.py"])
    assert result.mode == "all"
    assert result.tests == []
    assert "conftest.py" in result.reason


def test_build_config_change_falls_back_to_full_suite(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    result = select_affected_tests(root, ["pyproject.toml", "app/money.py"])
    assert result.mode == "all"


def test_python_change_without_mapped_tests_falls_back(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _write(root, "app/orphan.py", "Y = 2\n")
    result = select_affected_tests(root, ["app/orphan.py"])
    assert result.mode == "all"
    assert "no test" in result.reason.lower()


def test_no_changed_files_falls_back(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    result = select_affected_tests(root, [])
    assert result.mode == "all"


def test_only_non_python_changes_skip_python_tests_but_run_full_suite(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    result = select_affected_tests(root, ["README.md"])
    assert result.mode == "all"


def test_deleted_module_still_selects_its_importers(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "app/unrelated.py").unlink()
    result = select_affected_tests(root, ["app/unrelated.py"])
    assert result.tests == ["tests/test_unrelated.py"]


def test_syntax_error_file_does_not_break_selection(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _write(root, "app/broken.py", "def (:\n")
    result = select_affected_tests(root, ["app/money.py"])
    assert "tests/test_money.py" in result.tests


def test_virtualenv_and_node_modules_are_ignored(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _write(root, ".venv/lib/tests/test_x.py", "from app.money import add\n")
    _write(root, "node_modules/pkg/test_y.py", "from app.money import add\n")
    result = select_affected_tests(root, ["app/money.py"])
    assert all(not t.startswith((".venv", "node_modules")) for t in result.tests)


def test_src_layout_modules_are_resolved(tmp_path: Path) -> None:
    _write(tmp_path, "src/pkg/__init__.py")
    _write(tmp_path, "src/pkg/core.py", "V = 1\n")
    _write(tmp_path, "tests/test_core.py", "from pkg.core import V\n")
    result = select_affected_tests(tmp_path, ["src/pkg/core.py"])
    assert result.tests == ["tests/test_core.py"]
