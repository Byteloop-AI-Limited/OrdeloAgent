"""The three environment routes over the switching module, with the module's own fakes.

Covers: the session guard (401), the portal limit on plan and apply (403 for ELAS targets and `all`),
bad names (400), an unreadable restaurant list (503), strict bodies (no `force`), the status shape,
the 409 for a stale plan, the audit actor, a partly failed switch (200), and an apply that keeps
writing after its request is cancelled.
"""

import asyncio
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI

from tests.ordelo_env.env_fakes import Scenario
from watomation.routers import sys_admin_env as route

PHONE = "447700900101"
HEADERS = {"Authorization": "Bearer secret-cookie", "X-Dashboard-User-Agent": "Browser"}


class Harness:
    def __init__(self, **board_options):
        self.sc = Scenario(**board_options)
        self.closed = 0
        self.app = FastAPI()
        self.app.include_router(route.router)
        self.app.dependency_overrides[route.require_sys_admin] = lambda: PHONE
        self.app.dependency_overrides[route.get_board_opener] = lambda: self.opener

    @asynccontextmanager
    async def opener(self):
        try:
            yield self.sc.board
        finally:
            self.closed += 1

    def client(self):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="https://test")

    @property
    def stack_service(self) -> str:
        return next(name for name in self.sc.env.stack if name in self.sc.hooks)


@pytest.fixture
def h():
    return Harness()


async def _plan(h, names, to="test"):
    async with h.client() as client:
        return await client.post("/sys-admin/env/plan", json={"names": names, "to": to}, headers=HEADERS)


async def _apply(h, names, to, plan_id):
    async with h.client() as client:
        return await client.post(
            "/sys-admin/env/apply", json={"names": names, "to": to, "plan_id": plan_id}, headers=HEADERS)


# --- the session --------------------------------------------------------------------------


async def test_no_session_is_401_with_a_top_level_error(h):
    del h.app.dependency_overrides[route.require_sys_admin]
    async with h.client() as client:
        for method, path in (("get", ""), ("post", "/plan"), ("post", "/apply")):
            reply = await getattr(client, method)(f"/sys-admin/env{path}")
            assert reply.status_code == 401
            assert reply.json() == {"error": "sys_admin_session_required"}
    h.sc.assert_no_writes()


# --- plan ---------------------------------------------------------------------------------


async def test_plan_returns_id_and_rows_and_writes_nothing(h):
    reply = await _plan(h, ["ordelo_stack"], "test")
    body = reply.json()
    assert reply.status_code == 200
    assert set(body) == {"plan_id", "rows"} and len(body["plan_id"]) == 64
    assert {row["name"] for row in body["rows"]} == set(h.sc.env.stack)
    h.sc.assert_no_writes()
    assert h.sc.audit.rows == []
    assert h.closed == 1


@pytest.mark.parametrize("names", [["elas_agent"], ["all"], ["ordelo_stack", "elas_waba"]])
async def test_portal_limit_is_enforced_on_plan_and_apply(h, names):
    plan = await _plan(h, names, "test")
    assert (plan.status_code, plan.json()) == (403, {"error": "not_switchable"})
    applied = await _apply(h, names, "test", "0" * 64)
    assert (applied.status_code, applied.json()) == (403, {"error": "not_switchable"})
    h.sc.assert_no_writes()
    assert h.sc.audit.rows == []


async def test_unknown_name_and_bad_state_are_400(h):
    assert (await _plan(h, ["nope"], "test")).json() == {"error": "bad_target"}
    assert (await _plan(h, [""], "test")).json() == {"error": "bad_target"}
    reply = await _plan(h, ["ordelo_stack"], "live")
    assert (reply.status_code, reply.json()) == (400, {"error": "bad_target"})
    reply = await _plan(h, ["strk"], "prod")
    assert (reply.status_code, reply.json()) == (400, {"error": "bad_target"})
    two = await _plan(h, ["STRK", "CRDO"], "live")
    assert (two.status_code, two.json()) == (400, {"error": "bad_target"})


async def test_unreadable_restaurant_list_is_503_but_services_still_plan():
    h = Harness()
    h.sc.mode.options_error = RuntimeError("postgres://user:secret@host")
    reply = await _plan(h, ["STRK"], "live")
    assert (reply.status_code, reply.json()) == (503, {"error": "restaurants_unavailable"})
    assert "secret" not in reply.text
    assert (await _plan(h, ["ordelo_stack"], "test")).status_code == 200


@pytest.mark.parametrize("body", [
    {"names": ["ordelo_stack"], "to": "test", "force": True},
    {"names": [], "to": "test"},
    {"names": "ordelo_stack", "to": "test"},
    {"names": [1], "to": "test"},
    {"names": ["ordelo_stack"]},
])
async def test_plan_body_is_strict(h, body):
    async with h.client() as client:
        reply = await client.post("/sys-admin/env/plan", json=body, headers=HEADERS)
    assert (reply.status_code, reply.json()) == (422, {"error": "validation_error"})


async def test_apply_body_rejects_force_and_unknown_fields(h):
    async with h.client() as client:
        for extra in ({"force": True}, {"actor": "someone"}):
            body = {"names": ["ordelo_stack"], "to": "test", "plan_id": "x", **extra}
            reply = await client.post("/sys-admin/env/apply", json=body, headers=HEADERS)
            assert reply.status_code == 422
        missing = await client.post("/sys-admin/env/apply", json={"names": ["STRK"], "to": "live"}, headers=HEADERS)
        assert missing.status_code == 422
    h.sc.assert_no_writes()


# --- apply --------------------------------------------------------------------------------


async def test_apply_writes_with_the_portal_actor(h):
    plan = (await _plan(h, ["ordelo_stack"], "test")).json()
    reply = await _apply(h, ["ordelo_stack"], "test", plan["plan_id"])
    body = reply.json()
    assert reply.status_code == 200
    assert set(body) == {"rows", "summary"}
    assert body["summary"]["failed"] == []
    assert h.sc.audit.rows and {row["actor"] for row in h.sc.audit.rows} == {f"sys-admin:{PHONE}"}
    assert h.closed == 2  # plan and apply each closed their own client


async def test_stale_plan_is_409_with_the_new_plan_and_nothing_written(h):
    reply = await _apply(h, ["ordelo_stack"], "test", "f" * 64)
    body = reply.json()
    assert reply.status_code == 409
    assert body["error"] == "plan_changed" and len(body["plan_id"]) == 64 and body["rows"]
    h.sc.assert_no_writes()
    assert h.sc.audit.rows == []
    # The new plan id is the one a fresh plan gives, so the page can confirm it.
    assert body["plan_id"] == (await _plan(h, ["ordelo_stack"], "test")).json()["plan_id"]


async def test_a_restaurant_can_be_switched_from_the_portal(h):
    plan = (await _plan(h, ["CHAI"], "closed")).json()
    reply = await _apply(h, ["CHAI"], "closed", plan["plan_id"])
    assert reply.status_code == 200
    assert h.sc.mode.calls == [("CHAI", "closed", f"sys-admin:{PHONE}")]


async def test_partly_failed_switch_is_still_200(h):
    h.sc.hooks[h.stack_service].fail = True
    plan = (await _plan(h, ["ordelo_stack"], "test")).json()
    reply = await _apply(h, ["ordelo_stack"], "test", plan["plan_id"])
    body = reply.json()
    assert reply.status_code == 200
    assert body["summary"]["failed"] == [h.stack_service] or h.stack_service in body["summary"]["failed"]
    assert "sensitive client message" not in reply.text


async def test_cancelled_request_does_not_stop_the_writes(h):
    name = h.stack_service
    plan = (await _plan(h, [name], "test")).json()
    hook = h.sc.hooks[name]
    gate, started = asyncio.Event(), asyncio.Event()
    write = hook.set_url

    async def slow_write(url):
        started.set()
        await gate.wait()
        return await write(url)

    hook.set_url = slow_write
    closed_before = h.closed
    handler = asyncio.create_task(route.apply_env(
        route.ApplyRequest(names=[name], to="test", plan_id=plan["plan_id"]), PHONE, h.opener))
    await asyncio.wait_for(started.wait(), 5)
    handler.cancel()
    with pytest.raises(asyncio.CancelledError):
        await handler
    assert hook.writes == [] and len(route._apply_tasks) == 1 and h.closed == closed_before  # still running, client open
    gate.set()
    await asyncio.wait_for(asyncio.gather(*route._apply_tasks), 5)
    assert hook.writes == [h.sc.env.services[name].values["test"]]
    assert [row["actor"] for row in h.sc.audit.rows] == [f"sys-admin:{PHONE}"]
    assert h.closed == closed_before + 1
    assert not route._apply_tasks


async def test_failure_with_nobody_waiting_is_logged_by_class_only(h, monkeypatch):
    logged = []
    monkeypatch.setattr(route.logger, "error", logged.append)
    started = asyncio.Event()

    async def boom(*args, **kwargs):
        started.set()
        await asyncio.sleep(0.05)
        raise RuntimeError("Bearer secret-cookie")

    monkeypatch.setattr(h.sc.board, "apply", boom)
    handler = asyncio.create_task(route.apply_env(
        route.ApplyRequest(names=[h.stack_service], to="test", plan_id="x"), PHONE, h.opener))
    await asyncio.wait_for(started.wait(), 5)
    handler.cancel()
    with pytest.raises(asyncio.CancelledError):
        await handler
    await asyncio.wait_for(asyncio.gather(*route._apply_tasks, return_exceptions=True), 5)
    await asyncio.sleep(0)
    assert logged == ["[sys_admin_env] apply failed: RuntimeError"]
    assert "secret" not in " ".join(logged)


async def test_unexpected_failure_while_waiting_is_a_500_without_text(h, monkeypatch):
    async def boom(*args, **kwargs):
        raise RuntimeError("postgres://user:secret@host")

    monkeypatch.setattr(h.sc.board, "apply", boom)
    monkeypatch.setattr(route.logger, "error", lambda *_: None)
    reply = await _apply(h, ["ordelo_stack"], "test", "x")
    assert (reply.status_code, reply.json()) == (500, {"error": "apply_failed"})


# --- status -------------------------------------------------------------------------------


async def test_status_shape(h):
    async with h.client() as client:
        reply = await client.get("/sys-admin/env", headers=HEADERS)
    body = reply.json()
    assert reply.status_code == 200
    assert set(body) == {"checked_at", "stack", "services", "restaurants", "restaurants_error"}
    assert body["stack"] == h.sc.env.stack and body["restaurants_error"] is None
    assert {row["name"] for row in body["services"]} == set(h.sc.env.services)
    assert all(row["switchable"] == (row["name"] in body["stack"]) for row in body["services"])
    assert any(not row["switchable"] for row in body["services"])  # the ELAS services
    assert {row["name"] for row in body["restaurants"]} == set(h.sc.mode.values)
    assert all(row["options"]["rest_ref"] == row["name"] for row in body["restaurants"])
    assert all(row["kind"] != "restaurant_list" for row in body["services"] + body["restaurants"])
    h.sc.assert_no_writes()


async def test_options_never_overwrite_status_fields(h, monkeypatch):
    async def options():
        return [{"rest_ref": ref, "name": "from-options", "kind": "from-options", "health": "from-options"}
                for ref in h.sc.mode.values]

    monkeypatch.setattr(h.sc.mode, "options", options)
    async with h.client() as client:
        body = (await client.get("/sys-admin/env", headers=HEADERS)).json()
    for row in body["restaurants"]:
        assert row["name"] in h.sc.mode.values and row["kind"] == "restaurant" and row["health"] != "from-options"
        assert row["options"]["name"] == "from-options"


async def test_unreadable_restaurant_list_is_a_text_not_a_row(h):
    h.sc.mode.options_error = RuntimeError("postgres://user:secret@host")
    async with h.client() as client:
        reply = await client.get("/sys-admin/env", headers=HEADERS)
    body = reply.json()
    assert reply.status_code == 200
    assert body["restaurants"] == [] and "RuntimeError" in body["restaurants_error"]
    assert "secret" not in reply.text
    assert {row["name"] for row in body["services"]} == set(h.sc.env.services)
