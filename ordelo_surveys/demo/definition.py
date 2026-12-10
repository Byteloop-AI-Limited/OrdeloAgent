"""
Guided demo definition rules, dependency-free (no config, no aiogram, no database).
    . validate_demo(d) -> list[str]: the rules for ordelo_surveys/surveys/rider-demo-v1.json (plan section 4).
      Used by `python -m ordelo_surveys FILE --dry-run`, by the router at load time and by a test on every shipped file.
      t_survey_run_start re-checks the structural part in SQL (kind, steps, question options, slug).
    . Rules: kind 'guided_demo'; steps exactly intro, offer, card, pickup, dropoff in that order, each with the advance kind
      the router supports (intro tap start; offer tap accept; card wait_s; pickup type_code restaurant_code; dropoff type_code
      customer_code); a question with 2-6 options; demo codes are exactly 2 digits, differ, and are NOT 77 or 44 (the real
      backdoor codes: they may not appear anywhere in the file as a standalone number); placeholders are limited to the
      dummy keys plus rider_name, pickup_time and minutes; no unfilled <PLACEHOLDER>; balanced Telegram HTML tags; every
      DemoTap callback stays within 64 bytes.
  Classes/Functions:
    . validate_demo
    . PLACEHOLDER_RE, FORBIDDEN_CODES, STEP_ORDER, RESERVED_ACTIONS
"""

import re
from typing import Any

STEP_ORDER = ("intro", "offer", "card", "pickup", "dropoff")
FORBIDDEN_CODES = frozenset({"77", "44"})
# Actions the router itself uses in DemoTap.a: an option key may not collide with them.
RESERVED_ACTIONS = frozenset({"start", "accept", "decline", "pk", "dr", "cc", "cx", "replay"})
CARD_TAPS = ("pk", "dr", "cc", "cx")
DUMMY_KEYS = (
    "order_number", "rest_name", "rest_address", "customer_name", "customer_address", "distance", "rider_payout",
    "vehicle_type", "pickup_in_minutes", "reminder_minutes", "restaurant_code", "customer_code",
)
PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")
_UNFILLED_RE = re.compile(r"(?:<|&lt;)([A-Z][A-Z_]*)(?:>|&gt;)")
_BANNER_RE = re.compile(r"<i>🧪 DEMO · Step [0-5]/5 · ")
_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{2,63}")
_ID_RE = re.compile(r"[a-z0-9_]{1,12}")
_KEY_RE = re.compile(r"[a-z0-9]{1,8}")
_CODE_RE = re.compile(r"\d{2}")
_NUMBER_RE = re.compile(r"(?<!\d)(77|44)(?!\d)")
_TAG_RE = re.compile(r"<(/?)([a-zA-Z]+)[^>]*>")
_ALLOWED_TAGS = frozenset({"b", "i", "u", "s", "code", "pre", "a"})
_PACKED_PREFIX = len("dm1:") + len(str(2**63)) + 1 + 12 + 1  # run id (up to 19 digits), step id (<=12), action added below
MAX_CALLBACK_BYTES = 64


def _has_text(v: Any) -> bool:
    return isinstance(v, str) and v.strip() != ""


def _strings(node: Any):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from _strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v)


def _html_errors(where: str, text: str) -> list[str]:
    stack: list[str] = []
    for m in _TAG_RE.finditer(text):
        closing, tag = m.group(1) == "/", m.group(2).lower()
        if tag not in _ALLOWED_TAGS:
            return [f"{where}: unsupported HTML tag <{tag}>"]
        if not closing:
            stack.append(tag)
        elif not stack or stack.pop() != tag:
            return [f"{where}: unbalanced HTML tag </{tag}>"]
    return [f"{where}: unclosed HTML tag <{stack[-1]}>"] if stack else []


def _text_field(errors: list[str], where: str, v: Any, *, banner: bool = False) -> None:
    if not _has_text(v):
        errors.append(f"{where}: must be non-empty text")
        return
    if banner and not _BANNER_RE.match(v):
        errors.append(f"{where}: must start with '<i>🧪 DEMO · Step n/5 · ' (every dummy bubble carries the demo banner)")
    errors.extend(_html_errors(where, v))


def _check_step(errors: list[str], step: dict, sid: str) -> None:
    _text_field(errors, f"step {sid} banner", step.get("banner"), banner=True)
    adv = step.get("advance")
    show = step.get("show")
    if not isinstance(adv, dict):
        errors.append(f"step {sid}: advance must be an object")
        adv = {}
    if sid == "intro":
        _text_field(errors, "step intro text", step.get("text"))
        if adv != {"tap": "start"}:
            errors.append('step intro: advance must be {"tap": "start"}')
        buttons = step.get("buttons")
        if not (isinstance(buttons, list) and len(buttons) == 1 and isinstance(buttons[0], dict)
                and buttons[0].get("key") == "start" and _has_text(buttons[0].get("label"))):
            errors.append('step intro: buttons must be one {"key": "start", "label": ...}')
    elif sid == "offer":
        notice = show.get("notice") if isinstance(show, dict) else None
        if not (isinstance(show, dict) and show.get("card") == "offer" and isinstance(notice, list) and len(notice) == 2
                and all(isinstance(n, int) and n >= 1 for n in notice) and notice[0] <= notice[1]):
            errors.append('step offer: show must be {"card": "offer", "notice": [n, of]}')
        if adv != {"tap": "accept", "edit_to": "accepted"}:
            errors.append('step offer: advance must be {"tap": "accept", "edit_to": "accepted"}')
        taps = step.get("taps")
        _text_field(errors, "step offer taps.decline", taps.get("decline") if isinstance(taps, dict) else None)
    elif sid == "card":
        if not (isinstance(show, dict) and show.get("card") == "job_card" and show.get("state") == "assigned"):
            errors.append('step card: show must be {"card": "job_card", "state": "assigned"}')
        wait = adv.get("wait_s")
        if set(adv) != {"wait_s"} or isinstance(wait, bool) or not isinstance(wait, int) or not 0 <= wait <= 60:
            errors.append('step card: advance must be {"wait_s": 0-60}')
        taps = step.get("taps")
        for a in CARD_TAPS:
            _text_field(errors, f"step card taps.{a}", taps.get(a) if isinstance(taps, dict) else None)
        then = step.get("then")
        if not isinstance(then, list) or not then:
            errors.append("step card: then must list the heads-up reply")
        else:
            for i, t in enumerate(then, 1):
                if not isinstance(t, dict):
                    errors.append(f"step card then {i}: must be an object")
                    continue
                _text_field(errors, f"step card then {i} banner", t.get("banner"), banner=True)
                _text_field(errors, f"step card then {i} text", t.get("text"))
                if t.get("reply_to") != "card":
                    errors.append(f'step card then {i}: reply_to must be "card"')
    elif sid in ("pickup", "dropoff"):
        want = "restaurant_code" if sid == "pickup" else "customer_code"
        if adv != {"type_code": want}:
            errors.append(f'step {sid}: advance must be {{"type_code": "{want}"}}')
        if not isinstance(show, dict):
            errors.append(f"step {sid}: show must be an object with text")
        else:
            _text_field(errors, f"step {sid} show.text", show.get("text"))
            if sid == "pickup" and show.get("reply_to") != "card":
                errors.append('step pickup: show.reply_to must be "card"')
        # The instruction to type the code is its own bold last line, so riders cannot miss it (owner, 9 Dec 2026).
        _text_field(errors, f"step {sid} action", step.get("action"))
        if isinstance(step.get("action"), str) and "{" + want + "}" not in step["action"]:
            errors.append(f"step {sid}: action must name the code with {{{want}}}")
        ok = step.get("on_success")
        if not isinstance(ok, dict):
            errors.append(f"step {sid}: on_success must be an object")
        else:
            _text_field(errors, f"step {sid} on_success.banner", ok.get("banner"), banner=True)
            _text_field(errors, f"step {sid} on_success.text", ok.get("text"))
            if ok.get("react") != "👍":
                errors.append(f"step {sid}: on_success.react must be 👍")
            if ok.get("edit_card") != ("picked_up" if sid == "pickup" else "delivered"):
                errors.append(f"step {sid}: on_success.edit_card must be {'picked_up' if sid == 'pickup' else 'delivered'}")
        _text_field(errors, f"step {sid} on_wrong", step.get("on_wrong"))


def _check_question(errors: list[str], q: Any) -> list[str]:
    """Returns the option keys (for the callback size check)."""
    if not isinstance(q, dict):
        errors.append("question must be an object")
        return []
    qid = q.get("id")
    if not isinstance(qid, str) or not _KEY_RE.fullmatch(qid):
        errors.append("question: id must match ^[a-z0-9]{1,8}$")
    _text_field(errors, "question banner", q.get("banner"), banner=True)
    _text_field(errors, "question text", q.get("text"))
    options = q.get("options")
    if not isinstance(options, list) or not 2 <= len(options) <= 6:
        errors.append("question: needs 2-6 options")
        return []
    keys: list[str] = []
    for o in options:
        key = o.get("key") if isinstance(o, dict) else None
        if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
            errors.append("question: option key must match ^[a-z0-9]{1,8}$")
            continue
        if key in keys:
            errors.append(f"question: duplicate option key {key!r}")
        if key in RESERVED_ACTIONS:
            errors.append(f"question: option key {key!r} is reserved")
        keys.append(key)
        _text_field(errors, f"question option {key} label", o.get("label"))
        _text_field(errors, f"question option {key} reply", o.get("reply"))
        if "replay_button" in o and not _has_text(o["replay_button"]):
            errors.append(f"question option {key}: replay_button must be non-empty text")
        if "alert_ops" in o and not isinstance(o["alert_ops"], bool):
            errors.append(f"question option {key}: alert_ops must be true or false")
    return keys


def validate_demo(d: Any) -> list[str]:
    """Rules for a guided_demo file. Returns error strings ([] = valid). Pure: never raises on malformed input."""
    if not isinstance(d, dict):
        return ["demo must be an object"]
    errors: list[str] = []
    if d.get("kind") != "guided_demo":
        errors.append('kind must be "guided_demo"')
    if not isinstance(d.get("slug"), str) or not _SLUG_RE.fullmatch(d["slug"]):
        errors.append("slug must match ^[a-z0-9][a-z0-9-]{2,63}$")
    if (d.get("bot_key"), d.get("audience")) != ("rider", "rider"):
        errors.append("bot_key and audience must both be rider")
    ttl = d.get("run_ttl_minutes", 30)
    if isinstance(ttl, bool) or not isinstance(ttl, int) or not 1 <= ttl <= 1440:
        errors.append("run_ttl_minutes must be a whole number of minutes, 1-1440")

    dummy = d.get("dummy")
    allowed = set(DUMMY_KEYS) | {"rider_name", "pickup_time", "minutes"}
    if not isinstance(dummy, dict):
        errors.append("dummy must be an object")
    else:
        for k in DUMMY_KEYS:
            if k not in dummy or dummy[k] in (None, ""):
                errors.append(f"dummy.{k} is required")
        for k in ("pickup_in_minutes", "reminder_minutes"):
            v = dummy.get(k)
            if k in dummy and (isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 180):
                errors.append(f"dummy.{k} must be a whole number of minutes, 1-180")
        rc, cc = dummy.get("restaurant_code"), dummy.get("customer_code")
        for name, code in (("restaurant_code", rc), ("customer_code", cc)):
            if code is not None and (not isinstance(code, str) or not _CODE_RE.fullmatch(code)):
                errors.append(f"dummy.{name} must be exactly 2 digits")
            elif code in FORBIDDEN_CODES:
                errors.append(f"dummy.{name} {code!r} is a real backdoor code and may never be a demo code")
        if rc is not None and rc == cc:
            errors.append("dummy.restaurant_code and dummy.customer_code must differ")

    steps = d.get("steps")
    if not isinstance(steps, list) or not steps:
        errors.append("steps must be a non-empty list")
    else:
        ids = [s.get("id") if isinstance(s, dict) else None for s in steps]
        for i, sid in enumerate(ids, 1):
            if not isinstance(sid, str) or not _ID_RE.fullmatch(sid):
                errors.append(f"step {i}: id must match ^[a-z0-9_]{{1,12}}$")
        if len(set(map(str, ids))) != len(ids):
            errors.append("step ids must be unique")
        if tuple(ids) != STEP_ORDER:
            errors.append(f"steps must be exactly {', '.join(STEP_ORDER)} in that order")
        else:
            for s in steps:
                _check_step(errors, s, s["id"])

    keys = _check_question(errors, d.get("question"))
    longest = max([len(k) for k in keys] + [len(a) for a in RESERVED_ACTIONS])
    if _PACKED_PREFIX + longest > MAX_CALLBACK_BYTES:  # pragma: no cover - bounded by the id/key regexes above
        errors.append("DemoTap callback data would exceed 64 bytes")

    for text in _strings({k: v for k, v in d.items() if k != "dummy"}) if isinstance(d, dict) else ():
        for name in sorted(set(PLACEHOLDER_RE.findall(text))):
            if name not in allowed:
                errors.append(f"unknown placeholder {{{name}}}")
        for name in sorted(set(_UNFILLED_RE.findall(text))):
            errors.append(f"unfilled placeholder <{name}>")
    for text in _strings(d):
        if _NUMBER_RE.search(text):
            errors.append("77 and 44 are real backdoor codes and may not appear in the demo file")
            break
    return list(dict.fromkeys(errors))
