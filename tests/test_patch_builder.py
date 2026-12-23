"""featureflow.patch_builder: LLM file changes -> unified diff that fs_ops.apply_patch accepts."""
from __future__ import annotations

import importlib
from pathlib import Path

import pytest

import featureflow.errors as errors
import featureflow.llm.models as llm_models
from featureflow.fs_ops import apply_patch
from featureflow.llm.service import LLMServiceError

ROOTS = ["src", "tests"]


def _pb():
    return importlib.import_module("featureflow.patch_builder")


def _cfg(llm: dict | None = None, outputs_dir: str = "outputs/runs", **fs_ops: int) -> dict:
    return {
        "project": {"base_branch": "main"},
        "runs": {"outputs_dir": outputs_dir},
        "security": {"allowed_write_roots": list(ROOTS), "fs_ops": fs_ops},
        "llm": llm or {},
    }


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Repo under tmp_path, with a config that lets apply_patch write inside it."""
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    config = tmp_path / "apply-config.yaml"
    config.write_text(
        "project: {base_branch: main}\n"
        "runs: {outputs_dir: outputs/runs}\n"
        f"security: {{allowed_write_roots: ['{root.as_posix()}']}}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("FEATUREFLOW_CONFIG_PATH", str(config))
    return root


def _write(repo: Path, rel: str, data: bytes) -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _snapshot(repo: Path) -> dict[str, bytes]:
    return {p.relative_to(repo).as_posix(): p.read_bytes() for p in repo.rglob("*") if p.is_file()}


def _modify(path: str, *edits: tuple[str, str]) -> dict:
    return {"path": path, "action": "modify", "edits": [{"old_text": o, "new_text": n} for o, n in edits]}


def _create(path: str, content: str = "x = 1\n") -> dict:
    return {"path": path, "action": "create", "content": content}


def _build(repo: Path, *changes: dict, roots: list[str] | None = None, cfg: dict | None = None) -> str:
    return _pb().build_unified_diff(
        [llm_models.FileChange.model_validate(change) for change in changes],
        repo,
        roots or list(ROOTS),
        cfg or _cfg(),
    )


def _assert_rejected(repo: Path, *changes: dict, mentions: str = "", **kwargs) -> None:
    _pb()
    before = _snapshot(repo)

    with pytest.raises(errors.PatchBuildError) as excinfo:
        _build(repo, *changes, **kwargs)

    assert mentions in str(excinfo.value)
    assert _snapshot(repo) == before


# --- build_unified_diff: valid changes ---------------------------------------


def test_modify_and_create_produce_an_applicable_diff_without_touching_disk(repo: Path) -> None:
    _write(repo, "src/a.py", b"def f():\n    return 1\n")
    before = _snapshot(repo)

    diff = _build(
        repo,
        _modify("src/a.py", ("return 1", "return 2")),
        _create("src/pkg/novo.py", "# ação\ny = 2\n"),
    )

    assert _snapshot(repo) == before
    assert apply_patch(repo, diff) == ["src/a.py", "src/pkg/novo.py"]
    assert (repo / "src/a.py").read_bytes() == b"def f():\n    return 2\n"
    assert (repo / "src/pkg/novo.py").read_bytes() == "# ação\ny = 2\n".encode("utf-8")


def test_edits_in_the_same_file_are_applied_in_sequence(repo: Path) -> None:
    lines = [f"v{i} = {i}" for i in range(30)]
    _write(repo, "src/a.py", ("\n".join(lines) + "\n").encode())

    diff = _build(
        repo,
        _modify(
            "src/a.py",
            ("v2 = 2\n", "w = 1\n"),
            ("w = 1\n", "w = 2\n"),  # only exists after the first edit
            ("v25 = 25\n", "v25 = 0\n"),
        ),
    )
    apply_patch(repo, diff)

    lines[2] = "w = 2"
    lines[25] = "v25 = 0"
    assert (repo / "src/a.py").read_bytes() == ("\n".join(lines) + "\n").encode()


def test_lf_edits_match_crlf_files_and_crlf_is_preserved(repo: Path) -> None:
    _write(repo, "src/a.py", b"a = 1\r\nb = 2\r\nc = 3\r\n")

    diff = _build(repo, _modify("src/a.py", ("a = 1\nb = 2\n", "a = 1\nb = 20\nb2 = 21\n")))
    apply_patch(repo, diff)

    assert (repo / "src/a.py").read_bytes() == b"a = 1\r\nb = 20\r\nb2 = 21\r\nc = 3\r\n"


@pytest.mark.parametrize(
    "original,edit,expected",
    [
        (b"a\nb", ("b", "c"), b"a\nc"),
        (b"a\nb", ("a", "z"), b"z\nb"),
        (b"a\nb", ("b", "b\n"), b"a\nb\n"),
        (b"a\nb\n", ("b\n", "b"), b"a\nb"),
        (b"a\r\nb", ("b", "c"), b"a\r\nc"),
        (b"a\r\nb", ("b", "b\n"), b"a\r\nb\r\n"),
        (b"1\n2\n3\n4\n5\n6\n7\n8\n9", ("1\n", "um\n"), b"um\n2\n3\n4\n5\n6\n7\n8\n9"),
    ],
    ids=["keeps-none", "context-last-line", "gains", "loses", "crlf-none", "crlf-gains", "far-from-eof"],
)
def test_trailing_newline_follows_the_edit(
    repo: Path, original: bytes, edit: tuple[str, str], expected: bytes
) -> None:
    _write(repo, "src/a.txt", original)

    apply_patch(repo, _build(repo, _modify("src/a.txt", edit)))

    assert (repo / "src/a.txt").read_bytes() == expected


def test_create_with_empty_content_yields_an_applicable_patch(repo: Path) -> None:
    diff = _build(repo, _create("src/__init__.py", ""))

    assert apply_patch(repo, diff) == ["src/__init__.py"]
    assert (repo / "src/__init__.py").read_bytes() == b""


def test_lines_looking_like_diff_headers_are_handled(repo: Path) -> None:
    _write(repo, "src/q.sql", b"-- old comment\nselect 1;\n")

    diff = _build(
        repo,
        _modify("src/q.sql", ("-- old comment\n", "++ marker\n-- new comment\n")),
        _create("src/r.sql", "++ a\n-- b\n"),
    )
    apply_patch(repo, diff)

    assert (repo / "src/q.sql").read_bytes() == b"++ marker\n-- new comment\nselect 1;\n"
    assert (repo / "src/r.sql").read_bytes() == b"++ a\n-- b\n"


def test_control_and_unicode_separator_characters_are_kept_as_content(repo: Path) -> None:
    odd = "\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"
    _write(repo, "src/a.py", f"a = '{odd}'\nb = 1\n".encode("utf-8"))

    diff = _build(repo, _modify("src/a.py", ("b = 1", "b = 2")), _create("src/new.py", f"c = '{odd}'\n"))
    apply_patch(repo, diff)

    assert (repo / "src/a.py").read_bytes() == f"a = '{odd}'\nb = 2\n".encode("utf-8")
    assert (repo / "src/new.py").read_bytes() == f"c = '{odd}'\n".encode("utf-8")


# --- build_unified_diff: rejections ------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "../intruso.py",
        "src/../../intruso.py",
        "src\\..\\..\\intruso.py",
        "/tmp/intruso.py",
        "C:/temp/intruso.py",
        "C:intruso.py",
        "other/intruso.py",
        "srcx/intruso.py",
        "intruso.py",
    ],
)
def test_rejects_paths_outside_the_writable_roots(repo: Path, path: str) -> None:
    _assert_rejected(repo, _create(path), mentions="intruso.py")


def test_rejects_absolute_path_even_inside_an_allowed_root(repo: Path) -> None:
    _assert_rejected(repo, _create((repo / "src" / "intruso.py").as_posix()), mentions="intruso.py")


@pytest.mark.parametrize(
    "path,outputs_dir",
    [
        ("outputs/intruso.py", "outputs/runs"),
        ("outputs/runs/r1/intruso.json", "outputs/runs"),
        ("artifacts/runs/r1/intruso.md", "artifacts/runs"),
    ],
)
def test_rejects_run_outputs_even_when_listed_as_allowed_root(repo: Path, path: str, outputs_dir: str) -> None:
    _assert_rejected(
        repo,
        _create(path),
        mentions="intruso",
        roots=["src", "outputs", "artifacts"],
        cfg=_cfg(outputs_dir=outputs_dir),
    )


@pytest.mark.parametrize("second", ["src/a.py", "src/./a.py", "src\\a.py"])
def test_rejects_repeated_path(repo: Path, second: str) -> None:
    _write(repo, "src/a.py", b"a = 1\nb = 2\n")

    _assert_rejected(
        repo,
        _modify("src/a.py", ("a = 1", "a = 10")),
        _modify(second, ("b = 2", "b = 20")),
        mentions="a.py",
    )


@pytest.mark.parametrize(
    "change",
    [
        _modify("src/missing.py", ("a", "b")),
        _create("src/a.py", "other\n"),
        _modify("src/a.py", ("not there", "b")),
        _modify("src/a.py", ("x = 1", "x = 2")),
        _modify("src/a.py", ("y = 2", "y = 2")),
        _modify("src/a.py", ("y = 2", "y = 3"), ("y = 3", "y = 2")),
    ],
    ids=["modify-missing", "create-existing", "old-text-absent", "old-text-twice", "no-op", "edits-cancel-out"],
)
def test_rejects_change_that_cannot_be_applied(repo: Path, change: dict) -> None:
    _write(repo, "src/a.py", b"x = 1\nx = 1\ny = 2\n")

    _assert_rejected(repo, change, mentions=Path(change["path"]).name)


def test_rejects_non_utf8_file(repo: Path) -> None:
    _write(repo, "src/bin.py", b"\xff\xfe abc\n")

    _assert_rejected(repo, _modify("src/bin.py", ("abc", "def")), mentions="bin.py")


@pytest.mark.parametrize(
    "change",
    [
        _modify("src/big.py", ("aaaa", "b")),
        _modify("src/small.py", ("s", "s" * 40)),
        _create("src/created.py", "c" * 40),
    ],
    ids=["source-too-large", "result-too-large", "new-file-too-large"],
)
def test_rejects_file_above_max_file_bytes(repo: Path, change: dict) -> None:
    _write(repo, "src/big.py", b"aaaa\n" + b"z" * 40 + b"\n")
    _write(repo, "src/small.py", b"s\n")

    _assert_rejected(repo, change, mentions=Path(change["path"]).name, cfg=_cfg(max_file_bytes=20))


def test_blocks_diff_above_max_diff_lines(repo: Path) -> None:
    _assert_rejected(repo, _create("src/a.py", "x\n" * 10), cfg=_cfg(max_diff_lines=5))


def test_blocks_diff_above_max_files_changed(repo: Path) -> None:
    _assert_rejected(repo, _create("src/a.py"), _create("src/b.py"), cfg=_cfg(max_files_changed=1))


def test_rejects_file_with_mixed_line_endings_instead_of_rewriting_them(repo: Path) -> None:
    _write(repo, "src/mixed.py", b"a = 1\r\nb = 2\nc = 3\n")

    _assert_rejected(repo, _modify("src/mixed.py", ("c = 3", "c = 4")), mentions="mixed.py")


@pytest.mark.parametrize(
    "changes",
    [
        [_create("src/a.py/inner.py")],
        [_create("src/pkg"), _create("src/pkg/mod.py")],
    ],
    ids=["parent-is-existing-file", "parent-is-created-file"],
)
def test_rejects_new_file_below_another_file(repo: Path, changes: list[dict]) -> None:
    _write(repo, "src/a.py", b"a\n")

    _assert_rejected(repo, *changes, mentions=Path(changes[-1]["path"]).name)


# --- generate_patch ----------------------------------------------------------


def _fake_llm(monkeypatch: pytest.MonkeyPatch, *responses: object) -> list[dict]:
    """Each response is a list of change dicts or an exception; the last one repeats."""
    calls: list[dict] = []

    def _generate_code_changes(story, change_request_md, test_plan_md, steps, files, cfg, feedback="", failure=None):
        calls.append({"story": story, "steps": steps, "files": dict(files), "feedback": feedback})
        response = responses[min(len(calls), len(responses)) - 1]
        if isinstance(response, BaseException):
            raise response
        return llm_models.CodeChangesOutput.model_validate({"files": response})

    monkeypatch.setattr(_pb(), "generate_code_changes", _generate_code_changes)
    return calls


def _generate(repo: Path, *step_files: str, cfg: dict | None = None, roots: list[str] | None = None):
    steps = [
        {"id": f"step-{index}", "file": name, "intent": "i", "reason": "r"}
        for index, name in enumerate(step_files, start=1)
    ]
    return _pb().generate_patch(
        story="story",
        change_request_md="cr",
        test_plan_md="tp",
        steps=steps,
        repo_root=repo,
        allowed_roots=roots or list(ROOTS),
        cfg=cfg or _cfg(),
    )


def test_generate_patch_sends_step_files_and_returns_applicable_patch(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(repo, "src/a.py", b"a = 1\r\nb = 2\r\n")
    calls = _fake_llm(
        monkeypatch,
        [_modify("src/a.py", ("a = 1\nb = 2\n", "a = 1\nb = 3\n")), _create("src/new.py")],
    )
    before = _snapshot(repo)

    result = _generate(repo, "src/a.py", "src/new.py")

    assert _snapshot(repo) == before
    assert calls[0]["files"] == {"src/a.py": "a = 1\nb = 2\n", "src/new.py": None}
    assert calls[0]["story"] == "story"
    assert [step["file"] for step in calls[0]["steps"]] == ["src/a.py", "src/new.py"]
    assert calls[0]["feedback"] == ""
    assert isinstance(result, _pb().GeneratedPatch)
    assert result.files == ["src/a.py", "src/new.py"]
    assert result.attempts == 1
    apply_patch(repo, result.patch_text)
    assert (repo / "src/a.py").read_bytes() == b"a = 1\r\nb = 3\r\n"
    assert (repo / "src/new.py").read_bytes() == b"x = 1\n"


def test_generate_patch_ignores_directories_and_unwritable_step_files(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(repo, "src/pkg/mod.py", b"m\n")
    _write(repo, "README.md", b"readme\n")
    _write(repo, "outputs/runs/r1/run.json", b"{}\n")
    _write(repo.parent, "secret.py", b"token\n")
    calls = _fake_llm(monkeypatch, [_create("src/new.py")])

    _generate(
        repo,
        "src/pkg",
        "README.md",
        "outputs/runs/r1/run.json",
        "../secret.py",
        (repo.parent / "secret.py").as_posix(),
        "src/pkg/mod.py",
        roots=["src", "outputs"],
    )

    assert calls[0]["files"] == {"src/pkg/mod.py": "m\n"}


@pytest.mark.parametrize(
    "contents,llm,fs_ops",
    [
        ([b"12345678\n", b"12345678\n"], {"max_codegen_input_chars": 10}, {}),
        ([b"x" * 50 + b"\n"], {}, {"max_file_bytes": 20}),
        ([b"\xff\xfe\n"], {}, {}),
    ],
    ids=["input-budget", "file-too-large", "not-utf8"],
)
def test_generate_patch_fails_before_calling_the_llm(
    repo: Path, monkeypatch: pytest.MonkeyPatch, contents: list[bytes], llm: dict, fs_ops: dict
) -> None:
    names = [f"src/f{index}.py" for index in range(len(contents))]
    for name, data in zip(names, contents):
        _write(repo, name, data)
    calls = _fake_llm(monkeypatch, [_create("src/new.py")])

    with pytest.raises(errors.PatchBuildError):
        _generate(repo, *names, cfg=_cfg(llm=llm, **fs_ops))

    assert calls == []


def test_generate_patch_accepts_input_exactly_at_the_budget(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(repo, "src/a.py", b"1234\r\n")  # 5 chars once normalized to LF
    calls = _fake_llm(monkeypatch, [_create("src/new.py")])

    _generate(repo, "src/a.py", cfg=_cfg(llm={"max_codegen_input_chars": 5}))

    assert len(calls) == 1


@pytest.mark.parametrize(
    "bad_response",
    [
        LLMServiceError("Code changes response validation failed: boom"),
        [_modify("src/a.py", ("not there", "b"))],
        [_modify("src/unsent.py", ("u", "v"))],
        [_create("other/intruso.py")],
    ],
    ids=["invalid-response", "old-text-absent", "modify-unsent-file", "create-outside-roots"],
)
def test_generate_patch_retries_once_with_the_error_as_feedback(
    repo: Path, monkeypatch: pytest.MonkeyPatch, bad_response: object
) -> None:
    _write(repo, "src/a.py", b"a\n")
    _write(repo, "src/unsent.py", b"u\n")
    calls = _fake_llm(monkeypatch, bad_response, [_modify("src/a.py", ("a", "b"))])

    result = _generate(repo, "src/a.py")

    assert result.attempts == 2
    assert len(calls) == 2
    assert calls[0]["feedback"] == ""
    assert calls[1]["feedback"]
    if isinstance(bad_response, Exception):
        assert str(bad_response) in calls[1]["feedback"]
    else:
        assert Path(bad_response[0]["path"]).name in calls[1]["feedback"]


@pytest.mark.parametrize(
    "bad_response",
    [LLMServiceError("still broken"), [_modify("src/unsent.py", ("u", "v"))]],
    ids=["invalid-response", "modify-unsent-file"],
)
def test_generate_patch_gives_up_after_the_second_failure(
    repo: Path, monkeypatch: pytest.MonkeyPatch, bad_response: object
) -> None:
    _write(repo, "src/a.py", b"a\n")
    _write(repo, "src/unsent.py", b"u\n")
    calls = _fake_llm(monkeypatch, bad_response)

    with pytest.raises(errors.PatchBuildError):
        _generate(repo, "src/a.py")

    assert len(calls) == 2


def test_generate_patch_does_not_retry_other_errors(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _fake_llm(monkeypatch, ConnectionError("network down"))

    with pytest.raises(ConnectionError):
        _generate(repo, "src/new.py")

    assert len(calls) == 1


# --- secrets and empty files -------------------------------------------------


@pytest.mark.parametrize("name", [".env", ".env.local", "featureflow.yaml", "server.pem", "id.key", ".ENV"])
def test_secret_files_are_never_sent_nor_written(repo: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    _write(repo, f"src/{name}", b"API_KEY=sk-secret\n")
    calls = _fake_llm(monkeypatch, [_create("src/new.py")])

    _generate(repo, f"src/{name}")

    assert calls[0]["files"] == {}
    _assert_rejected(repo, _modify(f"src/{name}", ("sk-secret", "x")), mentions=name)


def test_example_env_file_is_not_treated_as_secret(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(repo, "src/.env.example", b"API_KEY=\n")
    calls = _fake_llm(monkeypatch, [_create("src/new.py")])

    _generate(repo, "src/.env.example")

    assert calls[0]["files"] == {"src/.env.example": "API_KEY=\n"}


def test_create_fills_an_existing_empty_file(repo: Path) -> None:
    _write(repo, "src/__init__.py", b"")

    diff = _build(repo, _create("src/__init__.py", "x = 1\n"))

    assert apply_patch(repo, diff) == ["src/__init__.py"]
    assert (repo / "src/__init__.py").read_bytes() == b"x = 1\n"


def test_create_that_keeps_an_empty_file_empty_is_rejected(repo: Path) -> None:
    _write(repo, "src/__init__.py", b"")

    _assert_rejected(repo, _create("src/__init__.py", ""), mentions="__init__.py")


def test_rejects_file_name_longer_than_the_filesystem_allows(repo: Path) -> None:
    _assert_rejected(repo, _create("src/ok.py"), _create("src/" + "a" * 300 + ".py"), mentions="aaaa")


def test_env_symlink_is_treated_as_secret_by_the_name_requested(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(repo, "src/prod.txt", b"API_KEY=sk-secret\n")
    try:
        (repo / "src/.env").symlink_to(repo / "src/prod.txt")
    except OSError:
        pytest.skip("symlinks not available")
    calls = _fake_llm(monkeypatch, [_create("src/new.py")])

    _generate(repo, "src/.env")

    assert calls[0]["files"] == {}


def test_an_edit_that_changes_nothing_is_explained_to_the_model(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Seen with a local model: to add a missing import it sent new_text equal to old_text.
    _write(repo, "src/a.py", b"a = 1\n")
    calls = _fake_llm(monkeypatch, [_modify("src/a.py", ("a = 1\n", "a = 1\n"))])

    with pytest.raises(errors.PatchBuildError):
        _generate(repo, "src/a.py")

    assert "new_text" in calls[1]["feedback"]
    assert "import" in calls[1]["feedback"]


def test_creating_an_existing_file_tells_the_model_to_modify_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Seen with a local model: it sent "create" for a test file it had been given.
    _write(repo, "src/a.py", b"a = 1\n")
    calls = _fake_llm(monkeypatch, [_create("src/a.py")])

    with pytest.raises(errors.PatchBuildError):
        _generate(repo, "src/a.py")

    assert '"modify"' in calls[1]["feedback"]


@pytest.mark.parametrize(
    "change",
    [
        _modify("src/a.py", ("a = 1\n", "a = r'x\\'\"\n")),
        _create("src/new.py", "def broken(:\n    pass\n"),
    ],
    ids=["modify", "create"],
)
def test_python_that_does_not_compile_never_becomes_a_patch(
    repo: Path, monkeypatch: pytest.MonkeyPatch, change: dict
) -> None:
    # Seen with a local model: the patch reached the PATCH gate with an unterminated string.
    _write(repo, "src/a.py", b"a = 1\n")
    calls = _fake_llm(monkeypatch, [change])

    with pytest.raises(errors.PatchBuildError):
        _generate(repo, "src/a.py", "src/new.py")

    assert "not valid Python" in calls[1]["feedback"]
    assert "line 1" in calls[1]["feedback"]


def test_a_file_that_was_already_broken_can_still_be_edited(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(repo, "src/a.py", b"def broken(:\n    pass\nx = 1\n")
    _fake_llm(monkeypatch, [_modify("src/a.py", ("x = 1\n", "x = 2\n"))])

    assert "+x = 2" in _generate(repo, "src/a.py").patch_text


def test_python_syntax_is_only_checked_for_python_files(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_llm(monkeypatch, [_create("src/notes.txt", "def broken(:\n")])

    assert "+def broken(:" in _generate(repo, "src/notes.txt").patch_text


def test_a_new_control_character_is_refused_and_explained(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # JSON "\b" is a backspace, not the regex word boundary the model meant.
    _write(repo, "src/a.py", b"a = 1\n")
    calls = _fake_llm(monkeypatch, [_modify("src/a.py", ("a = 1\n", "a = r'\x08word'\n"))])

    with pytest.raises(errors.PatchBuildError):
        _generate(repo, "src/a.py")

    assert "U+0008" in calls[1]["feedback"]
    assert "backslash" in calls[1]["feedback"]


def test_control_characters_already_in_the_file_are_kept(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(repo, "src/a.py", b"a = '\x1b[0m'\nb = 1\n")
    _fake_llm(monkeypatch, [_modify("src/a.py", ("b = 1\n", "b = 2\n"))])

    assert "+b = 2" in _generate(repo, "src/a.py").patch_text
