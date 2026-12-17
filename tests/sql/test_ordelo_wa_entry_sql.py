"""Chat-started orders get updates by default (ordering/ordelo_wa_entry.sql)."""

from hashlib import sha256
from pathlib import Path

import pytest

from tests.sql.test_ordelo_wa_sql import CHAT_THREAD, chat_thread

CHAT = "447700900001"
ORDER, THREAD = "STRK-TEST-60", "WEB-E1"
ORDER2 = "STRK-TEST-61"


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
        for oid, number in (("TEST-60", ORDER), ("TEST-61", ORDER2)):
            db.execute("""INSERT INTO food_order(order_id, order_number, origin_channel, payment_mode, action,
                          payment_status, total_price, rest_cost, commission_rate)
                          VALUES (%s, %s, 'web', 'test', 'takeaway', 'requires_payment', 19, 12, .1)""", (oid, number))
        yield db


def fn(db, name, *args):
    return db.execute(f"SELECT ordelo_wa_{name}({', '.join(['%s'] * len(args))})", args).fetchone()[0]


def create(db, token="tok", chat=CHAT, chat_id=CHAT_THREAD):
    return fn(db, "entry_create", sha256(token.encode()).hexdigest(), chat, chat_id)


def test_via_wa_checkout_claims_and_order_is_subscribed_silently(db_tx):
    chat_thread(db_tx)
    assert create(db_tx)
    assert not create(db_tx)                                   # a token is never re-pointed
    assert not fn(db_tx, "entry_claim", h("tok"), "WEB-PLAIN")  # only ?via=wa checkouts
    assert fn(db_tx, "entry_claim", h("tok"), THREAD)
    assert not fn(db_tx, "progress_linked", ORDER)
    assert fn(db_tx, "entry_subscribe", ORDER, THREAD)
    assert fn(db_tx, "progress_linked", ORDER)
    assert db_tx.execute("SELECT claimed_thread_id, chat_thread_id FROM ordelo_wa_entry").fetchone() == (
        THREAD, None)
    assert db_tx.execute("SELECT destination, staged_state->>'state', chat_thread_id FROM ordelo_wa_subscription"
                         ).fetchone() == (CHAT, "awaiting_payment", None)
    stage = "SELECT ordelo_wa_stage_order_events(%s)"
    assert db_tx.execute(stage, (ORDER,)).fetchall() == []    # an unpaid draft sends nothing
    db_tx.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    ticket = db_tx.execute(stage, (ORDER,)).fetchone()[0]
    claimed = fn(db_tx, "order_event_claim", ticket)
    assert claimed["milestone"]["state"] == "waiting_for_restaurant" and claimed["destination"] == CHAT
    assert set(fn(db_tx, "status", CHAT, ORDER)[0]) == {"order_number", "state", "collection", "timing", "payment_state"}


def test_checkout_preferences_revision_and_withdrawal(db_tx):
    create(db_tx)
    assert fn(db_tx, 'entry_claim', h('tok'), THREAD)
    db_tx.execute("UPDATE food_order SET action='delivery' WHERE order_number=%s", (ORDER,))
    db_tx.execute("INSERT INTO web_order_request(idempotency_key,thread_id,body_hash,order_number) VALUES ('pref',%s,'hash',%s)", (THREAD, ORDER))
    def prefs(updates, share, revision, new=False):
        return fn(db_tx, 'checkout_preferences', ORDER, THREAD, updates, share, revision, new)
    first = prefs(True, True, None, True)
    assert first['preferences'] == {'whatsapp_updates': True, 'share_delivery_code': True, 'revision': 1}
    assert db_tx.execute("SELECT source,share_delivery_code FROM ordelo_wa_subscription WHERE stopped_at IS NULL").fetchone() == ('entry', True)
    second = prefs(False, True, 1)
    assert second['preferences'] == {'whatsapp_updates': False, 'share_delivery_code': False, 'revision': 2}
    assert prefs(True, True, 1)['result'] == 'stale_preferences'
    assert not fn(db_tx, 'entry_subscribe', ORDER, THREAD)  # delayed legacy checkout cannot undo withdrawal
    assert db_tx.execute("SELECT count(*) FROM ordelo_wa_subscription WHERE stopped_at IS NULL").fetchone()[0] == 0
    assert prefs(True, False, 2)['preferences']['revision'] == 3
    assert db_tx.execute("SELECT share_delivery_code FROM ordelo_wa_subscription WHERE stopped_at IS NULL").fetchone()[0] is False
    assert fn(db_tx, 'checkout_preferences', ORDER, 'WEB-E2', True, True, 3, False)['result'] == 'unavailable'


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
    assert db_tx.execute("SELECT count(*) FROM ordelo_wa_entry_checkout").fetchone() == (0,)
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
        assert not priv("table", role, "ordelo_wa_entry_checkout", "SELECT")
        assert not priv("function", role, "ordelo_wa_entry_purge()", "EXECUTE")
        assert not priv("function", role, "ordelo_wa_entry_destination(text)", "EXECUTE")  # peer pool is the owner
    for role in ("anon", "authenticated"):
        assert not priv("function", role, "ordelo_wa_entry_claim(bytea,text)", "EXECUTE")
    assert priv("function", "service_role", "ordelo_wa_entry_create(text,text,text)", "EXECUTE")


def test_legacy_chat_argument_is_ignored_and_payment_starts_a_thread(db_tx):
    assert create(db_tx, chat_id="WEB-E1")
    assert fn(db_tx, "entry_claim", h("tok"), THREAD)
    assert fn(db_tx, "entry_subscribe", ORDER, THREAD)
    assert db_tx.execute("SELECT chat_thread_id FROM ordelo_wa_subscription").fetchone() == (None,)
    assert db_tx.execute("SELECT to_regprocedure('ordelo_wa_entry_create(text,text)')").fetchone() == (None,)
    db_tx.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    ticket, = db_tx.execute("SELECT ordelo_wa_stage_order_events(%s)", (ORDER,)).fetchone()
    claim = fn(db_tx, "order_event_claim", ticket)
    assert claim["thread_started"] is True and claim["destination"] == CHAT
    assert claim["milestone"]["state"] == "waiting_for_restaurant"


def test_every_checkout_claims_and_each_order_subscribes_the_chat(db_tx):
    """D5: a reopened link claims again (no first-wins), and each order subscribes the same chat."""
    assert create(db_tx)
    assert fn(db_tx, "entry_claim", h("tok"), THREAD)
    assert fn(db_tx, "entry_claim", h("tok"), THREAD)              # a repeated claim is idempotent
    assert fn(db_tx, "entry_claim", h("tok"), "WEB-E2")            # the second checkout claims too
    assert db_tx.execute("SELECT thread_id FROM ordelo_wa_entry_checkout ORDER BY thread_id").fetchall() == [
        (THREAD,), ("WEB-E2",)]
    assert db_tx.execute("SELECT claimed_thread_id FROM ordelo_wa_entry").fetchone() == (THREAD,)  # legacy: first
    assert fn(db_tx, "entry_subscribe", ORDER, THREAD)
    assert fn(db_tx, "entry_subscribe", ORDER2, "WEB-E2")
    assert db_tx.execute("SELECT order_number, destination FROM ordelo_wa_subscription ORDER BY order_number"
                         ).fetchall() == [(ORDER, CHAT), (ORDER2, CHAT)]


def test_a_checkout_claims_one_entry_only(db_tx):
    assert create(db_tx) and create(db_tx, "tok2")
    assert fn(db_tx, "entry_claim", h("tok"), THREAD)
    assert not fn(db_tx, "entry_claim", h("tok2"), THREAD)         # no unique violation, no re-point
    assert not fn(db_tx, "entry_claim", h("unknown"), "WEB-E2")
    assert db_tx.execute("SELECT count(*) FROM ordelo_wa_entry_checkout").fetchone() == (1,)
    assert db_tx.execute("SELECT count(*) FROM ordelo_wa_entry WHERE claimed_thread_id IS NOT NULL").fetchone() == (1,)


def test_destination_includes_expired_rows_until_purged(db_tx):
    """Contract: any row still present counts, expired or not; unknown or malformed hashes give NULL."""
    hx = sha256(b"tok").hexdigest()
    assert fn(db_tx, "entry_destination", hx) is None
    create(db_tx)
    assert fn(db_tx, "entry_destination", hx) == CHAT
    db_tx.execute("UPDATE ordelo_wa_entry SET expires_at=now()-interval '2 hours'")
    assert fn(db_tx, "entry_destination", hx) == CHAT              # expired but present: still blocks
    for bad in (None, "", "x" * 64, hx.upper(), hx[:-1], hx + "0"):
        assert fn(db_tx, "entry_destination", bad) is None         # never raises
    db_tx.execute("UPDATE ordelo_wa_entry SET expires_at=now()-interval '2 days'")
    fn(db_tx, "entry_claim", h("tok"), THREAD)
    assert fn(db_tx, "entry_purge") == 1
    assert fn(db_tx, "entry_destination", hx) is None


def test_purge_cascades_claim_rows(db_tx):
    create(db_tx)
    assert fn(db_tx, "entry_claim", h("tok"), THREAD)
    db_tx.execute("UPDATE ordelo_wa_entry SET expires_at=now()-interval '2 days'")
    assert fn(db_tx, "entry_purge") == 1
    assert db_tx.execute("SELECT count(*) FROM ordelo_wa_entry_checkout").fetchone() == (0,)


def test_backfill_from_legacy_claims_is_idempotent(db_tx):
    create(db_tx)
    db_tx.execute("UPDATE ordelo_wa_entry SET claimed_thread_id=%s, claimed_at=now()-interval '1 hour'", (THREAD,))
    sql = (Path(__file__).resolve().parents[2] / "ordelo_datamodels/ordering/ordelo_wa_entry.sql").read_text()
    for _ in range(2):
        db_tx.execute(sql)
        assert db_tx.execute("SELECT thread_id, token_hash FROM ordelo_wa_entry_checkout").fetchall() == [
            (THREAD, h("tok"))]
    assert fn(db_tx, "entry_subscribe", ORDER, THREAD)             # a pre-change claim still subscribes


def test_a_plain_web_checkout_never_claims(db_tx):
    """The utm guard stays: a checkout without the ?via=wa basket marker gets no claim row."""
    create(db_tx)
    assert not fn(db_tx, "entry_claim", h("tok"), "WEB-PLAIN")
    assert db_tx.execute("SELECT count(*) FROM ordelo_wa_entry_checkout").fetchone() == (0,)
    assert db_tx.execute("SELECT claimed_thread_id FROM ordelo_wa_entry").fetchone() == (None,)
