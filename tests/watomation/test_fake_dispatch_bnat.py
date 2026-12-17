"""Verify the actual Burger Nation notebook cells with a fake WhatsApp client."""

import ast
import json
from dataclasses import replace
from datetime import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from config import waba_setting

NOTEBOOK = Path(__file__).resolve().parents[2] / "notebooks/db_queries/fake_dispatch_bnat.py"
TEST_PHONE = "447700900123"


@pytest.fixture
def notebook():
    setup, remaining_cells = NOTEBOOK.read_text().split("# %% Preview all recipients\n", 1)
    preview, send = remaining_cells.split("# %% Send one marketing message per rider\n", 1)
    scope = {"__name__": __name__}
    exec(compile(setup, str(NOTEBOOK), "exec"), scope)
    return scope, preview, send


async def test_send_cell_submits_only_after_preview(notebook, monkeypatch, capsys):
    scope, preview, send = notebook
    wa = SimpleNamespace(send_template=AsyncMock(return_value=SimpleNamespace(id="message-1")))
    monkeypatch.setattr(waba_setting, "_async_wa_client", wa)
    scope["recipients"] = []
    await eval(compile(send, str(NOTEBOOK), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT), scope)
    wa.send_template.assert_not_awaited()

    scope["recipients"] = [("Test", TEST_PHONE)]
    scope["offer"] = replace(
        scope["offer"], pickup_london_time=time(21, 41), dropoff_name="Alex Example",
        street="1 Example Lane", postcode="BR6 0XX", order_suffix="DEMO",
        distance_miles=scope["Decimal"]("1.45"), payout=scope["Decimal"]("6.55"),
    )
    exec(compile(preview, str(NOTEBOOK), "exec"), scope)
    output = capsys.readouterr().out
    assert "••••0123" in output and TEST_PHONE not in output
    assert "BNAT-DEMO-07" in output
    wa.send_template.assert_not_awaited()

    await eval(compile(send, str(NOTEBOOK), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT), scope)
    wa.send_template.assert_awaited_once()
    submission = wa.send_template.await_args.kwargs
    assert (submission["to"], submission["name"], submission["language"]) == (TEST_PHONE, "wa_order_sim", "en")
    header, body, accept, decline = [component.to_dict() for component in submission["params"]]
    assert header["type"] == "HEADER"
    assert [param["text"] for param in header["parameters"]] == ["1.45 miles, £6.55, @9:41 PM"]
    assert body["type"] == "BODY"
    assert [param["text"] for param in body["parameters"]] == [
        "9:41", "Alex Example", "1 Example Lane", "BR6 0XX", "DEMO",
    ]
    for index, button, action in ((0, accept, "/simOrderAccept"), (1, decline, "/simOrderDecline")):
        assert (button["sub_type"], button["index"]) == ("QUICK_REPLY", index)
        assert json.loads(button["parameters"][0]["payload"]) == {"action": action}
    assert "WhatsApp accepted message message-1" in capsys.readouterr().out


@pytest.mark.parametrize("changes", [{"pickup_london_time": time(9, 41)}, {"order_suffix": "DEMO-07"}])
async def test_invalid_template_values_never_send(notebook, changes):
    scope, _, _ = notebook
    wa = SimpleNamespace(send_template=AsyncMock())

    with pytest.raises(ValueError):
        await scope["send_simulated_order"](wa, TEST_PHONE, replace(scope["offer"], **changes))

    wa.send_template.assert_not_awaited()
