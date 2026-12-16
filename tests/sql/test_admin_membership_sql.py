"""ADR 0023 membership RPCs on the isolated Postgres database."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import psycopg
import pytest

from .conftest import _connect, fetch_one, migration_sql

REST = "WPAX"
ADA, BOB, CAL, DEE = (f"4477009009{i:02}" for i in range(81, 85))


def add(conn, phone, position=None, *, name=None, rest=REST):
    return fetch_one(conn, "SELECT public.admin_membership_add(%s, %s, %s, 'operator', %s)", (rest, phone, name, position))


def remove(conn, phone):
    return fetch_one(conn, "SELECT public.admin_membership_remove(%s, %s, 'remover')", (REST, phone))


def reorder(conn, phones):
    return fetch_one(conn, "SELECT public.admin_membership_reorder(%s, %s, 'operator')", (REST, phones))


def memberships(conn):
    return fetch_one(conn, "SELECT public.admin_memberships(%s)", (REST,))


def active(conn):
    return [(row["phone"], row["ord"]) for row in memberships(conn)["members"]]


@pytest.fixture
def conn(db):
    with db.transaction(force_rollback=True):
        db.execute("INSERT INTO public.restaurant_master (rest_ref, rest_name) VALUES (%s, 'Memberships')", (REST,))
        yield db


def test_mode_schema_defaults_and_constraints(conn):
    assert conn.execute(
        "SELECT mode, mode_since, regular_hours_json, regular_city FROM public.restaurant_master WHERE rest_ref = %s", (REST,)
    ).fetchone() == ("live", None, {}, "Testville")
    for invalid in ("paused", None):
        with pytest.raises((psycopg.errors.CheckViolation, psycopg.errors.NotNullViolation)), conn.transaction():
            conn.execute("INSERT INTO public.restaurant_master (rest_ref, rest_name, mode) VALUES ('BAD', 'Bad mode', %s)", (invalid,))


def test_add_creates_person_and_status_reports_history_after_readd(conn):
    assert memberships(conn) == {"result": "ok", "members": [], "history": []}
    assert add(conn, "+44 7700 900981", name="Ada") == {"result": "ok", "position": 1}
    listing = memberships(conn)
    entry, = listing["members"]
    assert {**entry, "added_at": None} == {
        "phone": ADA, "ord": 1, "name": "Ada", "is_tester": False, "linked": False,
        "channels": ["whatsapp"], "added_at": None, "added_by": "operator",
    }
    first_id = fetch_one(conn, "SELECT id FROM public.restaurant_admin_membership WHERE rest_ref = %s", (REST,))
    add(conn, BOB)
    assert remove(conn, ADA)["result"] == "ok"
    assert add(conn, ADA) == {"result": "ok", "position": 2}
    listing = memberships(conn)
    assert listing["members"][1]["name"] == "Ada"
    removed, = listing["history"]
    assert (removed["id"], removed["phone"], removed["ord"], removed["removed_by"]) == (first_id, ADA, 1, "remover")
    assert removed["added_at"] == entry["added_at"] and removed["removed_at"]
    assert fetch_one(conn, "SELECT id FROM public.restaurant_admin_membership WHERE rest_ref = %s AND phone = %s "
                           "AND removed_at IS NULL", (REST, ADA)) != first_id


def test_positions_in_front_middle_and_at_end_and_remove_densifies(conn):
    assert add(conn, BOB)["position"] == 1
    assert add(conn, ADA, 1)["position"] == 1
    assert add(conn, DEE, 3)["position"] == 3
    assert add(conn, CAL, 2)["position"] == 2
    assert active(conn) == [(ADA, 1), (CAL, 2), (BOB, 3), (DEE, 4)]
    assert remove(conn, CAL)["result"] == "ok"
    assert active(conn) == [(ADA, 1), (BOB, 2), (DEE, 3)]


@pytest.mark.parametrize("phones", [[ADA], [ADA, ADA], [ADA, CAL], [ADA, None], [ADA, BOB, CAL], None])
def test_reorder_rejects_anything_other_than_exact_active_phones(conn, phones):
    add(conn, ADA)
    add(conn, BOB)
    assert reorder(conn, phones) == {"result": "mismatch"}
    assert active(conn) == [(ADA, 1), (BOB, 2)]


def test_reorder_only_changes_active_members(conn):
    assert reorder(conn, []) == {"result": "ok"}
    for phone in (ADA, BOB, CAL):
        add(conn, phone)
    remove(conn, BOB)
    assert reorder(conn, [CAL, ADA]) == {"result": "ok"}
    assert active(conn) == [(CAL, 1), (ADA, 2)]
    assert memberships(conn)["history"][0]["ord"] == 2


def test_successful_add_with_name_updates_the_existing_person_across_restaurants(conn):
    conn.execute("INSERT INTO public.restaurant_master (rest_ref, rest_name) VALUES ('WPAY', 'Other Restaurant')")
    add(conn, ADA, name="Old name")
    fetch_one(conn, "SELECT public.admin_tester_add(%s, %s, NULL, 'operator')", (REST, ADA))
    assert add(conn, ADA, name="New name", rest="WPAY") == {"result": "ok", "position": 1}
    entry, = memberships(conn)["members"]
    assert (entry["name"], entry["is_tester"], entry["channels"]) == ("New name", True, ["whatsapp"])


def test_position_is_clamped_to_list_bounds(conn):
    assert add(conn, ADA)["position"] == 1
    assert add(conn, BOB, 0)["position"] == 1
    assert add(conn, CAL, 99)["position"] == 3
    assert active(conn) == [(BOB, 1), (ADA, 2), (CAL, 3)]


def test_bad_phone_missing_restaurant_duplicate_add_and_remove(conn):
    assert add(conn, "bad") == {"result": "bad_phone"}
    assert add(conn, ADA, rest="NONE") == {"result": "not_found"}
    assert fetch_one(conn, "SELECT count(*) FROM public.restaurant_admin WHERE phone = %s", (ADA,)) == 0
    assert remove(conn, ADA) == {"result": "not_member"}
    add(conn, ADA, name="Ada")
    assert add(conn, "+44 7700 900981", name="Changed") == {"result": "already_member"}
    assert memberships(conn)["members"][0]["name"] == "Ada"
    with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
        conn.execute("INSERT INTO public.restaurant_admin_membership (rest_ref, phone, ord) VALUES (%s, %s, 2)", (REST, ADA))


def test_setters_can_change_and_clear_person_details(conn):
    def set_name(name):
        return fetch_one(conn, "SELECT public.admin_set_name('+44 7700 900981', %s, 'operator')", (name,))

    assert set_name("Ada") == {"result": "not_found"}
    add(conn, ADA, name="Earlier")
    assert set_name("Ada") == {"result": "ok"}
    assert fetch_one(conn, "SELECT public.admin_tester_add(%s, %s, NULL, 'operator')", (REST, ADA)) == {"result": "ok"}
    entry, = memberships(conn)["members"]
    assert entry["name"] == "Ada" and entry["is_tester"] is True
    assert set_name(None) == {"result": "ok"}
    assert fetch_one(conn, "SELECT public.admin_tester_remove(%s, %s, 'operator')", (REST, ADA)) == {"result": "ok"}
    entry, = memberships(conn)["members"]
    assert entry["name"] is None and entry["is_tester"] is False


@pytest.mark.parametrize("mode, result", [("live", "last_member"), ("closed", "last_member"), ("test", "ok")])
def test_removing_last_member_depends_on_mode(conn, mode, result):
    add(conn, ADA)
    if mode == 'test':
        assert fetch_one(conn, "SELECT public.admin_tester_add(%s, %s, NULL, 'test')", (REST, ADA))['result'] == 'ok'
    assert fetch_one(conn, "SELECT public.restaurant_set_mode(%s, %s)", (REST, mode))["result"] == (
        "same_mode" if mode == "live" else "ok"
    )
    assert remove(conn, ADA)["result"] == result
    assert active(conn) == ([] if mode == "test" else [(ADA, 1)])
    assert len(memberships(conn)["history"]) == (1 if mode == "test" else 0)


def test_concurrent_removals_cannot_both_pass(db):
    db.execute("INSERT INTO public.restaurant_master (rest_ref, rest_name) VALUES (%s, 'Memberships')", (REST,))
    try:
        for phone in (ADA, BOB):
            add(db, phone)
        barrier = Barrier(2, timeout=5)

        def go(phone):
            with _connect() as other:
                other.execute("SET statement_timeout = '5s'")
                barrier.wait()
                return remove(other, phone)["result"]

        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(go, (ADA, BOB))) == ["last_member", "ok"]
        assert [ord_ for _, ord_ in active(db)] == [1]
    finally:
        db.execute("TRUNCATE public.restaurant_master, public.restaurant_admin CASCADE")


@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_public_roles_cannot_read_memberships_or_execute_rpcs(db, role):
    db.execute(f"SET ROLE {role}")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute("SELECT * FROM public.restaurant_admin_membership")
    for sql in (
        "SELECT public.admin_membership_add('WPAX', NULL, NULL, NULL)",
        "SELECT public.admin_membership_remove('WPAX', NULL, NULL)",
        "SELECT public.admin_membership_reorder('WPAX', ARRAY[]::text[], NULL)",
        "SELECT public.admin_set_name(NULL, NULL, NULL)",
        "SELECT public.admin_memberships('WPAX')",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute(sql)


def test_service_role_can_add_and_list_and_rls_has_no_policies(conn):
    assert fetch_one(conn, "SELECT relrowsecurity FROM pg_class WHERE oid = 'public.restaurant_admin_membership'::regclass")
    assert fetch_one(conn, "SELECT count(*) FROM pg_policies WHERE schemaname = 'public' AND tablename = 'restaurant_admin_membership'") == 0
    conn.execute("SET LOCAL ROLE service_role")
    assert add(conn, ADA)["result"] == "ok"
    assert active(conn) == [(ADA, 1)]


def test_owner_files_can_be_reapplied_without_resetting_membership(conn):
    add(conn, ADA, name="Ada")
    for name in ("restaurant_master.sql", "admin_roster.sql", "tester_membership.sql", "admin_membership.sql", "restaurant_order_decision.sql"):
        conn.execute(migration_sql(name))
    assert active(conn) == [(ADA, 1)]
    assert memberships(conn)["members"][0]["name"] == "Ada"


def test_unknown_restaurant_is_not_found_for_remove_reorder_and_list(conn):
    assert fetch_one(conn, "SELECT public.admin_membership_remove('NONE', %s, 'test')", (ADA,)) == {"result": "not_found"}
    assert fetch_one(conn, "SELECT public.admin_membership_reorder('NONE', ARRAY[%s], 'test')", (ADA,)) == {"result": "not_found"}
    assert fetch_one(conn, "SELECT public.admin_memberships('NONE')") == {"result": "not_found", "members": [], "history": []}
