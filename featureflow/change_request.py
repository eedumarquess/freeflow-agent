"""The parts of change-request.md a person edits, read and written without touching the rest."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .contracts import SECTION_TITLES, extract_section_start

FIELDS = tuple(SECTION_TITLES)
# The opening line of a code fence; backticks cannot reappear after a backtick fence.
_FENCE = re.compile(r"(`{3,})[^`]*$|(~{3,})")


@dataclass
class _Block:
    """A title line (none for the text before the first one) and the lines under it."""

    title: str | None
    section: str | None  # the field the title stands for, as the contract recognises it
    inline: str  # content on the title line itself, as in "Objective: ..."
    body: list[str] = field(default_factory=list)


def _fenced_lines(lines: list[str]) -> set[int]:
    """Indexes of the lines inside a closed code fence; an unclosed one hides nothing."""
    inside: set[int] = set()
    opening = ""
    start = 0
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not opening:
            match = _FENCE.match(stripped)
            if match:
                opening, start = match.group(1) or match.group(2), index
        elif stripped.startswith(opening) and stripped == stripped[0] * len(stripped):
            inside.update(range(start + 1, index))
            opening = ""
    return inside


def _blocks(text: str) -> list[_Block]:
    blocks = [_Block(title=None, section=None, inline="")]
    lines = text.splitlines()
    code = _fenced_lines(lines)
    for index, line in enumerate(lines):
        # In code, "#" is a comment and "scope:" a key: neither ends a section.
        section, inline = (None, "") if index in code else extract_section_start(line)
        if section is not None or (index not in code and line.strip().startswith("#")):
            blocks.append(_Block(title=line, section=section, inline=inline))
        else:
            blocks[-1].body.append(line)
    return blocks


def _content_bounds(lines: list[str]) -> tuple[int, int]:
    """Start and end of ``lines`` without the blank ones at the edges; (0, 0) when all are blank."""
    filled = [index for index, line in enumerate(lines) if line.strip()]
    return (filled[0], filled[-1] + 1) if filled else (0, 0)


def _trimmed(lines: list[str]) -> str:
    start, end = _content_bounds(lines)
    return "\n".join(lines[start:end])


def normalize_value(value: str) -> str:
    """A field as ``read_fields`` returns it: "\\n" newlines, no blank lines at the edges."""
    return _trimmed(value.splitlines())


def read_fields(text: str) -> dict[str, str]:
    lines: dict[str, list[str]] = {name: [] for name in FIELDS}
    for block in _blocks(text):
        if block.section is None:
            continue
        if block.inline:
            lines[block.section].append(block.inline)
        lines[block.section].extend(block.body)
    return {name: _trimmed(value) for name, value in lines.items()}


def replace_fields(text: str, fields: dict[str, str]) -> str:
    """``text`` with the content of the ``fields`` sections replaced; a missing one goes to the end.

    A section whose value does not change is left exactly as it was written.
    """
    current = read_fields(text)
    changed = {name: value for name, value in fields.items() if normalize_value(value) != current[name]}
    out: list[str] = []
    written: set[str] = set()
    for block in _blocks(text):
        if block.section not in changed:
            out.extend([] if block.title is None else [block.title])
            out.extend(block.body)
            continue
        # "Objective: old value" keeps only its label; the value goes below it.
        title = block.title.split(":", 1)[0] + ":" if block.inline else block.title
        value = "" if block.section in written else normalize_value(changed[block.section])
        written.add(block.section)
        start, end = _content_bounds(block.body)
        out.extend([title, *block.body[:start], *value.splitlines(), *block.body[end:]])
    for name in FIELDS:
        value = normalize_value(changed.get(name, ""))
        if name in written or not value:
            continue
        if out and out[-1].strip():
            out.append("")
        out.extend([f"## {SECTION_TITLES[name]}", *value.splitlines()])
    return "\n".join(out) + "\n"
