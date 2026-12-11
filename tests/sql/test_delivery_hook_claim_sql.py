"""claim_delivery_hook() (ordelo_datamodels/delivery/delivery_hook_claim.sql) on isolated Postgres: every result value,
idempotent re-claims, independent hooks per order, and the service-role-only grants."""

import pytest

from .conftest import fetch_one

pytestmark = pytest.mark.usefixtures("sql_env")


@pytest.fixture(autouse=True)
def clean(db):
    db.execute("TRUNCATE public.delivery_hook_claim")
    yield


def claim(db, order, hook="no_rider_found"):
    return fetch_one(db, "SELECT public.claim_delivery_hook(%s, %s) ->> 'result'", (order, hook))


def test_first_claim_wins_and_repeats_are_duplicates(db):
    assert claim(db, "ELAS-GKSH-28") == "claimed"
    assert [claim(db, "ELAS-GKSH-28") for _ in range(11)] == ["duplicate"] * 11
    assert fetch_one(db, "SELECT count(*) FROM public.delivery_hook_claim WHERE order_number = 'ELAS-GKSH-28'") == 1


def test_hooks_and_orders_are_claimed_independently(db):
    assert claim(db, "ELAS-GKSH-28") == "claimed"
    assert claim(db, "ELAS-GKSH-28", "other_hook") == "claimed"
    assert claim(db, "ELAS-ABCD-1") == "claimed"


def test_order_and_hook_are_trimmed(db):
    assert claim(db, " ELAS-GKSH-28 ", " no_rider_found ") == "claimed"
    assert claim(db, "ELAS-GKSH-28") == "duplicate"


@pytest.mark.parametrize("order, hook", [(None, "no_rider_found"), ("", "no_rider_found"), ("  ", "x"), ("ELAS-1", None), ("ELAS-1", " ")])
def test_bad_input(db, order, hook):
    assert claim(db, order, hook) == "bad_input"
    assert fetch_one(db, "SELECT count(*) FROM public.delivery_hook_claim") == 0


@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_only_service_role_may_claim(db, role):
    assert fetch_one(db, "SELECT has_function_privilege(%s, 'public.claim_delivery_hook(text, text)', 'EXECUTE')", (role,)) is False
    assert fetch_one(db, "SELECT has_table_privilege(%s, 'public.delivery_hook_claim', 'SELECT')", (role,)) is False
    assert fetch_one(db, "SELECT has_function_privilege('service_role', 'public.claim_delivery_hook(text, text)', 'EXECUTE')") is True
