-- =============================================================================================
-- ordelo_datamodels/dispatch/job_rider_offer_alerts.sql
-- Telegram rider offer reminders and the unanswered-order escalation.
-- =============================================================================================
-- LIVE CHECK    Applied to live 2026-10-27: migrations rider_offer_alerts.sql (r1) and rider_offer_alerts_r2.sql (r2), owner-confirmed;
--                 rider_offer_alerts_r3.sql (r3) applied 2026-10-27, owner-confirmed; cron 'job_rider_offer_alerts' active every 5 seconds.
-- OBJECTS       fn     job_rider_offer_alerts() -> boolean
-- REQUIRES      dispatch/rider_offer_alert.sql; core/ordelo_config.sql
-- HOW TO RUN    Apply the migration first; this file maintains the definitions. Safe to re-run.
-- SIDE EFFECTS  Seeds and updates checkpoints; may POST reminders and escalations.
-- HOW IT FITS   Telegram only: delivery_dispatch.sql step 4 -> job_rider_offer_alerts -> rider-hooks/offer-alerts.
-- LIFECYCLE     pending -> sent, superseded or cancelled; a decline restarts nothing; one escalation per dispatch round.
-- CALLED BY     cron job_rider_offer_alerts, every 5 seconds
-- PYTHON MODEL  ordelo/offer_reminders.py: SupabaseOfferReminderStore
-- SECURITY      RLS enabled; PUBLIC, anon and authenticated revoked; service role only.
-- TESTS         tests/sql/test_rider_offer_alerts_sql.py; tests/ordelo/test_offer_reminders.py
-- GOTCHAS       cycle is always 0 for rows seeded since r3; older rows keep the r2 decline count.
-- SEE ALSO      dispatch/delivery_dispatch.sql; plans/rider-dispatch-alerts-plan.md
-- =============================================================================================

-- job_rider_offer_alerts() -> boolean (r3). Every 5 seconds (pg_cron 'job_rider_offer_alerts').
--   OFFSETS  parse_alert_offsets('RIDER_OFFER_ALERT_OFFSETS_SECS'), > 0 only; NULL = OFF (cancel all pending, seed nothing).
--   SEED     reminders: for every open Telegram offer (unassigned, < 15 min old, rider_offer_state() 'open') that has NO
--            reminder row yet: cycle 0, due = offer time (dtts) + offset. Never re-seeded: a decline does not restart anything.
--            escalation: one per order AND round. Round start = delivery_summary.redispatch_dtts (cancel before pickup) or
--            -infinity; due = the round's first Telegram offer + RIDER_OFFER_ESCALATION_SECS (a positive whole number of
--            seconds), or the LAST offset when that key is missing, blank or not a positive number. Declines never move it.
--   CANCEL   pending reminders whose offer is not 'open'; pending escalations whose order is no longer open.
--   DUE      one reminder per offer (largest due offset); every due escalation with its round's offered / declined counts and
--            redispatched = (round_at > -infinity).
--   POST     /rider-hooks/offer-alerts {reminders:[{dispatch_id,n,of}], escalations:[{order_number,after_secs,offered,declined,redispatched}]}
--   MARK     only on 2xx: due losers 'superseded' first, then due rows 'sent'.

CREATE OR REPLACE FUNCTION public.job_rider_offer_alerts ()
    RETURNS boolean
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
DECLARE
    v_offsets int[];
    v_last int;
    v_escalate int;
    v_reminders jsonb;
    v_escalations jsonb;
    v_payload jsonb;
    v_app_url text;
    v_hook_url text;
    v_resp http_response;
BEGIN
    SELECT
        array_agg(o ORDER BY o) INTO v_offsets
    FROM
        unnest(public.parse_alert_offsets ('RIDER_OFFER_ALERT_OFFSETS_SECS')) AS o
    WHERE
        o > 0;
    IF v_offsets IS NULL THEN
        -- ---- OFF: cancel everything pending, seed nothing ---------------------------------------------------
        UPDATE
            public.rider_offer_alert
        SET
            status = 'cancelled',
            swept_at = now()
        WHERE
            status = 'pending';
        RETURN TRUE;
    END IF;
    v_last := v_offsets[cardinality(v_offsets)];
    -- Escalation delay: its own key so the reminders can run longer than the overwatch wait; falls back to the last offset.
    SELECT
        CASE WHEN btrim(config_value) ~ '^[0-9]{1,6}$'
            AND btrim(config_value)::int > 0 THEN btrim(config_value)::int
        END INTO v_escalate
    FROM
        public.ordelo_config
    WHERE
        config_key = 'RIDER_OFFER_ESCALATION_SECS';
    v_escalate := COALESCE(v_escalate, v_last);
    -- ---- SEED reminders: once per offer, when it first becomes open (r3: a decline never restarts) ---------
    WITH o AS (
        SELECT
            d.dispatch_id,
            d.order_number::text AS order_number,
            d.rider_id::text AS rider_id,
            d.dtts::timestamptz AS offered_at,
            (
                SELECT
                    max(a.cycle)
                FROM
                    public.rider_offer_alert a
                WHERE
                    a.kind = 'reminder'
                    AND a.dispatch_id = d.dispatch_id) AS last_cycle
        FROM
            public.delivery_dispatch d
        WHERE
            d.channel = 'telegram'
            AND d.status = 'unassigned'
            AND d.dtts > (now() - interval '15 minutes')::timestamp
            AND (public.rider_offer_state (d.dispatch_id) ->> 'state') = 'open'
),
todo AS (
    SELECT
        *
    FROM
        o
    WHERE
        o.last_cycle IS NULL
)
INSERT INTO public.rider_offer_alert (kind, order_number, dispatch_id, rider_id, offset_secs, n, of_n, due_at, cycle)
SELECT
    'reminder',
    t.order_number,
    t.dispatch_id,
    t.rider_id,
    off.v,
    off.n::int,
    cardinality(v_offsets),
    t.offered_at + off.v * interval '1 second',
    0
FROM
    todo t
    CROSS JOIN LATERAL unnest(v_offsets)
    WITH ORDINALITY AS off (v, n)
ON CONFLICT (dispatch_id,
    cycle,
    offset_secs)
WHERE (kind = 'reminder')
    DO NOTHING;
    -- ---- SEED escalation: once per order AND dispatch round, due after the round's first Telegram offer + last offset ----
    INSERT INTO public.rider_offer_alert (kind, order_number, offset_secs, n, of_n, due_at, round_at)
    SELECT
        'escalation',
        d.order_number::text,
        v_escalate,
        1,
        1,
        min(d.dtts)::timestamptz + v_escalate * interval '1 second',
        COALESCE(s.redispatch_dtts, '-infinity'::timestamptz)
    FROM
        public.delivery_dispatch d
        JOIN public.delivery_summary s ON s.order_number = d.order_number
    WHERE
        d.channel = 'telegram'
        AND d.dtts > (now() - interval '15 minutes')::timestamp
        AND d.dtts::timestamptz >= COALESCE(s.redispatch_dtts, '-infinity'::timestamptz)
        AND public.rider_offer_order_open (d.order_number::text)
    GROUP BY
        d.order_number,
        s.redispatch_dtts
    ON CONFLICT (order_number,
        round_at)
WHERE (kind = 'escalation')
    DO NOTHING;
    -- ---- CANCEL: the offer (or the order) stopped being open before its checkpoint fell due ---------------------
    UPDATE
        public.rider_offer_alert a
    SET
        status = 'cancelled',
        swept_at = now()
    WHERE
        a.status = 'pending'
        AND ((a.kind = 'reminder'
                AND (public.rider_offer_state (a.dispatch_id) ->> 'state') <> 'open')
            OR (a.kind = 'escalation'
                AND NOT public.rider_offer_order_open (a.order_number)));
    -- ---- DUE: one reminder per offer (the largest due offset) and every due escalation --------------------------
    SELECT
        jsonb_agg(jsonb_build_object('dispatch_id', w.dispatch_id, 'n', w.n, 'of', w.of_n) ORDER BY w.dispatch_id) INTO v_reminders
    FROM (
        SELECT
            a.*,
            row_number() OVER (PARTITION BY a.dispatch_id ORDER BY a.cycle DESC, a.offset_secs DESC) AS rn
        FROM
            public.rider_offer_alert a
        WHERE
            a.status = 'pending'
            AND a.kind = 'reminder'
            AND a.due_at <= now()) w
WHERE
    w.rn = 1;
    SELECT
        jsonb_agg(jsonb_build_object('order_number', a.order_number, 'after_secs', a.offset_secs, 'redispatched', a.round_at > '-infinity'::timestamptz, 'offered', (
                    SELECT
                        count(*)
                    FROM public.delivery_dispatch d
                    WHERE
                        d.order_number = a.order_number
                        AND d.channel = 'telegram'
                        AND d.dtts::timestamptz >= a.round_at), 'declined', (
                    SELECT
                        count(*)
                    FROM public.delivery_dispatch d
                    WHERE
                        d.order_number = a.order_number
                        AND d.channel = 'telegram'
                        AND d.status = 'declined'
                        AND d.dtts::timestamptz >= a.round_at))
        ORDER BY a.order_number) INTO v_escalations
    FROM
        public.rider_offer_alert a
    WHERE
        a.status = 'pending'
        AND a.kind = 'escalation'
        AND a.due_at <= now();
    IF v_reminders IS NULL AND v_escalations IS NULL THEN
        RETURN TRUE;
        -- nothing to say: the endpoint is not called at all
    END IF;
    -- ---- POST ---------------------------------------------------------------------------------------------------
    v_payload := jsonb_build_object('event_type', 'rider_offer_alerts', 'timestamp', extract(epoch FROM now()), 'reminders', COALESCE(v_reminders, '[]'::jsonb), 'escalations', COALESCE(v_escalations, '[]'::jsonb));
    SELECT
        config_value INTO v_app_url
    FROM
        public.ordelo_config
    WHERE
        config_key = 'ORDELO_APP_URL';
    IF v_app_url IS NULL OR length(v_app_url) = 0 THEN
        v_app_url := 'https://agent.ordelo.app';
    END IF;
    IF RIGHT (v_app_url, 1) = '/' THEN
        v_app_url := LEFT (v_app_url, length(v_app_url) - 1);
    END IF;
    v_hook_url := v_app_url || '/rider-hooks/offer-alerts';
    SELECT
        * INTO v_resp
    FROM
        http_post (v_hook_url, v_payload::text, 'application/json');
    IF v_resp.status IS NULL OR v_resp.status < 200 OR v_resp.status > 299 THEN
        RAISE NOTICE 'job_rider_offer_alerts: POST to % returned %, leaving checkpoints pending', v_hook_url, v_resp.status;
        RETURN FALSE;
    END IF;
    -- ---- MARK, only on 2xx. ORDER MATTERS: supersede FIRST (see job_t_order_alerts / job_rider_pickup_alerts) ------
    UPDATE
        public.rider_offer_alert a
    SET
        status = 'superseded',
        swept_at = now()
    FROM (
        SELECT
            x.id,
            row_number() OVER (PARTITION BY x.dispatch_id ORDER BY x.cycle DESC, x.offset_secs DESC) AS rn
        FROM
            public.rider_offer_alert x
        WHERE
            x.status = 'pending'
            AND x.kind = 'reminder'
            AND x.due_at <= now()) r
WHERE
    a.id = r.id
        AND r.rn > 1;
    UPDATE
        public.rider_offer_alert a
    SET
        status = 'sent',
        swept_at = now()
    WHERE
        a.status = 'pending'
        AND a.due_at <= now();
    RETURN TRUE;
END
$$;

REVOKE ALL ON FUNCTION public.job_rider_offer_alerts () FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.job_rider_offer_alerts () TO service_role;

COMMENT ON FUNCTION public.job_rider_offer_alerts () IS 'Every 5 seconds: seed (once per offer), cancel, find due Telegram offer reminders and per-round overwatch escalations, POST them, and mark them on success.';


-- ===== STEP 3: CONFIG (operator-editable; blank = reminders off) =====
INSERT INTO public.ordelo_config (config_key, config_value, description)
    VALUES ('RIDER_OFFER_ALERT_OFFSETS_SECS', '10,20,30,45,60,90,120', 'Seconds after a Telegram job offer at which an unanswered offer is sent again (fresh copy, previous copy deleted). Reminders stop when any rider of the order accepts. Overwatch is told once per dispatch round at the last offset if nobody accepted (or at RIDER_OFFER_ESCALATION_SECS when set). Blank = off. Changes apply to new offers.')
ON CONFLICT (config_key)
    DO NOTHING;

INSERT INTO public.ordelo_config (config_key, config_value, description)
    VALUES ('RIDER_OFFER_ESCALATION_SECS', '120', 'Seconds after the first Telegram offer of a dispatch round at which overwatch is told once if nobody accepted. Missing, blank or not a positive whole number = the last RIDER_OFFER_ALERT_OFFSETS_SECS offset. Changes apply to rounds not yet seeded.')
ON CONFLICT (config_key)
    DO NOTHING;


-- Active on live since r1; r3 does not require rescheduling.
SELECT cron.schedule('job_rider_offer_alerts', '5 seconds', 'SELECT public.job_rider_offer_alerts()');
