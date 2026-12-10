"""Drift guard (plan section 4, option A): the heads-up and pickup-reminder texts in the demo JSON must equal the f-strings the
real code sends. The test fails when ordelo/agent_app_handlers.py or ordelo/agents/rider_agent.py changes the wording."""

from __future__ import annotations

import ast
import json
from pathlib import Path

from ordelo.rider_messaging.formatting import wa_to_html

ROOT = Path(__file__).resolve().parents[3]
DEMO = json.loads((ROOT / "ordelo_surveys" / "surveys" / "rider-demo-v1.json").read_text(encoding="utf-8"))

# The real f-string's formatted value -> the JSON placeholder name.
NAMES = {
    "pickup_display": "pickup_time", "pickup_time_display": "pickup_time", "minutes_to_pickup": "minutes",
    "rider_name": "rider_name", "order_number": "order_number",
}


def fstrings(path: str, needle: str) -> list[str]:
    """Every f-string in the file containing `needle`, rebuilt as a wa_to_html template with {placeholder} names."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.JoinedStr):
            continue
        if needle not in "".join(v.value for v in node.values if isinstance(v, ast.Constant)):
            continue
        parts = []
        for v in node.values:
            if isinstance(v, ast.Constant):
                parts.append(v.value)
            else:
                assert isinstance(v, ast.FormattedValue) and isinstance(v.value, ast.Name), ast.dump(v)
                parts.append("{" + NAMES[v.value.id] + "}")
        found.append(wa_to_html("".join(parts)))
    return found


def json_text(step_id: str, *path) -> str:
    node = next(s for s in DEMO["steps"] if s["id"] == step_id)
    for p in path:
        node = node[p]
    return node


def test_heads_up_text_matches_the_real_f_string():
    real = fstrings("ordelo/agent_app_handlers.py", "Heads up")
    assert len(real) == 1, "expected exactly one 'Heads up' f-string in ordelo/agent_app_handlers.py"
    assert json_text("card", "then")[0]["text"] == real[0]


def test_pickup_reminder_text_matches_the_real_f_string():
    real = fstrings("ordelo/agents/rider_agent.py", "is in about")
    assert len(real) == 1, "expected exactly one 'is in about' f-string in ordelo/agents/rider_agent.py"
    assert json_text("pickup", "show")["text"] == real[0]


def test_the_extractor_sees_a_changed_wording():
    """The guard has teeth: a different template does not equal the JSON text."""
    assert wa_to_html("⏱️ *Heads up!* Changed {pickup_time}") != json_text("card", "then")[0]["text"]
