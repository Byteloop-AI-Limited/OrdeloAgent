"""Saved contact and the collection path of ordering/ordelo_wa_profile.sql (ADR 0025 D11; plans/web-customer-contact §3.1):
contact-only collection, both proofs in both modes, SQL validation, scoped Forget, and the delivery pair never NULLed."""

import pytest
from psycopg.types.json import Jsonb

from tests.sql.test_ordelo_wa_profile_sql import (ADDRESS, CHAT, CUST, NC, OTHER, POSTCODE, THREAD, claim, db_tx, fn, link, session, start,  # noqa: F401
                                                  verified, verify)

pytestmark = pytest.mark.usefixtures("sql_env")

THREAD2, CUST2 = "WEB-T2", "W00000000002"
CONTACT = {"name": "Ann Lee", "phone": "447700900123"}


def collection(db, postcode=None):
    session(db, thread=THREAD2, cust=CUST2, mode="collection", postcode=postcode)


def with_address(db):
    db.execute("UPDATE web_session_meta SET address=%s WHERE thread_id=%s", (Jsonb(ADDRESS), THREAD))


def row(db):
    return db.execute("SELECT town_slug, postcode, address, contact, version FROM ordelo_wa_profile WHERE destination=%s", (CHAT,)).fetchone()


def remember(db, thread, cust, version, contact=None):
    return fn(db, "remember", thread, cust, version, Jsonb(contact) if contact is not None else None)


def test_delivery_remember_stores_the_contact_with_the_address(db_tx):
    link(db_tx)
    with_address(db_tx)
    assert remember(db_tx, THREAD, CUST, 1, {**CONTACT, "name": " Ann Lee ", "extra": 1}) == {"result": "saved", "version": 2}
    saved = row(db_tx)
    assert saved[3] == CONTACT and saved[2]["street"] == "Waring Drive"  # trimmed, extra key dropped
    read = fn(db_tx, "read", THREAD, CUST)
    assert read["has_contact"] is True and read["contact"] == CONTACT and read["has_address"] is True and read["address"]["postcode"] == POSTCODE


def test_contact_only_collection_path_keeps_the_saved_delivery_address(db_tx):
    link(db_tx)
    with_address(db_tx)
    assert remember(db_tx, THREAD, CUST, 1) == {"result": "saved", "version": 2}  # a delivery address, no contact yet (the old 3-argument shape)
    collection(db_tx)
    link(db_tx, thread=THREAD2, token="link2")
    assert fn(db_tx, "read", THREAD2, CUST2) == {"result": "ok", "proof": "link", "version": 2, "has_address": False, "has_contact": False, "contact": None}
    assert remember(db_tx, THREAD2, CUST2, 2) == {"result": "no_contact"}  # collection needs the contact
    assert remember(db_tx, THREAD2, CUST2, 2, CONTACT) == {"result": "saved", "version": 3}
    kept = row(db_tx)
    assert kept[2]["street"] == "Waring Drive" and kept[3] == CONTACT and kept[0:2] == ("orpington", POSTCODE)  # nothing NULLed
    coll = fn(db_tx, "read", THREAD2, CUST2)
    assert coll["has_address"] is False and "address" not in coll and "saved_postcode" not in coll and coll["contact"] == CONTACT
    deliv = fn(db_tx, "read", THREAD, CUST)  # the delivery checkout still sees both
    assert deliv["has_address"] is True and deliv["has_contact"] is True and deliv["address"]["street"] == "Waring Drive"


def test_contact_only_remember_provisions_a_profile_without_a_town(db_tx):
    collection(db_tx)
    link(db_tx, thread=THREAD2, token="link2")
    assert fn(db_tx, "read", THREAD2, CUST2) == {"result": "ok", "proof": "link", "has_address": False, "has_contact": False, "contact": None}
    assert remember(db_tx, THREAD2, CUST2, 1, CONTACT) == {"result": "saved", "version": 2}
    assert row(db_tx) == (None, None, None, CONTACT, 2)
    assert db_tx.execute("SELECT ordelo_wa_profile_town(%s)", (CHAT,)).fetchone()[0] is None  # a contact-only row has no town


@pytest.mark.parametrize("contact", [
    {"name": "", "phone": "447700900123"}, {"name": "   ", "phone": "447700900123"}, {"name": "a" * 61, "phone": "447700900123"},
    {"name": "Ann", "phone": "0770090012"}, {"name": "Ann", "phone": "+447700900123"}, {"name": "Ann", "phone": "123456"},
    {"name": "Ann"}, {"phone": "447700900123"}, {"name": 7, "phone": "447700900123"}, {"name": "Ann", "phone": 447700900123}, ["Ann"], "Ann"])
def test_remember_validates_the_contact_in_sql(db_tx, contact):
    link(db_tx)
    with_address(db_tx)
    assert fn(db_tx, "remember", THREAD, CUST, 1, Jsonb(contact)) == {"result": "invalid_contact"}
    assert row(db_tx) is None  # nothing provisioned, nothing saved


def test_a_60_character_name_is_accepted_and_json_null_changes_no_contact(db_tx):
    link(db_tx)
    with_address(db_tx)
    assert remember(db_tx, THREAD, CUST, 1, {"name": "a" * 60, "phone": "1234567"})["result"] == "saved"
    assert fn(db_tx, "remember", THREAD, CUST, 2, Jsonb(None))["result"] == "saved"  # JSON null = no contact change
    assert row(db_tx)[3] == {"name": "a" * 60, "phone": "1234567"}


def test_stale_version_and_unproven_checkout_for_the_contact(db_tx):
    link(db_tx)
    with_address(db_tx)
    assert remember(db_tx, THREAD, CUST, 5, CONTACT) == {"result": "stale", "version": 1}
    assert remember(db_tx, THREAD, "W00000000009", 1, CONTACT) == {"result": "not_verified"}
    assert row(db_tx)[3] is None


def test_forget_scopes(db_tx):
    link(db_tx)
    with_address(db_tx)
    assert remember(db_tx, THREAD, CUST, 1, CONTACT)["version"] == 2
    assert fn(db_tx, "forget", THREAD, CUST, 2, "contact") == {"result": "forgotten", "version": 3}
    assert row(db_tx)[2] is not None and row(db_tx)[3] is None  # the address stays
    assert remember(db_tx, THREAD, CUST, 3, CONTACT)["version"] == 4
    assert fn(db_tx, "forget", THREAD, CUST, 4) == {"result": "forgotten", "version": 5}  # default scope = address (the old behaviour)
    assert row(db_tx)[2] is None and row(db_tx)[3] == CONTACT
    assert fn(db_tx, "forget", THREAD, CUST, 5, "all") == {"result": "forgotten", "version": 6}
    assert row(db_tx)[2:4] == (None, None) and row(db_tx)[0:2] == ("orpington", POSTCODE)
    assert fn(db_tx, "forget", THREAD, CUST, 6, "everything") == {"result": "invalid_scope"}
    assert fn(db_tx, "forget", THREAD, CUST, 6, None) == {"result": "invalid_scope"}
    assert fn(db_tx, "forget", THREAD, CUST, 1, "contact") == {"result": "stale", "version": 6}


def test_collection_session_can_forget_its_contact(db_tx):
    link(db_tx)
    with_address(db_tx)
    remember(db_tx, THREAD, CUST, 1, CONTACT)
    collection(db_tx)
    link(db_tx, thread=THREAD2, token="link2")
    assert fn(db_tx, "forget", THREAD2, CUST2, 2, "contact") == {"result": "forgotten", "version": 3}
    assert fn(db_tx, "read", THREAD2, CUST2)["has_contact"] is False and row(db_tx)[2] is not None


def test_code_proof_works_for_a_collection_checkout_and_never_nulls_the_delivery_pair(db_tx):
    assert verified(db_tx, "tokA")["result"] == "verified"  # a delivery checkout provisions orpington / BR6 6DN
    assert row(db_tx)[0:2] == ("orpington", POSTCODE)
    collection(db_tx, postcode=None)
    assert fn(db_tx, "enabled", THREAD2, CUST2) is True
    assert start(db_tx, "tokB", THREAD2, CUST2) and claim(db_tx, "tokB", CHAT, "654321")
    assert verify(db_tx, "654321", THREAD2, CUST2) == {"result": "verified", "proof": "code", "version": 1, "has_address": False, **NC}
    assert row(db_tx)[0:2] == ("orpington", POSTCODE)  # the collection session (no postcode) did not overwrite it
    assert remember(db_tx, THREAD2, CUST2, 1, CONTACT) == {"result": "saved", "version": 2}
    assert fn(db_tx, "read", THREAD2, CUST2)["contact"] == CONTACT


def test_a_collection_checkout_that_verifies_first_provisions_no_town(db_tx):
    collection(db_tx)
    assert start(db_tx, "tokC", THREAD2, CUST2) and claim(db_tx, "tokC", CHAT, "111222")
    assert verify(db_tx, "111222", THREAD2, CUST2)["result"] == "verified"
    assert row(db_tx) == (None, None, None, None, 1)


def test_collection_checkout_keeps_code_before_link_precedence(db_tx):
    collection(db_tx)
    link(db_tx, thread=THREAD2, token="link2", chat=OTHER)
    assert fn(db_tx, "read", THREAD2, CUST2)["proof"] == "link"
    assert start(db_tx, "tokC", THREAD2, CUST2) and claim(db_tx, "tokC", CHAT, "111222") and verify(db_tx, "111222", THREAD2, CUST2)["result"] == "verified"
    assert fn(db_tx, "session", THREAD2, CUST2) == CHAT and fn(db_tx, "read", THREAD2, CUST2)["proof"] == "code"  # a verified code wins


def test_exactly_one_remember_and_one_forget_function_and_service_only_grants(db_tx):
    for name in ("ordelo_wa_profile_remember", "ordelo_wa_profile_forget"):
        assert db_tx.execute("SELECT count(*) FROM pg_proc WHERE proname=%s AND pronamespace='public'::regnamespace", (name,)).fetchone()[0] == 1
    for sig in ("ordelo_wa_profile_remember(text,text,integer,jsonb)", "ordelo_wa_profile_forget(text,text,integer,text)"):
        assert db_tx.execute("SELECT has_function_privilege('service_role',%s,'EXECUTE')", (sig,)).fetchone()[0]
        for role in ("anon", "authenticated"):
            assert not db_tx.execute("SELECT has_function_privilege(%s,%s,'EXECUTE')", (role, sig)).fetchone()[0]
