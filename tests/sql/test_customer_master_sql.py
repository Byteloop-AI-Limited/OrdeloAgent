"""core/customer_master.sql on isolated Postgres: the cust_phone CHECK and the stage-1 access fallback (RLS on, anon limited
to non-web rows, authenticated denied, service_role unaffected). plans/web-customer-contact/plan.md §3.1, §5.1, §8.1."""

import psycopg
import pytest

from .conftest import fetch_one

pytestmark = pytest.mark.usefixtures("sql_env")

WEB, WEB2, WA = "WTESTCM00001", "WTESTCM00002", "447700900071"


@pytest.fixture
def cm(db):
    """Rows for the tests, inside one rolled-back transaction."""
    with db.transaction(force_rollback=True):
        db.execute("INSERT INTO public.customer_master (cust_id, cust_name, cust_phone) VALUES (%s, 'Web Person', '447700900123')", (WEB,))
        db.execute("INSERT INTO public.customer_master (cust_id, cust_name) VALUES (%s, 'Wa Person')", (WA,))
        yield db


@pytest.mark.parametrize("phone", ["0770090012", "+447700900123", "44 7700 900123", "1234567890123456", "123456", "abc", ""])
def test_cust_phone_check_rejects_bad_values(cm, phone):
    with pytest.raises(psycopg.errors.CheckViolation):
        with cm.transaction():
            cm.execute("INSERT INTO public.customer_master (cust_id, cust_phone) VALUES (%s, %s)", (WEB2, phone))


@pytest.mark.parametrize("phone", [None, "447700900123", "1234567", "123456789012345"])
def test_cust_phone_check_accepts_null_and_e164_digits(cm, phone):
    cm.execute("INSERT INTO public.customer_master (cust_id, cust_phone) VALUES (%s, %s)", (WEB2, phone))


def test_existing_style_rows_keep_null_phone(cm):
    assert fetch_one(cm, "SELECT cust_phone FROM public.customer_master WHERE cust_id = %s", (WA,)) is None


def test_rls_on_and_policy_present(cm):
    assert fetch_one(cm, "SELECT relrowsecurity FROM pg_class WHERE oid = 'public.customer_master'::regclass") is True
    assert fetch_one(cm, "SELECT count(*) FROM pg_policies WHERE tablename = 'customer_master' AND policyname = 'customer_master_anon_non_web'") == 1


def test_anon_sees_and_writes_only_non_web_rows(cm):
    cm.execute("SET LOCAL ROLE anon")
    try:
        assert [r[0] for r in cm.execute("SELECT cust_id FROM public.customer_master ORDER BY 1").fetchall()] == [WA]
        assert cm.execute("UPDATE public.customer_master SET cust_name = 'x' WHERE cust_id = %s", (WEB,)).rowcount == 0
        assert cm.execute("DELETE FROM public.customer_master WHERE cust_id = %s", (WEB,)).rowcount == 0
        assert cm.execute("UPDATE public.customer_master SET cust_name = 'Wa Renamed' WHERE cust_id = %s", (WA,)).rowcount == 1
        cm.execute("INSERT INTO public.customer_master (cust_id, cust_name) VALUES ('447700900072', 'New Wa')")  # ELAS-style insert
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with cm.transaction():
                cm.execute("INSERT INTO public.customer_master (cust_id) VALUES (%s)", (WEB2,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with cm.transaction():
                cm.execute("UPDATE public.customer_master SET cust_id = %s WHERE cust_id = %s", (WEB2, WA))  # cannot move a row into W
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with cm.transaction():
                cm.execute("TRUNCATE public.customer_master")
    finally:
        cm.execute("RESET ROLE")


def test_authenticated_is_denied(cm):
    cm.execute("SET LOCAL ROLE authenticated")
    try:
        for sql in ("SELECT 1 FROM public.customer_master", "INSERT INTO public.customer_master (cust_id) VALUES ('447700900073')",
                    "UPDATE public.customer_master SET cust_name = 'x'", "DELETE FROM public.customer_master"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with cm.transaction():
                    cm.execute(sql)
    finally:
        cm.execute("RESET ROLE")


def test_service_role_sees_every_row_and_the_phone(cm):
    cm.execute("SET LOCAL ROLE service_role")
    try:
        rows = dict(cm.execute("SELECT cust_id, cust_phone FROM public.customer_master ORDER BY 1").fetchall())
        assert rows[WEB] == "447700900123" and WA in rows
    finally:
        cm.execute("RESET ROLE")


def test_policy_and_column_comments(cm):
    assert "checkout contact phone" in fetch_one(
        cm, "SELECT lower(col_description('public.customer_master'::regclass, (SELECT attnum FROM pg_attribute WHERE attrelid = 'public.customer_master'::regclass AND attname = 'cust_phone')))")
