"""Saved contact (ADR 0025 D11): /web/profile/status passes contact through, remember(contact), forget(scope)."""
import pytest

from unittest.mock import AsyncMock

from tests.utils_common.ordelo_wa.test_profile import FakeSql, client
from utils_common.ordelo_wa import profile

THREAD = {"thread_id": "WEB-T1", "cust_id": "W1"}


@pytest.fixture
def peer(monkeypatch):
    monkeypatch.setattr(profile, "peer_number", AsyncMock(return_value="447700900999"))


def test_status_passes_has_contact_and_contact_through(monkeypatch, peer):
    read = {"result": "ok", "proof": "link", "version": 4, "has_address": False, "has_contact": True,
            "contact": {"name": "Ann", "phone": "447700900123"}}
    monkeypatch.setattr(profile, "one", FakeSql(enabled=True, read=read))
    assert client(monkeypatch).post("/web/profile/status", json=THREAD).json() == {"available": True, **read}


def test_remember_normalises_the_contact_and_returns_the_new_version(monkeypatch, peer):
    sql = FakeSql(remember={"result": "saved", "version": 5})
    monkeypatch.setattr(profile, "one", sql)
    body = {**THREAD, "version": 4, "contact": {"name": "  Ann  ", "phone": "+44 7700 900123"}}
    assert client(monkeypatch).post("/web/profile/remember", json=body).json() == {"result": "saved", "version": 5}
    name, params = sql.calls[0]
    assert name == "remember" and params[:3] == ("WEB-T1", "W1", 4)
    assert params[3].obj == {"name": "Ann", "phone": "447700900123"}


def test_remember_without_contact_sends_null(monkeypatch, peer):
    sql = FakeSql(remember={"result": "saved", "version": 2})
    monkeypatch.setattr(profile, "one", sql)
    client(monkeypatch).post("/web/profile/remember", json={**THREAD, "version": 1})
    assert sql.calls[0][1] == ("WEB-T1", "W1", 1, None)


def test_remember_refuses_an_invalid_contact_before_sql(monkeypatch, peer):
    sql = FakeSql(remember={"result": "saved", "version": 2})
    monkeypatch.setattr(profile, "one", sql)
    response = client(monkeypatch).post("/web/profile/remember", json={
        **THREAD, "version": 1, "contact": {"name": "Ann", "phone": "12"}})
    assert (response.status_code, response.json()) == (422, {"error": "invalid_contact", "fields": {"phone": "invalid"}})
    assert sql.calls == []


@pytest.mark.parametrize("scope", ["address", "contact", "all"])
def test_forget_passes_scope(monkeypatch, peer, scope):
    sql = FakeSql(forget={"result": "forgotten", "version": 6})
    monkeypatch.setattr(profile, "one", sql)
    client(monkeypatch).post("/web/profile/forget", json={**THREAD, "version": 5, "scope": scope})
    assert sql.calls[0] == ("forget", ("WEB-T1", "W1", 5, scope))


def test_forget_defaults_to_address_and_rejects_an_unknown_scope(monkeypatch, peer):
    sql = FakeSql(forget={"result": "forgotten", "version": 6})
    monkeypatch.setattr(profile, "one", sql)
    api = client(monkeypatch)
    api.post("/web/profile/forget", json={**THREAD, "version": 5})
    assert sql.calls[0][1][3] == "address"
    assert api.post("/web/profile/forget", json={**THREAD, "version": 5, "scope": "everything"}).status_code == 422


@pytest.mark.parametrize("result", ["stale", "not_verified", "no_contact", "no_address", "invalid_contact", "invalid_scope"])
async def test_sql_results_are_returned_unchanged(monkeypatch, result):
    monkeypatch.setattr(profile, "one", FakeSql(remember={"result": result}, forget={"result": result}))
    assert await profile.remember("WEB-T1", "W1", 1) == {"result": result}
    assert await profile.forget("WEB-T1", "W1", 1, "contact") == {"result": result}
