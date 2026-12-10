"""Hold-campaign captures use the real SQL and roll back their test rows."""

from pathlib import Path

import pytest

CAMPAIGN = "pre-launch-interactions"
PUBLIC, OVERWATCH = "447700900121", "447700900122"


@pytest.fixture
def db_tx(db):
    with db.transaction(force_rollback=True):
        yield db


def configure_allowlist(db):
    db.execute("""INSERT INTO ordelo_config (config_key, config_value) VALUES ('overwatch_list', %s)
                  ON CONFLICT (config_key) DO UPDATE SET config_value = EXCLUDED.config_value""",
               (f"  +{OVERWATCH}  , +447700900123",))


def record(db, sender=PUBLIC, name=None, campaign=CAMPAIGN):
    return db.execute("SELECT ordelo_wa_hold_interaction_record(%s, %s, %s)->>'result'",
                      (campaign, sender, name)).fetchone()[0]


def test_first_usable_name_and_first_seen_stay_on_one_row(db_tx):
    configure_allowlist(db_tx)
    rows = "SELECT wa_name, first_seen_at FROM ordelo_wa_hold_interaction WHERE campaign_key = %s"
    assert record(db_tx, name="x" * 41) == "recorded"
    first_name, first_seen = db_tx.execute(rows, (CAMPAIGN,)).fetchone()
    assert first_name is None
    assert record(db_tx, name=" Priya ") == "name_filled"
    assert record(db_tx, name="New name") == "already_recorded"
    assert db_tx.execute(rows, (CAMPAIGN,)).fetchall() == [("Priya", first_seen)]
    assert record(db_tx, sender="447700900124") == "recorded"
    assert len(db_tx.execute(rows, (CAMPAIGN,)).fetchall()) == 2
    assert record(db_tx, campaign="later-event") == "recorded"


def test_excludes_overwatch_and_bad_numbers(db_tx):
    configure_allowlist(db_tx)
    assert record(db_tx, sender=OVERWATCH) == "overwatch"
    assert record(db_tx, sender=f"+{PUBLIC}") == "invalid_input"
    assert record(db_tx, campaign="!") == "invalid_input"
    db_tx.execute("UPDATE ordelo_config SET config_key = 'fixture_overwatch_list' WHERE config_key = 'overwatch_list'")
    assert record(db_tx) == "allowlist_unavailable"
    assert db_tx.execute("SELECT count(*) FROM ordelo_wa_hold_interaction").fetchone() == (0,)


def test_service_role_can_execute_but_clients_cannot_read_the_table(db_tx):
    # The scratch fixture adds broad service_role grants after loading migrations.
    path = Path(__file__).resolve().parents[2] / "ordelo_datamodels/ordering/ordelo_wa_hold_interaction.sql"
    db_tx.execute(path.read_text())
    row = db_tx.execute("""SELECT relrowsecurity,
        has_function_privilege('service_role', 'ordelo_wa_hold_interaction_record(text,text,text)', 'EXECUTE'),
        has_function_privilege('anon', 'ordelo_wa_hold_interaction_record(text,text,text)', 'EXECUTE'),
        has_function_privilege('authenticated', 'ordelo_wa_hold_interaction_record(text,text,text)', 'EXECUTE'),
        has_table_privilege('service_role', 'ordelo_wa_hold_interaction', 'SELECT')
        FROM pg_class WHERE oid = 'ordelo_wa_hold_interaction'::regclass""").fetchone()
    assert row == (True, True, False, False, False)
