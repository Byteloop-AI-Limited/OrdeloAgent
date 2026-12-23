"""ordelo/dashboard_links.py issue(): the optional origin and to (sys_admin only), and unchanged callers."""

from __future__ import annotations

import pytest

from ordelo import dashboard_links as dl
from ordelo.dashboard_links import Actor

BASE = "https://restaurant.example"
CONTROL = "https://control.example"


@pytest.fixture
def fake(monkeypatch):
    calls = []

    async def rpc(name, args):
        calls.append((name, args))
        if name == "portal_access":
            return {"result": "ok", "phone": "x", "sys_admin": True, "restaurants": [{"rest_ref": "ELAS", "rest_name": "Elas"}]}
        return {"result": "ok"}

    async def origin(role):
        return BASE + "/"

    monkeypatch.setattr(dl, "_rpc", rpc)
    monkeypatch.setattr(dl, "get_dashboard_app_url_async", origin)
    return calls


async def test_origin_and_to_make_the_environment_link(fake):
    out = await dl.issue("sys_admin", Actor(tuid=7), origin=CONTROL + "/", to="environment")
    url = out.links[0].url
    assert out.ok and url.startswith(CONTROL + "/sys-admin/activate/") and url.endswith("?to=environment")
    token = url.rsplit("/", 1)[1].split("?")[0]
    assert len(token) >= 40 and "?" not in token
    assert fake == [("sys_admin_dashboard_mint", {"p_tuid": 7, "p_phone": None, "p_token_hash": fake[0][1]["p_token_hash"]})]


async def test_existing_callers_get_exactly_the_old_link(fake):
    url = (await dl.issue("sys_admin", Actor(tuid=7))).links[0].url
    assert url.startswith(BASE + "/sys-admin/activate/") and "?" not in url
    assert (await dl.issue("rider", Actor(tuid=7))).links[0].url.startswith(BASE + "/rider/activate/")
    assert (await dl.issue("rest_admin", Actor(tuid=7))).links[0].url.startswith(BASE + "/rest-admin/activate/")


async def test_origin_alone_has_no_query_and_to_alone_uses_the_configured_origin(fake):
    assert "?" not in (await dl.issue("sys_admin", Actor(tuid=7), origin=CONTROL)).links[0].url
    url = (await dl.issue("sys_admin", Actor(tuid=7), to="environment")).links[0].url
    assert url.startswith(BASE + "/sys-admin/activate/") and url.endswith("?to=environment")


@pytest.mark.parametrize("bad", [
    "http://control.example", "control.example", "https://", "https://u:p@control.example", "https://control.example/x",
    "https://control.example?a=1", "https://control.example#f",
])
async def test_origin_gets_the_same_https_checks(fake, bad):
    with pytest.raises(ValueError):
        await dl.issue("sys_admin", Actor(tuid=7), origin=bad, to="environment")
    assert fake == []  # nothing minted


@pytest.mark.parametrize("portal", ["rider", "rest_admin"])
async def test_other_portals_refuse_origin_and_to(fake, portal):
    with pytest.raises(ValueError):
        await dl.issue(portal, Actor(tuid=7), origin=CONTROL)
    with pytest.raises(ValueError):
        await dl.issue(portal, Actor(tuid=7), to="environment")
    assert fake == []


@pytest.mark.parametrize("to", ["", "restaurants", "environment?x=1", "../x"])
async def test_to_is_an_allow_list(fake, to):
    with pytest.raises(ValueError):
        await dl.issue("sys_admin", Actor(tuid=7), origin=CONTROL, to=to)
    assert fake == []


async def test_a_refused_mint_gives_no_link(fake, monkeypatch):
    async def refuse(name, args):
        return {"result": "not_allowed"}

    monkeypatch.setattr(dl, "_rpc", refuse)
    out = await dl.issue("sys_admin", Actor(tuid=7), origin=CONTROL, to="environment")
    assert not out.ok and out.links == ()
