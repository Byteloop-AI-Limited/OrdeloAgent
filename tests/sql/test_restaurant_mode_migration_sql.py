"""A4 rehearses from pinned pre-change SQL, not from already-upgraded fixtures."""

import json
import shutil
import subprocess

import pytest

from .conftest import MIGRATION_FILES, ROOT, URI, sql_env as current_schema_fixture
from scripts.restaurant_mode.rehearse import (
    HERE, LOCAL, MIGRATION, connect, load_baseline, load_snapshot, local_env, psql, state,
)

WORKER = "ordelo_wp_a4"
TESTERS = ["447446933210", "447448440754", "447919202938"]
TEST_HOURS = dict.fromkeys(("mon", "tue", "wed", "thu", "fri", "sat", "sun"), [["00:00", "24:00"]])
LIVE_HOURS = {"mon": [["10:00", "25:00"]], "dates": {"2026-12-25": []}}
LINKED = "447700900003"
UNLINKED = "447700900002"
UNREGISTERED = "447700900001"
REQUIRE_PSQL = pytest.mark.skipif(not shutil.which("psql"), reason="psql not on PATH")


def sample(dirty=False):
    def restaurant(ref, admins, city="Testville", hours=None):
        return {"rest_ref": ref, "rest_name": f"Synthetic {ref}", "city": city, "admins": admins,
                "service_hours_json": {} if hours is None else hours, "a_live_only_column": "ignored"}

    def claimed(ref, phone, name, claim_day):
        return {"rest_ref": ref, "phone_number": phone, "bot_key": "rest_admin", "status": "claimed",
                "claimed_at": f"2026-11-{claim_day:02d}T10:00:00Z", "expires_at": "2026-12-12T10:00:00Z",
                "telegram_user_id": 42, "telegram_chat_id": 42, "telegram_first_name": name}

    return {
        "restaurant_master": [
            restaurant("ELAS", [LINKED, UNLINKED, UNREGISTERED], hours=LIVE_HOURS),
            restaurant("CRDO", list(reversed(TESTERS)), "dummy", {"mon": [["08:00", "24:00"]]}),
            restaurant("STRK", list(reversed(TESTERS)), "dummy", TEST_HOURS),
            restaurant("INDI", ["dummy"], "dummy"),
        ] + ([restaurant("DIRT", [UNLINKED, "bad phone", f"+{UNLINKED}", UNREGISTERED])] if dirty else []),
        "restaurant_admin": [
            {"phone": LINKED, "tuid": 42, "tcid": 42, "t_first_name": "Telegram name", "channels": ["telegram"]},
            {"phone": UNLINKED, "channels": ["whatsapp"]},
            {"phone": TESTERS[0], "tuid": 47, "tcid": 47, "t_first_name": "Telegram tester",
             "channels": ["telegram", "whatsapp"]},
        ],
        "riders": [{"rider_id": TESTERS[1], "rider_name": "Synthetic Rider", "town": "dummy", "vehicle_type": "car"}],
        "t_invites_admins": [claimed("ELAS", LINKED, "Older invite name", 1),
                             claimed("STRK", LINKED, "Latest invite name", 2),
                             {"rest_ref": "ELAS", "phone_number": UNLINKED, "status": "pending",
                              "telegram_first_name": "Ignore pending", "expires_at": "2026-12-12T10:00:00Z"}],
    }


def apply_paths():
    return [(HERE / line.split()[1]).resolve() for line in (HERE / "live_apply.sql").read_text().splitlines()
            if line.startswith(r"\ir ")]


def fetch(conn, query, args=()):
    return conn.execute(query, args).fetchone()[0]


@pytest.fixture
def baseline(sql_env):
    # Use the suite's isolated DB, then restore the current session fixture schema for other modules.
    # Also support the explicitly documented local rehearsal DB when the conductor re-runs the suite.
    dbname = URI.removeprefix(f"{LOCAL}/")
    if dbname not in {WORKER, "ordelo_rehearsal"}:
        pytest.skip("A4 migration tests rebuild only a designated local rehearsal database")
    with connect(dbname) as conn:
        load_baseline(conn)
        try:
            yield conn, dbname
        finally:
            current_schema_fixture.__wrapped__()


def test_apply_includes_wave_a_owner_files_in_fixture_order():
    paths = apply_paths()
    assert paths[-1] == MIGRATION
    owners = {
        "restaurant_master.sql", "admin_roster.sql", "admin_membership.sql", "restaurant_order_decision.sql",
        "restaurant_settings.sql", "restaurant_service_hours.sql", "order_intake_guard.sql",
        "create_food_order_with_items.sql", "restaurant_mode.sql",
    }
    assert [path.name for path in paths[:-1]] == [name for name in MIGRATION_FILES if name in owners]
    assert {path.name for path in paths[:-1]} == owners


def test_first_fill_and_rerun_preserve_live_fields_and_operator_edits(baseline):
    conn, _ = baseline
    load_snapshot(conn, sample(dirty=True))
    notices = []
    conn.add_notice_handler(lambda diag: notices.append(diag.message_primary))
    legacy = conn.execute("SELECT phone, to_jsonb(a) FROM restaurant_admin a ORDER BY phone").fetchall()
    before_live = conn.execute("SELECT admins, service_hours_json, city FROM restaurant_master "
                               "WHERE rest_ref = 'ELAS'").fetchone()
    with conn.transaction():
        for path in apply_paths()[:-1]:
            conn.execute(path.read_text())
        conn.execute("UPDATE restaurant_admin SET name = 'Operator name' WHERE phone = %s", (UNLINKED,))
        conn.execute(MIGRATION.read_text())
        assert fetch(conn, "SELECT bool_and(mode_since IS NOT DISTINCT FROM now()) FROM restaurant_master")
        # The first-fill bypass did not leak to statements later in this transaction.
        assert fetch(conn, "SELECT current_setting('ordelo.restaurant_mode_projection', true)") != "on"

    assert conn.execute("SELECT admins, service_hours_json, city FROM restaurant_master "
                        "WHERE rest_ref = 'ELAS'").fetchone() == before_live
    assert fetch(conn, "SELECT admins FROM restaurant_master WHERE rest_ref = 'DIRT'") == [UNLINKED, UNREGISTERED]
    assert f"DIRT | 3 | \"+{UNLINKED}\" | duplicate of {UNLINKED}" in notices
    assert 'DIRT | 2 | "bad phone" | invalid' in notices
    assert 'INDI | 1 | "dummy" | invalid' in notices
    assert 'Created 3 administrator rows; 3 invalid/duplicate roster entries reported.' in notices
    assert [row for row in conn.execute("SELECT phone, to_jsonb(a) - 'name' - 'is_tester' FROM restaurant_admin a "
                                       "WHERE phone = ANY(%s) ORDER BY phone", ([p for p, _ in legacy],))] == legacy
    assert dict(conn.execute("SELECT phone, name FROM restaurant_admin")) == {
        LINKED: "Latest invite name", UNLINKED: "Operator name", UNREGISTERED: None,
        TESTERS[0]: "Telegram tester", TESTERS[1]: None, TESTERS[2]: None,
    }
    assert fetch(conn, "SELECT channels FROM restaurant_admin WHERE phone = %s", (UNREGISTERED,)) == ["whatsapp"]
    assert fetch(conn, "SELECT count(*) FROM restaurant_master WHERE mode_since IS NULL") == 0
    assert conn.execute("SELECT rest_ref, phone, ord FROM restaurant_admin_membership ORDER BY rest_ref, ord").fetchall() == [
        ("CRDO", TESTERS[1], 1), ("DIRT", UNLINKED, 1), ("DIRT", UNREGISTERED, 2),
        ("ELAS", LINKED, 1), ("ELAS", UNLINKED, 2), ("ELAS", UNREGISTERED, 3), ("STRK", TESTERS[1], 1),
    ]
    assert conn.execute("SELECT rest_ref, admins, service_hours_json, city FROM restaurant_master "
                        "WHERE mode = 'test' ORDER BY rest_ref").fetchall() == [
        (ref, TESTERS, TEST_HOURS, "dummy") for ref in ("CRDO", "INDI", "STRK")]
    switch_dir = ROOT / "notebooks/db_queries/switch_test_prod_queries"
    for ref in ("STRK", "CRDO"):
        source = (switch_dir / f"switch_test_prod_{ref.lower()}.sql").read_text().split("Production Setup", 1)[1]
        expected = json.loads(source.split("service_hours_json = '", 1)[1].split("'::jsonb", 1)[0])
        assert conn.execute("SELECT regular_city, regular_hours_json FROM restaurant_master WHERE rest_ref = %s",
                            (ref,)).fetchone() == ("Orpington", expected)
    assert conn.execute("SELECT regular_city, regular_hours_json FROM restaurant_master "
                        "WHERE rest_ref = 'INDI'").fetchone() == ("dummy", {})
    before = state(conn)
    conn.execute(MIGRATION.read_text())
    assert state(conn) == before

    assert fetch(conn, "SELECT admin_membership_remove('ELAS', %s, 'test')", (LINKED,))["result"] == "ok"
    assert fetch(conn, "SELECT admin_membership_reorder('ELAS', %s, 'test')", ([UNREGISTERED, UNLINKED],))["result"] == "ok"
    assert fetch(conn, "SELECT admin_set_name(%s, 'Edited name', 'test')", (UNLINKED,))["result"] == "ok"
    assert fetch(conn, "SELECT admin_set_name(%s, NULL, 'test')", (LINKED,))["result"] == "ok"
    assert fetch(conn, "SELECT admin_set_tester(%s, false, 'test')", (TESTERS[0],))["result"] == "ok"
    conn.execute("SELECT restaurant_setting_write('STRK', 'hours_weekly', 'mon', '[]'::jsonb)")
    edited = state(conn)
    conn.execute(MIGRATION.read_text())
    assert state(conn) == edited


@REQUIRE_PSQL
def test_live_apply_failure_rolls_back_ddl_and_rows(baseline):
    conn, dbname = baseline
    load_snapshot(conn, sample(dirty=True))
    conn.execute("CREATE TABLE strk_menu (id bigint PRIMARY KEY, title text NOT NULL)")
    conn.execute("INSERT INTO strk_menu (id, title) VALUES (1, 'TEST3100'), (2, 'TEST3101')")
    snapshot = read_snapshot(dbname)
    assert snapshot["restaurant_admin_membership"] == []
    assert [r["title"] for r in snapshot["test_menu_rows"]["strk_menu"]] == ["TEST3100"]
    # A malformed live array cannot be projected from canonical memberships unchanged. G4 must abort.
    before = [conn.execute(f"SELECT xmin::text, to_jsonb(t) FROM {table} t ORDER BY {key}").fetchall()
              for table, key in (("restaurant_master", "rest_ref"), ("restaurant_admin", "phone"))]
    old_function = fetch(conn, "SELECT pg_get_functiondef('order_intake_block(text,timestamptz,jsonb)'::regprocedure)")
    result = psql(dbname, HERE / "live_apply.sql", capture_output=True, text=True)
    assert result.returncode == 3
    assert "G4: live values or restaurant census changed for DIRT" in result.stderr
    assert "COMMIT" not in result.stdout.splitlines()
    assert fetch(conn, "SELECT to_regclass('public.restaurant_admin_membership')") is None
    assert fetch(conn, "SELECT to_regprocedure('public.restaurant_mode_project(text,text)')") is None
    assert fetch(conn, "SELECT pg_get_functiondef('order_intake_block(text,timestamptz,jsonb)'::regprocedure)") == old_function
    after = [conn.execute(f"SELECT xmin::text, to_jsonb(t) FROM {table} t ORDER BY {key}").fetchall()
             for table, key in (("restaurant_master", "rest_ref"), ("restaurant_admin", "phone"))]
    assert after == before


def read_snapshot(dbname):
    result = subprocess.run(["psql", f"{LOCAL}/{dbname}", "-XqAt", "-f", HERE / "snapshot.sql"],
                            env=local_env(), check=True, capture_output=True, text=True)
    return json.loads(result.stdout)


@REQUIRE_PSQL
def test_rehearse_and_snapshot_end_to_end(tmp_path):
    if URI != f"{LOCAL}/{WORKER}":
        pytest.skip("Default rehearsal database must not be the SQL test fixture database")
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(sample()))
    cmd = ["bash", str(HERE / "rehearse.sh"), str(path)]
    refused = subprocess.run([*cmd, "postgresql://invalid.example/ordelo_rehearsal"],
                             capture_output=True, text=True, cwd=ROOT)
    assert refused.returncode != 0 and "not a URI" in refused.stderr
    result = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert result.returncode == 0, result.stderr
    assert "INDI | 1 | \"dummy\" | invalid" in result.stderr
    assert "Before/after diff" in result.stderr
    assert "first fill re-run changed no rows" in result.stdout

    after = read_snapshot("ordelo_rehearsal")
    assert {r["rest_ref"] for r in after["restaurant_master"]} == {"STRK", "CRDO", "INDI", "ELAS"}
    assert after["restaurant_admin_membership"]
    assert all("invite_code" not in inv for inv in after["t_invites_admins"])
    assert after["riders"][0]["town"] == "dummy"
