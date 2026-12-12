"""Fixture helpers for the current roster and explicitly pre-mode test data."""

from contextlib import contextmanager

from .conftest import fetch_one


def link_admin(db, phone, uid, first):
    """Link a member through the same RPC as the restaurant bot."""
    result = fetch_one(db, "SELECT public.t_admin_link(%s, %s, %s, NULL, %s)", (uid, uid, phone, first))
    assert result["result"] == "linked", result


def unlink_admin(db, phone):
    result = fetch_one(db, "SELECT public.admin_unlink_telegram(%s, 'test')", (phone,))
    assert result["result"] == "ok", result


@contextmanager
def pre_mode_roster_insert(db):
    """Seed historical invite-only rows without the ADR 0023 INSERT backfill.

    The trigger is disabled only within the transaction that inserts those rows.
    Leave the write guard and all the reader functions installed.
    """
    with db.transaction():
        db.execute("ALTER TABLE public.restaurant_master DISABLE TRIGGER restaurant_mode_master_seed")
        yield
        db.execute("ALTER TABLE public.restaurant_master ENABLE TRIGGER restaurant_mode_master_seed")
