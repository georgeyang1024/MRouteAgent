"""Skill completion in the terminal chat (ADR 0090).

The rules match the panel's frontend/src/skillComplete.js line for line: a
mention only counts at the start of the message, the name field ends at
whitespace or a second slash, and confirming replaces the typed part with
"/name " so the body can follow. Kept out of the widgets so it is testable
without a terminal (as in tui/mrouteagent_tui/view.py).
"""

from __future__ import annotations

import re

_QUERY = re.compile(r"^\s*/([^\s/]*)$")
_LEAD = re.compile(r"^\s*")
_TYPED = re.compile(r"^\s*/[^\s/]*\s*")


def skill_query(draft: str) -> str | None:
    """The name being typed, or None when the popup must stay closed."""
    m = _QUERY.match(draft)
    return m.group(1) if m else None


def filter_skills(skills: list[dict], query: str) -> list[dict]:
    """Case-insensitive substring of the name, in the session's own order."""
    q = query.lower()
    return [s for s in skills if q in str(s.get("name") or "").lower()]


def apply_skill(draft: str, name: str) -> tuple[str, int]:
    """Replace the typed mention with "/name " and put the caret after it."""
    indent = _LEAD.match(draft).group(0)
    rest = _TYPED.sub("", draft).lstrip()
    text = f"{indent}/{name} {rest}"
    return text, len(indent) + len(name) + 2


def move_active(count: int, active: int, delta: int) -> int:
    """The highlighted item, wrapping around at both ends."""
    if not count:
        return 0
    return (active + delta + count) % count
