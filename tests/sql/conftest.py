"""Isolated-database fixtures for the SQL tests (the SQL files under ordelo_datamodels/: telegram/, restaurant_admin/, migrations/).

These tests run the real migration files against a THROWAWAY Postgres and are skipped unless
ORDELO_TEST_DB_URI is set. They reset the `public` schema, so they refuse to run against anything that
is not a local server (host localhost/127.0.0.1/::1 or a unix-socket directory). Never point this at the
shared Supabase database; preparing SQL does not authorise applying it (database-operations skill).

    ORDELO_TEST_DB_URI=postgresql://postgres@localhost:5544/postgres pytest tests/sql -q

The port must be 5544 (the ordelo-sql-test-db cluster) unless PGTEST_PORT names another throwaway port.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from psycopg.types.json import Jsonb

URI = os.environ.get("ORDELO_TEST_DB_URI")
ROOT = Path(__file__).resolve().parents[2]
DATAMODELS = ROOT / "ordelo_datamodels"
MIGRATIONS = DATAMODELS / "migrations"


def sql_path(name: str) -> Path:
    """The one file called `name` anywhere under ordelo_datamodels/ (feature folders: telegram/, restaurant_admin/, migrations/)."""
    found = [p for p in DATAMODELS.rglob(name) if not {"archive", "_archive", "migrations"} & set(p.parts)]
    if len(found) != 1:
        raise FileNotFoundError(f"{name}: expected exactly one file under ordelo_datamodels/, found {found}")
    return found[0]
HERE = Path(__file__).parent

pytestmark = pytest.mark.skipif(not URI, reason="ORDELO_TEST_DB_URI not set (isolated Postgres required)")


def _expected_port() -> int:
    port = int(os.environ.get("PGTEST_PORT") or 5544)
    if port == 5432:
        raise RuntimeError("PGTEST_PORT may not name the everyday Postgres port 5432")
    return port


def _assert_local(uri: str) -> None:
    """Checks the parameters libpq will actually use (query parameters override the URI authority), not a URL view.
    The suite runs DROP SCHEMA public CASCADE, so only the disposable cluster on port 5544 (ordelo-sql-test-db skill),
    or the throwaway port PGTEST_PORT names, is accepted; _connect then checks the server's own port."""
    from psycopg.conninfo import conninfo_to_dict

    params = conninfo_to_dict(uri)
    host, port = str(params.get("host") or ""), str(params.get("port") or "")
    if "," in host or "," in port or params.get("hostaddr") or params.get("service"):
        raise RuntimeError("ORDELO_TEST_DB_URI must name exactly one local endpoint (no host lists, hostaddr or service)")
    if host not in ("localhost", "127.0.0.1", "::1") and not host.startswith("/"):
        raise RuntimeError(f"ORDELO_TEST_DB_URI must be a local throwaway database, got host {host!r}")
    expected = _expected_port()
    if not port.isdigit() or int(port) != expected:
        raise RuntimeError(
            f"ORDELO_TEST_DB_URI must use the disposable cluster on port {expected} (PGTEST_PORT), got port {port!r}"
        )


def pytest_collection_modifyitems(config, items):
    skip = pytest.mark.skip(reason="ORDELO_TEST_DB_URI not set (isolated Postgres required)")
    for item in items:
        if "tests/sql" in str(item.fspath).replace("\\", "/") and not URI:
            item.add_marker(skip)


def _connect(autocommit: bool = True):
    import psycopg

    conn = psycopg.connect(URI, autocommit=autocommit)
    served = int(conn.execute("SELECT current_setting('port')").fetchone()[0])
    if served != _expected_port():  # the server we reached, whatever the URI said
        conn.close()
        raise RuntimeError(f"connected server listens on port {served}, not the disposable {_expected_port()}")
    conn.execute("SET TIME ZONE 'UTC'")  # tests compare ISO strings; do not depend on the server or PGTZ
    return conn


# Migrations are applied in this order (each file is idempotent). Extended as phases are added.
MIGRATION_FILES = [
    "t_inbox.sql",
    "t_sent_messages.sql",
    "t_invites.sql",
    # pauses.sql (rider bot R1) comes before t_order_alerts.sql since R6: t_alert_destinations() (a SQL function, checked
    # when created) calls is_paused(). On live pauses.sql has been applied since 22 Oct.
    "pauses.sql",
    # Admin roster (plans/restaurant-admin-roster-onboarding-plan.md): before every t_* function that reads it.
    "restaurant_master.sql",  # apply ADR 0023 mode columns to the stand-in table
    "admin_roster.sql",
    "tester_membership.sql",
    "admin_membership.sql",
    "restaurant_order_decision.sql",
    # Confirmation timeout policy (plans/restaurant-confirmation-timeout-action-plan.md): the policy function before the job that calls it.
    "restaurant_confirmation_policy.sql",
    "process_restaurant_confirmation.sql",
    "t_order_alerts.sql",
    # Restaurant demo guard (plans/telegram-restaurant-demo-plan.md section 6): reads t_order_card_status, so after t_order_alerts.sql.
    "t_admin_awaiting_order.sql",
    # Order close time (plans/web-customer-contact §5.2): a trigger on both summary stand-ins.
    "order_closed_at.sql",
    "customer_master.sql",
    # Web customer contact (plans/web-customer-contact): the projection, then the reveal that reads it (and the closed_at above).
    "customer_contact.sql",
    "restaurant_customer_disclosure.sql",
    "customer_contact_reveal.sql",
    "restaurant_ready_adjust_notices.sql",
    "t_housekeeping.sql",
    # Rider bot phase R1 (docs/telegram-layer.md): rider_master is created in its target shape by minimal_schema.sql.
    "rider_master.sql",
    "rider_offer_alert.sql",
    "job_rider_offer_alerts.sql",
    "auth_sessions.sql",
    "rider_registrations.sql",
    "get_rider_jobs.sql",
    "t_rider_onboarding.sql",
    # pg_cron schedules (docs/adr/0019-scheduled-work-is-owned-by-pg-cron.md): the shared hook seam, then the rider invite RPCs
    # (plpgsql, after t_invites.sql and t_rider_onboarding.sql) and the job that wakes their alert sweep.
    "app_hook_post.sql",
    "t_rider_invites.sql",
    "job_rider_invite_alerts.sql",
    # Telegram surveys: after rider_master.sql (recipients are riders).
    "t_surveys.sql",
    # Phase 2: the customer notifier sweeps. The outbox and lifecycle jobs (option B, docs/to-do.md) read no table; the
    # hourly price audit reads web_monitor_run for its due check, so that table comes first.
    "job_customer_outbox_sweep.sql",
    "job_web_lifecycle_sweep.sql",
    "web_monitor_run.sql",
    "job_web_price_audit.sql",
    "job_pause_sweep.sql",
    # Rider bot phases R2-R4: thread per dispatch (the thread table itself comes from minimal_schema.sql).
    "rider_threads.sql",
    # Rider cancel: the race-safe cancel RPC and the reason RPCs (plans/telegram-rider-cancel-job-card-plan.md S1, S3).
    "dispatch_cancel_before_pickup.sql",
    "rider_cancel_reason.sql",
    # Rider bot phases R5-R6: shift rule, WhatsApp-only shift question, admin pauses, Telegram location source.
    "rider_shift.sql",
    "enquire_shift_availability.sql",
    "t_admin_pauses.sql",
    "wa_location.sql",
    "ordelo_wa_rider_location.sql",  # plans/ordelo-wa-rider-location: the chat as a rider-location requester
    "web_order_request.sql",
    "order_access_grant.sql",
    "web_order_lookup.sql",
    # Restaurant-dashboard settings (docs/adr/0018-restaurant-dashboard-settings-are-audited-and-enforced-at-order-creation.md): after auth_sessions.sql
    # (rest_admin_session_actor). resolve_initial_restaurant_acceptance.sql is here for the agreement test.
    "resolve_initial_restaurant_acceptance.sql",
    "restaurant_settings.sql",
    "rest_admin_dashboard_alerts.sql",
    # Closures and hidden items (Phases 7-8): the reading rule + editor, the hidden-item table, then the order guard.
    "restaurant_service_hours.sql",
    "menu_item_visibility.sql",
    "search_discovery.sql",  # plans/ordelo-search-discovery.md: keyed by menu_item_key(), switched by ordelo_config
    "order_intake_guard.sql",
    "create_food_order_with_items.sql",
    "restaurant_mode.sql",
    # Operational report: the progress-event table and the test-order rule it reads, then the report itself.
    "order_customer_event.sql",
    "web_payment_release.sql",  # release evidence read by ordelo_wa_progress_state
    "order_has_test_item.sql",
    "rest_admin_reports.sql",
    "v_admin_orders.sql",
    "ordelo_wa_order.sql",
    "ordelo_wa_sales.sql",
    # The projection must exist when Postgres validates the chat adapter's SQL body.
    "order_progress.sql",
    "ordelo_wa_progress.sql",
    # OA-0 (restaurant-agents plans/elas-move-and-delivery-support.md): the installed status CHECKs of minimal_schema.sql are the
    # old ones on purpose, so this migration is tested as an upgrade.
    "migrations/2026-12-delivery-failed-status.sql",
    "payment_event.sql",
    "record_payment_capture.sql",
    "rider_pickup_alert.sql",
    "dispatch_complete_func.sql",
    "delivery_failure.sql",
    "restaurant_order_owned.sql",
    "rider_instruction_update.sql",  # wa-support phase 4: customer delivery-instruction updates
    "ordelo_wa_support_case.sql",  # wa-support phase 3: Overwatch support cases (reads subscriptions and admin_roster)
    # S1a saved details: the checkout session table it reads, the entry claims its link proof reads
    # (ordelo_wa_profile_session is LANGUAGE sql, validated at create time), then the profile file.
    "web_session_meta.sql",
    "ordelo_wa_entry.sql",
    "ordelo_wa_hold_interaction.sql",
    "ordelo_wa_profile.sql",
    "ordelo_wa_hint.sql",
    "ordelo_wa_consent.sql",
    "ordelo_wa_threads.sql",
    "job_terminate_stale_active_threads.sql",
    "migrations/ordelo_wa_order_event_cleanup.sql",
    # Agent-run order events: the payment receipt (P2) and the takeaway auto-collected job (P5).
    "ordelo_wa_receipt.sql",
    "job_takeaway_auto_collected.sql",
    # No-rider webhook dedupe (ELAS-GKSH-28, 2026-12-11): standalone table + RPC.
    "delivery_hook_claim.sql",
    "ordelo_env_switch_log.sql",
    "ordelo_env_watch.sql",  # environment portal phase 4: the watch state and claim (reads the support recipients above)
    "job_env_watch.sql",
]


def invite_profile_column_sql() -> str:
    """migrations/telegram_rider_invites.sql's rider_master column: the current owner files (rider_master.sql COMMENT ON COLUMN,
    t_rider_onboarding.sql t_rider_profile) need it, and live gets it from that migration, not from rider_master.sql."""
    text = (MIGRATIONS / "telegram_rider_invites.sql").read_text()
    return next(ln for ln in text.splitlines() if ln.startswith("ALTER TABLE public.rider_master ADD COLUMN IF NOT EXISTS invite_profile_update_id"))


def dispatch_channel_trigger_sql() -> str:
    """Only the channel-stamping row trigger from dispatch/delivery_dispatch.sql (R2-R4).

    The rest of that file (the statement trigger that POSTs every offer) is left out on purpose: other SQL tests insert
    delivery_dispatch rows and must not see extra http_calls.
    """
    text = sql_path("delivery_dispatch.sql").read_text()
    start = text.index("CREATE OR REPLACE FUNCTION public.delivery_dispatch_stamp_channel")
    end = text.index("EXECUTE FUNCTION delivery_dispatch_stamp_channel ();") + len("EXECUTE FUNCTION delivery_dispatch_stamp_channel ();")
    return text[start:end]

def dispatch_times_trigger_sql() -> str:
    """Load only the status-time row trigger, never the outbound webhook."""
    text = sql_path("delivery_dispatch.sql").read_text()
    start = text.index("CREATE OR REPLACE FUNCTION public.delivery_dispatch_stamp_times")
    end_marker = "EXECUTE FUNCTION public.delivery_dispatch_stamp_times ();"
    return text[start:text.index(end_marker, start) + len(end_marker)]


# The embedded test server has no pgcrypto. t_invites.sql needs gen_random_bytes() (invite codes) only,
# so that one statement is removed and a stand-in function is created in the `extensions` schema. Nothing else
# in any migration is altered before it runs.
_PGCRYPTO_STATEMENT = "CREATE EXTENSION IF NOT EXISTS pgcrypto;"
_GEN_RANDOM_BYTES_STUB = """
CREATE SCHEMA IF NOT EXISTS extensions;
CREATE OR REPLACE FUNCTION extensions.gen_random_bytes(n int) RETURNS bytea LANGUAGE sql VOLATILE AS $$
    -- exactly n bytes, like pgcrypto (rider invite codes take 24 bytes: one md5 gives only 16)
    SELECT decode(substr(string_agg(md5(random()::text || clock_timestamp()::text || g::text), ''), 1, n * 2), 'hex')
    FROM generate_series(1, (n + 15) / 16) AS g
$$;
"""

# The files under ordelo_datamodels/ schedule their own pg_cron jobs (SQL standard rule 1). The test server has no
# pg_cron, so a stand-in cron.schedule()/cron.unschedule() records the calls in cron.job and does nothing else.
_PG_CRON_STUB = """
CREATE SCHEMA IF NOT EXISTS cron;
CREATE TABLE IF NOT EXISTS cron.job (
    jobname text PRIMARY KEY, schedule text NOT NULL, command text NOT NULL,
    jobid bigint GENERATED ALWAYS AS IDENTITY, active boolean NOT NULL DEFAULT true
);
CREATE OR REPLACE FUNCTION cron.schedule(p_jobname text, p_schedule text, p_command text) RETURNS bigint LANGUAGE sql AS $$
    INSERT INTO cron.job(jobname, schedule, command) VALUES (p_jobname, p_schedule, p_command)
    ON CONFLICT (jobname) DO UPDATE SET schedule = EXCLUDED.schedule, command = EXCLUDED.command
    RETURNING 1::bigint
$$;
CREATE OR REPLACE FUNCTION cron.alter_job(p_jobid bigint, active boolean) RETURNS void LANGUAGE sql AS $$
    UPDATE cron.job j SET active = $2 WHERE j.jobid = p_jobid
$$;
CREATE OR REPLACE FUNCTION cron.unschedule(p_jobname text) RETURNS boolean LANGUAGE sql AS $$
    WITH d AS (DELETE FROM cron.job WHERE jobname = p_jobname RETURNING 1) SELECT EXISTS (SELECT 1 FROM d)
$$;
"""


# The order progress change signal (notifications/order_progress.sql, P3) posts with pg_net. The test server has no pg_net,
# so a stand-in net.http_post() records each call in net.http_calls and returns a request id.
_PG_NET_STUB = """
CREATE SCHEMA IF NOT EXISTS net;
CREATE TABLE IF NOT EXISTS net.http_calls (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, url text NOT NULL, body jsonb, params jsonb, headers jsonb,
    timeout_milliseconds int, called_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE OR REPLACE FUNCTION net.http_post(
    url text, body jsonb DEFAULT '{}'::jsonb, params jsonb DEFAULT '{}'::jsonb,
    headers jsonb DEFAULT '{"Content-Type": "application/json"}'::jsonb, timeout_milliseconds int DEFAULT 5000
) RETURNS bigint LANGUAGE sql AS $$
    INSERT INTO net.http_calls(url, body, params, headers, timeout_milliseconds)
    VALUES (url, body, params, headers, timeout_milliseconds) RETURNING id
$$;
GRANT USAGE ON SCHEMA net TO service_role;
GRANT INSERT, SELECT ON net.http_calls TO service_role;
"""


def migration_sql(name: str) -> str:
    path = DATAMODELS / name if name.startswith("migrations/") else sql_path(name)
    text = path.read_text()
    if name == "restaurant_customer_disclosure.sql":
        # Both sql_env and the independent migration test use the minimal food_order.
        text = "ALTER TABLE public.food_order ADD COLUMN IF NOT EXISTS storefront text, ADD COLUMN IF NOT EXISTS kitchen_note text;\n" + text
    if _PGCRYPTO_STATEMENT in text:
        text = text.replace(_PGCRYPTO_STATEMENT, "")
    return text


@pytest.fixture(scope="session")
def sql_env():
    """Reset the public schema, create the Supabase-style roles, minimal tables, then every migration."""
    _assert_local(URI)
    with _connect() as conn:
        conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
        conn.execute("CREATE SCHEMA public")
        for role in ("anon", "authenticated", "service_role"):
            conn.execute(
                f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') "
                f"THEN CREATE ROLE {role} NOLOGIN; END IF; END $$"
            )
            conn.execute(f"GRANT USAGE ON SCHEMA public TO {role}")
        conn.execute("ALTER ROLE service_role BYPASSRLS")
        conn.execute(_GEN_RANDOM_BYTES_STUB)
        conn.execute("DROP SCHEMA IF EXISTS cron CASCADE")
        conn.execute(_PG_CRON_STUB)
        conn.execute("DROP SCHEMA IF EXISTS net CASCADE")
        conn.execute(_PG_NET_STUB)
        conn.execute((HERE / "minimal_schema.sql").read_text())
        for name in MIGRATION_FILES:
            conn.execute(migration_sql(name))
        conn.execute(dispatch_channel_trigger_sql())
        conn.execute(dispatch_times_trigger_sql())
        conn.execute("GRANT ALL ON ALL TABLES IN SCHEMA public TO service_role")
        conn.execute("REVOKE DELETE, TRUNCATE, REFERENCES, TRIGGER ON public.restaurant_tester_membership FROM service_role")
        conn.execute("GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO service_role")
    return URI


@pytest.fixture
def db(sql_env):
    """A fresh autocommit connection."""
    conn = _connect()
    # Other SQL tests may truncate rider_master; restore the inactive pool rider
    # for tests that exercise mode switching without testing pool configuration.
    conn.execute("INSERT INTO public.rider_master (rider_id, rider_name, town, status, is_in_shift) "
                 "VALUES ('447700999999', 'Mode test pool', 'ModeTest', 'inactive', false) "
                 "ON CONFLICT (rider_id) DO NOTHING")
    conn.execute("INSERT INTO public.ordelo_config (config_key, config_value) "
                 "VALUES ('test_riders', '[{\"rider_id\":\"447700999999\"}]') "
                 "ON CONFLICT (config_key) DO NOTHING")
    try:
        yield conn
    finally:
        conn.close()


def fetch_one(conn, sql: str, params=None):
    return conn.execute(sql, params or ()).fetchone()[0]


def set_admins(cur, rest_ref, phones):
    """Replace regular memberships in order via the RPCs. Use canonical phones; live/closed need a member."""
    def rpc(sql, *args):
        return cur.execute(sql, args).fetchone()[0]

    members = rpc("SELECT public.admin_memberships(%s)", rest_ref)["members"]
    old = {row["phone"] for row in members}
    for phone in dict.fromkeys(phones):
        if phone not in old:
            assert rpc("SELECT public.admin_membership_add(%s, %s, NULL, 'test')", rest_ref, phone)["result"] == "ok"
    for phone in sorted(old.difference(phones)):
        assert rpc("SELECT public.admin_membership_remove(%s, %s, 'test')", rest_ref, phone)["result"] == "ok"
    assert rpc("SELECT public.admin_membership_reorder(%s, %s, 'test')", rest_ref, list(dict.fromkeys(phones)))["result"] == "ok"


def set_place(cur, rest_ref, hours=None, city=None):
    """Change the saved regular hours and/or city (None leaves that value unchanged)."""
    cur.execute("UPDATE public.restaurant_master SET regular_hours_json = coalesce(%s, regular_hours_json),"
                " regular_city = coalesce(%s, regular_city) WHERE rest_ref = %s",
                (Jsonb(hours) if hours is not None else None, city, rest_ref))
