"""Fixtures for the restaurant guided demo tests: a fake guard database and the shipped definition helpers."""

from __future__ import annotations

import copy
import hashlib
import json

import pytest

from ordelo_surveys.demo.common import SURVEYS_DIR

# Shared fake of the order-card ledger and decision RPCs: proves a REAL card in the demo admin's chat is left alone.
from tests.channels.telegram.conftest import card_store  # noqa: F401  (fixture)

RESTAURANT_PATH = SURVEYS_DIR / "restaurant-demo-v1.json"
RDEFN = json.loads(RESTAURANT_PATH.read_text(encoding="utf-8"))
RSHA = hashlib.sha256(RESTAURANT_PATH.read_bytes()).hexdigest()


def fresh() -> dict:
    """A deep copy of the shipped restaurant definition, to break one rule at a time."""
    return copy.deepcopy(RDEFN)


class _Resp:
    def __init__(self, data):
        self.data = data


class FakeGuardDb:
    """Mimic of t_admin_awaiting_order(p_tuid) as seen through guard.awaiting_order: result awaiting | none | not_linked.

    answer: what the next calls return (a result string or a full dict); counts: how many times it was asked; fail: raise.
    """

    def __init__(self):
        self.answer: str | dict = "none"
        self.calls: list[dict] = []
        self.fail = False

    def awaiting(self, count=1):
        self.answer = {"result": "awaiting", "count": count}

    def rpc(self, name, args=None):
        if self.fail:
            raise RuntimeError("guard db down")
        assert name == "t_admin_awaiting_order", name
        self.calls.append(dict(args or {}))
        data = {"result": self.answer, "count": 1 if self.answer == "awaiting" else 0} if isinstance(self.answer, str) else self.answer
        return type("Q", (), {"execute": lambda self_: _Resp(data)})()


@pytest.fixture
def guard_db(monkeypatch):
    db = FakeGuardDb()
    monkeypatch.setattr("ordelo_surveys.demo.restaurant.guard.client_ordelo_service", db)
    return db
