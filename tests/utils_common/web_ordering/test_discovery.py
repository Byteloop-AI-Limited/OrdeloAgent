"""POST /web/discovery and discovery.published(): validation, pass-through and error mapping.
The real SQL behind it is exercised in tests/sql/test_search_discovery_route.py.
"""

from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from utils_common.web_ordering import discovery
from utils_common.web_ordering.common import WebError
from watomation.routers import web_hooks

HEADERS = {"X-Ordelo-Web-Key": "k" * 48}
OK = {"result": "ok", "pages": [{"town": "orpington", "kind": "food", "slug": "dosa", "heading": "Dosa"}],
      "terms": [], "areas": [], "restaurants": {}, "items": {}}


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setenv("ORDELO_WEB_KEY", "k" * 48)
    q = AsyncMock(return_value=[{"payload": OK}])
    monkeypatch.setattr(discovery, "query", q)
    return q


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(web_hooks.router, prefix="/web")

    @app.exception_handler(WebError)
    async def errors(request, exc):
        return web_hooks.JSONResponse(exc.body, exc.status)

    return TestClient(app)


def test_published_is_passed_through_unchanged(client, fake):
    response = client.post("/web/discovery", headers=HEADERS, json={})
    assert response.status_code == 200 and response.json() == OK
    assert response.headers["cache-control"] == "private, no-store"
    assert fake.await_args.args[1] == (None, None, False)


def test_off_is_returned(client, fake):
    fake.return_value = [{"payload": {"result": "off"}}]
    assert client.post("/web/discovery", headers=HEADERS, json={}).json() == {"result": "off"}


def test_paths_only_and_town_refs(client, fake):
    fake.return_value = [{"payload": {"result": "ok", "pages": []}}]
    assert client.post("/web/discovery", headers=HEADERS, json={"town": "orpington", "paths_only": True}).status_code == 200
    assert fake.await_args.args[1] == ("orpington", ["BNAT", "CHAI", "CRDO", "CRMS", "STRK"], True)


def test_restaurant_ref_is_normalised(client, fake):
    client.post("/web/discovery", headers=HEADERS, json={"town": "orpington", "rest_ref": "chai"})
    assert fake.await_args.args[1] == ("orpington", ["CHAI"], False)


@pytest.mark.parametrize("body,error", [({"town": "narnia"}, "unknown_town"), ({"rest_ref": "ZZZZ"}, "unknown_restaurant")])
def test_unknown_values_are_400_without_a_query(client, fake, body, error):
    response = client.post("/web/discovery", headers=HEADERS, json=body)
    assert (response.status_code, response.json()) == (400, {"error": error})
    fake.assert_not_awaited()


def test_extra_fields_are_rejected(client, fake):
    assert client.post("/web/discovery", headers=HEADERS, json={"sql": "x"}).status_code == 422


def test_database_failure_is_503_and_logs_no_payload(client, fake):
    lines = []
    sink = discovery.logger.add(lines.append)
    fake.side_effect = RuntimeError("secret detail")
    try:
        response = client.post("/web/discovery", headers=HEADERS, json={})
    finally:
        discovery.logger.remove(sink)
    assert (response.status_code, response.json()) == (503, {"error": "discovery_unavailable"})
    assert lines and "secret detail" not in "".join(map(str, lines))


def test_missing_or_wrong_key_is_401(client, fake):
    assert client.post("/web/discovery", json={}).status_code == 401
    assert client.post("/web/discovery", headers={"X-Ordelo-Web-Key": "x" * 48}, json={}).status_code == 401
    fake.assert_not_awaited()

