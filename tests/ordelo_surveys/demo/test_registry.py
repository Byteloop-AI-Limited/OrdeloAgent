"""The demo registry (bot_key -> adapter) and the operator CLI's handling of a demo file for an unknown bot."""

from __future__ import annotations

import copy
import json

import pytest

from ordelo_surveys import cli
from ordelo_surveys.demo import registry
from ordelo_surveys.demo.common import SURVEYS_DIR
from tests.ordelo_surveys.demo.helpers import DEFN

RESTAURANT_DEFN = json.loads((SURVEYS_DIR / "restaurant-demo-v1.json").read_text(encoding="utf-8"))


def test_the_rider_and_restaurant_demos_are_ready():
    assert registry.KNOWN == ("rider", "rest_admin") and registry.ready("rider") and registry.ready("rest_admin")
    assert not registry.ready("nope")
    assert registry.adapter_module("rider", "definition").validate_demo(DEFN) == []
    assert registry.adapter_module("rest_admin", "definition").validate_demo(RESTAURANT_DEFN) == []
    with pytest.raises(registry.DemoBotUnknown):
        registry.adapter_module("nope", "definition")


@pytest.mark.parametrize("mode", ["--dry-run", "--report", "--send"])
def test_the_cli_refuses_a_demo_file_for_an_unknown_bot_with_exit_2(tmp_path, capsys, mode):
    path = tmp_path / "d.json"
    path.write_text(json.dumps(copy.deepcopy({**DEFN, "bot_key": "nope", "audience": "x"})))
    assert cli.main([str(path), mode]) == 2
    assert "bot_key must be one of" in capsys.readouterr().err


def test_the_restaurant_router_is_a_real_router_with_the_demo_handlers():
    from ordelo_surveys.demo.restaurant.router import build_demo_router

    router = build_demo_router()
    assert router.name == "rest_admin_demo" and len(router.message.handlers) == 1 and len(router.callback_query.handlers) == 1
    assert build_demo_router() is not router  # a NEW Router each call: aiogram routers join one parent only
