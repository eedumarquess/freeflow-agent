"""Phase 3, item 3 (docs/plano_interface_web.md, 4.7): ``featureflow.change_request``."""

from __future__ import annotations

import importlib
import re
from pathlib import Path
from typing import Any

from featureflow.artifacts import CHANGE_REQUEST_TEMPLATE
from featureflow.contracts import validate_change_request
from jobs_support import FIELDS, VALID_FIELDS

GENERATED = """# Change Request

Intro kept as it is.

## Objective
Dobrar o resultado.

## Scope
- módulo calc

- testes do módulo

## Likely Files
- `src/calc.py`

## Out of scope
- o resto

## Business Rules
- nenhuma regra nova

## Definition of done
- testes passam

## Risks
- baixo

## Notes
- anotação extra
"""

GENERATED_FIELDS = {
    "objective": "Dobrar o resultado.",
    "scope": "- módulo calc\n\n- testes do módulo",
    "out_of_scope": "- o resto",
    "definition_of_done": "- testes passam",
    "risks": "- baixo",
}


def _module() -> Any:
    return importlib.import_module("featureflow.change_request")


def _headings(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.startswith("#")]


def test_read_fields_of_a_generated_plan() -> None:
    assert _module().read_fields(GENERATED) == GENERATED_FIELDS


def test_read_fields_returns_unix_newlines() -> None:
    assert _module().read_fields(GENERATED.replace("\n", "\r\n")) == GENERATED_FIELDS


def test_missing_sections_are_empty_strings() -> None:
    fields = _module().read_fields("# Change Request\n\n## Objective\n- only this\n")

    assert fields == {**{name: "" for name in FIELDS}, "objective": "- only this"}


def test_any_heading_ends_a_section() -> None:
    fields = _module().read_fields("## Objective\n- a\n### Details\n- b\n# Top\n- c\n## Scope\n- d\n")

    assert fields["objective"] == "- a"
    assert fields["scope"] == "- d"


def test_sections_are_recognised_like_the_contract_does() -> None:
    fields = _module().read_fields(
        "Objective: Double it\n\nScope:\n- calc\nOut-of-scope:\n- rest\n\n## Done Criteria\n- green\n\n## Risk\n- low\n"
    )

    assert fields == {
        "objective": "Double it",
        "scope": "- calc",
        "out_of_scope": "- rest",
        "definition_of_done": "- green",
        "risks": "- low",
    }


def test_round_trip_of_a_generated_plan_keeps_everything_else() -> None:
    module = _module()

    text = module.replace_fields(GENERATED, VALID_FIELDS)

    assert module.read_fields(text) == VALID_FIELDS
    assert _headings(text) == _headings(GENERATED)
    for kept in (
        "Intro kept as it is.",
        "## Likely Files\n- `src/calc.py`",
        "## Business Rules\n- nenhuma regra nova",
        "## Notes\n- anotação extra",
    ):
        assert kept in text
    assert "Dobrar o resultado." not in text
    assert module.read_fields(module.replace_fields(text, GENERATED_FIELDS)) == GENERATED_FIELDS


def test_round_trip_of_the_empty_template(tmp_path: Path) -> None:
    module = _module()

    unchanged = module.replace_fields(CHANGE_REQUEST_TEMPLATE, module.read_fields(CHANGE_REQUEST_TEMPLATE))
    assert module.read_fields(unchanged) == module.read_fields(CHANGE_REQUEST_TEMPLATE)
    assert _headings(unchanged) == _headings(CHANGE_REQUEST_TEMPLATE)

    filled = module.replace_fields(CHANGE_REQUEST_TEMPLATE, VALID_FIELDS)
    assert module.read_fields(filled) == VALID_FIELDS
    # The template's own titles stay; no second section is added under the English name.
    assert _headings(filled) == _headings(CHANGE_REQUEST_TEMPLATE)
    path = tmp_path / "change-request.md"
    path.write_text(filled, encoding="utf-8")
    assert validate_change_request(path) == (True, [])


def test_a_missing_section_goes_to_the_end_with_the_english_title() -> None:
    module = _module()
    text = "# Change Request\n\n## Objective\n- a\n\n## Likely Files\n- `src/calc.py`\n"

    updated = module.replace_fields(text, VALID_FIELDS)

    assert module.read_fields(updated) == VALID_FIELDS
    assert updated.index("## Objective") < updated.index("## Likely Files")
    end_of_original = updated.index("- `src/calc.py`")
    for title in ("Scope", "Out of scope", "Definition of done", "Risks"):
        match = re.search(rf"^#+ {title}$", updated, flags=re.MULTILINE)
        assert match and match.start() > end_of_original, title
