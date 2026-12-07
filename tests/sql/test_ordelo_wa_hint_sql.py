"""S6 postcode hints (ordering/ordelo_wa_hint.sql)."""

from hashlib import sha256
from pathlib import Path

import pytest


@pytest.fixture
def db_tx(db):
    with db.transaction(force_rollback=True):
        yield db


def create(db, token, postcode):
    return db.execute("SELECT ordelo_wa_hint_create(%s,%s)", (sha256(token.encode()).hexdigest(), postcode)).fetchone()[0]


def read(db, token):
    return db.execute("SELECT ordelo_wa_hint_read(%s)", (sha256(token.encode()).digest(),)).fetchone()[0]


def test_create_read_expire_purge(db_tx):
    assert create(db_tx, "t1", "BR6 6DN")
    assert not create(db_tx, "t1", "BR6 0TW")      # a token is never re-pointed
    assert read(db_tx, "t1") == "BR6 6DN" and read(db_tx, "t1") == "BR6 6DN"  # previews may read it too
    assert read(db_tx, "nope") is None
    db_tx.execute("UPDATE ordelo_wa_hint SET expires_at=now()-interval '1 second'")
    assert read(db_tx, "t1") is None
    assert db_tx.execute("SELECT ordelo_wa_hint_purge()").fetchone()[0] == 1
    assert db_tx.execute("SELECT schedule FROM cron.job WHERE jobname='job_ordelo_wa_hint_purge'").fetchone()[0] == "17 * * * *"


@pytest.mark.parametrize("token_hash,postcode", [("x" * 64, "BR6 6DN"), (None, "BR6 6DN"),
                                                ("a" * 64, "br6 6dn"), ("a" * 64, "BR66DN"), ("a" * 64, None)])
def test_create_rejects_malformed(db_tx, token_hash, postcode):
    assert not db_tx.execute("SELECT ordelo_wa_hint_create(%s,%s)", (token_hash, postcode)).fetchone()[0]


def test_grants(db_tx):
    db_tx.execute((Path(__file__).resolve().parents[2] / "ordelo_datamodels/ordering/ordelo_wa_hint.sql").read_text())
    priv = lambda kind, role, obj, p: db_tx.execute(f"SELECT has_{kind}_privilege(%s,%s,%s)", (role, obj, p)).fetchone()[0]  # noqa: E731
    for role in ("anon", "authenticated", "service_role"):
        assert not priv("table", role, "ordelo_wa_hint", "SELECT")
        assert not priv("function", role, "ordelo_wa_hint_purge()", "EXECUTE")
    for role in ("anon", "authenticated"):
        assert not priv("function", role, "ordelo_wa_hint_read(bytea)", "EXECUTE")
    assert priv("function", "service_role", "ordelo_wa_hint_create(text,text)", "EXECUTE")
