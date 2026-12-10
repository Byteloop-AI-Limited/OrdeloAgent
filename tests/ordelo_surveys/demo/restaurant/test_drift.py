"""Drift guard for the one copied bubble: the Delivered notice (plan section 3, 'Real-bubble reuse').

The order card and the kitchen receipt come from the real builders, so they cannot drift. The Delivered notice has no builder:
utils_common/notify/restaurant_notifier.py builds it inline, and the demo holds a one-line copy (render.DELIVERED_TEMPLATE).
This test fails when the real wording changes, as tests/ordelo_surveys/demo/test_drift.py does for the rider texts.
"""

from __future__ import annotations

import ast

from ordelo_surveys.demo.common import SURVEYS_DIR
from ordelo_surveys.demo.restaurant import render

ROOT = SURVEYS_DIR.parent.parent
NOTIFIER = "utils_common/notify/restaurant_notifier.py"


def fstring_templates(path: str, needle: str) -> list[str]:
    """Every f-string in the file whose literal text contains `needle`, rebuilt with {order_number} for the escaped number."""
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
                assert isinstance(v, ast.FormattedValue), ast.dump(v)
                # escape(notice.order_number): the only formatted value the real notice has
                assert ast.unparse(v.value) == "escape(notice.order_number)", ast.unparse(v.value)
                parts.append("{order_number}")
        found.append("".join(parts))
    return found


def test_the_delivered_notice_copy_equals_the_real_f_string():
    real = fstring_templates(NOTIFIER, "Delivered")
    assert real == ["✅ Delivered — <b>{order_number}</b>"], "expected exactly one 'Delivered' f-string in restaurant_notifier.py"
    assert render.DELIVERED_TEMPLATE == real[0]
    assert render.delivered_notice("DEMO-0001") == "✅ Delivered — <b>DEMO-0001</b>"


def test_the_extractor_sees_a_changed_wording():
    """The guard has teeth: a different template does not equal the copy."""
    assert "✅ Delivered! — <b>{order_number}</b>" != render.DELIVERED_TEMPLATE
    source = "x = f'✅ Delivered! — <b>{escape(notice.order_number)}</b>'"
    node = next(n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.JoinedStr))
    assert ast.unparse(node.values[-2].value) == "escape(notice.order_number)"


def test_the_notice_is_still_sent_as_a_reply_to_the_receipt():
    """The demo sends the notice as a reply to the receipt; the real one does too (reply_to="receipt")."""
    text = (ROOT / NOTIFIER).read_text(encoding="utf-8")
    start = text.index("✅ Delivered")
    assert 'reply_to="receipt"' in text[start:start + 300]
