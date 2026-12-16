"""
Survey definition rules, dependency-free (no config, no database): usable by ordelo_surveys/cli.py --dry-run offline.
    . The SAME rules t_survey_upsert applies in SQL (ordelo_datamodels/telegram/t_surveys.sql); keep both in step:
        ids / option keys fullmatch ^[a-z0-9]{1,8}$; text and labels need a non-whitespace char (SQL: ~ '\\S');
        reminder_text is absent or JSON null (no reminder text), otherwise a string with a non-whitespace char;
        ids unique, option keys unique per question, 1-6 options, at least one message.
    . Re-exported by ordelo_surveys/storage.py (validate_definition) for compatibility.
  Classes/Functions:
    . validate_definition
"""

import re
from typing import Any

_KEY_RE = re.compile(r"[a-z0-9]{1,8}")
_NON_SPACE = re.compile(r"\S")
MAX_OPTIONS = 6
RIDER_DEMO_START = "rider_demo"


def _has_text(v: Any) -> bool:
    return isinstance(v, str) and _NON_SPACE.search(v) is not None


def validate_definition(d: Any) -> list[str]:
    """Rules for the stored definition {"messages": [...], "reminder_text": str|None}. Returns error strings ([] = valid)."""
    if not isinstance(d, dict):
        return ["definition must be an object"]
    errors: list[str] = []
    messages = d.get("messages")
    if not isinstance(messages, list) or not messages:
        return ["messages must be a non-empty list"]
    reminder = d.get("reminder_text")
    if reminder is not None and not _has_text(reminder):
        errors.append("reminder_text must be non-empty text or omitted")
    seen: set[str] = set()
    for i, m in enumerate(messages, 1):
        if not isinstance(m, dict):
            errors.append(f"message {i}: must be an object")
            continue
        mid = m.get("id")
        if not isinstance(mid, str) or not _KEY_RE.fullmatch(mid):
            errors.append(f"message {i}: id must match ^[a-z0-9]{{1,8}}$")
        elif mid in seen:
            errors.append(f"message {i}: duplicate id {mid!r}")
        else:
            seen.add(mid)
        text = m.get("text")
        if not _has_text(text):
            errors.append(f"message {mid or i}: text must be non-empty")
        if "demo_button" in m:
            button = m["demo_button"]
            if not (
                isinstance(button, dict) and button.get("target") == RIDER_DEMO_START
                and _has_text(button.get("label"))
            ):
                errors.append(f"message {mid or i}: demo_button needs a label and target rider_demo")
        if "options" not in m:
            continue
        options = m["options"]
        if not isinstance(options, list) or not 1 <= len(options) <= MAX_OPTIONS:
            errors.append(f"message {mid or i}: needs 1-{MAX_OPTIONS} options")
            continue
        keys: set[str] = set()
        for o in options:
            key = o.get("key") if isinstance(o, dict) else None
            label = o.get("label") if isinstance(o, dict) else None
            if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
                errors.append(f"message {mid or i}: option key must match ^[a-z0-9]{{1,8}}$")
            elif key in keys:
                errors.append(f"message {mid or i}: duplicate option key {key!r}")
            else:
                keys.add(key)
            if not _has_text(label):
                errors.append(f"message {mid or i}: option label must be non-empty")
    return errors
