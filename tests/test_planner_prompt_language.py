"""Phase 3, item 4: the planner writes the plan in Brazilian Portuguese, with English titles."""

from __future__ import annotations

import re
from pathlib import Path

PROMPT = Path(__file__).resolve().parents[1] / "featureflow" / "prompts" / "planner.md"


def _prompt() -> str:
    return PROMPT.read_text(encoding="utf-8")


def test_the_planner_is_asked_for_brazilian_portuguese() -> None:
    assert re.search(r"brazilian portuguese|portuguese \(brazil|pt-br|portugu[eê]s do brasil", _prompt(), re.IGNORECASE)


def test_the_planner_is_asked_to_keep_the_section_titles_in_english() -> None:
    text = _prompt()

    assert re.search(r"(titles?|headings?)[^.]*english|english[^.]*(titles?|headings?)", text, re.IGNORECASE)
    for title in ("## Objective", "## Scope", "## Out of scope", "## Definition of done", "## Risks"):
        assert title in text
