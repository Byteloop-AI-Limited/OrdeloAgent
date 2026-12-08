"""S1a assertions on the isolated database: peer issue/claim RPCs, the exact-postcode gate and grants
(ordering/ordelo_wa_profile_return.sql)."""

from psycopg.types.json import Jsonb

from tests.sql.test_ordelo_wa_profile_sql import CHAT, CUST, OTHER, POSTCODE, THREAD, db_tx, h, hx, session  # noqa: F401

CODE_HASH = hx("123456")
RESUME = hx("sample-continuation")
BROWSER = hx("verified-browser")
CHALLENGE = hx("sample-challenge")
ADDRESS = {"house_number": "9", "street": "Example Lane", "town": "Orpington", "postcode": POSTCODE}


def call(db, name, *args):
    query = f"SELECT public.ordelo_wa_return_{name}({', '.join(['%s'] * len(args))})"
    return db.execute(query, args).fetchone()[0]


def issue(db, token_hash=RESUME, sender=CHAT):
    return call(db, "issue", sender, token_hash)["result"]


def claim(db, challenge_hash=CHALLENGE, sender=CHAT, code_hash=CODE_HASH):
    return call(db, "challenge_claim", sender, challenge_hash, code_hash)["result"]


def test_challenge_requires_code_and_exact_full_postcode(db_tx):
    db_tx.execute("INSERT INTO ordelo_wa_profile(destination, address, version) VALUES (%s, %s, 3)", (CHAT, Jsonb(ADDRESS)))
    assert issue(db_tx) == "issued"
    check = call(db_tx, "start", RESUME, BROWSER, CHALLENGE)
    second = call(db_tx, "start", RESUME, hx("other-browser"), hx("other-challenge"))
    assert call(db_tx, "verify", check, BROWSER, CODE_HASH, POSTCODE) == {"result": "invalid"}
    assert claim(db_tx, sender=OTHER) == "invalid"
    assert claim(db_tx, challenge_hash=hx("unknown")) == "invalid"
    assert claim(db_tx) == "claimed"
    assert claim(db_tx) == "invalid"  # one claim per challenge
    assert call(db_tx, "verify", check, BROWSER, CODE_HASH, "BR6 6DT") == {"result": "invalid"}
    assert call(db_tx, "verify", check, BROWSER, hx("654321"), POSTCODE) == {"result": "invalid"}
    assert call(db_tx, "verify", check, hx("other-browser"), CODE_HASH, POSTCODE) == {"result": "expired"}
    assert call(db_tx, "verify", check, BROWSER, CODE_HASH, POSTCODE) == {
        "result": "verified", "version": 3, "address": ADDRESS,
    }
    assert call(db_tx, "verify", second, hx("other-browser"), CODE_HASH, POSTCODE) == {"result": "expired"}
    assert call(db_tx, "checkout", check, BROWSER, THREAD, CUST, None) == {"result": "invalid"}
    assert call(db_tx, "confirm", check, BROWSER, 2) == {"result": "invalid"}
    assert call(db_tx, "confirm", check, BROWSER, 3)["result"] == "confirmed"
    assert call(db_tx, "checkout", check, BROWSER, THREAD, CUST, None) == {"result": "bound", "address": ADDRESS}
    session(db_tx, "WEB-SECOND", "W00000000201")
    assert call(db_tx, "checkout", check, BROWSER, "WEB-SECOND", "W00000000201", None) == {"result": "invalid"}
    db_tx.execute("UPDATE ordelo_wa_profile SET version=4, address=NULL WHERE destination=%s", (CHAT,))
    assert call(db_tx, "checkout", check, BROWSER, THREAD, CUST, Jsonb(ADDRESS)) == {"result": "invalid"}


def test_issue_validates_input_and_limits_five_per_hour(db_tx):
    assert issue(db_tx, sender="07700900001") == "invalid"
    assert issue(db_tx, token_hash="A" * 64) == "invalid"
    assert issue(db_tx, token_hash="sample") == "invalid"
    assert [issue(db_tx, hx(f"continuation-{n}")) for n in range(5)] == ["issued"] * 5
    assert issue(db_tx, hx("continuation-0"), sender=OTHER) == "invalid"  # an existing digest never raises
    assert issue(db_tx, hx("continuation-5")) == "limited"
    assert issue(db_tx, hx("continuation-5"), sender=OTHER) == "issued"


def test_claim_validates_input_and_keeps_rate_limits_and_lock(db_tx):
    assert claim(db_tx, code_hash="123456") == "invalid"
    assert claim(db_tx, challenge_hash="x" * 64) == "invalid"
    assert claim(db_tx, sender="not-a-number") == "invalid"
    for n in range(4):
        assert issue(db_tx, hx(f"resume-{n}")) == "issued"
        assert call(db_tx, "start", hx(f"resume-{n}"), BROWSER, hx(f"challenge-{n}"))
    assert [claim(db_tx, hx(f"challenge-{n}")) for n in range(3)] == ["claimed"] * 3
    assert claim(db_tx, hx("challenge-3")) == "limited"  # three claims per chat per hour
    db_tx.execute("UPDATE ordelo_wa_return_challenge SET claimed_at = now() - interval '2 hours' WHERE claimed_at IS NOT NULL")
    db_tx.execute(
        """INSERT INTO ordelo_wa_profile_check(thread_id, cust_id, token_hash, expires_at, destination, claimed_at, failures)
           VALUES (%s, %s, %s, now() + interval '10 minutes', %s, now() - interval '2 hours', 10)""",
        (THREAD, CUST, h("locked"), CHAT),
    )
    assert claim(db_tx, hx("challenge-3")) == "limited"  # ordelo_wa_profile_locked
    db_tx.execute("DELETE FROM ordelo_wa_profile_check WHERE destination = %s", (CHAT,))
    assert claim(db_tx, hx("challenge-3")) == "claimed"


def test_scopes_do_not_cross_grants(db_tx):
    rows = db_tx.execute(
        """SELECT
             has_function_privilege('service_role', 'public.ordelo_wa_return_issue(text,text)', 'EXECUTE'),
             has_function_privilege('service_role', 'public.ordelo_wa_return_challenge_claim(text,text,text)', 'EXECUTE'),
             has_function_privilege('anon', 'public.ordelo_wa_return_issue(text,text)', 'EXECUTE'),
             has_function_privilege('authenticated', 'public.ordelo_wa_return_challenge_claim(text,text,text)', 'EXECUTE'),
             has_function_privilege('ordelo_wa_return_browser_role', 'public.ordelo_wa_return_issue(text,text)', 'EXECUTE'),
             has_function_privilege('service_role', 'public.ordelo_wa_return_verify(uuid,text,text,text)', 'EXECUTE'),
             has_function_privilege('ordelo_wa_return_browser_role', 'public.ordelo_wa_return_verify(uuid,text,text,text)', 'EXECUTE'),
             to_regprocedure('public.ordelo_wa_return_execute(text,text,int,text,text,text,text,text)') IS NULL,
             to_regclass('public.ordelo_wa_return_command') IS NULL,
             EXISTS (SELECT 1 FROM information_schema.columns
                      WHERE table_name = 'ordelo_wa_return' AND column_name = 'inbox')"""
    ).fetchone()
    assert rows == (True, True, False, False, False, False, True, True, True, False)
