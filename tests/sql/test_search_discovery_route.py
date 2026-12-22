"""POST /web/discovery against the real discovery_public(): only published fields reach the website."""

from unittest.mock import AsyncMock

import httpx
from fastapi import FastAPI
from psycopg_pool import AsyncConnectionPool

from utils_common.web_ordering import common
from utils_common.web_ordering.common import WebError
from watomation.routers import web_hooks
from .conftest import URI
from .test_search_discovery_sql import ADMIN, CHAI, DOSA, edit, payload, switch, sync

SECRETS = ("internal", "thechaiplace.uk", "checked_at", "skill:ordelo-seo", ADMIN, "fingerprint", "unclear dish", "sources", "note", "reason")


async def test_route_never_returns_drafts_sources_notes_or_actors(db, monkeypatch):
    monkeypatch.setenv("ORDELO_WEB_KEY", "k" * 48)
    db.execute("TRUNCATE discovery_doc_version, discovery_doc, discovery_item, discovery_area, discovery_term, discovery_release")
    switch(db, "true")
    try:
        assert sync(db, payload(), batch="route")["published"] == 2
        # A pending draft after publication must stay invisible.
        revision = db.execute("SELECT revision FROM discovery_doc WHERE doc_key = %s", (DOSA,)).fetchone()[0]
        draft = dict(payload()["docs"][0]["content"], intro="DRAFT-ONLY " + payload()["docs"][0]["content"]["intro"])
        assert edit(db, DOSA, "save", revision, draft)["result"] == "ok"
        app = FastAPI()
        app.include_router(web_hooks.router, prefix="/web")

        @app.exception_handler(WebError)
        async def errors(request, exc):
            return web_hooks.JSONResponse(exc.body, exc.status)

        async with AsyncConnectionPool(URI, open=False) as pool:
            monkeypatch.setattr(common, "pg_settings", AsyncMock(get_pool=AsyncMock(return_value=pool)))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                headers = {"X-Ordelo-Web-Key": "k" * 48}
                full = await client.post("/web/discovery", headers=headers, json={"town": "orpington"})
                paths = await client.post("/web/discovery", headers=headers, json={"paths_only": True})
                other = await client.post("/web/discovery", headers=headers, json={"town": "salisbury"})
                switch(db, "false")
                off = await client.post("/web/discovery", headers=headers, json={})
        body = full.json()
        assert full.status_code == 200 and body["result"] == "ok"
        assert body["pages"][0]["slug"] == "dosa" and "DRAFT-ONLY" not in full.text
        assert body["restaurants"]["CHAI"]["short"] and "CHAI" in body["items"]
        assert not [word for word in SECRETS if word in full.text], CHAI
        assert paths.json() == {"result": "ok", "pages": [{"town": "orpington", "kind": "food", "slug": "dosa"}]}
        assert other.json()["restaurants"] == {} and other.json()["items"] == {}
        assert off.json() == {"result": "off"}
    finally:
        db.execute("DELETE FROM ordelo_config WHERE config_key = 'DISCOVERY_ENABLED'")
