"""S15: the API exposes patch.diff and always sends edits.patch_text / edits.patch_note."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from featureflow.storage import init_run, read_run, write_run
from web.api import app

PATCH = "--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-a\r\n+ação\r\n"


@pytest.fixture
def runs_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "outputs" / "runs"
    monkeypatch.setattr("web.api._runs_dir", lambda: path)
    return path


def _make_run(runs_dir: Path, run_id: str, **fields: Any) -> str:
    roots = [str(runs_dir.parents[1])]
    init_run(run_id, {"story": "patch"}, str(runs_dir), roots)
    data = read_run(run_id, str(runs_dir))
    data.update(fields)
    write_run(run_id, str(runs_dir), data, roots)
    return run_id


def test_patch_diff_is_a_downloadable_plain_text_artifact(runs_dir: Path) -> None:
    run_id = _make_run(runs_dir, "run_api_patch")
    (runs_dir / run_id / "patch.diff").write_bytes(PATCH.encode("utf-8"))

    response = TestClient(app).get(f"/runs/{run_id}/artifacts/patch.diff")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "patch.diff" in response.headers.get("content-disposition", "")
    assert response.content == PATCH.encode("utf-8")


def test_markdown_artifacts_keep_their_media_type(runs_dir: Path) -> None:
    run_id = _make_run(runs_dir, "run_api_md")
    (runs_dir / run_id / "run-report.md").write_text("# Run Report\n", encoding="utf-8")

    response = TestClient(app).get(f"/runs/{run_id}/artifacts/run-report.md")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")


def test_missing_patch_diff_returns_404(runs_dir: Path) -> None:
    run_id = _make_run(runs_dir, "run_api_no_patch")

    response = TestClient(app).get(f"/runs/{run_id}/artifacts/patch.diff")

    assert response.status_code == 404


@pytest.mark.parametrize("edits", [None, {"patch_text": "diff"}], ids=["no-edits", "old-edits"])
def test_run_payloads_always_have_patch_text_and_patch_note(runs_dir: Path, edits: dict | None) -> None:
    fields = {"edits": edits} if edits is not None else {}
    run_id = _make_run(runs_dir, "run_api_fields", **fields)
    client = TestClient(app)

    single = client.get(f"/runs/{run_id}").json()
    listed = client.get("/runs").json()[0]

    for payload in (single, listed):
        assert payload["edits"]["patch_text"] == (edits or {}).get("patch_text", "")
        assert payload["edits"]["patch_note"] == ""
