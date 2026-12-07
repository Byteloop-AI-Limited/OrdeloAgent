"""Chat-started orders get updates by default (ordering/ordelo_wa_entry.sql)."""

from hashlib import sha256
from pathlib import Path

import pytest

CHAT = "447700900001"
ORDER, THREAD = "STRK-TEST-60", "WEB-E1"


def h(t):
    return sha256(t.encode()).digest()


@pytest.fixture
def db_tx(db):
    with db.transaction(force_rollback=True):
        for thread, via in ((THREAD, True), ("WEB-E2", True), ("WEB-PLAIN", False)):
            db.execute("INSERT INTO thread(thread_id, agent) VALUES (%s,'WEB')", (thread,))
            db.execute("""INSERT INTO web_session_meta(thread_id,visitor_id,cust_id,rest_ref,mode,town_slug,utm)
                          VALUES (%s,'v',%s,'STRK','collection','orpington',%s::jsonb)""",
                       (thread, "C" + thread, '{"ordelo_wa_basket": "%s"}' % ("a" * 32) if via else "{}"))
        db.execute("""INSERT INTO food_order(order_id, order_number, origin_channel, payment_mode, action,
                      payment_status, total_price, rest_cost, commission_rate)
                      VALUES ('TEST-60', %s, 'web', 'test', 'takeaway', 'requires_payment', 19, 12, .1)""", (ORDER,))
        yield db


def fn(db, name, *args):
    return db.execute(f"SELECT ordelo_wa_{name}({', '.join(['%s'] * len(args))})", args).fetchone()[0]


def create(db, token="tok", chat=CHAT):
    return fn(db, "entry_create", sha256(token.encode()).hexdigest(), chat)


def test_first_via_wa_checkout_claims_and_order_is_subscribed_silently(db_tx):
    assert create(db_tx)
    assert not create(db_tx)                                   # a token is never re-pointed
    assert not fn(db_tx, "entry_claim", h("tok"), "WEB-PLAIN")  # only ?via=wa checkouts
    assert fn(db_tx, "entry_claim", h("tok"), THREAD)
    assert not fn(db_tx, "entry_claim", h("tok"), "WEB-E2")     # a forwarded link can't take it again
    assert not fn(db_tx, "progress_linked", ORDER)
    assert fn(db_tx, "entry_subscribe", ORDER, THREAD)
    assert fn(db_tx, "progress_linked", ORDER)
    dest, staged = db_tx.execute("SELECT destination, staged_state->>'state' FROM ordelo_wa_subscription").fetchone()
    assert (dest, staged) == (CHAT, "awaiting_payment")
    stage = "SELECT ordelo_wa_stage_progress(%s)"
    assert db_tx.execute(stage, (ORDER,)).fetchall() == []    # an unpaid draft sends nothing
    db_tx.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    ticket = db_tx.execute(stage, (ORDER,)).fetchone()[0]
    claimed = fn(db_tx, "claim", ticket)
    assert claimed["state"] == "waiting_for_restaurant" and claimed["destination"] == CHAT
    assert set(fn(db_tx, "status", CHAT, ORDER)[0]) == {"order_number", "state", "collection"}


def test_subscribe_refusals(db_tx):
    assert not fn(db_tx, "entry_subscribe", ORDER, THREAD)    # nothing claimed
    create(db_tx)
    fn(db_tx, "entry_claim", h("tok"), THREAD)
    db_tx.execute("UPDATE ordelo_wa_entry SET created_at=now()-interval '24 hours'")
    assert not fn(db_tx, "entry_subscribe", ORDER, THREAD)    # past the chat's 24-hour window
    db_tx.execute("UPDATE ordelo_wa_entry SET created_at=now()")
    assert fn(db_tx, "entry_subscribe", ORDER, THREAD)
    assert not fn(db_tx, "entry_subscribe", ORDER, THREAD)    # one active chat per order
    fn(db_tx, "stop", CHAT)
    assert not fn(db_tx, "progress_linked", ORDER)


def test_expired_entry_and_purge(db_tx):
    create(db_tx)
    db_tx.execute("UPDATE ordelo_wa_entry SET expires_at=now()-interval '2 days'")
    assert not fn(db_tx, "entry_claim", h("tok"), THREAD)
    assert fn(db_tx, "entry_purge") == 1
    assert db_tx.execute("SELECT schedule FROM cron.job WHERE jobname='job_ordelo_wa_entry_purge'").fetchone()[0] == "23 * * * *"


@pytest.mark.parametrize("token_hash,chat", [("x" * 64, CHAT), ("a" * 64, "+447700900001"), (None, CHAT)])
def test_create_rejects_malformed(db_tx, token_hash, chat):
    assert not fn(db_tx, "entry_create", token_hash, chat)


def test_grants(db_tx):
    db_tx.execute((Path(__file__).resolve().parents[2] / "ordelo_datamodels/ordering/ordelo_wa_entry.sql").read_text())
    priv = lambda kind, role, obj, p: db_tx.execute(f"SELECT has_{kind}_privilege(%s,%s,%s)", (role, obj, p)).fetchone()[0]  # noqa: E731
    for role in ("anon", "authenticated", "service_role"):
        assert not priv("table", role, "ordelo_wa_entry", "SELECT")
        assert not priv("function", role, "ordelo_wa_entry_purge()", "EXECUTE")
    for role in ("anon", "authenticated"):
        assert not priv("function", role, "ordelo_wa_entry_claim(bytea,text)", "EXECUTE")
    assert priv("function", "service_role", "ordelo_wa_entry_create(text,text)", "EXECUTE")
