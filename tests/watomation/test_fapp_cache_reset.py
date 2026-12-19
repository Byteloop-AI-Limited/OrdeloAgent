"""Route coverage for Ordelo's operational cache reset endpoint."""

from __future__ import annotations


def test_operational_cache_reset_uses_shared_path_and_keeps_legacy_path(
    monkeypatch,
) -> None:
    from config import waba_business_settings

    # The application registers encrypted WhatsApp Flow handlers at import
    # time.  The shared test environment normally leaves this empty because
    # router tests do not need it; a non-empty inert value is sufficient here.
    monkeypatch.setattr(
        waba_business_settings,
        "private_key_base64",
        "dGVzdA==",  # base64 for the inert value "test"
    )

    from fastapi.testclient import TestClient
    from utils_common.ordelo_wa import app_url
    from watomation.fapp_ordelo_agent import app

    post_paths = {
        route.path
        for route in app.routes
        if "POST" in getattr(route, "methods", set())
    }

    assert "/internal/cache/reset" in post_paths
    assert "/restaurant-base-url-cache/reset" in post_paths

    monkeypatch.setattr(app_url, "_CACHE", ("https://peer.example", float("inf")))
    response = TestClient(app).post("/internal/cache/reset")
    assert response.status_code == 200
    assert response.json()["removed_entries"]["ordelo_wa_app_url"] == 1
    assert app_url._CACHE is None
