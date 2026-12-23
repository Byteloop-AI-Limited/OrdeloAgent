"""watomation/routers/env_hooks.py: answers 200 at once, runs one check in the background, ignores extra calls."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from channels.telegram import env_alerts
from watomation.routers import env_hooks


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(env_hooks.router)
    return TestClient(app)


@pytest.mark.parametrize("body", [None, {"event_type": "env_watch"}, {"anything": [1]}])
def test_answers_200_and_runs_one_check(client, monkeypatch, body):
    calls = []

    async def fake_watch():
        calls.append(1)
        return "none"

    monkeypatch.setattr(env_alerts, "_last_start", None)
    monkeypatch.setattr(env_alerts, "watch", fake_watch)
    r = client.post("/env-hooks/watch", json=body)
    assert r.status_code == 200 and r.json() == {"status": "accepted"}
    assert calls == [1]


def test_a_call_while_a_check_runs_is_200_and_does_nothing(client, monkeypatch):
    calls = []

    async def fake_watch():
        calls.append(1)

    monkeypatch.setattr(env_alerts, "watch", fake_watch)
    monkeypatch.setattr(env_alerts, "busy", lambda: True)
    r = client.post("/env-hooks/watch")
    assert r.status_code == 200 and calls == []


def test_sql_not_applied_is_a_clean_200(client, monkeypatch):
    """Deploy order: the code may run before the SQL. The route answers 200 and the check ends with one logged line."""
    real = env_alerts.run_watch

    asked = []
    monkeypatch.setattr(env_alerts, "_last_start", None)

    async def missing(name, args):
        asked.append(name)
        raise RuntimeError("PGRST202")

    async def with_missing_rpc():
        return await real(rpc=missing)

    monkeypatch.setattr(env_alerts, "run_watch", with_missing_rpc)
    r = client.post("/env-hooks/watch")
    assert r.status_code == 200 and r.json() == {"status": "accepted"}
    assert asked == ["ordelo_env_on_test", "env_watch_claim"]  # the check really ran, and ended at the claim
