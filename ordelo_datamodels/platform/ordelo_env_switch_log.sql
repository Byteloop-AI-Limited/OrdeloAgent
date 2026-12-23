-- =============================================================================================
-- ordelo_datamodels/platform/ordelo_env_switch_log.sql
-- Audit attempted switches of service routing and restaurant mode.
-- =============================================================================================
-- LIVE CHECK    applied to live 2026-12-23 (environment portal phase 1: new and changed functions only; bodies match this file)
-- OBJECTS       table  ordelo_env_switch_log
--                   Append-only outcome journal of every switch (CLI and System dashboard), keyed by service or restaurant name.
--               fn     ordelo_env_on_test() -> jsonb
--                   What is on test now: services, restaurants and whether ORDELO_APP_URL moved off ORDELO_CONTROL_URL.
-- REQUIRES      Supabase roles anon, authenticated and service_role; core/restaurant_master.sql (mode, mode_since),
--               core/ordelo_config.sql (ORDELO_APP_URL, ORDELO_CONTROL_URL).
-- HOW TO RUN    Apply before deploying ordelo-env; safe to re-run.
-- SIDE EFFECTS  Creates the audit table and grants service-role insert/select. ordelo_env_on_test only reads.
-- HOW IT FITS   Status compares actual state against the latest made change (ok or reset_failed), so a refused attempt is not drift; apply can retry failed cache resets.
--               ordelo_env_on_test is the one rule for what counts as on test: the System dashboard banner and the watch
--               (platform/job_env_watch.sql) both read it. A service is on test when its latest made change (ok or
--               reset_failed) is to test; restaurants come from their mode, not from this log.
-- LIFECYCLE     One row per attempted change; preflight refusals and planned no-ops are not attempts.
--               ordelo_env_on_test: {services: [{name, since, actor}], restaurants: [{rest_ref, since}], app_url_moved}.
--               app_url_moved is null while ORDELO_CONTROL_URL is not set.
-- CALLED BY     ordelo_env/switchboard.py: AuditClient.latest and AuditClient.append.
--               ordelo_env_on_test: frontend restaurant-frontend/app/sys-admin/_components/OnTestBanner.tsx (server rendered);
--               python channels/telegram/env_alerts.py (_read_names); sql platform/job_env_watch.sql (job_env_watch).
-- PYTHON MODEL  ordelo_env/switchboard.py (service-role audit reader/writer).
-- SECURITY      RLS enabled; only service_role can insert/select through the app; no update/delete grants.
--               ordelo_env_on_test: REVOKE ALL FROM PUBLIC, anon, authenticated; execute for service_role only.
-- TESTS         tests/sql/test_ordelo_env_switch_log_sql.py, tests/ordelo_env/test_switchboard.py, tests/ordelo_env/test_cli.py.
-- GOTCHAS       The audit insert is not in the same transaction as a switch; the caller surfaces an audit failure.
--               The state of a service in this log is only what ordelo_env recorded: a service changed by hand shows only
--               through app_url_moved (for the app URL) or not at all.
-- SEE ALSO      docs/restaurant-mode.md section 5.2, docs/adr/0023-restaurant-mode-derives-roster-hours-and-city.md, plans/restaurant-mode/PLAN.md.
-- =============================================================================================

-- Attempt history: records the destination requested, the outcome, and non-secret response details.
CREATE TABLE IF NOT EXISTS public.ordelo_env_switch_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(),
    actor text NOT NULL,
    target_kind text NOT NULL CHECK (target_kind IN ('service', 'restaurant')),
    name text NOT NULL,
    from_value text NOT NULL, -- 'unknown' when the operator forced an unrecognized source.
    to_value text NOT NULL,
    result text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS ordelo_env_switch_log_target_idx ON public.ordelo_env_switch_log (target_kind, name, id DESC);

ALTER TABLE public.ordelo_env_switch_log ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.ordelo_env_switch_log FROM PUBLIC, anon, authenticated, service_role;

GRANT INSERT, SELECT ON TABLE public.ordelo_env_switch_log TO service_role;

COMMENT ON TABLE public.ordelo_env_switch_log IS 'Append-only outcomes of attempted ordelo-env switches and cache-reset retries.';

-- ---------------------------------------------------------------------------------------------
-- function ordelo_env_on_test() -> jsonb
--   {services: [{name, since, actor}], restaurants: [{rest_ref, since}], app_url_moved: boolean | null}
--   The one "what is on test" rule for the banner and the watch (read only).
--   services:      a service is on test when its latest row with result ok or reset_failed (a change that was made) has
--                  to_value 'test'. since and actor come from the row that began the current run of test: the first of the
--                  unbroken rows to 'test' after the last such row to anything else. Refused or failed attempts are ignored.
--   restaurants:   from the mode data (restaurant_master.mode = 'test', since = mode_since), not from this log, so a switch
--                  made outside ordelo_env still shows.
--   app_url_moved: ORDELO_APP_URL differs from ORDELO_CONTROL_URL (trailing slashes ignored); null when the control URL is
--                  not set. It catches the app URL being changed by hand, outside ordelo_env.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_env_on_test ()
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SET search_path = public, pg_temp
    AS $$
    WITH made AS (
        SELECT id, at, actor, name, to_value
        FROM ordelo_env_switch_log
        WHERE target_kind = 'service' AND result IN ('ok', 'reset_failed')
    ), latest AS (
        SELECT DISTINCT ON (name) name, id, to_value FROM made ORDER BY name, id DESC
    ), runs AS (
        SELECT l.name, r.at, r.actor, r.id
        FROM latest l
        JOIN made r ON r.name = l.name AND r.to_value = 'test'
                   AND r.id > coalesce((SELECT max(o.id) FROM made o WHERE o.name = l.name AND o.to_value <> 'test'), 0)
        WHERE l.to_value = 'test'
    ), began AS (
        SELECT DISTINCT ON (name) name, at, actor FROM runs ORDER BY name, id
    ), url AS (
        SELECT (SELECT rtrim(btrim(config_value), '/') FROM ordelo_config WHERE config_key = 'ORDELO_APP_URL') AS app,
               (SELECT nullif(rtrim(btrim(config_value), '/'), '') FROM ordelo_config WHERE config_key = 'ORDELO_CONTROL_URL') AS control
    )
    SELECT jsonb_build_object(
        'services', coalesce((SELECT jsonb_agg(jsonb_build_object('name', b.name, 'since', b.at, 'actor', b.actor) ORDER BY b.name)
                              FROM began b), '[]'::jsonb),
        'restaurants', coalesce((SELECT jsonb_agg(jsonb_build_object('rest_ref', rm.rest_ref, 'since', rm.mode_since) ORDER BY rm.rest_ref)
                                 FROM restaurant_master rm WHERE rm.mode = 'test'), '[]'::jsonb),
        'app_url_moved', (SELECT CASE WHEN u.control IS NULL THEN NULL ELSE coalesce(u.app, '') <> u.control END FROM url u))
$$;

REVOKE ALL ON FUNCTION public.ordelo_env_on_test () FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.ordelo_env_on_test () TO service_role;

COMMENT ON FUNCTION public.ordelo_env_on_test () IS 'What is on test now: services (from the switch log), restaurants (from mode) and whether ORDELO_APP_URL moved off the control URL.';
