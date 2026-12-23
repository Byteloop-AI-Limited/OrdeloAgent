"""Restaurant-dashboard settings on the isolated DB (ordelo_datamodels/restaurant_admin/restaurant_settings.sql).

Acceptance policy through the session-bound RPCs, the audit trail, the stale-edit guard, needs_defaults, inherit/reset,
the sys-admin change list and undo (ok / changed_since / already_reverted / not_found / not_revertible), and agreement of
restaurant_default_pickup_minutes() with the live order-creation lookup resolve_initial_restaurant_acceptance().
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep

import psycopg
import pytest
from psycopg.types.json import Jsonb

from .conftest import fetch_one, migration_sql, set_admins, set_place

pytestmark = pytest.mark.usefixtures("sql_env")

ADA, BOB = "447700900931", "447700900932"
H = {c: c * 64 for c in "abcdef"}
UA = "9" * 64
KEYS = ("SET1_DEFAULT_DELIVERY_PICKUP_TIME", "SET1_DEFAULT_COLLECTION_PICKUP_TIME",
        "DEFAULT_DELIVERY_PICKUP_TIME", "DEFAULT_COLLECTION_PICKUP_TIME")


@pytest.fixture(autouse=True)
def clean(db):
    def wipe():
        db.execute("DELETE FROM public.restaurant_settings_audit WHERE rest_ref IN ('SET1', 'SET2')")
        db.execute("DELETE FROM public.auth_sessions WHERE principal_id LIKE '4477009009%'")
        db.execute("DELETE FROM public.restaurant_admin WHERE phone LIKE '4477009009%'")
        db.execute("DELETE FROM public.restaurant_master WHERE rest_ref IN ('SET1', 'SET2')")
        db.execute("DELETE FROM public.ordelo_config WHERE config_key = ANY(%s)", (list(KEYS),))
    wipe()
    db.execute("INSERT INTO public.restaurant_master (rest_ref, rest_name, admins) VALUES ('SET1', 'Set One', %s),"
               " ('SET2', 'Set Two', %s)", ([ADA], [BOB]))
    db.execute("INSERT INTO public.ordelo_config (config_key, config_value) VALUES"
               " ('DEFAULT_DELIVERY_PICKUP_TIME', '30'), ('DEFAULT_COLLECTION_PICKUP_TIME', '25')")
    yield
    wipe()


def session(db, phone=ADA, ref="SET1", token="a", cookie="c"):
    db.execute("INSERT INTO public.auth_sessions (role, principal_id, scope_ref, wa_number, token_hash, expires_at)"
               " VALUES ('rest_admin', %s, %s, %s, %s, now() + interval '30 minutes')", (phone, ref, phone, H[token]))
    return fetch_one(db, "SELECT public.admin_dashboard_activate('rest_admin', %s, %s, %s, NULL)", (H[token], H[cookie], UA))["session_id"]


def get(db, sid):
    return fetch_one(db, "SELECT public.rest_admin_acceptance_get(%s)", (sid,))


def put(db, sid, auto, dmin, cmin, version):
    return fetch_one(db, "SELECT public.rest_admin_acceptance_set(%s, %s, %s, %s, %s)", (sid, auto, dmin, cmin, version))


def audit(db, ref="SET1"):
    return db.execute("SELECT setting, old_value, new_value, by_who, via FROM public.restaurant_settings_audit"
                      " WHERE rest_ref = %s ORDER BY id", (ref,)).fetchall()


def test_get_reports_inherited_defaults(db):
    s = get(db, session(db))
    assert s["result"] == "ok" and s["auto_accept"] is False
    assert s["delivery"] == {"minutes": 30, "inherited": True, "own": None}
    assert s["collection"] == {"minutes": 25, "inherited": True, "own": None}


def test_set_writes_values_and_one_audit_row_per_changed_setting(db):
    sid = session(db)
    v = get(db, sid)["version"]
    out = put(db, sid, True, 20, None, v)
    assert out["result"] == "ok" and out["state"]["auto_accept"] is True
    assert out["state"]["delivery"] == {"minutes": 20, "inherited": False, "own": 20}
    assert fetch_one(db, "SELECT config_value FROM public.ordelo_config WHERE config_key = 'SET1_DEFAULT_DELIVERY_PICKUP_TIME'") == "20"
    assert fetch_one(db, "SELECT auto_accept FROM public.restaurant_master WHERE rest_ref = 'SET1'") is True
    assert audit(db) == [("delivery_pickup_minutes", None, 20, ADA, "dashboard"), ("auto_accept", False, True, ADA, "dashboard")]


def test_unchanged_values_write_no_audit(db):
    sid = session(db)
    put(db, sid, False, None, None, get(db, sid)["version"])
    assert audit(db) == []


def test_stale_version_is_refused_without_writing(db):
    sid = session(db)
    v = get(db, sid)["version"]
    put(db, sid, False, 15, None, v)
    out = put(db, sid, True, 40, None, v)  # second admin with the old version
    assert out["result"] == "stale" and out["state"]["delivery"]["minutes"] == 15
    assert len(audit(db)) == 1


@pytest.mark.parametrize("dmin, cmin", [(0, None), (181, None), (None, -5)])
def test_bad_minutes(db, dmin, cmin):
    sid = session(db)
    assert put(db, sid, False, dmin, cmin, get(db, sid)["version"]) == {"result": "bad_minutes"}


def test_enabling_auto_accept_needs_both_effective_defaults_and_rolls_back(db):
    db.execute("DELETE FROM public.ordelo_config WHERE config_key = 'DEFAULT_COLLECTION_PICKUP_TIME'")
    sid = session(db)
    assert put(db, sid, True, 20, None, get(db, sid)["version"]) == {"result": "needs_defaults"}
    assert audit(db) == [] and fetch_one(db, "SELECT auto_accept FROM public.restaurant_master WHERE rest_ref = 'SET1'") is False
    assert put(db, sid, True, 20, 15, get(db, sid)["version"])["result"] == "ok"


def test_reset_to_inherit_clears_the_restaurant_key(db):
    sid = session(db)
    put(db, sid, False, 12, 12, get(db, sid)["version"])
    out = put(db, sid, False, None, 12, get(db, sid)["version"])
    assert out["state"]["delivery"] == {"minutes": 30, "inherited": True, "own": None}


def test_session_binding_and_removed_admin(db):
    sid = session(db)
    other = session(db, phone=BOB, ref="SET2", token="b", cookie="d")
    put(db, other, True, 10, 10, get(db, other)["version"])
    assert fetch_one(db, "SELECT auto_accept FROM public.restaurant_master WHERE rest_ref = 'SET1'") is False  # SET2 only
    set_admins(db, "SET1", [BOB])
    assert get(db, sid) == {"result": "not_authorised"}
    assert put(db, sid, True, 10, 10, "x") == {"result": "not_authorised"}
    assert get(db, "00000000-0000-0000-0000-000000000000") == {"result": "not_authorised"}


@pytest.mark.parametrize("kind, suffix", [("delivery", "DELIVERY"), ("takeaway", "COLLECTION")])
@pytest.mark.parametrize("own, glob, expected", [
    ("20", "30", (20, False)), ("", "30", (30, True)), (" 7 ", "30", (7, False)), ("0", "30", (30, True)),
    ("abc", "30", (30, True)), (None, "30", (30, True)), (None, None, (None, True)), ("15", "x", (15, False)),
])
def test_default_minutes_agree_with_order_creation(db, own, glob, expected, kind, suffix):
    db.execute("DELETE FROM public.ordelo_config WHERE config_key = ANY(%s)", (list(KEYS),))
    if own is not None:
        db.execute("INSERT INTO public.ordelo_config VALUES (%s, %s)", (f"SET1_DEFAULT_{suffix}_PICKUP_TIME", own))
    if glob is not None:
        db.execute("INSERT INTO public.ordelo_config VALUES (%s, %s)", (f"DEFAULT_{suffix}_PICKUP_TIME", glob))
    got = db.execute("SELECT minutes, inherited FROM public.restaurant_default_pickup_minutes('SET1', %s)", (kind,)).fetchone()
    assert got == expected
    db.execute("UPDATE public.restaurant_master SET auto_accept = true WHERE rest_ref = 'SET1'")
    if expected[0] is None:
        with pytest.raises(Exception):
            db.execute("SELECT * FROM public.resolve_initial_restaurant_acceptance('SET1', %s, now())", (kind,))
    else:
        live = db.execute("SELECT pickup_minutes FROM public.resolve_initial_restaurant_acceptance('SET1', %s, now())", (kind,)).fetchone()[0]
        assert live == expected[0]


# ---- sys-admin change list and undo ------------------------------------------------------------------------------------
def test_changes_list_newest_first(db):
    sid = session(db)
    put(db, sid, False, 18, None, get(db, sid)["version"])
    put(db, sid, False, 19, None, get(db, sid)["version"])
    rows = fetch_one(db, "SELECT public.restaurant_settings_changes('set1', 10)")
    assert [r["new_value"] for r in rows] == [19, 18] and rows[0]["via"] == "dashboard"


def test_revert_restores_and_is_audited_once(db):
    sid = session(db)
    put(db, sid, True, 20, None, get(db, sid)["version"])
    auto_id = db.execute("SELECT id FROM public.restaurant_settings_audit WHERE setting = 'auto_accept'").fetchone()[0]
    out = fetch_one(db, "SELECT public.restaurant_setting_revert(%s, 'sys-admin:447700900999')", (auto_id,))
    assert out["result"] == "ok"
    assert fetch_one(db, "SELECT auto_accept FROM public.restaurant_master WHERE rest_ref = 'SET1'") is False
    assert audit(db)[-1] == ("auto_accept", True, False, "sys-admin:447700900999", "sys-admin")
    assert fetch_one(db, "SELECT public.restaurant_setting_revert(%s, 'x')", (auto_id,)) == {"result": "already_reverted"}


def test_revert_refuses_when_changed_since(db):
    sid = session(db)
    put(db, sid, False, 20, None, get(db, sid)["version"])
    first = db.execute("SELECT id FROM public.restaurant_settings_audit ORDER BY id LIMIT 1").fetchone()[0]
    put(db, sid, False, 21, None, get(db, sid)["version"])
    out = fetch_one(db, "SELECT public.restaurant_setting_revert(%s, 'x')", (first,))
    assert out == {"result": "changed_since", "current": 21}


def test_revert_inherit_value_and_unknown_ids(db):
    sid = session(db)
    put(db, sid, False, 20, None, get(db, sid)["version"])
    aid = db.execute("SELECT id FROM public.restaurant_settings_audit").fetchone()[0]
    assert fetch_one(db, "SELECT public.restaurant_setting_revert(%s, 'x')", (aid,))["result"] == "ok"
    assert get(db, sid)["delivery"] == {"minutes": 30, "inherited": True, "own": None}
    assert fetch_one(db, "SELECT public.restaurant_setting_revert(-1, 'x')") == {"result": "not_found"}
    db.execute("INSERT INTO public.restaurant_settings_audit (rest_ref, setting, by_who, via) VALUES ('SET1', 'alert_pause', 'x', 'dashboard')")
    pid = db.execute("SELECT max(id) FROM public.restaurant_settings_audit").fetchone()[0]
    assert fetch_one(db, "SELECT public.restaurant_setting_revert(%s, 'x')", (pid,)) == {"result": "not_revertible"}


@pytest.mark.parametrize("fn", ["rest_admin_acceptance_get(uuid)", "rest_admin_acceptance_set(uuid,boolean,integer,integer,text)",
                                "restaurant_settings_changes(text,integer)", "restaurant_setting_revert(bigint,text)",
                                "restaurant_setting_change(text,text,text,jsonb,text,text,uuid)",
                                "sysadmin_restaurant_save(text,jsonb,text)"])
def test_service_role_only(db, fn):
    for role in ("anon", "authenticated"):
        assert fetch_one(db, "SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, "public." + fn)) is False
    assert fetch_one(db, "SELECT has_function_privilege('service_role', %s, 'EXECUTE')", ("public." + fn,)) is True

# ---- mode-aware writes and sys-admin saves ---------------------------------------------------------------------------
BASE_HOURS = {"mon": [["12:00", "22:00"]], "dates": {"2027-01-01": []}}
PATCH_HOURS = {"mon": [["10:00", "25:00"]]}
ACTOR = "sys-admin:447700900999"
NEW = "447700900933"


def switch(db, mode):
    if mode == "test":
        assert fetch_one(db, "SELECT public.admin_tester_add('SET1', %s, NULL, 'test')", (ADA,))['result'] in ('ok', 'already_tester')
        db.execute("CREATE TABLE IF NOT EXISTS public.set1_menu "
                   "(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, title text, availability text, price numeric)")
    assert fetch_one(db, "SELECT public.restaurant_set_mode('SET1', %s)", (mode,))["result"] == "ok"


def save(db, payload, ref="SET1"):
    return fetch_one(db, "SELECT public.sysadmin_restaurant_save(%s, %s, %s)", (ref, Jsonb(payload), ACTOR))


def place(db):
    return db.execute("SELECT mode, service_hours_json, regular_hours_json, city, regular_city, "
                      "rest_stale_active_threads_minutes FROM public.restaurant_master WHERE rest_ref = 'SET1'").fetchone()


def changes(db):
    return fetch_one(db, "SELECT public.restaurant_settings_changes('SET1', 50)")


def revert(db, row):
    return fetch_one(db, "SELECT public.restaurant_setting_revert(%s, %s)", (row["id"], ACTOR))


@pytest.mark.parametrize("mode", ["live", "closed", "test"])
def test_sysadmin_save_targets_place_and_preserves_target_dates(db, mode):
    set_place(db, "SET1", hours=BASE_HOURS, city="Bath")
    if mode != "live":
        switch(db, mode)
    if mode == "test":
        fetch_one(db, "SELECT public.restaurant_setting_change('SET1', 'hours_date', '2027-01-02', '[]', "
                      "'operator', 'operator', NULL)")
    before = place(db)
    dates = {"2027-01-02": []} if mode == "test" else BASE_HOURS["dates"]
    expected = {**PATCH_HOURS, "dates": dates}
    db.execute("SET ROLE service_role")
    try:
        out = save(db, {"service_hours_json": {**PATCH_HOURS, "dates": {"2027-01-03": []}},
                        "city": "Bristol", "rest_stale_active_threads_minutes": 0})
    finally:
        db.execute("RESET ROLE")
    assert out["result"] == "ok"
    row = out["restaurant"]
    assert (row["mode"], row["service_hours_json"], row["regular_hours_json"], row["city"], row["regular_city"],
            row["rest_stale_active_threads_minutes"]) == place(db)
    assert place(db) == (
        mode, before[1] if mode == "closed" else expected, BASE_HOURS if mode == "test" else expected,
        "Bristol", "Bath" if mode == "test" else "Bristol", 0,
    )
    target = "current" if mode == "test" else "regular"
    audited = {r["setting"]: r for r in changes(db)[:2]}
    assert set(audited) == {"hours_weekly", "city"}
    assert all((r["target"], r["mode"], r["by_who"], r["via"]) == (target, mode, ACTOR, "sys-admin")
               for r in audited.values())
    assert audited["hours_weekly"]["new_value"] == PATCH_HOURS
    if mode == "closed":
        switch(db, "live")
        assert place(db) == ("live", expected, expected, "Bristol", "Bristol", 0)
    if mode == "test":
        switch(db, "closed")
        switch(db, "test")
        assert place(db)[1:5] == ({d: [["00:00", "24:00"]] for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")},
                                  BASE_HOURS, "dummy", "Bath")


@pytest.mark.parametrize("mode", ["live", "closed", "test"])
def test_revert_same_mode_restores_target_and_keeps_later_dates(db, mode):
    set_place(db, "SET1", hours=BASE_HOURS, city="Bath")
    if mode != "live":
        switch(db, mode)
    before = place(db)
    assert save(db, {"service_hours_json": PATCH_HOURS, "city": "York"})["result"] == "ok"
    rows = changes(db)
    fetch_one(db, "SELECT public.restaurant_setting_change('SET1', 'hours_date', '2027-02-03', '[]', "
                  "'operator', 'operator', NULL)")
    for row in rows:
        assert revert(db, row)["result"] == "ok"
    expected = list(before)
    i = 1 if mode == "test" else 2
    expected[i] = {**before[i], "dates": {**before[i].get("dates", {}), "2027-02-03": []}}
    if mode == "live":
        expected[1] = expected[2]
    assert place(db) == tuple(expected)
    assert all((row["target"], row["mode"], row["is_undo"]) ==
               ("current" if mode == "test" else "regular", mode, True) for row in changes(db)[:2])


def test_revert_after_mode_change_does_not_write(db):
    set_place(db, "SET1", hours=BASE_HOURS, city="Bath")
    assert save(db, {"service_hours_json": PATCH_HOURS, "city": "York"})["result"] == "ok"
    rows = changes(db)
    switch(db, "closed")  # Same target and same stored value; still refuse.
    before = place(db)
    for row in rows:
        assert revert(db, row) == {"result": "mode_changed"}
    assert place(db) == before and changes(db) == rows


def test_revert_compares_regular_hours_even_while_all_current_hours_are_closed(db):
    set_place(db, "SET1", hours=BASE_HOURS)
    switch(db, "closed")
    assert save(db, {"service_hours_json": PATCH_HOURS})["result"] == "ok"
    first, = changes(db)
    latest = {"mon": [["10:00", "21:00"]]}
    assert save(db, {"service_hours_json": latest})["result"] == "ok"
    assert revert(db, first) == {"result": "changed_since", "current": latest}
    assert place(db)[2] == {**latest, "dates": BASE_HOURS["dates"]}


def test_legacy_audit_row_is_regular_live(db):
    set_place(db, "SET1", hours=PATCH_HOURS)
    db.execute("INSERT INTO public.restaurant_settings_audit "
               "(rest_ref, setting, setting_key, old_value, new_value, by_who, via) "
               "VALUES ('SET1', 'hours_weekly', 'mon', NULL, %s, 'x', 'dashboard')", (Jsonb(PATCH_HOURS["mon"]),))
    db.execute(migration_sql("restaurant_settings.sql"))
    db.execute(migration_sql("restaurant_service_hours.sql"))
    row, = changes(db)
    assert row["target"] is None and row["mode"] is None
    switch(db, "closed")
    assert revert(db, row) == {"result": "mode_changed"}
    switch(db, "live")
    assert revert(db, row)["result"] == "ok"
    assert place(db)[1:3] == ({}, {})


@pytest.mark.parametrize("admins, result", [([ADA, "bad"], "bad_phone"), ([], "last_member")])
def test_sysadmin_save_errors_leave_place_membership_and_audit_unchanged(db, admins, result):
    set_place(db, "SET1", hours=BASE_HOURS, city="Bath")
    set_admins(db, "SET1", [ADA, BOB])
    before = place(db)
    roster = fetch_one(db, "SELECT public.admin_memberships('SET1')")
    assert save(db, {"admins": admins, "service_hours_json": PATCH_HOURS, "city": "York",
                     "rest_stale_active_threads_minutes": 39}) == {"result": result}
    assert place(db) == before and changes(db) == []
    assert fetch_one(db, "SELECT public.admin_memberships('SET1')") == roster


@pytest.mark.parametrize("mode", ["live", "closed", "test"])
def test_sysadmin_save_membership_diff_and_order(db, mode):
    third = "447700900934"
    set_admins(db, "SET1", [ADA, BOB, third])
    if mode != "live":
        switch(db, mode)
    out = save(db, {"admins": [third, NEW, ADA], "names": {NEW: "New admin", ADA: "Ada"}})
    assert out["result"] == "ok"
    assert out["restaurant"]["admins"] == ([ADA] if mode == "test" else [third, NEW, ADA])
    roster = fetch_one(db, "SELECT public.admin_memberships('SET1')")
    assert [(m["phone"], m["ord"], m["name"]) for m in roster["members"]] == [
        (third, 1, None), (NEW, 2, "New admin"), (ADA, 3, "Ada"),
    ]
    removed, = roster["history"]
    assert (removed["phone"], removed["removed_by"]) == (BOB, ACTOR)


@pytest.mark.parametrize("payload", [None, [], {"unknown": True}, {"service_hours_json": {"mon": [5]}},
                                    {"service_hours_json": {"mon": ["ab"]}}, {"city": " "},
                                    {"admins": {}}, {"names": {ADA: 17}},
                                    {"rest_stale_active_threads_minutes": 2147483648},
                                    {"rest_stale_active_threads_minutes": 1.5}])
def test_sysadmin_save_bad_payload(db, payload):
    assert save(db, payload) == {"result": "bad_payload"}


def test_sysadmin_save_not_found(db):
    assert save(db, {"city": "Bath"}, ref="NONE") == {"result": "not_found"}


def test_sysadmin_save_waits_for_mode_switch_and_uses_new_target(db, sql_env):
    set_place(db, "SET1", hours=BASE_HOURS, city="Bath")
    db.execute("CREATE TABLE IF NOT EXISTS public.set1_menu "
               "(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, title text, availability text, price numeric)")
    with psycopg.connect(sql_env, autocommit=True) as writer, ThreadPoolExecutor(max_workers=1) as pool:
        writer.execute("SET statement_timeout = '5s'")
        with db.transaction():
            switch(db, "test")
            future = pool.submit(save, writer, {"service_hours_json": PATCH_HOURS, "city": "York"})
            deadline = monotonic() + 4
            while not fetch_one(db, "SELECT %s = ANY(pg_blocking_pids(%s))", (db.info.backend_pid, writer.info.backend_pid)):
                assert not future.done(), "stale save finished before the mode switch committed"
                assert monotonic() < deadline, "save never waited for the mode switch"
                sleep(0.01)
        assert future.result(timeout=5)["result"] == "ok"
    assert place(db)[:5] == ("test", PATCH_HOURS, BASE_HOURS, "York", "Bath")
    assert all((row["mode"], row["target"]) == ("test", "current") for row in changes(db))


def test_guard_does_not_leak_to_later_statements(db):
    switch(db, "test")
    with db.transaction():
        assert save(db, {"service_hours_json": PATCH_HOURS, "city": "York"})["result"] == "ok"
        with pytest.raises(psycopg.errors.RaiseException, match="are derived"), db.transaction():
            db.execute("UPDATE public.restaurant_master SET city = 'not allowed' WHERE rest_ref = 'SET1'")


# ---- sysadmin_config_save: a restaurant's own <REF>_ config keys ------------------------------------------------------
# AB and AB_C are look-alikes: every AB_C_ key also starts with AB_, but belongs to AB_C only.
@pytest.fixture
def cfg_env(db):
    def wipe():
        db.execute("DELETE FROM public.restaurant_settings_audit WHERE rest_ref IN ('AB', 'AB_C')")
        db.execute("DELETE FROM public.ordelo_config WHERE config_key LIKE 'AB%'")
        db.execute("DELETE FROM public.restaurant_master WHERE rest_ref IN ('AB', 'AB_C')")
    wipe()
    db.execute("INSERT INTO public.restaurant_master (rest_ref, rest_name) VALUES ('AB', 'Ab'), ('AB_C', 'Ab C')")
    db.execute("INSERT INTO public.ordelo_config (config_key, config_value) VALUES ('AB_NOTE', 'one'), ('AB_C_NOTE', 'cee'),"
               " ('ABXNOTE', 'wild'), ('AB_APP_URL', 'https://ab.example'),"
               " ('AB_DEFAULT_DELIVERY_PICKUP_TIME', '30'), ('AB_DEFAULT_COLLECTION_PICKUP_TIME', '25')")
    yield db
    wipe()


def cfg_save(db, updates, ref="AB", by=ACTOR):
    return fetch_one(db, "SELECT public.sysadmin_config_save(%s, %s, %s)", (ref, Jsonb(updates), by))


def cfg_value(db, key):
    row = db.execute("SELECT config_value FROM public.ordelo_config WHERE config_key = %s", (key,)).fetchone()
    return row[0] if row else "<missing>"


def cfg_audit(db, ref="AB"):
    return db.execute("SELECT setting, setting_key, old_value, new_value, by_who, via FROM public.restaurant_settings_audit"
                      " WHERE rest_ref = %s ORDER BY id", (ref,)).fetchall()


def test_config_save_writes_owned_keys_audited_and_skips_unchanged(cfg_env):
    db = cfg_env
    assert cfg_save(db, {"AB_NOTE": "two"}) == {"result": "ok", "changed": ["AB_NOTE"]}
    assert cfg_value(db, "AB_NOTE") == "two"
    assert cfg_audit(db) == [("config", "AB_NOTE", "one", "two", ACTOR, "sys-admin")]
    assert cfg_save(db, {"AB_NOTE": "two"}) == {"result": "ok", "changed": []}
    assert cfg_save(db, {}) == {"result": "ok", "changed": []}
    assert len(cfg_audit(db)) == 1
    assert cfg_save(db, {"AB_NOTE": ""}) == {"result": "ok", "changed": ["AB_NOTE"]}  # an empty string is a value
    assert cfg_value(db, "AB_NOTE") == ""


def test_config_save_look_alike_refs_never_cross(cfg_env):
    db = cfg_env
    assert cfg_save(db, {"AB_C_NOTE": "x"}) == {"result": "not_owned", "key": "AB_C_NOTE"}  # AB_C's key, not AB's
    assert cfg_save(db, {"AB_C_NOTE": "x"}, ref="AB_C") == {"result": "ok", "changed": ["AB_C_NOTE"]}
    assert cfg_save(db, {"AB_NOTE": "x"}, ref="AB_C") == {"result": "not_owned", "key": "AB_NOTE"}
    assert cfg_value(db, "AB_NOTE") == "one" and cfg_value(db, "AB_C_NOTE") == "x"
    assert [r[1] for r in cfg_audit(db, "AB")] == [] and [r[1] for r in cfg_audit(db, "AB_C")] == ["AB_C_NOTE"]


@pytest.mark.parametrize("key", ["ABXNOTE", "SET1_NOTE", "AB", "ab_note", "XAB_NOTE", "ORDELO_NOTE"])
def test_config_save_underscore_is_not_a_wildcard(cfg_env, key):
    db = cfg_env
    db.execute("INSERT INTO public.ordelo_config (config_key, config_value) VALUES (%s, 'v') ON CONFLICT DO NOTHING", (key,))
    try:
        assert cfg_save(db, {key: "changed"}) == {"result": "not_owned", "key": key}
        assert cfg_value(db, key) == "v" or key == "ABXNOTE" and cfg_value(db, key) == "wild"
    finally:
        db.execute("DELETE FROM public.ordelo_config WHERE config_key = %s AND config_value = 'v'", (key,))


@pytest.mark.parametrize("key, owner", [("AB_APP_URL", "AB"), ("ab_app_url", "AB"), ("ORDELO_APP_URL", "AB"), ("AB_C_APP_URL", "AB"),
                                        ("AB_C_APP_URL", "AB_C")])
def test_config_save_never_writes_an_app_url(cfg_env, key, owner):
    db = cfg_env
    db.execute("INSERT INTO public.ordelo_config (config_key, config_value) VALUES (%s, 'https://keep.example') ON CONFLICT DO NOTHING", (key,))
    before = cfg_value(db, key)
    assert cfg_save(db, {key: "https://other.example"}, ref=owner) == {"result": "read_only", "key": key}
    assert cfg_value(db, key) == before and cfg_audit(db, owner) == []
    db.execute("DELETE FROM public.ordelo_config WHERE config_key = %s AND config_value = 'https://keep.example'", (key,))


def test_config_save_unknown_key_never_inserts(cfg_env):
    db = cfg_env
    assert cfg_save(db, {"AB_NEW": "x"}) == {"result": "unknown_key", "key": "AB_NEW"}
    assert cfg_value(db, "AB_NEW") == "<missing>"
    db.execute("DELETE FROM public.ordelo_config WHERE config_key = 'AB_DEFAULT_DELIVERY_PICKUP_TIME'")
    assert cfg_save(db, {"AB_DEFAULT_DELIVERY_PICKUP_TIME": "20"}) == {"result": "unknown_key", "key": "AB_DEFAULT_DELIVERY_PICKUP_TIME"}
    assert cfg_value(db, "AB_DEFAULT_DELIVERY_PICKUP_TIME") == "<missing>"


@pytest.mark.parametrize("updates", [None, [], "x", {"AB_NOTE": 5}, {"AB_NOTE": None}, {"AB_NOTE": ["a"]}, {"AB_NOTE": {"a": 1}}, {"": "x"}])
def test_config_save_bad_payload(cfg_env, updates):
    assert cfg_save(cfg_env, updates)["result"] == "bad_payload"
    assert cfg_value(cfg_env, "AB_NOTE") == "one" and cfg_audit(cfg_env) == []


@pytest.mark.parametrize("by", [None, "", "  "])
def test_config_save_needs_an_actor(cfg_env, by):
    assert cfg_save(cfg_env, {"AB_NOTE": "x"}, by=by) == {"result": "bad_payload"}
    assert cfg_value(cfg_env, "AB_NOTE") == "one"


def test_config_save_not_found(cfg_env):
    assert cfg_save(cfg_env, {"NOPE_NOTE": "x"}, ref="NOPE") == {"result": "not_found"}


def test_config_save_is_all_or_nothing_and_reports_the_first_bad_key(cfg_env):
    db = cfg_env
    assert cfg_save(db, {"AB_NOTE": "new", "AB_NOTEX": "z"}) == {"result": "unknown_key", "key": "AB_NOTEX"}
    assert cfg_save(db, {"AB_NOTE": "new", "AB_C_NOTE": "z"}) == {"result": "not_owned", "key": "AB_C_NOTE"}
    assert cfg_save(db, {"AB_NOTE": "new", "AB_DEFAULT_DELIVERY_PICKUP_TIME": "45", "AB_DEFAULT_COLLECTION_PICKUP_TIME": "0"}) == {
        "result": "bad_minutes", "key": "AB_DEFAULT_COLLECTION_PICKUP_TIME"}
    assert cfg_save(db, {"AB_NOTE": "new", "AB_APP_URL": "https://x.example"}) == {"result": "read_only", "key": "AB_APP_URL"}
    assert cfg_value(db, "AB_NOTE") == "one" and cfg_value(db, "AB_DEFAULT_DELIVERY_PICKUP_TIME") == "30"
    assert cfg_audit(db) == []


def test_config_save_sends_pickup_minutes_to_their_own_settings(cfg_env):
    db = cfg_env
    assert cfg_save(db, {"AB_DEFAULT_DELIVERY_PICKUP_TIME": " 45 ", "AB_DEFAULT_COLLECTION_PICKUP_TIME": "25", "AB_NOTE": "n"}) == {
        "result": "ok", "changed": ["AB_DEFAULT_DELIVERY_PICKUP_TIME", "AB_NOTE"]}
    assert cfg_value(db, "AB_DEFAULT_DELIVERY_PICKUP_TIME") == "45"
    assert sorted(cfg_audit(db)) == sorted([("delivery_pickup_minutes", None, 30, 45, ACTOR, "sys-admin"),
                                             ("config", "AB_NOTE", "one", "n", ACTOR, "sys-admin")])
    assert fetch_one(db, "SELECT minutes FROM public.restaurant_default_pickup_minutes('AB', 'delivery')") == 45
    # '' inherits the global default, the same as the acceptance editor's NULL
    db.execute("INSERT INTO public.ordelo_config (config_key, config_value) VALUES ('DEFAULT_DELIVERY_PICKUP_TIME', '30') ON CONFLICT DO NOTHING")
    assert cfg_save(db, {"AB_DEFAULT_DELIVERY_PICKUP_TIME": ""}) == {"result": "ok", "changed": ["AB_DEFAULT_DELIVERY_PICKUP_TIME"]}
    assert cfg_value(db, "AB_DEFAULT_DELIVERY_PICKUP_TIME") == ""
    assert fetch_one(db, "SELECT inherited FROM public.restaurant_default_pickup_minutes('AB', 'delivery')") is True


@pytest.mark.parametrize("value", ["x", "0", "181", "1.5", "045", "-5", "1000", "4 5"])
def test_config_save_bad_minutes(cfg_env, value):
    assert cfg_save(cfg_env, {"AB_DEFAULT_COLLECTION_PICKUP_TIME": value}) == {
        "result": "bad_minutes", "key": "AB_DEFAULT_COLLECTION_PICKUP_TIME"}
    assert cfg_value(cfg_env, "AB_DEFAULT_COLLECTION_PICKUP_TIME") == "25"


@pytest.mark.parametrize("key", ["AB_BOT_TOKEN", "AB_webhook_secret", "AB_PASSWORD", "AB_STRIPE_API_KEY", "AB_APIKEY"])
def test_config_save_refuses_keys_named_like_a_secret(cfg_env, key):
    db = cfg_env
    db.execute("INSERT INTO public.ordelo_config (config_key, config_value) VALUES (%s, 'keep')", (key,))
    assert cfg_save(db, {key: "x", "AB_NOTE": "new"}) == {"result": "read_only", "key": key}
    assert cfg_value(db, key) == "keep" and cfg_value(db, "AB_NOTE") == "one" and cfg_audit(db) == []


def test_config_save_keeps_pickup_minutes_while_auto_accept_needs_them(cfg_env):
    db = cfg_env
    key = "AB_DEFAULT_DELIVERY_PICKUP_TIME"
    saved = db.execute("DELETE FROM public.ordelo_config WHERE config_key = 'DEFAULT_DELIVERY_PICKUP_TIME' RETURNING config_value").fetchone()
    try:
        db.execute("UPDATE public.restaurant_master SET auto_accept = TRUE WHERE rest_ref = 'AB'")
        assert cfg_save(db, {key: "", "AB_NOTE": "new"}) == {"result": "needs_defaults"}
        assert cfg_value(db, key) == "30" and cfg_value(db, "AB_NOTE") == "one" and cfg_audit(db) == []
        db.execute("UPDATE public.restaurant_master SET auto_accept = FALSE WHERE rest_ref = 'AB'")
        assert cfg_save(db, {key: ""}) == {"result": "ok", "changed": [key]}
    finally:
        if saved:
            db.execute("INSERT INTO public.ordelo_config (config_key, config_value) VALUES ('DEFAULT_DELIVERY_PICKUP_TIME', %s)", saved)


def test_config_change_is_undone_by_the_existing_revert(cfg_env):
    db = cfg_env
    assert cfg_save(db, {"AB_NOTE": "two"})["changed"] == ["AB_NOTE"]
    row = fetch_one(db, "SELECT public.restaurant_settings_changes('AB', 10)")[0]
    assert (row["setting"], row["setting_key"], row["old_value"], row["new_value"]) == ("config", "AB_NOTE", "one", "two")
    assert fetch_one(db, "SELECT public.restaurant_setting_revert(%s, %s)", (row["id"], ACTOR))["result"] == "ok"
    assert cfg_value(db, "AB_NOTE") == "one"
    assert fetch_one(db, "SELECT public.restaurant_setting_revert(%s, %s)", (row["id"], ACTOR))["result"] == "already_reverted"


def test_config_revert_refuses_a_value_changed_since(cfg_env):
    db = cfg_env
    cfg_save(db, {"AB_NOTE": "two"})
    row = fetch_one(db, "SELECT public.restaurant_settings_changes('AB', 10)")[0]
    db.execute("UPDATE public.ordelo_config SET config_value = 'by hand' WHERE config_key = 'AB_NOTE'")
    assert fetch_one(db, "SELECT public.restaurant_setting_revert(%s, %s)", (row["id"], ACTOR)) == {"result": "changed_since", "current": "by hand"}
    assert cfg_value(db, "AB_NOTE") == "by hand"


def test_config_revert_never_touches_an_app_url(cfg_env):
    db = cfg_env
    audit_id = fetch_one(db, "INSERT INTO public.restaurant_settings_audit (rest_ref, setting, setting_key, old_value, new_value, by_who, via, target, mode)"
                             " VALUES ('AB', 'config', 'AB_APP_URL', to_jsonb('https://old.example'::text), to_jsonb('https://ab.example'::text),"
                             " 'operator', 'operator', 'regular', 'live') RETURNING id")
    assert fetch_one(db, "SELECT public.restaurant_setting_revert(%s, %s)", (audit_id, ACTOR)) == {"result": "not_revertible"}
    assert cfg_value(db, "AB_APP_URL") == "https://ab.example"


def test_config_setting_writer_updates_only_and_refuses_app_urls(cfg_env):
    db = cfg_env
    for key in ("AB_NEW", "AB_APP_URL"):
        with pytest.raises(psycopg.errors.InvalidParameterValue), db.transaction():
            db.execute("SELECT public.restaurant_setting_write('AB', 'config', %s, to_jsonb('x'::text))", (key,))
    assert cfg_value(db, "AB_NEW") == "<missing>" and cfg_value(db, "AB_APP_URL") == "https://ab.example"


def test_config_save_is_service_role_only(cfg_env):
    fn = "public.sysadmin_config_save(text,jsonb,text)"
    for role in ("anon", "authenticated"):
        assert fetch_one(cfg_env, "SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, fn)) is False
    assert fetch_one(cfg_env, "SELECT has_function_privilege('service_role', %s, 'EXECUTE')", (fn,)) is True
    assert fetch_one(cfg_env, "SELECT has_function_privilege('public', %s, 'EXECUTE')", (fn,)) is False
