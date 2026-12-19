"""ordelo_wa_entry_prefill (ordering/ordelo_wa_entry.sql): the chat number a checkout thread successfully claimed and that
is not expired, for the D10 phone prefill (plans/web-customer-contact §3.1). ordelo_wa_entry_destination is unchanged."""

import pytest

from tests.sql.test_ordelo_wa_entry_sql import CHAT, THREAD, create, db_tx, fn, h  # noqa: F401

pytestmark = pytest.mark.usefixtures("sql_env")

NONE = {"result": "none", "phone": None}


def test_a_claimed_unexpired_entry_prefills_the_chat_number(db_tx):
    assert create(db_tx)
    assert fn(db_tx, "entry_claim", h("tok"), THREAD)
    assert fn(db_tx, "entry_prefill", THREAD) == {"result": "ok", "phone": CHAT}


def test_an_unclaimed_checkout_gets_no_prefill(db_tx):
    assert create(db_tx)
    assert fn(db_tx, "entry_prefill", THREAD) == NONE            # the entry exists but this thread never claimed it
    assert fn(db_tx, "entry_prefill", "WEB-E2") == NONE


def test_a_plain_checkout_whose_claim_was_refused_gets_no_prefill(db_tx):
    assert create(db_tx)
    assert not fn(db_tx, "entry_claim", h("tok"), "WEB-PLAIN")  # no ?via=wa basket marker, so no claim row
    assert fn(db_tx, "entry_prefill", "WEB-PLAIN") == NONE


def test_another_threads_claim_does_not_leak_to_this_thread(db_tx):
    assert create(db_tx)
    assert fn(db_tx, "entry_claim", h("tok"), THREAD)
    assert fn(db_tx, "entry_prefill", "WEB-E2") == NONE


def test_an_expired_entry_gives_no_prefill_but_the_destination_still_resolves(db_tx):
    assert create(db_tx)
    assert fn(db_tx, "entry_claim", h("tok"), THREAD)
    db_tx.execute("UPDATE ordelo_wa_entry SET expires_at = now() - interval '1 second'")
    assert fn(db_tx, "entry_prefill", THREAD) == NONE
    from hashlib import sha256
    assert fn(db_tx, "entry_destination", sha256(b"tok").hexdigest()) == CHAT  # expired rows still count for the in-progress block


@pytest.mark.parametrize("thread", [None, "", "NO-SUCH-THREAD"])
def test_unknown_or_empty_thread(db_tx, thread):
    assert create(db_tx)
    assert fn(db_tx, "entry_prefill", thread) == NONE


def test_prefill_is_service_only(db_tx):
    sig = "ordelo_wa_entry_prefill(text)"
    assert db_tx.execute("SELECT has_function_privilege('service_role', %s, 'EXECUTE')", (sig,)).fetchone()[0]
    for role in ("anon", "authenticated"):
        assert not db_tx.execute("SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, sig)).fetchone()[0]
