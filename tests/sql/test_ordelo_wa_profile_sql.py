"""S1a saved details: code-checked recall, per-chat limits, versioned Remember/Forget (ordering/ordelo_wa_profile.sql)."""

from hashlib import sha256
from pathlib import Path

import pytest

THREAD, CUST = "WEB-T1", "W00000000001"
CHAT, OTHER = "447700900001", "447700900002"
POSTCODE = "BR6 6DN"
ADDRESS = {"flat": "2", "house_number": "1", "street": "Waring Drive", "town": "Orpington",
           "postcode": POSTCODE, "instructions": "Ring twice", "latitude": 51.3, "longitude": 0.1}


NC = {"has_contact": False, "contact": None}  # read always carries the contact keys
NOT_VERIFIED = {"result": "not_verified", "proof": "code"}


def h(text):
    return sha256(text.encode()).digest()


def hx(text):
    return sha256(text.encode()).hexdigest()


def session(db, thread=THREAD, cust=CUST, rest="STRK", mode="delivery", via=True, postcode=POSTCODE):
    db.execute("INSERT INTO thread(thread_id, agent) VALUES (%s,'WEB')", (thread,))
    db.execute("""INSERT INTO web_session_meta(thread_id,visitor_id,cust_id,rest_ref,mode,town_slug,postcode,utm)
                  VALUES (%s,'v',%s,%s,%s,'orpington',%s,%s::jsonb)""",
               (thread, cust, rest, mode, postcode, '{"ordelo_wa_basket": "%s"}' % ("a" * 32) if via else "{}"))


@pytest.fixture
def db_tx(db):
    with db.transaction(force_rollback=True):
        session(db)
        yield db


def fn(db, name, *args):
    return db.execute(f"SELECT ordelo_wa_profile_{name}({', '.join(['%s'] * len(args))})", args).fetchone()[0]


def start(db, token="tok1", thread=THREAD, cust=CUST):
    return fn(db, "check_start", thread, cust, h(token))


def claim(db, token="tok1", sender=CHAT, code="123456"):
    return fn(db, "check_claim", hx(token), sender, hx(code))


def verify(db, code="123456", thread=THREAD, cust=CUST):
    return fn(db, "check_verify", thread, cust, h(code))


def verified(db, token="tok1", sender=CHAT):
    assert start(db, token) and claim(db, token, sender)
    return verify(db)


def test_lifecycle_and_first_use_profile(db_tx):
    assert fn(db_tx, "read", THREAD, CUST) == NOT_VERIFIED
    assert verify(db_tx) == {"result": "no_code"}
    assert start(db_tx)
    assert not claim(db_tx, "unknown-token")
    assert claim(db_tx)
    assert not claim(db_tx, sender=OTHER)           # one claimant per check
    assert verify(db_tx, "000000") == {"result": "wrong_code", "attempts_left": 4}
    assert verify(db_tx) == {"result": "verified", "proof": "code", "version": 1, "has_address": False, **NC}
    assert db_tx.execute("SELECT town_slug, postcode FROM ordelo_wa_profile WHERE destination=%s",
                         (CHAT,)).fetchone() == ("orpington", POSTCODE)
    assert verify(db_tx) == {"result": "no_code"}    # a code is used once


def test_wrong_codes_lock_the_check_and_expiry(db_tx):
    assert start(db_tx) and claim(db_tx)
    for left in (4, 3, 2, 1, 0):
        assert verify(db_tx, "999999") == {"result": "wrong_code", "attempts_left": left}
    assert verify(db_tx) == {"result": "locked"}
    assert start(db_tx, "tok2") and claim(db_tx, "tok2")
    db_tx.execute("UPDATE ordelo_wa_profile_check SET expires_at=now()-interval '1 second' WHERE verified_at IS NULL")
    assert verify(db_tx) == {"result": "expired"}


def test_per_chat_limits(db_tx):
    for i in range(3):
        assert start(db_tx, f"t{i}") and claim(db_tx, f"t{i}")
    assert start(db_tx, "t3") and not claim(db_tx, "t3")  # 3 codes per hour per chat
    db_tx.execute("UPDATE ordelo_wa_profile_check SET claimed_at=now()-interval '2 hours' WHERE destination=%s", (CHAT,))
    for i in range(7):  # 3 old + 7 new = 10 in a day
        db_tx.execute("UPDATE ordelo_wa_profile_check SET claimed_at=now()-interval '2 hours' WHERE destination=%s", (CHAT,))
        session(db_tx, f"WEB-D{i}", f"W0000000010{i}")
        assert start(db_tx, f"d{i}", f"WEB-D{i}", f"W0000000010{i}") and claim(db_tx, f"d{i}"), i
    session(db_tx, "WEB-X", "W00000000200")
    db_tx.execute("UPDATE ordelo_wa_profile_check SET claimed_at=now()-interval '2 hours' WHERE destination=%s", (CHAT,))
    assert start(db_tx, "x", "WEB-X", "W00000000200") and not claim(db_tx, "x")  # 10 per day


def test_wrong_codes_across_checks_lock_the_chat(db_tx):
    db_tx.execute("""INSERT INTO ordelo_wa_profile_check(thread_id,cust_id,token_hash,destination,claimed_at,failures,expires_at)
                     VALUES ('WEB-OLD','W00000000300',%s,%s,now()-interval '1 hour',10,now())""", (h("old"), CHAT))
    assert start(db_tx) and not claim(db_tx)  # no new code for a locked chat
    db_tx.execute("UPDATE ordelo_wa_profile_check SET failures=0 WHERE thread_id='WEB-OLD'")
    assert claim(db_tx)
    db_tx.execute("UPDATE ordelo_wa_profile_check SET failures=10 WHERE thread_id='WEB-OLD'")
    assert verify(db_tx) == {"result": "locked"}   # locked between code and entry


def test_session_binding(db_tx):
    session(db_tx, "WEB-T2", "W00000000002")
    assert verified(db_tx)["result"] == "verified"
    assert fn(db_tx, "read", "WEB-T2", "W00000000002") == NOT_VERIFIED
    assert fn(db_tx, "read", THREAD, "W00000000002") == NOT_VERIFIED  # wrong cust for the thread
    db_tx.execute("UPDATE web_session_meta SET expires_at=now()-interval '1 second' WHERE thread_id=%s", (THREAD,))
    assert fn(db_tx, "read", THREAD, CUST) == NOT_VERIFIED


def test_remember_read_replace_forget_with_versions(db_tx):
    verified(db_tx)
    assert fn(db_tx, "remember", THREAD, CUST, 1) == {"result": "no_address"}
    db_tx.execute("UPDATE web_session_meta SET address=%s::jsonb WHERE thread_id=%s",
                  (__import__("json").dumps(ADDRESS), THREAD))
    assert fn(db_tx, "remember", THREAD, CUST, 1) == {"result": "saved", "version": 2}
    saved = db_tx.execute("SELECT address FROM ordelo_wa_profile WHERE destination=%s", (CHAT,)).fetchone()[0]
    assert saved == {k: ADDRESS[k] for k in ("flat", "house_number", "street", "town", "postcode")}  # no instructions/pin
    assert fn(db_tx, "remember", THREAD, CUST, 1) == {"result": "stale", "version": 2}  # an old tab loses
    assert fn(db_tx, "read", THREAD, CUST) == {"result": "ok", "proof": "code", "version": 2, "has_address": True, "has_contact": False, "contact": None,
                                                 "address": saved}
    assert fn(db_tx, "forget", THREAD, CUST, 1) == {"result": "stale", "version": 2}
    assert fn(db_tx, "forget", THREAD, CUST, 2) == {"result": "forgotten", "version": 3}
    assert db_tx.execute("SELECT address, postcode FROM ordelo_wa_profile WHERE destination=%s",
                         (CHAT,)).fetchone() == (None, POSTCODE)  # the pair survives an address forget
    assert fn(db_tx, "read", THREAD, CUST) == {"result": "ok", "proof": "code", "version": 3, "has_address": False, **NC}


def test_prefill_only_for_the_same_full_postcode(db_tx):
    verified(db_tx)
    db_tx.execute("UPDATE ordelo_wa_profile SET address=%s::jsonb WHERE destination=%s",
                  ('{"street": "Elsewhere Road", "town": "Orpington", "postcode": "BR6 6AA"}', CHAT))
    assert fn(db_tx, "read", THREAD, CUST) == {"result": "ok", "proof": "code", "version": 1, "has_address": True, "has_contact": False, "contact": None,
                                               "saved_postcode": "BR6 6AA"}


@pytest.mark.parametrize("rest,via,checkout,offered", [
    ("STRK", True, "delivery", True), ("ELAS", True, "delivery", True),   # any restaurant: no switch
    ("STRK", False, "delivery", True),                                    # every delivery checkout (D7)
    ("STRK", True, "collection", True), ("STRK", False, "collection", True)])  # collection too (contact only, ADR 0025 D11)
def test_eligibility_without_a_switch(db, rest, via, checkout, offered):
    with db.transaction(force_rollback=True):
        db.execute("INSERT INTO ordelo_config(config_key,config_value) VALUES ('ORDELO_WA_PROFILE_MODE','off')")  # ignored
        session(db, rest=rest, via=via, mode=checkout)
        assert fn(db, "enabled", THREAD, CUST) is offered
        assert start(db) is offered


def test_expired_checkout_refuses_claim_verify_and_read(db_tx):
    verified(db_tx)
    assert start(db_tx, "tok2")
    db_tx.execute("UPDATE web_session_meta SET expires_at=now()-interval '1 second' WHERE thread_id=%s", (THREAD,))
    assert not claim(db_tx, "tok2")
    assert verify(db_tx) == {"result": "unavailable"}
    assert fn(db_tx, "read", THREAD, CUST) == NOT_VERIFIED
    assert fn(db_tx, "forget", THREAD, CUST, 1) == {"result": "not_verified"}  # only read carries proof


def test_checkout_limit_and_grants(db_tx):
    for i in range(5):
        assert start(db_tx, f"s{i}")
    assert not start(db_tx, "s5")
    priv = lambda kind, role, obj, p: db_tx.execute(f"SELECT has_{kind}_privilege(%s,%s,%s)", (role, obj, p)).fetchone()[0]  # noqa: E731
    db_tx.execute((__import__("pathlib").Path(__file__).resolve().parents[2]
                   / "ordelo_datamodels/ordering/ordelo_wa_profile.sql").read_text())  # re-apply: its grants decide
    for role in ("anon", "authenticated", "service_role"):
        assert not priv("table", role, "ordelo_wa_profile", "SELECT")
        assert not priv("table", role, "ordelo_wa_profile_check", "SELECT")
        assert not priv("function", role, "ordelo_wa_profile_purge()", "EXECUTE")
    for role in ("anon", "authenticated"):
        assert not priv("function", role, "ordelo_wa_profile_read(text,text)", "EXECUTE")
    assert priv("function", "service_role", "ordelo_wa_profile_check_claim(text,text,text)", "EXECUTE")


def test_town_read_is_service_only_and_leaves_profile_and_proof_intact(db_tx):
    db_tx.execute(
        """INSERT INTO ordelo_wa_profile(destination, town_slug, postcode, address, last_used_at)
           VALUES (%s, 'orpington', %s, '{"street": "An Address"}', now() - interval '11 months')""",
        (CHAT, POSTCODE),
    )
    db_tx.execute("INSERT INTO ordelo_wa_profile(destination) VALUES (%s)", (OTHER,))
    profiles = "SELECT to_jsonb(p) FROM ordelo_wa_profile p ORDER BY destination"
    before = db_tx.execute(profiles).fetchall()
    sql = Path(__file__).resolve().parents[2] / "ordelo_datamodels/ordering/ordelo_wa_profile.sql"
    for _ in range(2):
        db_tx.execute(sql.read_text())
        for role in ("public", "anon", "authenticated"):
            assert not db_tx.execute(
                "SELECT has_function_privilege(%s, 'ordelo_wa_profile_town(text)', 'EXECUTE')", (role,),
            ).fetchone()[0]
        db_tx.execute("SET LOCAL ROLE service_role")
        assert fn(db_tx, "town", CHAT) == "orpington"
        assert fn(db_tx, "town", OTHER) is None
        assert fn(db_tx, "town", "447700900003") is None
        assert fn(db_tx, "town", "+447700900001") is None
        assert fn(db_tx, "town", None) is None
        assert fn(db_tx, "read", THREAD, CUST) == NOT_VERIFIED
        db_tx.execute("RESET ROLE")
        assert db_tx.execute(profiles).fetchall() == before
        assert db_tx.execute("SELECT count(*) FROM ordelo_wa_profile_check").fetchone() == (0,)


def test_purge(db_tx):
    verified(db_tx)
    db_tx.execute("UPDATE ordelo_wa_profile_check SET created_at=now()-interval '2 days'")
    db_tx.execute("UPDATE ordelo_wa_profile SET last_used_at=now()-interval '13 months'")
    assert fn(db_tx, "purge") == {"checks_deleted": 1, "profiles_deleted": 1}
    assert fn(db_tx, "purge") == {"checks_deleted": 0, "profiles_deleted": 0}


def link(db, thread=THREAD, token="link1", chat=CHAT):
    """The chat's shopping link, claimed by this checkout (ordering/ordelo_wa_entry.sql)."""
    assert db.execute("SELECT ordelo_wa_entry_create(%s, %s)", (hx(token), chat)).fetchone()[0]
    assert db.execute("SELECT ordelo_wa_entry_claim(%s, %s)", (h(token), thread)).fetchone()[0]


def test_claimed_link_reads_remembers_and_forgets_without_a_check(db_tx):
    """D6: a checkout that claimed the chat's link is proven for that chat; no profile row is needed first."""
    link(db_tx)
    assert fn(db_tx, "session", THREAD, CUST) == CHAT
    assert fn(db_tx, "read", THREAD, CUST) == {"result": "ok", "proof": "link", "has_address": False, **NC}
    db_tx.execute("UPDATE web_session_meta SET address=%s::jsonb WHERE thread_id=%s",
                  (__import__("json").dumps(ADDRESS), THREAD))
    assert fn(db_tx, "remember", THREAD, CUST, 1) == {"result": "saved", "version": 2}  # storefront default version
    saved = {k: ADDRESS[k] for k in ("flat", "house_number", "street", "town", "postcode")}
    assert fn(db_tx, "read", THREAD, CUST) == {"result": "ok", "proof": "link", "version": 2, "has_address": True, "has_contact": False, "contact": None,
                                               "address": saved}
    assert fn(db_tx, "remember", THREAD, CUST, 2) == {"result": "saved", "version": 3}  # Replace
    assert fn(db_tx, "forget", THREAD, CUST, 3) == {"result": "forgotten", "version": 4}
    assert db_tx.execute("SELECT town_slug, postcode, address FROM ordelo_wa_profile WHERE destination=%s",
                         (CHAT,)).fetchone() == ("orpington", POSTCODE, None)
    assert db_tx.execute("SELECT count(*) FROM ordelo_wa_profile_check").fetchone() == (0,)


def test_link_proof_keeps_the_postcode_rule(db_tx):
    db_tx.execute("""INSERT INTO ordelo_wa_profile(destination, address)
                     VALUES (%s, '{"street": "Elsewhere Road", "postcode": "BR6 6AA"}')""", (CHAT,))
    link(db_tx)
    assert fn(db_tx, "read", THREAD, CUST) == {"result": "ok", "proof": "link", "version": 1, "has_address": True, "has_contact": False, "contact": None,
                                               "saved_postcode": "BR6 6AA"}


def test_link_proof_needs_an_unexpired_link_and_session(db_tx):
    link(db_tx)
    db_tx.execute("UPDATE ordelo_wa_entry SET expires_at=now()-interval '1 second'")
    assert fn(db_tx, "read", THREAD, CUST) == NOT_VERIFIED                   # an expired link falls back to the code
    assert fn(db_tx, "remember", THREAD, CUST, 1) == {"result": "not_verified"}
    db_tx.execute("UPDATE ordelo_wa_entry SET expires_at=now()+interval '1 hour'")
    assert fn(db_tx, "read", THREAD, CUST)["proof"] == "link"
    assert fn(db_tx, "read", THREAD, "W00000000009") == NOT_VERIFIED          # wrong cust for the thread
    db_tx.execute("UPDATE web_session_meta SET expires_at=now()-interval '1 second' WHERE thread_id=%s", (THREAD,))
    assert fn(db_tx, "read", THREAD, CUST) == NOT_VERIFIED


def test_link_on_collection_checkout_proves_the_chat_for_the_contact(db):
    with db.transaction(force_rollback=True):
        session(db, mode="collection")
        link(db)
        assert fn(db, "enabled", THREAD, CUST) is True
        assert fn(db, "read", THREAD, CUST) == {"result": "ok", "proof": "link", "has_address": False, **NC}


def test_web_delivery_checkout_gets_the_code_option(db):
    """D7: a plain web delivery checkout (no link) is offered the code; the code releases the address."""
    with db.transaction(force_rollback=True):
        session(db, via=False)
        assert fn(db, "read", THREAD, CUST) == NOT_VERIFIED
        assert verified(db)["proof"] == "code"
        assert fn(db, "session", THREAD, CUST) == CHAT


def test_a_verified_code_wins_over_the_link(db_tx):
    link(db_tx, chat=OTHER)
    assert fn(db_tx, "read", THREAD, CUST)["proof"] == "link"
    assert verified(db_tx)["proof"] == "code"
    assert fn(db_tx, "session", THREAD, CUST) == CHAT
    assert fn(db_tx, "read", THREAD, CUST)["proof"] == "code"


def test_internal_helpers_are_not_granted(db_tx):
    priv = lambda role, obj: db_tx.execute("SELECT has_function_privilege(%s,%s,'EXECUTE')", (role, obj)).fetchone()[0]  # noqa: E731
    for role in ("anon", "authenticated", "service_role"):
        assert not priv(role, "ordelo_wa_profile_proof(text,text)")
        assert not priv(role, "ordelo_wa_profile_session(text,text)")


def test_link_mode_without_a_profile_row_forget_and_wrong_version_are_stale(db_tx):
    link(db_tx)
    assert fn(db_tx, "forget", THREAD, CUST, 1) == {"result": "stale", "version": None}  # nothing to forget yet
    assert db_tx.execute("SELECT count(*) FROM ordelo_wa_profile").fetchone() == (0,)
    db_tx.execute("UPDATE web_session_meta SET address=%s::jsonb WHERE thread_id=%s",
                  (__import__("json").dumps(ADDRESS), THREAD))
    assert fn(db_tx, "remember", THREAD, CUST, 2) == {"result": "stale", "version": 1}  # provisioned at 1


def test_read_after_a_verified_code_reports_proof_code(db_tx):
    assert verified(db_tx) == {"result": "verified", "proof": "code", "version": 1, "has_address": False, **NC}
    assert fn(db_tx, "read", THREAD, CUST) == {"result": "ok", "proof": "code", "version": 1, "has_address": False, **NC}
