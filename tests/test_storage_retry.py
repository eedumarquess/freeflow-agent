"""Phase 1, item 2 (docs/plano_interface_web.md, 4.3): run.json survives a concurrent reader.

On Windows, replacing or reading run.json raises PermissionError while another handle is on it.
Writing and reading retry: up to 20 attempts, 25 ms apart, and only for PermissionError.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from featureflow.storage import init_run, read_run, write_run

RUN_ID = "run_retry"


@pytest.fixture
def outputs(tmp_path: Path) -> str:
    outputs_dir = str(tmp_path / "outputs" / "runs")
    init_run(RUN_ID, {"story": "retry"}, outputs_dir, [str(tmp_path)])
    return outputs_dir


class Flaky:
    """Wraps a Path method: run.json calls raise ``error`` for the first ``failures`` times."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, method: str, error: Exception, failures: int) -> None:
        self.calls = 0
        self.error = error
        original = getattr(Path, method)
        flaky = self

        def _wrapped(path: Path, *args: Any, **kwargs: Any) -> Any:
            if not path.name.startswith("run.json"):
                return original(path, *args, **kwargs)
            flaky.calls += 1
            if flaky.calls <= failures:
                raise flaky.error
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, method, _wrapped)


def _denied() -> PermissionError:
    return PermissionError(13, "The process cannot access the file")


def _write(outputs: str, tmp_path: Path, story: str) -> None:
    write_run(RUN_ID, outputs, {"run_id": RUN_ID, "inputs": {"story": story}}, [str(tmp_path)])


def _story_on_disk(outputs: str) -> str:
    with open(Path(outputs) / RUN_ID / "run.json", encoding="utf-8") as handle:
        return json.load(handle)["inputs"]["story"]


@pytest.mark.parametrize("failures", [2, 19])
def test_write_succeeds_after_temporary_permission_errors(
    outputs: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failures: int
) -> None:
    replace = Flaky(monkeypatch, "replace", _denied(), failures)

    _write(outputs, tmp_path, "written")

    assert replace.calls == failures + 1
    assert _story_on_disk(outputs) == "written"


def test_write_gives_up_after_20_attempts_with_the_original_error(
    outputs: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = _denied()
    replace = Flaky(monkeypatch, "replace", error, failures=1000)

    started = time.perf_counter()
    with pytest.raises(PermissionError) as raised:
        _write(outputs, tmp_path, "never")
    elapsed = time.perf_counter() - started

    assert raised.value is error
    assert replace.calls == 20
    assert elapsed >= 0.4, "attempts must be 25 ms apart"
    assert _story_on_disk(outputs) == "retry"


def test_write_does_not_retry_other_errors(outputs: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    replace = Flaky(monkeypatch, "replace", OSError(28, "No space left on device"), failures=1000)

    with pytest.raises(OSError, match="No space left"):
        _write(outputs, tmp_path, "never")

    assert replace.calls == 1


@pytest.mark.parametrize("failures", [2, 19])
def test_read_succeeds_after_temporary_permission_errors(
    outputs: str, monkeypatch: pytest.MonkeyPatch, failures: int
) -> None:
    read = Flaky(monkeypatch, "read_text", _denied(), failures)

    data = read_run(RUN_ID, outputs)

    assert data["inputs"]["story"] == "retry"
    assert read.calls == failures + 1


def test_read_gives_up_after_20_attempts_with_the_original_error(
    outputs: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = _denied()
    read = Flaky(monkeypatch, "read_text", error, failures=1000)

    with pytest.raises(PermissionError) as raised:
        read_run(RUN_ID, outputs)

    assert raised.value is error
    assert read.calls == 20


def test_read_of_a_missing_run_is_not_retried(outputs: str, monkeypatch: pytest.MonkeyPatch) -> None:
    read = Flaky(monkeypatch, "read_text", FileNotFoundError(2, "No such file"), failures=1000)

    with pytest.raises(FileNotFoundError):
        read_run(RUN_ID, outputs)

    assert read.calls == 1


def test_read_of_corrupt_json_is_not_retried(outputs: str, monkeypatch: pytest.MonkeyPatch) -> None:
    (Path(outputs) / RUN_ID / "run.json").write_text("{not json", encoding="utf-8")
    read = Flaky(monkeypatch, "read_text", _denied(), failures=0)

    with pytest.raises(json.JSONDecodeError):
        read_run(RUN_ID, outputs)

    assert read.calls == 1
