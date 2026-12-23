"""Exercise the audit owner file against the isolated Supabase-style test schema."""

import psycopg
import pytest

from tests.sql.conftest import migration_sql

TABLE = "public.ordelo_env_switch_log"
INSERT = f"""
    INSERT INTO {TABLE} (actor, target_kind, name, from_value, to_value, result)
    VALUES ('operator', %s, 'ordelo_api', 'prod', 'test', 'ok')
    RETURNING id, at, detail
"""


@pytest.fixture
def audit_db(db):
    # The shared fixture blanket-grants ALL to service_role after applying the
    # migrations. Re-applying this file restores the production ACL and tests reruns.
    db.execute(migration_sql("ordelo_env_switch_log.sql"))
    return db


def test_rls_and_exact_app_grants(audit_db):
    rls, public_grants = audit_db.execute(
        """
        SELECT relrowsecurity, EXISTS (
            SELECT FROM aclexplode(relacl) AS ace WHERE ace.grantee = 0
        )
        FROM pg_class WHERE oid = %s::regclass
        """,
        (TABLE,),
    ).fetchone()
    assert rls is True
    assert public_grants is False
    for role in ("anon", "authenticated", "service_role"):
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
            granted = audit_db.execute("SELECT has_table_privilege(%s,%s,%s)", (role, TABLE, privilege)).fetchone()[0]
            assert granted is (role == "service_role" and privilege in ("SELECT", "INSERT"))


def test_service_role_can_insert_and_select_but_cannot_rewrite_history(audit_db):
    audit_db.execute("SET ROLE service_role")
    try:
        audit_id, at, detail = audit_db.execute(INSERT, ("service",)).fetchone()
        assert audit_id > 0 and at is not None and detail == {}
        assert audit_db.execute(f"SELECT to_value FROM {TABLE} WHERE id = %s", (audit_id,)).fetchone() == ("test",)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            audit_db.execute(f"UPDATE {TABLE} SET result = 'failed' WHERE id = %s", (audit_id,))
        with pytest.raises(psycopg.errors.CheckViolation):
            audit_db.execute(INSERT, ("other",))
    finally:
        audit_db.execute("RESET ROLE")


# ---- ordelo_env_on_test: the one "what is on test" rule -------------------------------------------------------------------
TENANT = "447700900961"


@pytest.fixture
def on_test(audit_db):
    """Everything inside one rolled-back transaction, so no log row, restaurant or config value outlives the test."""
    with audit_db.transaction(force_rollback=True):
        audit_db.execute("DELETE FROM public.ordelo_config WHERE config_key IN ('ORDELO_APP_URL', 'ORDELO_CONTROL_URL')")
        yield audit_db


def log(db, name, to, result="ok", at="2026-12-01 10:00+00", actor="op", kind="service"):
    db.execute(f"INSERT INTO {TABLE} (at, actor, target_kind, name, from_value, to_value, result) VALUES (%s, %s, %s, %s, 'x', %s, %s)",
               (at, actor, kind, name, to, result))


def now_on_test(db):
    return db.execute("SELECT public.ordelo_env_on_test()").fetchone()[0]


def mine(report, prefix="svc_"):
    return [s for s in report["services"] if s["name"].startswith(prefix)]


def test_service_is_on_test_when_its_latest_made_change_is_to_test(on_test):
    log(on_test, "svc_a", "test", at="2026-12-01 10:00+00", actor="ann")
    assert mine(now_on_test(on_test)) == [{"name": "svc_a", "since": "2026-12-01T10:00:00+00:00", "actor": "ann"}]
    log(on_test, "svc_a", "prod", at="2026-12-01 11:00+00")
    assert mine(now_on_test(on_test)) == []
    log(on_test, "svc_b", "prod", at="2026-12-01 10:00+00")
    assert mine(now_on_test(on_test)) == []


def test_since_and_actor_are_where_the_current_run_of_test_began(on_test):
    log(on_test, "svc_a", "test", at="2026-12-01 09:00+00", actor="old")
    log(on_test, "svc_a", "prod", at="2026-12-01 10:00+00", actor="mid")
    log(on_test, "svc_a", "test", at="2026-12-01 11:00+00", actor="bob")
    log(on_test, "svc_a", "test", at="2026-12-01 12:00+00", actor="cat", result="reset_failed")  # still the same run
    log(on_test, "svc_a", "test", at="2026-12-01 13:00+00", actor="dan")
    assert mine(now_on_test(on_test)) == [{"name": "svc_a", "since": "2026-12-01T11:00:00+00:00", "actor": "bob"}]


def test_reset_failed_is_a_made_change_but_nothing_else_is(on_test):
    log(on_test, "svc_a", "test", at="2026-12-01 09:00+00", actor="ann")
    log(on_test, "svc_a", "prod", result="reset_failed", at="2026-12-01 10:00+00")
    assert mine(now_on_test(on_test)) == []                                             # went back to prod, caches still to reset
    log(on_test, "svc_b", "prod", at="2026-12-01 09:00+00")
    log(on_test, "svc_b", "test", result="reset_failed", at="2026-12-01 10:00+00", actor="eve")
    assert mine(now_on_test(on_test)) == [{"name": "svc_b", "since": "2026-12-01T10:00:00+00:00", "actor": "eve"}]
    for i, result in enumerate(("refused", "failed", "preflight", "unknown")):               # attempts that changed nothing
        log(on_test, "svc_b", "prod", result=result, at=f"2026-12-01 1{i + 1}:00+00")
        log(on_test, "svc_c", "test", result=result, at=f"2026-12-01 1{i + 1}:00+00")
    got = mine(now_on_test(on_test))
    assert [s["name"] for s in got] == ["svc_b"] and got[0]["since"] == "2026-12-01T10:00:00+00:00"


def test_services_are_listed_by_name_and_restaurant_rows_do_not_count_as_services(on_test):
    log(on_test, "svc_z", "test", at="2026-12-01 10:00+00")
    log(on_test, "svc_b", "test", at="2026-12-01 10:00+00")
    log(on_test, "svc_q", "test", at="2026-12-01 10:00+00", kind="restaurant")
    assert [s["name"] for s in mine(now_on_test(on_test))] == ["svc_b", "svc_z"]


def test_restaurants_come_from_the_mode_data_not_the_log(on_test):
    on_test.execute("INSERT INTO public.restaurant_master (rest_ref, rest_name) VALUES ('ENV1', 'Env one'), ('ENV2', 'Env two')")
    on_test.execute("CREATE TABLE public.env1_menu (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, title text, availability text, price numeric)")
    assert on_test.execute("SELECT public.admin_tester_add('ENV1', %s, NULL, 'test')", (TENANT,)).fetchone()[0]["result"] == "ok"
    log(on_test, "ENV2", "test", kind="restaurant")                                    # the log says test; the mode says live
    assert [r for r in now_on_test(on_test)["restaurants"] if r["rest_ref"] in ("ENV1", "ENV2")] == []
    assert on_test.execute("SELECT public.restaurant_set_mode('ENV1', 'test')").fetchone()[0]["result"] == "ok"
    since = on_test.execute("SELECT mode_since FROM public.restaurant_master WHERE rest_ref = 'ENV1'").fetchone()[0]
    got = [r for r in now_on_test(on_test)["restaurants"] if r["rest_ref"] in ("ENV1", "ENV2")]
    assert got == [{"rest_ref": "ENV1", "since": since.isoformat()}]


@pytest.mark.parametrize("app, control, moved", [
    (None, None, None), ("https://a.example", None, None), ("https://a.example", "", None), ("https://a.example", "  ", None),
    ("https://a.example", "https://a.example", False), ("https://a.example/", "https://a.example", False),
    ("https://a.example", "https://a.example//", False), (" https://a.example/ ", "https://a.example", False),
    ("https://a.example", "https://b.example", True), ("https://a.example/x", "https://a.example", True),
    (None, "https://a.example", True), ("", "https://a.example", True),
])
def test_app_url_moved(on_test, app, control, moved):
    for key, value in (("ORDELO_APP_URL", app), ("ORDELO_CONTROL_URL", control)):
        if value is not None:
            on_test.execute("INSERT INTO public.ordelo_config (config_key, config_value) VALUES (%s, %s)", (key, value))
    assert now_on_test(on_test)["app_url_moved"] is moved


def test_on_test_is_read_only_and_service_role_only(on_test):
    log(on_test, "svc_a", "test")
    before = on_test.execute(f"SELECT count(*) FROM {TABLE}").fetchone()[0]
    assert on_test.execute("SELECT prosecdef FROM pg_proc WHERE proname = 'ordelo_env_on_test'").fetchone()[0] is False
    for role in ("anon", "authenticated", "public"):
        assert on_test.execute("SELECT has_function_privilege(%s, 'public.ordelo_env_on_test()', 'EXECUTE')", (role,)).fetchone()[0] is False
    on_test.execute("SET LOCAL ROLE service_role")
    assert mine(now_on_test(on_test))[0]["name"] == "svc_a"
    on_test.execute("RESET ROLE")
    assert on_test.execute(f"SELECT count(*) FROM {TABLE}").fetchone()[0] == before


def test_on_test_denied_to_anon(on_test):
    on_test.execute("SET LOCAL ROLE anon")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), on_test.transaction():
        on_test.execute("SELECT public.ordelo_env_on_test()")


@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_unprivileged_role_cannot_select_or_insert(audit_db, role):
    audit_db.execute(f"SET ROLE {role}")
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            audit_db.execute(f"SELECT * FROM {TABLE}")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            audit_db.execute(INSERT, ("restaurant",))
    finally:
        audit_db.execute("RESET ROLE")
