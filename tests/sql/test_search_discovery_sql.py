"""ordering/search_discovery.sql on a real Postgres: publication, stale edits, repeat syncs, permissions and the switch."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from psycopg.types.json import Jsonb

from .conftest import _connect

SKILL = "skill:ordelo-seo"
ADMIN = "sys-admin:447700900001"
DOSA = "page/orpington/food/dosa"
CHAI = "restaurant/CHAI"
INTRO = "Compare crisp, soft and filled dosas from Orpington kitchens, with the price each restaurant charges when you order direct."


def page(**over):
    return {"heading": "Dosa in Orpington", "intro": INTRO, "meta_title": "Dosa in Orpington | Ordelo",
            "meta_description": "Compare dosas from Orpington restaurants, see menu prices and order for delivery or collection.",
            "note": "internal", **over}


def profile(**over):
    return {"short": "South Indian street food and chai in Orpington.", "full": INTRO, "meta_title": "The Chai Place Orpington menu",
            "meta_description": "See The Chai Place menu in Orpington, with dosas, chaat and chai at direct prices.",
            "cuisines": ["cuisine/south-indian"], "specialities": ["Masala Chai"],
            "sources": [{"url": "https://thechaiplace.uk/", "checked_at": "2026-12-22"}], **over}


def payload(**over):
    return {
        "terms": [{"term": "cuisine/indian", "name": "Indian"},
                  {"term": "cuisine/south-indian", "name": "South Indian", "parent": "cuisine/indian"},
                  {"term": "food/dosa", "name": "Dosa", "synonyms": ["dosai"]}],
        "items": [{"rest_ref": "chai", "title": " Set  Dosa ", "terms": ["food/dosa", "cuisine/south-indian"], "fingerprint": "a"},
                  {"rest_ref": "CHAI", "title": "Mystery Bowl", "terms": ["cuisine/indian"], "fingerprint": "b",
                   "confidence": 0.4, "review": "unclear dish"}],
        "areas": [{"town": "orpington", "slug": "br6", "name": "BR6", "aliases": [], "decision": "page", "reason": "18 of 20",
                   "coverage": {"CHAI": {"status": "partial", "covered": 18, "sampled": 20}},
                   "checked_at": "2026-12-22T00:00:00Z", "expires_at": "2027-03-22T00:00:00Z"}],
        "docs": [{"doc_key": DOSA, "content": page()}, {"doc_key": CHAI, "content": profile()}],
        **over,
    }


@pytest.fixture
def sd(db):
    db.execute("TRUNCATE discovery_doc_version, discovery_doc, discovery_item, discovery_area, discovery_term, discovery_release")
    switch(db, "true")
    yield db
    db.execute("DELETE FROM ordelo_config WHERE config_key = 'DISCOVERY_ENABLED'")


def switch(db, value):
    db.execute("INSERT INTO ordelo_config (config_key, config_value) VALUES ('DISCOVERY_ENABLED', %s) "
               "ON CONFLICT (config_key) DO UPDATE SET config_value = excluded.config_value", (value,))


def sync(db, body, batch=None, dry=False, actor=SKILL):
    return db.execute("SELECT discovery_sync(%s, %s, %s, %s)", (Jsonb(body), actor, batch, dry)).fetchone()[0]


def edit(db, key, action, revision, content=None, version=None):
    return db.execute("SELECT discovery_doc_set(%s, %s, %s, %s, %s, %s)",
                      (key, action, revision, ADMIN, Jsonb(content) if content is not None else None, version)).fetchone()[0]


def public(db, *args):
    return db.execute("SELECT discovery_public(%s, %s, %s)", args or (None, None, False)).fetchone()[0]


def doc(db, key):
    return next(d for d in db.execute("SELECT discovery_admin()").fetchone()[0]["docs"] if d["doc_key"] == key)


def snapshot(db):
    return db.execute("SELECT (SELECT jsonb_agg(t ORDER BY term) FROM discovery_term t), (SELECT jsonb_agg(i ORDER BY item_key) FROM discovery_item i),"
                      " (SELECT jsonb_agg(d ORDER BY doc_key) FROM discovery_doc d), (SELECT jsonb_agg(a) FROM discovery_area a)").fetchone()


def test_first_release_publishes_once_and_only_public_fields(sd):
    assert sync(sd, payload(), batch="launch", dry=True) == {
        "result": "ok", "dry_run": True, "terms": 3, "items": 2, "manual_kept": 0, "areas": 1, "drafts": 2, "published": 2, "stale": 0, "skipped": []}
    assert public(sd)["pages"] == [] and snapshot(sd) == (None, None, None, None)

    assert sync(sd, payload(), batch="launch")["published"] == 2
    out = public(sd)
    assert out["pages"] == [{"town": "orpington", "kind": "food", "slug": "dosa", "heading": "Dosa in Orpington", "intro": INTRO,
                             "meta_title": page()["meta_title"], "meta_description": page()["meta_description"]}]
    assert out["items"] == {"CHAI": [{"key": "set dosa", "terms": ["cuisine/south-indian", "food/dosa"], "variant": "set dosa"}]}
    assert set(out["restaurants"]["CHAI"]) == {"short", "full", "specialities", "cuisines", "meta_title", "meta_description"}
    assert out["areas"] == [{"town": "orpington", "slug": "br6", "name": "BR6", "aliases": [], "page": False, "coverage": {"CHAI": "partial"}}]
    assert public(sd, "salisbury", ["ELAS"], False)["pages"] == [] and public(sd, "salisbury", ["ELAS"], False)["items"] == {}
    assert public(sd, None, None, True) == {"result": "ok", "pages": [{"town": "orpington", "kind": "food", "slug": "dosa"}]}
    assert sync(sd, payload(), batch="launch")["result"] == "already_released"

    switch(sd, "false")
    assert public(sd) == {"result": "off"}


def test_unchanged_sync_writes_nothing_and_changes_wait_for_approval(sd):
    sync(sd, payload(), batch="launch")
    before = snapshot(sd)
    out = sync(sd, payload())
    assert [out[k] for k in ("terms", "items", "areas", "drafts", "published", "stale")] == [0] * 6 and snapshot(sd) == before

    changed = payload(docs=[{"doc_key": DOSA, "content": page(heading="Dosas around Orpington")}],
                      stale=[{"doc_key": CHAI, "reason": "Masala Chai left the menu"}])
    assert sync(sd, changed)["drafts"] == 1
    assert public(sd)["pages"][0]["heading"] == "Dosa in Orpington"
    assert doc(sd, DOSA)["review"] == "changed" and doc(sd, CHAI)["review"] == "stale: Masala Chai left the menu"
    # a later launch batch must not publish over an approval either
    assert sync(sd, changed, batch="launch-2")["published"] == 0


def test_person_edits_survive_syncs(sd):
    sync(sd, payload(), batch="launch")
    d = doc(sd, DOSA)
    mine = page(heading="My dosa heading")
    saved = edit(sd, DOSA, "save", d["revision"], mine)
    assert saved["result"] == "ok"
    out = sync(sd, payload(docs=[{"doc_key": DOSA, "content": page(heading="Another heading")}]))
    assert out["skipped"] == [{"doc_key": DOSA, "reason": "a person edited the draft"}]
    assert edit(sd, DOSA, "publish", saved["revision"])["version"] == 2
    assert sync(sd, payload())["drafts"] == 0  # the unchanged old proposal is not raised again
    assert public(sd)["pages"][0]["heading"] == "My dosa heading"

    item = lambda terms, rev: sd.execute("SELECT discovery_item_set('CHAI', 'mystery bowl', %s, %s, %s)", (terms, rev, ADMIN)).fetchone()[0]
    assert item(["food/pizza"], 1) == {"result": "unknown_term"}
    assert item(["cuisine/indian"], 1) == {"result": "ok", "revision": 2}
    assert item([], 1) == {"result": "stale", "revision": 2}
    assert sync(sd, payload(items=[{**payload()["items"][1], "fingerprint": "changed"}]))["manual_kept"] == 1
    assert {i["key"] for i in public(sd)["items"]["CHAI"]} == {"set dosa", "mystery bowl"}


def test_stale_invalid_rollback_and_disable(sd):
    sync(sd, payload(), batch="launch")
    rev = doc(sd, DOSA)["revision"]
    assert edit(sd, DOSA, "save", rev - 1, page()) == {"result": "stale", "revision": rev}
    assert edit(sd, DOSA, "save", rev, page(heading=""))["result"] == "invalid"
    assert edit(sd, DOSA, "save", rev, page(sources=[{"url": "javascript:alert(1)"}]))["result"] == "invalid"
    assert edit(sd, DOSA, "publish", rev) == {"result": "nothing_to_publish"}
    assert edit(sd, DOSA, "rollback", rev, version=9) == {"result": "no_version"}
    assert edit(sd, "page/orpington/food/none", "publish", 1) == {"result": "not_found"}
    assert edit(sd, DOSA, "drop", rev) == {"result": "bad_action"}

    rev = edit(sd, DOSA, "save", rev, page(heading="Second heading"))["revision"]
    rev = edit(sd, DOSA, "publish", rev)["revision"]
    rolled = edit(sd, DOSA, "rollback", rev, version=1)
    assert rolled["version"] == 3 and public(sd)["pages"][0]["heading"] == "Dosa in Orpington"
    assert edit(sd, DOSA, "disable", rolled["revision"])["result"] == "ok" and public(sd)["pages"] == []
    history = sd.execute("SELECT discovery_doc_history(%s)", (DOSA,)).fetchone()[0]["versions"]
    assert [(v["version"], v["action"], v["actor"]) for v in history] == [
        (4, "disable", ADMIN), (3, "rollback", ADMIN), (2, "publish", ADMIN), (1, "publish", SKILL)]


def test_bad_payloads_change_nothing_and_unproven_pages_are_skipped(sd):
    assert sync(sd, payload(items=[{"rest_ref": "CHAI", "title": "X", "terms": ["food/none"], "fingerprint": "a"}]))["result"] == "bad_payload"
    assert sync(sd, payload(areas=[{"town": "orpington", "slug": "br6"}]))["result"] == "bad_payload"
    assert sync(sd, [])["result"] == "bad_payload"
    assert snapshot(sd) == (None, None, None, None)
    area = {**payload()["areas"][0], "decision": "town_only"}
    out = sync(sd, payload(areas=[area], docs=[{"doc_key": "page/orpington/area/br6", "content": page()},
                                               {"doc_key": CHAI, "content": profile(sources=[])}, {"doc_key": DOSA, "content": page()}]), batch="launch")
    assert out["published"] == 1 and {s["doc_key"] for s in out["skipped"]} == {"page/orpington/area/br6", CHAI}


def test_concurrent_approvals_and_releases_have_one_winner(sd):
    sync(sd, payload())
    rev = doc(sd, DOSA)["revision"]

    def approve(_):
        with _connect() as conn:
            return edit(conn, DOSA, "publish", rev)["result"]

    def release(_):
        with _connect() as conn:
            return sync(conn, payload(), batch="race")["result"]

    with ThreadPoolExecutor(4) as pool:
        assert sorted(pool.map(approve, range(4))) == ["ok", "stale", "stale", "stale"]
        assert sorted(pool.map(release, range(4))) == ["already_released"] * 3 + ["ok"]
    assert len(sd.execute("SELECT * FROM discovery_doc_version WHERE doc_key = %s", (DOSA,)).fetchall()) == 1


def test_only_service_role_can_reach_it(sd):
    fns = ["discovery_public(text,text[],boolean)", "discovery_doc_set(text,text,int,text,jsonb,int)", "discovery_item_set(text,text,text[],int,text)",
           "discovery_sync(jsonb,text,text,boolean)", "discovery_admin(text)", "discovery_doc_history(text)", "discovery_doc_error(text,jsonb)"]
    tables = ["term", "item", "area", "doc", "doc_version", "release"]
    for role, expected in (("anon", False), ("authenticated", False), ("service_role", True)):
        for fn in fns:
            assert sd.execute("SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, "public." + fn)).fetchone()[0] is expected
        for table in tables:
            assert sd.execute("SELECT has_table_privilege(%s, %s, 'SELECT')", (role, "public.discovery_" + table)).fetchone()[0] is expected
