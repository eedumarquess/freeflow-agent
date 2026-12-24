from __future__ import annotations

from pathlib import Path

import pytest

from featureflow.errors import PatchApplyError
from featureflow.fs_ops import apply_patch, inspect_patch_limits
from featureflow.unified_diff import apply_hunks, parse_unified_diff


def _apply(original: str, diff: str) -> str:
    return apply_hunks(original, parse_unified_diff(diff)[0].hunks)


def test_new_file_is_created_with_trailing_newline() -> None:
    diff = "--- /dev/null\n+++ b/x.py\n@@ -0,0 +1,2 @@\n+x = 1\n+y = 2\n"

    assert _apply("", diff) == "x = 1\ny = 2\n"


def test_new_file_honours_no_newline_marker() -> None:
    diff = "--- /dev/null\n+++ b/x.py\n@@ -0,0 +1 @@\n+x = 1\n\\ No newline at end of file\n"

    assert _apply("", diff) == "x = 1"


def test_marker_on_old_side_only_adds_trailing_newline() -> None:
    diff = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n\\ No newline at end of file\n+b\n"

    assert _apply("a", diff) == "b\n"


def test_insertion_without_context_goes_after_the_given_line() -> None:
    diff = "--- a/x.py\n+++ b/x.py\n@@ -1,0 +2 @@\n+new\n"

    assert _apply("a\nb\n", diff) == "a\nnew\nb\n"


def test_removed_line_starting_with_two_dashes_is_not_a_file_header() -> None:
    diff = "--- a/q.sql\n+++ b/q.sql\n@@ -1,2 +1 @@\n--- comment\n select 1;\n"

    assert _apply("-- comment\nselect 1;\n", diff) == "select 1;\n"


def test_lines_beyond_the_hunk_header_count_are_rejected() -> None:
    diff = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n+silently dropped\n"

    with pytest.raises(PatchApplyError):
        parse_unified_diff(diff)


def test_second_file_is_still_split_after_a_counted_hunk() -> None:
    diff = "--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-a\n+b\n--- a/b.py\n+++ b/b.py\n@@ -1 +1 @@\n-c\n+d\n"

    patches = parse_unified_diff(diff)

    assert [patch.new_path for patch in patches] == ["b/a.py", "b/b.py"]


@pytest.mark.parametrize("eol", [b"\n", b"\r\n"])
def test_apply_patch_preserves_line_endings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, eol: bytes) -> None:
    cfg_path = tmp_path / "featureflow.yaml"
    cfg_path.write_text(
        "project: {base_branch: main}\n"
        "runs: {outputs_dir: outputs/runs}\n"
        f"security: {{allowed_write_roots: ['{tmp_path.as_posix()}']}}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("FEATUREFLOW_CONFIG_PATH", str(cfg_path))
    target = tmp_path / "x.py"
    target.write_bytes(eol.join([b"a", b"b", b""]))

    apply_patch(tmp_path, "--- a/x.py\n+++ b/x.py\n@@ -1,2 +1,2 @@\n a\n-b\n+c\n")

    assert target.read_bytes() == eol.join([b"a", b"c", b""])


# Characters str.splitlines() treats as line breaks but that are ordinary file content.
_NOT_LINE_BREAKS = ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029", "\r"]


@pytest.mark.parametrize("char", _NOT_LINE_BREAKS, ids=[f"U+{ord(c):04X}" for c in _NOT_LINE_BREAKS])
def test_only_newline_separates_lines(char: str) -> None:
    diff = f"--- a/x.py\n+++ b/x.py\n@@ -1,2 +1,2 @@\n a{char}b\n-c\n+d{char}e\n"

    assert _apply(f"a{char}b\nc\n", diff) == f"a{char}b\nd{char}e\n"


def test_patch_limits_count_only_newline_separated_lines() -> None:
    diff = "--- /dev/null\n+++ b/x.py\n@@ -0,0 +1 @@\n+a\x0cb\u2028c\n"

    limits = inspect_patch_limits(diff, cfg={"security": {"fs_ops": {"max_diff_lines": 4}}})

    assert limits["diff_lines"] == 4
    assert limits["violations"] == []
