-- =============================================================================================
-- ordelo_datamodels/platform/ordelo_env_watch.sql
-- Environment watch: when to alert that a service left on test has no test host, repeat, and say it is over.
-- =============================================================================================
-- LIVE CHECK    applied to live 2026-12-23 (environment portal phase 4, plans/2026-12-23-environment-portal.md section 5.2).
-- OBJECTS       table  ordelo_env_watch_state
--                   One row: the failed-check counter, the delivered alert and the claim a backend holds while it sends.
--               fn     env_watch_recipients() -> jsonb
--                   internal: overwatch admins with a linked Telegram chat, as [{name, tuid, tcid}].
--               fn     env_watch_claim(p_down text[]) -> jsonb
--                   {action: none | alert | repeat | recovered, names, recipients: [{name, tuid, tcid}]}.
--               fn     env_watch_record(p_ok int, p_failed int) -> jsonb
--                   {result: recorded, applied, released}. Nothing delivered (p_ok = 0) releases the claim.
-- REQUIRES      notifications/ordelo_wa_support_case.sql (ordelo_wa_support_recipients), restaurant_admin/admin_roster.sql
--               (restaurant_admin, is_overwatch). platform/ordelo_env_switch_log.sql is needed by job_env_watch.sql, not by this file.
-- HOW TO RUN    Supabase SQL editor, whole file. Idempotent (IF NOT EXISTS, CREATE OR REPLACE). No BEGIN/COMMIT.
--               Safe to apply before the backend has the route; nothing calls these functions until the backend does.
-- SIDE EFFECTS  Creates the state table and its single row (on the first claim). The functions write that row; they send nothing.
-- HOW IT FITS   job_env_watch (every 5 minutes, only when due) -> POST {ORDELO_CONTROL_URL}/env-hooks/watch -> the backend reads
--                 the status of the services on test (ordelo_env_on_test), checks their test hosts, then
--                 env_watch_claim(down) -> one Telegram message per recipient -> env_watch_record(ok, failed).
--               down is the list of names that are on test AND whose test host did not answer. [] = all fine.
--                 NULL = the check itself could not run: it counts as neither failed nor fine.
--               Rules (all times are database time):
--                 counting   a check counts when at least 4 minutes (the gap) have passed since the last counted check, so a
--                              5-minute schedule always counts and two calls seconds apart count once. Any call inside the gap
--                              returns none and changes nothing.
--                 clearing   it takes two all-fine checks in a row to clear a failure or end an outage. One lucky answer from a
--                              host that comes and goes neither restarts the count nor says "recovered".
--                 alert      the 2nd failed check with no such clearing in between, when no alert has been delivered in this
--                              outage. So failed, fine, failed alerts.
--                 repeat     a failed check 29 minutes or more after the last delivered alert or repeat: "every 30 minutes",
--                              with one minute of slack so that schedule jitter does not push the repeat to the next tick (35).
--                 recovered  the 2nd all-fine check in a row after an alert was really delivered (5 to 10 minutes after the
--                              fix); then the outage is over and a new one starts again from zero. No alert delivered means
--                              no recovered message.
--                 names      the repeat always carries the names that are down at that moment. A service that goes down during
--                              an outage therefore waits for the next repeat (at most 30 minutes), never longer. It does not
--                              alert at once: the simplest rule that hides nothing for more than one repeat interval.
--                 claim      one claim at a time. The row lock lets one of two concurrent callers win; the other sees the
--                              gap or the open claim and gets none. A claim that is not recorded within 4 minutes (the lease)
--                              is dropped by the next claim: a backend that died between claim and record cannot silence the
--                              alert for ever. Nothing delivered releases the claim at once and the next run tries again.
-- LIFECYCLE     failed_checks 0 -> 1 -> 2 (alert claimed) -> alert recorded (alerted_at set) -> repeats ->
--               the 2nd all-fine check in a row claims recovered -> recovered recorded -> failed_checks 0, alerted_at NULL.
--               job_env_watch counts an outage as open while failed_checks > 0 or alerted_at is set, so the run that
--               sees "all fine" still happens after the service is back on prod.
-- CALLED BY     env_watch_claim, env_watch_record: channels/telegram/env_alerts.py (OrdeloAgent), through
--                 watomation/routers/env_hooks.py POST /env-hooks/watch (service-role RPC).
--               env_watch_recipients: env_watch_claim.
--               table: platform/job_env_watch.sql (job_env_watch reads failed_checks and alerted_at to know an outage is open).
-- PYTHON MODEL  channels/telegram/env_alerts.py (claim, send, record).
-- SECURITY      RLS on, no policies; table and functions revoked from PUBLIC, anon, authenticated (and the table from
--               service_role too); EXECUTE for service_role only. The functions are SECURITY DEFINER with a pinned
--               search_path, so service_role needs no table access. The names are service names only: no phone, link or secret.
-- TESTS         tests/sql/test_ordelo_env_watch_sql.py
-- GOTCHAS       A forged or repeated call to the route can only cause a check early; the gap, the repeat interval and the single
--                 claim in this file bound what it can send. A recipient list that is empty is returned as []: the caller must
--                 treat that as "nobody could be told" and record 0 delivered (it is retried on the next run).
--               Delivery is at least once: a backend that sends and dies before env_watch_record sends the same alert again
--                 after the lease.
--               A send that reached some people counts as delivered; the backend retries the others once before it records.
--               env_watch_record has no claim id: it applies to the claim held now. A late record after a newer claim took over
--                 would be applied to the newer one; the lease (4 minutes) is far longer than a send takes.
--               A service that is down for two checks and then fine for two, again and again, alerts and recovers each time:
--                 at most two messages per 20 minutes.
--               Operator SQL is at the end of this file (state, reset, drop).
-- SEE ALSO      platform/job_env_watch.sql, platform/ordelo_env_switch_log.sql (ordelo_env_on_test),
--               notifications/ordelo_wa_support_case.sql (same recipient rule), docs/adr/0027-environment-control-runs-on-a-fixed-control-host.md
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- table ordelo_env_watch_state
--   Exactly one row (id is always true). Created by the first claim.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.ordelo_env_watch_state (
    id boolean PRIMARY KEY DEFAULT TRUE CONSTRAINT ordelo_env_watch_state_one_row CHECK (id),
    failed_checks integer NOT NULL DEFAULT 0, -- failed checks since the last clearing; two all-fine checks in a row set 0
    fine_checks integer NOT NULL DEFAULT 0, -- all-fine checks in a row; a failed check sets 0
    names text[] NOT NULL DEFAULT '{}', -- down at the last counted failed check
    last_check_at timestamptz, -- the last counted check, failed or fine (the gap runs from here)
    alerted_at timestamptz, -- when the last delivered alert or repeat was claimed; NULL = none delivered in this outage
    alerted_names text[] NOT NULL DEFAULT '{}', -- what that message named
    claim_kind text CONSTRAINT ordelo_env_watch_state_claim_kind_check CHECK (claim_kind IN ('alert', 'repeat', 'recovered')), -- NULL = no claim held
    claim_at timestamptz, -- when the held claim was taken (its lease runs from here)
    claim_names text[] NOT NULL DEFAULT '{}', -- what the held claim will name
    last_ok integer NOT NULL DEFAULT 0, -- recipients reached by the last recorded send
    last_failed integer NOT NULL DEFAULT 0, -- recipients not reached by it
    last_record_at timestamptz,
    CONSTRAINT ordelo_env_watch_state_claim_pair CHECK ((claim_kind IS NULL) = (claim_at IS NULL))
);

COMMENT ON TABLE public.ordelo_env_watch_state IS 'Environment watch: one row with the failed-check counter, the delivered alert and the claim held while a backend sends.';

ALTER TABLE public.ordelo_env_watch_state ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.ordelo_env_watch_state FROM PUBLIC, anon, authenticated, service_role;

-- ---------------------------------------------------------------------------------------------
-- function env_watch_recipients() -> jsonb
--   Internal. [{name, tuid, tcid}] ordered by tcid: the people ordelo_wa_support_recipients() returns (overwatch admins with
--   a linked Telegram chat and the telegram channel, one per chat, read fresh), each with the Telegram user id of the same
--   admin row (the one with the lowest phone for that chat, as that function picks) for the sign-in link. The rule itself
--   stays in that one function. [] when nobody qualifies.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.env_watch_recipients ()
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
    SELECT
        coalesce(jsonb_agg(jsonb_build_object('name', r.name, 'tuid', a.tuid, 'tcid', r.tcid) ORDER BY r.tcid), '[]'::jsonb)
    FROM
        public.ordelo_wa_support_recipients () r
        CROSS JOIN LATERAL (
            SELECT
                x.tuid
            FROM
                public.restaurant_admin x
            WHERE
                x.tcid = r.tcid
                AND x.tuid IS NOT NULL
                AND public.is_overwatch (x.phone)
                AND 'telegram' = ANY (x.channels)
            ORDER BY
                x.phone
            LIMIT 1) a
$$;

REVOKE ALL ON FUNCTION public.env_watch_recipients () FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.env_watch_recipients () TO service_role;

COMMENT ON FUNCTION public.env_watch_recipients () IS 'Internal: overwatch admins with a linked Telegram chat as [{name, tuid, tcid}] (the ordelo_wa_support_recipients rule plus the Telegram user id).';

-- ---------------------------------------------------------------------------------------------
-- function env_watch_claim(p_down text[]) -> jsonb
--   {action, names, recipients}. action none: nothing to send (names [] and recipients []).
--   alert / repeat: names = the names down now; recovered: names = what the delivered alert named.
--   recipients is [] when nobody can be told: the caller records 0 delivered, which releases the claim.
--   p_down NULL, or only blank names: "could not check": returns none and changes nothing. [] = all fine.
--   Names are trimmed, de-duplicated and sorted.
--   Timing: see HOW IT FITS (4 minute gap and lease, alert on the 2nd failed check, recovered on the 2nd all-fine one,
--   repeat after 29 minutes).
--   Concurrency: the single row is locked first, so two callers run one after the other; the second sees the first's
--   changes (the gap, or the open claim) and gets none.
--   Writes ordelo_env_watch_state. Reads restaurant_admin and ordelo_config (for the recipients).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.env_watch_claim (p_down text[])
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
DECLARE
    c_gap CONSTANT interval := interval '4 minutes';
    c_lease CONSTANT interval := interval '4 minutes';
    c_repeat CONSTANT interval := interval '29 minutes';
    s public.ordelo_env_watch_state;
    v_down text[];
    v_failed integer;
    v_fine integer := 0;
    v_action text := 'none';
    v_names text[] := '{}';
    v_none constant jsonb := jsonb_build_object('action', 'none', 'names', '[]'::jsonb, 'recipients', '[]'::jsonb);
BEGIN
    IF p_down IS NOT NULL THEN
        SELECT
            coalesce(array_agg(DISTINCT n ORDER BY n), '{}') INTO v_down
        FROM (
            SELECT
                btrim(x) AS n
            FROM
                unnest(p_down) AS x) q
        WHERE
            n <> '';
        IF cardinality(p_down) > 0 AND cardinality(v_down) = 0 THEN
            v_down := NULL; -- only blank names: nothing usable, same as "could not check"
        END IF;
    END IF;
    IF v_down IS NULL THEN
        RETURN v_none;
    END IF;
    INSERT INTO public.ordelo_env_watch_state (id)
        VALUES (TRUE)
    ON CONFLICT (id)
        DO NOTHING;
    SELECT
        * INTO s
    FROM
        public.ordelo_env_watch_state
    WHERE
        id FOR UPDATE;
    -- a claim nobody recorded within the lease is dropped (the backend died); its send is retried below
    IF s.claim_kind IS NOT NULL AND s.claim_at <= now() - c_lease THEN
        UPDATE
            public.ordelo_env_watch_state
        SET
            claim_kind = NULL,
            claim_at = NULL,
            claim_names = '{}'
        WHERE
            id;
        s.claim_kind := NULL;
    END IF;
    IF s.claim_kind IS NOT NULL OR s.last_check_at > now() - c_gap THEN
        RETURN v_none;
    END IF;
    IF cardinality(v_down) = 0 THEN
        -- all fine: only the 2nd in a row clears the count or ends an outage
        v_fine := s.fine_checks + 1;
        v_failed := s.failed_checks;
        IF v_fine >= 2 THEN
            v_failed := 0;
            IF s.alerted_at IS NOT NULL THEN
                v_action := 'recovered';
                v_names := s.alerted_names;
            END IF;
        END IF;
    ELSE
        v_failed := s.failed_checks + 1;
        IF s.alerted_at IS NULL THEN
            IF v_failed >= 2 THEN
                v_action := 'alert';
            END IF;
        ELSIF s.alerted_at <= now() - c_repeat THEN
            v_action := 'repeat';
        END IF;
        IF v_action <> 'none' THEN
            v_names := v_down;
        END IF;
    END IF;
    UPDATE
        public.ordelo_env_watch_state
    SET
        failed_checks = v_failed,
        fine_checks = v_fine,
        names = v_down,
        last_check_at = now(),
        claim_kind = CASE WHEN v_action = 'none' THEN NULL ELSE v_action END,
        claim_at = CASE WHEN v_action = 'none' THEN NULL ELSE now() END,
        claim_names = v_names
    WHERE
        id;
    IF v_action = 'none' THEN
        RETURN v_none;
    END IF;
    RETURN jsonb_build_object('action', v_action, 'names', to_jsonb(v_names), 'recipients', public.env_watch_recipients ());
END;
$$;

REVOKE ALL ON FUNCTION public.env_watch_claim (text[]) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.env_watch_claim (text[]) TO service_role;

COMMENT ON FUNCTION public.env_watch_claim (text[]) IS 'Environment watch: given the names on test whose test host is down ([] fine, NULL could not check), returns {action none|alert|repeat|recovered, names, recipients}. One claim at a time.';

-- ---------------------------------------------------------------------------------------------
-- function env_watch_record(p_ok int, p_failed int) -> jsonb
--   {result: 'recorded', applied: boolean, released: boolean}. Reports what the sends of the held claim achieved.
--   p_ok > 0 (at least one person told): the claim is done. alert / repeat: alerted_at = the time of the claim and
--     alerted_names = what it named. recovered: the outage is over (counter 0, no alert on record).
--   p_ok = 0 (or NULL, or negative): nothing was delivered: released = true, the claim is dropped and nothing else
--     changes, so the next run tries the same action again.
--   applied is false when no claim was held (nothing changes). Negative values count as 0.
--   Writes ordelo_env_watch_state.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.env_watch_record (p_ok integer, p_failed integer)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
DECLARE
    s public.ordelo_env_watch_state;
    v_ok integer := greatest(coalesce(p_ok, 0), 0);
    v_failed integer := greatest(coalesce(p_failed, 0), 0);
BEGIN
    SELECT
        * INTO s
    FROM
        public.ordelo_env_watch_state
    WHERE
        id FOR UPDATE;
    IF NOT FOUND OR s.claim_kind IS NULL THEN
        RETURN jsonb_build_object('result', 'recorded', 'applied', FALSE, 'released', FALSE);
    END IF;
    UPDATE
        public.ordelo_env_watch_state
    SET
        failed_checks = CASE WHEN v_ok > 0 AND s.claim_kind = 'recovered' THEN 0 ELSE failed_checks END,
        names = CASE WHEN v_ok > 0 AND s.claim_kind = 'recovered' THEN '{}' ELSE names END,
        alerted_at = CASE WHEN v_ok = 0 THEN alerted_at WHEN s.claim_kind = 'recovered' THEN NULL ELSE s.claim_at END,
        alerted_names = CASE WHEN v_ok = 0 THEN alerted_names WHEN s.claim_kind = 'recovered' THEN '{}' ELSE s.claim_names END,
        claim_kind = NULL,
        claim_at = NULL,
        claim_names = '{}',
        last_ok = v_ok,
        last_failed = v_failed,
        last_record_at = now()
    WHERE
        id;
    RETURN jsonb_build_object('result', 'recorded', 'applied', TRUE, 'released', v_ok = 0);
END;
$$;

REVOKE ALL ON FUNCTION public.env_watch_record (integer, integer) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.env_watch_record (integer, integer) TO service_role;

COMMENT ON FUNCTION public.env_watch_record (integer, integer) IS 'Environment watch: record how many people the held claim reached. Nothing delivered releases the claim so the next run retries.';

-- ---------------------------------------------------------------------------------------------
-- Operator SQL (run as the database owner in the SQL editor; not part of applying this file)
--   State:      SELECT * FROM public.ordelo_env_watch_state;
--   Reset:      DELETE FROM public.ordelo_env_watch_state;   -- forgets the outage; the next claim recreates the row
--   Drop all:   DROP FUNCTION IF EXISTS public.env_watch_record (integer, integer);
--               DROP FUNCTION IF EXISTS public.env_watch_claim (text[]);
--               DROP FUNCTION IF EXISTS public.env_watch_recipients ();
--               DROP TABLE IF EXISTS public.ordelo_env_watch_state;
--               (unschedule and drop job_env_watch first: see platform/job_env_watch.sql)
-- ---------------------------------------------------------------------------------------------
