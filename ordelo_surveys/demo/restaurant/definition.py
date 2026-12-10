"""
Restaurant-admin guided demo definition rules, dependency-free (no config, no database; shared checks come from
ordelo_surveys/demo/common.py).
    . validate_demo(d) -> list[str]: the rules for ordelo_surveys/surveys/restaurant-demo-v1.json (plan section 4).
      Used by `python -m ordelo_surveys FILE --dry-run`, by the restaurant adapter at load time and by a test on every shipped
      file. t_survey_run_start re-checks the structural part in SQL (kind, steps, question options, slug, bot_key).
    . Rules: kind 'guided_demo', bot_key 'rest_admin', audience 'restaurant_admin'; steps exactly intro, order, pickup, finding,
      receipt, pickedup in that order, each with the fixed advance kind the adapter supports (button taps only: no wait_s, no
      type_code) and the fixed 'show' the adapter renders; the order step has a taps.decline pop-up, the receipt step a taps.st
      pop-up, the pickedup step the Delivered notice (then); every pop-up text is at most 200 characters (Telegram's
      answerCallbackQuery limit); every banner starts '<i>🧪 DEMO · Step n/5 · ' with the right n (the question banner
      '<i>🧪 DEMO · All done'), ends '</i>' and uses only <i> and <b>; the receipt banner holds the sentence 'When the delivery
      rider arrives at the pickup time, share the 2 digit code' (owner decision 3); the dummy order is complete, its
      restaurant code is exactly 2 digits and is not 77 or 44 (the real backdoor codes: they may not appear anywhere in the
      file as a standalone number); no string holds a phone-like number (a run of 7 or more digits, with spaces or hyphens
      allowed between them, or a +44 / 07 prefix) or 'ord:' (an order-card callback); placeholders are limited to the dummy
      keys plus admin_name and pickup_time; labels.next and labels.replay are required; the question has 2-6 options whose keys
      are not a reserved action or a p<digits> pickup action; every DemoTap callback stays within 64 bytes.
  Classes/Functions:
    . validate_demo
    . STEP_ORDER, RESERVED_ACTIONS, DUMMY_KEYS, POPUP_MAX, MUST_SAY, REF_LABEL, START_HINT, USAGE_HINT, INVITE_SLUG_OK, MASK_REF
"""

import re
from typing import Any

from ..common import (
    FORBIDDEN_CODES, TAG_RE, Banner, backdoor_number_errors, callback_size_errors, check_question, has_text,
    placeholder_errors, strings, text_field,
)

STEP_ORDER = ("intro", "order", "pickup", "finding", "receipt", "pickedup")
STEP_NUMBER = {"order": 1, "pickup": 2, "finding": 3, "receipt": 4, "pickedup": 5}  # n of '<i>🧪 DEMO · Step n/5 · '
# Actions the adapter itself uses in DemoTap.a: an option key may not collide with them (nor with p<digits>, a pickup time).
RESERVED_ACTIONS = frozenset({"start", "accept", "decline", "p5", "p15", "p25", "next", "st", "replay"})
DUMMY_KEYS = (
    "order_number", "rest_name", "order_type", "items", "total", "customer_address", "rider_name", "restaurant_code",
)
POPUP_MAX = 200  # answerCallbackQuery text limit
MUST_SAY = "When the delivery rider arrives at the pickup time, share the 2 digit code"
REF_LABEL = "admin"  # the first column of the --report table (the admin's phone, masked)
START_HINT = "Admins start it themselves with /demo."
USAGE_HINT = "Use --dry-run or --report."
INVITE_SLUG_OK = False  # there is no admin invite: --invite-slug is refused for this file
MASK_REF = True  # the report ref is a phone: the CLI prints it masked
HIDDEN_COUNTS = ("riders",)  # t_survey_run_report keeps counts.riders for old callers; the report shows people

_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{2,63}")
_ID_RE = re.compile(r"[a-z0-9_]{1,12}")
_CODE_RE = re.compile(r"\d{2}")
_MONEY_RE = re.compile(r"\d+\.\d{2}")
_PICKUP_ACTION_RE = re.compile(r"p\d+")
_PHONE_RE = re.compile(r"(?<!\d)\d(?:[ -]?\d){6,}")  # 7 or more digits in a row, spaces or hyphens allowed between
_PHONE_PREFIX_RE = re.compile(r"\+44|(?<!\d)07\d")
_QUESTION_BANNER = Banner(re.compile(r"<i>🧪 DEMO · All done"), "'<i>🧪 DEMO · All done'")


def _step_banner(n: int) -> Banner:
    return Banner(re.compile(rf"<i>🧪 DEMO · Step {n}/5 · "), f"'<i>🧪 DEMO · Step {n}/5 · '")


def _banner(errors: list[str], where: str, v: Any, n: int | None) -> None:
    """A banner: the demo opening (step n, or 'All done' for n=None), closed </i>, only <i> and <b>."""
    text_field(errors, where, v, banner=_step_banner(n) if n is not None else _QUESTION_BANNER)
    _banner_shape(errors, where, v)


def _banner_shape(errors: list[str], where: str, v: Any) -> None:
    """Closed </i> and nothing but <i> and <b> inside (the rich form converts exactly these two)."""
    if isinstance(v, str):
        if not v.rstrip().endswith("</i>"):
            errors.append(f"{where}: must be wrapped in <i>...</i>")
        _rich_tags(errors, where, v)


def _rich_tags(errors: list[str], where: str, v: Any) -> None:
    if isinstance(v, str):
        for m in TAG_RE.finditer(v):
            if m.group(2).lower() not in ("i", "b"):
                errors.append(f"{where}: only <i> and <b> are allowed, found <{m.group(2).lower()}>")


def _popup(errors: list[str], where: str, v: Any) -> None:
    text_field(errors, where, v)
    if isinstance(v, str) and len(v) > POPUP_MAX:
        errors.append(f"{where}: pop-up text is {len(v)} characters; Telegram allows at most {POPUP_MAX}")


def _taps(step: dict, key: str) -> Any:
    taps = step.get("taps")
    return taps.get(key) if isinstance(taps, dict) else None


def _check_step(errors: list[str], step: dict, sid: str) -> None:
    adv, show = step.get("advance"), step.get("show")
    _banner(errors, f"step {sid} banner", step.get("banner"), 0 if sid == "intro" else STEP_NUMBER[sid])
    text_field(errors, f"step {sid} action", step.get("action"))
    if sid in ("receipt", "pickedup"):
        _rich_tags(errors, f"step {sid} action", step.get("action"))
    want_adv = {"intro": {"tap": "start"}, "order": {"tap": "accept"}, "pickup": {"tap": "pickup_time"}}.get(sid, {"tap": "next"})
    if adv != want_adv:
        errors.append(f"step {sid}: advance must be {want_adv!r} (button taps only: no wait_s, no type_code)".replace("'", '"'))
    if sid == "intro":
        text_field(errors, "step intro text", step.get("text"))
        buttons = step.get("buttons")
        if not (isinstance(buttons, list) and len(buttons) == 1 and isinstance(buttons[0], dict)
                and buttons[0].get("key") == "start" and has_text(buttons[0].get("label"))):
            errors.append('step intro: buttons must be one {"key": "start", "label": ...}')
        return
    want_show = {
        "order": {"card": "order", "status": "awaiting"}, "pickup": {"card": "order", "status": "accepted"},
        "finding": {"card": "order", "status": "pickup_set"}, "receipt": {"receipt": "open"},
        "pickedup": {"receipt": "picked_up"},
    }[sid]
    if show != want_show:
        errors.append(f"step {sid}: show must be {want_show!r}".replace("'", '"'))
    if sid == "order":
        _popup(errors, "step order taps.decline", _taps(step, "decline"))
    elif sid == "receipt":
        _popup(errors, "step receipt taps.st", _taps(step, "st"))
        banner = step.get("banner")
        if isinstance(banner, str) and MUST_SAY not in banner:
            errors.append(f"step receipt banner: must say '{MUST_SAY}'")
    elif sid == "pickedup":
        then = step.get("then")
        if not isinstance(then, list) or len(then) != 1 or not isinstance(then[0], dict):
            errors.append('step pickedup: then must be one {"notice": "delivered", ...}')
            return
        t = then[0]
        if t.get("notice") != "delivered":
            errors.append('step pickedup then: notice must be "delivered"')
        if t.get("reply_to") != "receipt":
            errors.append('step pickedup then: reply_to must be "receipt"')
        _banner(errors, "step pickedup then banner", t.get("banner"), 5)
        text_field(errors, "step pickedup then action", t.get("action"))
        _rich_tags(errors, "step pickedup then action", t.get("action"))


def _check_dummy(errors: list[str], dummy: Any) -> None:
    if not isinstance(dummy, dict):
        errors.append("dummy must be an object")
        return
    for k in DUMMY_KEYS:
        if k not in dummy or dummy[k] in (None, "", []):
            errors.append(f"dummy.{k} is required")
    num = dummy.get("order_number")
    if num is not None and not (isinstance(num, str) and num.startswith("DEMO-") and ":" not in num):
        errors.append("dummy.order_number must start with DEMO- and hold no ':'")
    if dummy.get("order_type") not in (None, "delivery"):
        errors.append('dummy.order_type must be "delivery"')
    for k in ("rest_name", "customer_address", "rider_name"):
        if k in dummy and not has_text(dummy[k]):
            errors.append(f"dummy.{k} must be non-empty text")
    total = dummy.get("total")
    if total is not None and not (isinstance(total, str) and _MONEY_RE.fullmatch(total)):
        errors.append('dummy.total must be a money text such as "19.00"')
    items = dummy.get("items")
    if items is not None:
        if not isinstance(items, list) or not items:
            errors.append("dummy.items must be a non-empty list")
        else:
            for i, it in enumerate(items, 1):
                ok = (isinstance(it, dict) and isinstance(it.get("qty"), int) and not isinstance(it.get("qty"), bool)
                      and it["qty"] >= 1 and has_text(it.get("name"))
                      and isinstance(it.get("line_total"), str) and _MONEY_RE.fullmatch(it["line_total"]))
                if not ok:
                    errors.append(f'dummy.items {i}: must be {{"qty": whole number, "name": text, "line_total": "19.00"}}')
    code = dummy.get("restaurant_code")
    if code is not None and (not isinstance(code, str) or not _CODE_RE.fullmatch(code)):
        errors.append("dummy.restaurant_code must be exactly 2 digits")
    elif code in FORBIDDEN_CODES:
        errors.append(f"dummy.restaurant_code {code!r} is a real backdoor code and may never be a demo code")


def _no_real_looking_data(d: Any) -> list[str]:
    for text in strings(d):
        if _PHONE_RE.search(text) or _PHONE_PREFIX_RE.search(text):
            return ["no string may hold a phone-like number (7 or more digits, or a +44 / 07 prefix)"]
    for text in strings(d):
        if "ord:" in text:
            return ['no string may contain "ord:" (an order-card callback); every demo button is a dm1 DemoTap']
    return []


def validate_demo(d: Any) -> list[str]:
    """Rules for the restaurant guided_demo file. Returns error strings ([] = valid). Pure: never raises on malformed input."""
    if not isinstance(d, dict):
        return ["demo must be an object"]
    errors: list[str] = []
    if d.get("kind") != "guided_demo":
        errors.append('kind must be "guided_demo"')
    if not isinstance(d.get("slug"), str) or not _SLUG_RE.fullmatch(d["slug"]):
        errors.append("slug must match ^[a-z0-9][a-z0-9-]{2,63}$")
    if (d.get("bot_key"), d.get("audience")) != ("rest_admin", "restaurant_admin"):
        errors.append("bot_key must be rest_admin and audience restaurant_admin")
    ttl = d.get("run_ttl_minutes", 30)
    if isinstance(ttl, bool) or not isinstance(ttl, int) or not 1 <= ttl <= 1440:
        errors.append("run_ttl_minutes must be a whole number of minutes, 1-1440")

    _check_dummy(errors, d.get("dummy"))

    labels = d.get("labels")
    for k in ("next", "replay"):
        if not (isinstance(labels, dict) and has_text(labels.get(k))):
            errors.append(f"labels.{k} is required")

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

    keys = check_question(errors, d.get("question"), RESERVED_ACTIONS, _QUESTION_BANNER)
    if isinstance(d.get("question"), dict):
        _banner_shape(errors, "question banner", d["question"].get("banner"))
    for k in keys:
        if _PICKUP_ACTION_RE.fullmatch(k):
            errors.append(f"question: option key {k!r} is reserved (a pickup time action)")
    errors.extend(callback_size_errors(keys, RESERVED_ACTIONS))
    errors.extend(placeholder_errors(d, set(DUMMY_KEYS) | {"admin_name", "pickup_time"}))
    errors.extend(backdoor_number_errors(d))
    errors.extend(_no_real_looking_data(d))
    return list(dict.fromkeys(errors))
