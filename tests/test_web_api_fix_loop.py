"""S13: the API always sends edits.applied_diff (change-request fase3)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from featureflow.storage import init_run, read_run, write_run
from web.api import app


@pytest.mark.parametrize("edits", [None, {"applied_diff": "diff\n"}], ids=["no-edits", "with-applied-diff"])
def test_run_payloads_always_have_applied_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edits: dict | None
) -> None:
    runs_dir = tmp_path / "outputs" / "runs"
    monkeypatch.setattr("web.api._runs_dir", lambda: runs_dir)
    roots = [str(tmp_path)]
    init_run("run_api_applied", {"story": "s"}, str(runs_dir), roots)
    if edits is not None:
        data = read_run("run_api_applied", str(runs_dir))
        data["edits"] = edits
        write_run("run_api_applied", str(runs_dir), data, roots)
    client = TestClient(app)

    single = client.get("/runs/run_api_applied").json()
    listed = client.get("/runs").json()[0]

    for payload in (single, listed):
        assert payload["edits"].get("applied_diff") == (edits or {}).get("applied_diff", "")
