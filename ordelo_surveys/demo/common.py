"""
Guided demo pieces shared by every bot's demo (rider and restaurant admin): pure, no I/O, no config, no database.
    . Importing this module imports no aiogram and no config (the builders import aiogram when called), so a definition module
      built on its checks stays dependency-free.
    . SURVEYS_DIR: the folder of the shipped JSON files (ordelo_surveys/surveys), resolved once here so no module has to count
      parent directories. Adapters, tests and the CLI use it.
    . Bubble (text + optional inline keyboard), DIVIDER, fill() ({placeholder} substitution, values HTML-escaped).
    . question_bubble / option_reply_bubble: the recap question and the reply to an answer, built from the JSON.
    . Definition checks used by every adapter's validate function: text_field (banner + balanced Telegram HTML),
      check_question, callback_size_errors (the 64-byte DemoTap limit), placeholder_errors, backdoor_number_errors (77 and 44).
    . Nothing here knows a step graph: each adapter owns its steps (ordelo_surveys/demo/engine.py runs the lifecycle).
  Classes/Functions:
    . Bubble, Banner, SURVEYS_DIR, DIVIDER, PLACEHOLDER_RE, FORBIDDEN_CODES, MAX_CALLBACK_BYTES
    . fill, demo_text, step_banner, question_bubble, option_reply_bubble
    . has_text, strings, html_errors, text_field, check_question, callback_size_errors, placeholder_errors, backdoor_number_errors
"""

from __future__ import annotations

import re
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Mapping, NamedTuple

if TYPE_CHECKING:  # aiogram stays out of the import: the definition modules that use the checks below must not load it
    from aiogram.types import InlineKeyboardMarkup

SURVEYS_DIR = Path(__file__).resolve().parent.parent / "surveys"
DIVIDER = "──────────"
ACTION_PREFIX = "\n\n👉 "
FORBIDDEN_CODES = frozenset({"77", "44"})  # the real backdoor codes: never a demo code, never a standalone number in a file
PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")
UNFILLED_RE = re.compile(r"(?:<|&lt;)([A-Z][A-Z_]*)(?:>|&gt;)")
KEY_RE = re.compile(r"[a-z0-9]{1,8}")
NUMBER_RE = re.compile(r"(?<!\d)(77|44)(?!\d)")
TAG_RE = re.compile(r"<(/?)([a-zA-Z]+)[^>]*>")
ALLOWED_TAGS = frozenset({"b", "i", "u", "s", "code", "pre", "a"})
PACKED_PREFIX = len("dm1:") + len(str(2**63)) + 1 + 12 + 1  # run id (up to 19 digits), step id (<=12), action added by the caller
MAX_CALLBACK_BYTES = 64


class Bubble(NamedTuple):
    text: str
    markup: InlineKeyboardMarkup | None = None


class Banner(NamedTuple):
    """What every dummy bubble's banner must start with: a compiled pattern and the words shown in the error."""

    pattern: re.Pattern
    hint: str


def step_banner(total: int) -> Banner:
    """The '<i>🧪 DEMO · Step n/total · ' opening (n from 0 to total; total below 10)."""
    return Banner(re.compile(rf"<i>🧪 DEMO · Step [0-{total}]/{total} · "), f"'<i>🧪 DEMO · Step n/{total} · '")


def fill(text: str, values: Mapping[str, Any]) -> str:
    """Replace {placeholders} with the HTML-escaped values. A name with no value raises KeyError (a validated file has none)."""
    escaped = {k: escape(str(v), quote=False) for k, v in values.items()}
    return PLACEHOLDER_RE.sub(lambda m: escaped[m.group(1)], text)


def demo_text(body: str, banner: str, action: str) -> str:
    """Put the card first, then its italic help and the next action."""
    return f"{body}\n{DIVIDER}\n{banner}{ACTION_PREFIX}{action}"


def _tap(run_id: int, step: str, action: str) -> str:
    from channels.telegram.callbacks import DemoTap

    return DemoTap(r=run_id, s=step, a=action).pack()


def question_bubble(defn: dict, run_id: int, fill_text: Callable[[str], str]) -> Bubble:
    """The recap question and one DemoTap button per option."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    q = defn["question"]
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=o["label"], callback_data=_tap(run_id, "question", o["key"]))]
                         for o in q["options"]]
    )
    return Bubble(demo_text(fill_text(q["text"]), fill_text(q["banner"]), fill_text(q["action"])), kb)


def option_reply_bubble(defn: dict, run_id: int, key: str, fill_text: Callable[[str], str]) -> Bubble | None:
    """The reply to a recorded answer; an option with replay_button also gets the 🔁 button. None if the key is unknown."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    o = next((o for o in defn["question"]["options"] if o["key"] == key), None)
    if o is None:
        return None
    kb = None
    if o.get("replay_button"):
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=o["replay_button"],
                                                                         callback_data=_tap(run_id, "question", "replay"))]])
    return Bubble(demo_text(fill_text(o["reply"]), fill_text(o["banner"]), fill_text(o["action"])), kb)


# ---- definition checks (pure) --------------------------------------------------------------------------------------
def has_text(v: Any) -> bool:
    return isinstance(v, str) and v.strip() != ""


def strings(node: Any):
    """Every string inside nested dicts and lists."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from strings(v)


def html_errors(where: str, text: str) -> list[str]:
    stack: list[str] = []
    for m in TAG_RE.finditer(text):
        closing, tag = m.group(1) == "/", m.group(2).lower()
        if tag not in ALLOWED_TAGS:
            return [f"{where}: unsupported HTML tag <{tag}>"]
        if not closing:
            stack.append(tag)
        elif not stack or stack.pop() != tag:
            return [f"{where}: unbalanced HTML tag </{tag}>"]
    return [f"{where}: unclosed HTML tag <{stack[-1]}>"] if stack else []


def text_field(errors: list[str], where: str, v: Any, *, banner: Banner | None = None) -> None:
    """A non-empty text with balanced Telegram HTML; with `banner`, it must also start with the demo banner."""
    if not has_text(v):
        errors.append(f"{where}: must be non-empty text")
        return
    if banner is not None and not banner.pattern.match(v):
        errors.append(f"{where}: must start with {banner.hint} (every dummy bubble carries the demo banner)")
    errors.extend(html_errors(where, v))


def check_question(errors: list[str], q: Any, reserved_actions: frozenset[str], banner: Banner) -> list[str]:
    """The recap question rules. Returns the option keys (for the callback size check)."""
    if not isinstance(q, dict):
        errors.append("question must be an object")
        return []
    qid = q.get("id")
    if not isinstance(qid, str) or not KEY_RE.fullmatch(qid):
        errors.append("question: id must match ^[a-z0-9]{1,8}$")
    text_field(errors, "question banner", q.get("banner"), banner=banner)
    text_field(errors, "question text", q.get("text"))
    text_field(errors, "question action", q.get("action"))
    options = q.get("options")
    if not isinstance(options, list) or not 2 <= len(options) <= 6:
        errors.append("question: needs 2-6 options")
        return []
    keys: list[str] = []
    for o in options:
        key = o.get("key") if isinstance(o, dict) else None
        if not isinstance(key, str) or not KEY_RE.fullmatch(key):
            errors.append("question: option key must match ^[a-z0-9]{1,8}$")
            continue
        if key in keys:
            errors.append(f"question: duplicate option key {key!r}")
        if key in reserved_actions:
            errors.append(f"question: option key {key!r} is reserved")
        keys.append(key)
        text_field(errors, f"question option {key} label", o.get("label"))
        text_field(errors, f"question option {key} reply", o.get("reply"))
        text_field(errors, f"question option {key} banner", o.get("banner"))
        text_field(errors, f"question option {key} action", o.get("action"))
        if "replay_button" in o and not has_text(o["replay_button"]):
            errors.append(f"question option {key}: replay_button must be non-empty text")
        if "alert_ops" in o and not isinstance(o["alert_ops"], bool):
            errors.append(f"question option {key}: alert_ops must be true or false")
    return keys


def callback_size_errors(option_keys: list[str], reserved_actions: frozenset[str]) -> list[str]:
    """Every DemoTap (run id up to 19 digits, step id up to 12 characters, the longest action) must fit in 64 bytes."""
    longest = max([len(k) for k in option_keys] + [len(a) for a in reserved_actions])
    if PACKED_PREFIX + longest > MAX_CALLBACK_BYTES:  # pragma: no cover - bounded by the id/key regexes
        return ["DemoTap callback data would exceed 64 bytes"]
    return []


def placeholder_errors(d: dict, allowed: set[str]) -> list[str]:
    """Unknown {placeholders} and unfilled <PLACEHOLDER> markers in every string except the dummy block."""
    errors: list[str] = []
    for text in strings({k: v for k, v in d.items() if k != "dummy"}):
        for name in sorted(set(PLACEHOLDER_RE.findall(text))):
            if name not in allowed:
                errors.append(f"unknown placeholder {{{name}}}")
        for name in sorted(set(UNFILLED_RE.findall(text))):
            errors.append(f"unfilled placeholder <{name}>")
    return errors


def backdoor_number_errors(d: Any) -> list[str]:
    """77 and 44 may not appear anywhere in the file as a standalone number."""
    for text in strings(d):
        if NUMBER_RE.search(text):
            return ["77 and 44 are real backdoor codes and may not appear in the demo file"]
    return []
