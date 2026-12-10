"""ordelo_surveys/demo/rider/definition.py: validate_demo on the shipped file and on every rule."""

from __future__ import annotations

import copy
import json

import pytest

from ordelo_surveys.demo.common import SURVEYS_DIR
from ordelo_surveys.demo.rider.definition import validate_demo

SURVEYS = SURVEYS_DIR
DEMO = json.loads((SURVEYS / "rider-demo-v1.json").read_text(encoding="utf-8"))


def mutated(fn):
    d = copy.deepcopy(DEMO)
    fn(d)
    return d


def step(d, sid):
    return next(s for s in d["steps"] if s["id"] == sid)


def test_the_shipped_demo_is_valid():
    assert validate_demo(DEMO) == []


def test_demo_codes_are_23_and_47_and_never_the_backdoor_codes():
    assert (DEMO["dummy"]["restaurant_code"], DEMO["dummy"]["customer_code"]) == ("23", "47")
    assert "77" not in json.dumps(DEMO) and "44" not in json.dumps(DEMO)


@pytest.mark.parametrize("field", ["restaurant_code", "customer_code"])
@pytest.mark.parametrize("code", ["77", "44"])
def test_backdoor_codes_are_rejected_as_demo_codes(field, code):
    errors = validate_demo(mutated(lambda d: d["dummy"].update({field: code})))
    assert any("backdoor" in e for e in errors)


def test_backdoor_number_anywhere_in_the_text_is_rejected():
    errors = validate_demo(mutated(lambda d: step(d, "intro").update(text="<b>Type 77</b>")))
    assert any("backdoor" in e for e in errors)
    assert validate_demo(mutated(lambda d: step(d, "intro").update(text="<b>Room 1774</b>"))) == []  # not a standalone number


@pytest.mark.parametrize("code", ["2", "234", "ab", 23, ""])
def test_codes_must_be_exactly_two_digits(code):
    assert validate_demo(mutated(lambda d: d["dummy"].update(restaurant_code=code)))


def test_codes_must_differ():
    errors = validate_demo(mutated(lambda d: d["dummy"].update(customer_code="23")))
    assert any("differ" in e for e in errors)


def test_kind_and_slug_and_bot():
    assert validate_demo(mutated(lambda d: d.update(kind="survey")))
    assert validate_demo(mutated(lambda d: d.update(slug="Bad Slug")))
    assert validate_demo(mutated(lambda d: d.update(bot_key="rest_admin")))
    assert validate_demo(mutated(lambda d: d.update(run_ttl_minutes=0)))
    assert validate_demo("x") == ["demo must be an object"]


def test_steps_must_be_the_supported_ones_in_order():
    assert validate_demo(mutated(lambda d: d["steps"].reverse()))
    assert validate_demo(mutated(lambda d: d["steps"].pop()))
    assert validate_demo(mutated(lambda d: d.update(steps=[])))
    assert validate_demo(mutated(lambda d: step(d, "offer").update(id="Offer!")))


@pytest.mark.parametrize("sid,adv", [
    ("intro", {"tap": "go"}), ("offer", {"tap": "accept"}), ("card", {"wait_s": -1}), ("card", {"wait_s": "5"}),
    ("card", {"wait_s": 5, "tap": "x"}), ("pickup", {"type_code": "customer_code"}), ("dropoff", {"type_code": "restaurant_code"}),
])
def test_advance_kinds_are_checked(sid, adv):
    assert validate_demo(mutated(lambda d: step(d, sid).update(advance=adv)))


def test_every_dummy_bubble_needs_the_demo_banner():
    assert any("banner" in e for e in validate_demo(mutated(lambda d: step(d, "offer").update(banner="<i>Step 1</i>"))))
    assert any("banner" in e for e in validate_demo(mutated(lambda d: d["question"].update(banner="Recap"))))
    assert any("banner" in e for e in validate_demo(mutated(lambda d: step(d, "card")["then"][0].update(banner="x"))))
    assert any("banner" in e for e in validate_demo(mutated(lambda d: step(d, "pickup")["on_success"].update(banner="x"))))


def test_question_needs_two_to_six_options_with_clean_keys():
    opt = lambda k: {**DEMO["question"]["options"][0], "key": k, "label": k}  # noqa: E731
    assert validate_demo(mutated(lambda d: d["question"].update(options=[opt("y")])))
    assert validate_demo(mutated(lambda d: d["question"].update(options=[opt(f"k{i}") for i in range(7)])))
    assert validate_demo(mutated(lambda d: d["question"].update(options=[opt("y"), opt("y")])))
    assert validate_demo(mutated(lambda d: d["question"].update(options=[opt("y"), opt("replay")])))  # reserved action
    assert validate_demo(mutated(lambda d: d["question"].update(options=[opt("y"), opt("Bad Key")])))
    assert validate_demo(mutated(lambda d: d["question"].update(options=[opt(f"k{i}") for i in range(6)]))) == []
    assert validate_demo(mutated(lambda d: d["question"]["options"][0].update(reply=" ")))


def test_placeholders_are_limited():
    errors = validate_demo(mutated(lambda d: step(d, "intro").update(text="Hello {nope}")))
    assert any("{nope}" in e for e in errors)
    for ok in ("{rider_name}", "{pickup_time}", "{minutes}", "{order_number}", "{restaurant_code}"):
        assert validate_demo(mutated(lambda d, ok=ok: step(d, "intro").update(text=f"Hi {ok}"))) == []


def test_unfilled_template_markers_are_rejected():
    assert any("<DATE>" in e for e in validate_demo(mutated(lambda d: step(d, "intro").update(text="On <DATE>"))))


def test_html_must_be_balanced_and_supported():
    assert validate_demo(mutated(lambda d: step(d, "intro").update(text="<b>open")))
    assert validate_demo(mutated(lambda d: step(d, "intro").update(text="<b>a</i>")))
    assert validate_demo(mutated(lambda d: step(d, "intro").update(text="<div>a</div>")))


def test_dummy_data_is_required():
    assert validate_demo(mutated(lambda d: d["dummy"].pop("rest_name")))
    assert validate_demo(mutated(lambda d: d["dummy"].update(pickup_in_minutes=0)))


def test_the_invite_file_is_an_ordinary_survey():
    from ordelo_surveys.definition import validate_definition

    invite = json.loads((SURVEYS / "rider-demo-invite.json").read_text(encoding="utf-8"))
    assert validate_definition({"messages": invite["messages"]}) == []
    assert invite["slug"] == "rider-demo-invite-2026-12" and invite["recipients"] == []
    assert all("options" not in m for m in invite["messages"]) and len(invite["messages"]) == 1
    assert "/demo" in invite["messages"][0]["text"] and "kind" not in invite


def test_definition_module_imports_no_config_or_aiogram():
    import subprocess
    import sys

    code = ("import sys; import ordelo_surveys.demo.rider.definition; "
            "print([m for m in ('config', 'aiogram') if m in sys.modules])")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip()
    assert out == "[]"


@pytest.mark.parametrize("sid,code", [("pickup", "restaurant_code"), ("dropoff", "customer_code")])
def test_code_steps_need_an_action_line_naming_the_code(sid, code):
    assert any(f"step {sid} action" in e for e in validate_demo(mutated(lambda d: step(d, sid).pop("action"))))
    errors = validate_demo(mutated(lambda d: step(d, sid).update(action="<b>Type the code and send it.</b>")))
    assert any(f"{{{code}}}" in e for e in errors)
