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
