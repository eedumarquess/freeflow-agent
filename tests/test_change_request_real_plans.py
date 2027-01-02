"""Phase 3: the plan form on plans as models and editors really write them."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import featureflow.storage as storage
from featureflow.change_request import read_fields, replace_fields
from jobs_support import VALID_FIELDS, passing_project, seed_run
from project_api_support import Workspace, isolate
from web.api import app

PLAN = """# Change Request

## Objective
Objective: dobrar o resultado

## Scope
- calc

## Out of scope
- o resto

## Definition of done
- rodar:

```bash
# roda os testes
python -m pytest -q
```

```yaml
scope: all
risk: low
```

## Risks
- baixo
Risk: perda de precisão
- nenhum outro
"""


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    return isolate(monkeypatch, tmp_path)


def test_lines_inside_a_code_fence_are_not_titles() -> None:
    fields = read_fields(PLAN)

    assert fields["scope"] == "- calc"
    assert fields["definition_of_done"] == (
        "- rodar:\n\n```bash\n# roda os testes\npython -m pytest -q\n```\n\n```yaml\nscope: all\nrisk: low\n```"
    )


def test_an_unclosed_fence_does_not_swallow_the_next_sections() -> None:
    fields = read_fields("## Scope\n```\n- a\n\n## Risks\n- b\n")

    assert fields["scope"] == "```\n- a"
    assert fields["risks"] == "- b"


def test_saving_without_changes_keeps_the_text_as_it_is() -> None:
    assert replace_fields(PLAN, read_fields(PLAN)) == PLAN


def test_editing_one_field_keeps_the_other_sections_as_they_are() -> None:
    updated = replace_fields(PLAN, {**read_fields(PLAN), "scope": "- calc e testes"})

    assert updated == PLAN.replace("- calc\n", "- calc e testes\n")


def test_a_file_saved_with_a_byte_order_mark_does_not_duplicate_its_first_section(ws: Workspace) -> None:
    repo = passing_project(ws)
    seed_run(repo, "run_plan", storage.STATUS_WAITING_APPROVAL_PLAN, "plan")
    plan_file = repo / "outputs" / "runs" / "run_plan" / "change-request.md"
    plan_file.write_text(
        "## Objective\n- a\n\n## Scope\n- b\n\n## Out of scope\n- c\n\n## Definition of done\n- d\n\n## Risks\n- e\n",
        encoding="utf-8-sig",
    )
    client = TestClient(app)
    url = "/runs/run_plan/change-request"

    assert client.get(url, params={"project": "target"}).json()["objective"] == "- a"
    saved = client.put(url, params={"project": "target"}, json=VALID_FIELDS)

    assert saved.status_code == 200, saved.text
    assert plan_file.read_text(encoding="utf-8").count("## Objective") == 1
