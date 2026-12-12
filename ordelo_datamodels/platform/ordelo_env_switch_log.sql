-- =============================================================================================
-- ordelo_datamodels/platform/ordelo_env_switch_log.sql
-- Audit attempted switches of service routing and restaurant mode.
-- =============================================================================================
-- LIVE CHECK    applied to live 2026-12-12 (ADR 0023 rollout, drift check clean for these objects)
-- OBJECTS       table  ordelo_env_switch_log
--                   Append-only CLI outcome journal, keyed by service or restaurant name.
-- REQUIRES      Supabase roles anon, authenticated and service_role.
-- HOW TO RUN    Apply before deploying ordelo-env; safe to re-run.
-- SIDE EFFECTS  Creates the audit table and grants service-role insert/select.
-- HOW IT FITS   Status compares actual state against the most recent attempt; apply can retry failed cache resets.
-- LIFECYCLE     One row per attempted change; preflight refusals and planned no-ops are not attempts.
-- CALLED BY     ordelo_env/cli.py: AuditClient.latest and AuditClient.append.
-- PYTHON MODEL  ordelo_env/cli.py (service-role audit reader/writer).
-- SECURITY      RLS enabled; only service_role can insert/select through the app; no update/delete grants.
-- TESTS         tests/sql/test_ordelo_env_switch_log_sql.py, tests/ordelo_env/test_cli.py.
-- GOTCHAS       The audit insert is not in the same transaction as a switch; the CLI surfaces an audit failure.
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
