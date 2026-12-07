-- =============================================================================================
-- ordelo_datamodels/notifications/ordelo_wa_progress.sql
-- Ordelo WhatsApp progress: one-time invitations, order-scoped chat subscriptions, a peer-only delivery queue, retention.
-- =============================================================================================
-- LIVE CHECK    Applied to live 7 Dec 2026. W2 retention (destination nullable, ordelo_wa_purge, cron job_ordelo_wa_purge)
--                 and S5 (FKs -> food_order, validated; ORDELO_WA_WEB_OPTIN_MODE in progress_enabled) applied 11:12 UTC in one
--                 transaction; the live diff was exactly those six objects.
--               Control switches removed (owner, 7 Dec 2026): applied to live ~11:26 UTC (only the *_enabled function changed).
--               S3 rich details (tables ordelo_wa_rich*, rich RPCs, details in ordelo_wa_status, purge): applied ~11:38 UTC (guarded diff).
-- OBJECTS       table  ordelo_wa_invitation    one row per order: hashed one-use invitation, 10-minute lifetime.
--               table  ordelo_wa_subscription  order -> chat (destination); one active per order; 23 h 50 m window.
--               table  ordelo_wa_delivery      peer-only queue: pending -> attempted -> accepted | unconfirmed, or superseded.
--               table  ordelo_wa_rich_check    S3: one code check per 'Show order details in WhatsApp' press (ticket, code hash).
--               table  ordelo_wa_rich          S3: a chat's unlocked details (items, total, restaurant, phone), backend snapshot.
--               alter  ordelo_wa_subscription.destination DROP NOT NULL (NULL once purged).
--               alter  ordelo_wa_invitation / ordelo_wa_subscription order_number FK -> food_order (was ordelo_wa_order; S5).
--               fn     ordelo_wa_progress_enabled(text) -> boolean   true for every web order (no switch, owner 7 Dec).
--               fn     ordelo_wa_progress_state(text) -> jsonb       current state and pickup from committed order facts.
--               fn     ordelo_wa_issue_invitation(text, bytea, bytea) -> boolean
--               fn     ordelo_wa_redeem_invitation(text, text) -> jsonb
--               fn     ordelo_wa_stop(text) -> void
--               fn     ordelo_wa_status(text, text) -> jsonb
--               fn     ordelo_wa_stage_progress(text) -> setof uuid    tickets for pending deliveries.
--               fn     ordelo_wa_claim(uuid) -> jsonb                   one claim per ticket.
--               fn     ordelo_wa_finish(uuid, boolean) -> void
--               fn     ordelo_wa_rich_offer(text) -> boolean           S3: a linked chat without details yet.
--               fn     ordelo_wa_rich_start(text, bytea) -> uuid       S3 backend: a code check (full page grant), the wake ticket.
--               fn     ordelo_wa_rich_claim(uuid, text) -> jsonb       S3 peer: store the code hash, or take the one-time summary.
--               fn     ordelo_wa_rich_verify(text, bytea, bytea, jsonb) -> jsonb  S3 backend: the typed code + details snapshot.
--               fn     ordelo_wa_full_grant(text, bytea) -> boolean    internal.
--               fn     ordelo_wa_purge() -> jsonb                       retention, daily.
-- REQUIRES      ordering/ordelo_wa_order.sql, food_order, order_item, order_access_grant, delivery_summary,
--                 takeaway_summary, delivery_dispatch, ordelo_config, order_has_test_item(), pg_cron.
-- HOW TO RUN    Supabase SQL editor, whole file, one transaction. Idempotent (IF NOT EXISTS, CREATE OR REPLACE,
--                 DROP NOT NULL is a no-op when already nullable, cron.schedule with an existing name updates in place).
-- SIDE EFFECTS  Schedules pg_cron 'job_ordelo_wa_purge' (40 3 * * * UTC). The purge clears destination 30 days after
--                 stop or expiry, deletes invitations 7 days after expiry (used ones also expire 10 minutes after issue),
--                 and deletes delivery rows older than 90 days. It never touches ordelo_wa_order (Sales credit).
-- HOW IT FITS   Credited (?via=wa) orders and ordinary web orders (S5) follow the same path;
--                 opting in never writes ordelo_wa_order, so Sales credit is unchanged.
--               Order page -> invite() issues an invitation; the chat's one Send -> peer redeem_invitation binds the chat.
--                 job_customer_outbox_sweep -> /customer-hooks/outbox-sweep -> wake_pending() -> stage_progress -> POST
--                 peer /progress-wake with a ticket -> peer claim -> WhatsApp send -> finish. STOP -> ordelo_wa_stop.
-- LIFECYCLE     invitation: issued -> redeemed | expired -> purged after 7 days.
--               subscription: active -> stopped | expired -> destination cleared after 30 days (row kept).
--               delivery: pending -> superseded | attempted -> accepted | unconfirmed (attempted > 5 min) -> purged after 90 days.
--               rich check: started -> claimed (code sent) -> verified (details stored, summary sent once) | expired | locked
--                 (5 wrong codes); 5 checks a day per chat; purged after 1 day. Details: deleted with the chat number (30 days).
-- CALLED BY     OrdeloAgent utils_common/ordelo_wa/progress.py: available() -> ordelo_wa_progress_enabled;
--                 invite() -> ordelo_wa_issue_invitation; wake_pending() -> ordelo_wa_stage_progress
--                 (from watomation/routers/sweep_hooks.py customer_outbox_sweep).
--               restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/progress.py: Progress.reply() -> ordelo_wa_stop,
--                 ordelo_wa_redeem_invitation, ordelo_wa_status; Progress.deliver() -> ordelo_wa_claim, ordelo_wa_finish.
--               S3: utils_common/ordelo_wa/progress.py details_offered() -> ordelo_wa_rich_offer, details_start() ->
--                 ordelo_wa_rich_start, details_verify() -> ordelo_wa_rich_verify; restaurant-agents progress.py
--                 Progress.details(ticket) -> ordelo_wa_rich_claim (POST /details-wake).
--               ordelo_wa_purge: pg_cron 'job_ordelo_wa_purge' only, no Python caller.
-- PYTHON MODEL  none
-- SECURITY      RLS on, no policies. Tables revoked from PUBLIC, anon, authenticated and service_role: queue and
--                 destination are reachable only through the SECURITY DEFINER RPCs. RPCs execute: service_role only.
--                 ordelo_wa_purge: no role but the owner (pg_cron). The random delivery ticket is an operation-specific claim.
-- TESTS         tests/sql/test_ordelo_wa_sql.py (grant fence, retention, scope, repair, STOP, S5 switch matrix,
--                 no credit for ordinary orders, upgrade from the live S4 shape: tests/sql/fixtures/ordelo_wa_progress_s4.sql)
--               tests/watomation/routers/test_sweep_hooks.py (both queues isolated)
-- GOTCHAS       Unsigned webhook sender is a claim. Ambiguous provider attempts are never repeated.
--                 A purged destination is NULL; stop, status and claim never match it.
--                 One active chat per order and 10-minute invitations (owner, 7 Dec); restaurant WhatsApp orders are excluded.
--                 The backend's direct Postgres role owns these objects; only its code keeps it off the claim path.
-- SEE ALSO      ordering/ordelo_wa_order.sql; admin_dashboard/ordelo_wa_sales.sql; docs/ordelo-wa-operations.md;
--                 plans/ordelo-whatsapp-aggregator/all-phases.md
-- =============================================================================================
CREATE TABLE IF NOT EXISTS public.ordelo_wa_invitation (
    order_number text PRIMARY KEY REFERENCES public.food_order (order_number) ON DELETE CASCADE,
    secret_hash bytea NOT NULL UNIQUE,
    expires_at timestamptz NOT NULL,
    redeemed_at timestamptz
);

CREATE TABLE IF NOT EXISTS public.ordelo_wa_subscription (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    order_number text NOT NULL REFERENCES public.food_order (order_number) ON DELETE CASCADE,
    destination text CHECK (destination ~ '^[1-9][0-9]{6,14}$'),  -- NULL once purged (ordelo_wa_purge)
    expires_at timestamptz NOT NULL,
    stopped_at timestamptz,
    staged_state jsonb
);
-- S5: invitations and subscriptions belong to any eligible web order, not only Ordelo-credited ones.
-- Live tables were created referencing ordelo_wa_order: retarget once (NOT VALID, then VALIDATE), idempotently.
DO $$
DECLARE
    t text;
    c text;
BEGIN
    FOREACH t IN ARRAY ARRAY['ordelo_wa_invitation', 'ordelo_wa_subscription'] LOOP
        FOR c IN SELECT conname FROM pg_constraint
                 WHERE conrelid = ('public.' || t)::regclass AND contype = 'f'
                   AND confrelid = 'public.ordelo_wa_order'::regclass LOOP
            EXECUTE format('ALTER TABLE public.%I DROP CONSTRAINT %I', t, c);
        END LOOP;
        IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = ('public.' || t)::regclass
                       AND contype = 'f' AND confrelid = 'public.food_order'::regclass) THEN
            EXECUTE format('ALTER TABLE public.%I ADD CONSTRAINT %I FOREIGN KEY (order_number) '
                           'REFERENCES public.food_order (order_number) ON DELETE CASCADE NOT VALID',
                           t, t || '_order_number_fkey');
        END IF;
        FOR c IN SELECT conname FROM pg_constraint WHERE conrelid = ('public.' || t)::regclass
                 AND contype = 'f' AND NOT convalidated LOOP
            EXECUTE format('ALTER TABLE public.%I VALIDATE CONSTRAINT %I', t, c);
        END LOOP;
    END LOOP;
END $$;

-- Live tables predate retention; relaxing NOT NULL lets the purge clear the phone number.
ALTER TABLE public.ordelo_wa_subscription ALTER COLUMN destination DROP NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ordelo_wa_subscription_active
    ON public.ordelo_wa_subscription (order_number) WHERE stopped_at IS NULL;
CREATE INDEX IF NOT EXISTS ordelo_wa_subscription_chat
    ON public.ordelo_wa_subscription (destination) WHERE stopped_at IS NULL;

CREATE TABLE IF NOT EXISTS public.ordelo_wa_delivery (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    subscription_id uuid NOT NULL REFERENCES public.ordelo_wa_subscription ON DELETE CASCADE,
    progress jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    attempted_at timestamptz,
    outcome text NOT NULL DEFAULT 'pending' CHECK (outcome IN ('pending', 'superseded', 'attempted', 'accepted', 'unconfirmed'))
);
CREATE UNIQUE INDEX IF NOT EXISTS ordelo_wa_delivery_pending
    ON public.ordelo_wa_delivery (subscription_id) WHERE outcome = 'pending';

-- S3 rich details (owner, 7 Dec 2026): items, total and restaurant phone for a chat, only after the order-page holder
-- types a code that Ordelo sent to that chat. Details are a backend snapshot taken at unlock.
CREATE TABLE IF NOT EXISTS public.ordelo_wa_rich_check (
    ticket uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    subscription_id uuid NOT NULL REFERENCES public.ordelo_wa_subscription ON DELETE CASCADE,
    code_hash bytea,
    claimed_at timestamptz,
    failures integer NOT NULL DEFAULT 0,
    verified_at timestamptz,
    summary_sent_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS ordelo_wa_rich_check_subscription ON public.ordelo_wa_rich_check (subscription_id, created_at);
CREATE TABLE IF NOT EXISTS public.ordelo_wa_rich (
    subscription_id uuid PRIMARY KEY REFERENCES public.ordelo_wa_subscription ON DELETE CASCADE,
    details jsonb NOT NULL CHECK (jsonb_typeof(details) = 'object'),
    unlocked_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE public.ordelo_wa_invitation ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ordelo_wa_subscription ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ordelo_wa_delivery ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ordelo_wa_rich_check ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ordelo_wa_rich ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.ordelo_wa_invitation, public.ordelo_wa_subscription, public.ordelo_wa_delivery,
    public.ordelo_wa_rich_check, public.ordelo_wa_rich FROM PUBLIC, anon, authenticated, service_role;

-- No control switch (owner, 7 Dec 2026): progress is offered on every web order, Ordelo-credited (?via=wa) or
-- ordinary (S5), from the moment the code is deployed. Restaurant WhatsApp orders keep their own channel.
CREATE OR REPLACE FUNCTION public.ordelo_wa_progress_enabled(p_order_number text)
RETURNS boolean LANGUAGE sql STABLE SET search_path = public AS $$
    SELECT EXISTS (SELECT 1 FROM food_order WHERE order_number = p_order_number AND origin_channel = 'web');
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_progress_state(p_order_number text)
RETURNS jsonb LANGUAGE sql STABLE SET search_path = public AS $$
    WITH current_state AS (
        SELECT CASE
            WHEN coalesce(d.status, t.status) IN ('declined','timedout','cancelled') THEN 'cancelled'
            WHEN d.status = 'completed' THEN 'delivered'
            WHEN t.status = 'completed' THEN 'collected'
            WHEN dd.status = 'pickedup' THEN 'on_its_way'
            WHEN dd.status = 'assigned' OR d.status = 'assigned' THEN 'rider_assigned'
            WHEN t.ready_at IS NOT NULL THEN 'ready_for_collection'
            WHEN coalesce(d.pickup_time, t.pickup_time) IS NOT NULL THEN 'preparing'
            WHEN f.payment_status <> 'requires_payment' THEN 'waiting_for_restaurant'
            ELSE 'awaiting_payment'
        END AS state,
        f.action,
        coalesce(d.pickup_time, t.pickup_time) AS pickup
        FROM food_order f
        LEFT JOIN delivery_summary d USING (order_number)
        LEFT JOIN takeaway_summary t USING (order_number)
        LEFT JOIN LATERAL (
            SELECT status FROM delivery_dispatch WHERE order_number = f.order_number
              AND status IN ('assigned','pickedup','completed')
            ORDER BY dispatch_id DESC LIMIT 1
        ) dd ON true
        WHERE f.order_number = p_order_number
    )
    SELECT jsonb_strip_nulls(jsonb_build_object('state', state, 'pickup',
        CASE WHEN state IN ('preparing','rider_assigned') THEN to_char(pickup AT TIME ZONE 'Europe/London', 'HH24:MI') END,
        'collection', action = 'takeaway'))
    FROM current_state;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_issue_invitation(
    p_order_number text, p_page_hash bytea, p_invite_hash bytea
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
    IF NOT ordelo_wa_progress_enabled(p_order_number) OR NOT EXISTS (
        SELECT 1 FROM order_access_grant WHERE order_number = p_order_number
          AND kind = 'page_token' AND detail_level = 'full'
          AND secret_hash = p_page_hash AND expires_at > now()
    ) THEN RETURN false; END IF;

    PERFORM 1 FROM ordelo_wa_order WHERE order_number = p_order_number FOR UPDATE;
    IF EXISTS (
        SELECT 1 FROM ordelo_wa_subscription WHERE order_number = p_order_number
          AND stopped_at IS NULL AND expires_at > now()
    ) OR (ordelo_wa_progress_state(p_order_number)->>'state') IN ('cancelled','delivered','collected')
    THEN RETURN false; END IF;

    INSERT INTO ordelo_wa_invitation(order_number, secret_hash, expires_at)
        VALUES (p_order_number, p_invite_hash, now() + interval '10 minutes')
    ON CONFLICT (order_number) DO UPDATE SET secret_hash = EXCLUDED.secret_hash,
        expires_at = EXCLUDED.expires_at, redeemed_at = NULL;
    RETURN true;
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_redeem_invitation(p_invite_hash text, p_sender text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    target text;
    snapshot jsonb;
BEGIN
    IF p_sender IS NULL OR p_sender !~ '^[1-9][0-9]{6,14}$'
        OR p_invite_hash IS NULL OR p_invite_hash !~ '^[a-f0-9]{64}$'
    THEN RETURN NULL; END IF;
    SELECT order_number INTO target FROM ordelo_wa_invitation
        WHERE secret_hash = decode(p_invite_hash, 'hex');
    IF target IS NULL OR NOT ordelo_wa_progress_enabled(target) THEN RETURN NULL; END IF;

    PERFORM 1 FROM ordelo_wa_order WHERE order_number = target FOR UPDATE;
    snapshot := ordelo_wa_progress_state(target);
    IF snapshot->>'state' IN ('cancelled','delivered','collected') THEN RETURN NULL; END IF;
    UPDATE ordelo_wa_invitation SET redeemed_at = now()
        WHERE order_number = target AND secret_hash = decode(p_invite_hash, 'hex')
          AND redeemed_at IS NULL AND expires_at > now();
    IF NOT FOUND THEN RETURN NULL; END IF;

    UPDATE ordelo_wa_subscription SET stopped_at = now()
        WHERE order_number = target AND stopped_at IS NULL AND expires_at <= now();
    INSERT INTO ordelo_wa_subscription(order_number, destination, expires_at, staged_state)
        VALUES (target, p_sender, now() + interval '23 hours 50 minutes', snapshot)
        ON CONFLICT (order_number) WHERE stopped_at IS NULL DO NOTHING;
    IF NOT FOUND THEN RETURN NULL; END IF;
    RETURN snapshot || jsonb_build_object('order_number', target);
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_stop(p_sender text)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = public AS $$
    UPDATE ordelo_wa_subscription SET stopped_at = now()
        WHERE destination = p_sender AND stopped_at IS NULL;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_status(p_sender text, p_order_number text)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT coalesce(jsonb_agg(state ORDER BY order_number), '[]'::jsonb) FROM (
        SELECT s.order_number, ordelo_wa_progress_state(s.order_number)
            || jsonb_build_object('order_number', s.order_number)
            || coalesce((SELECT jsonb_build_object('details', r.details) FROM ordelo_wa_rich r
                         WHERE r.subscription_id = s.id), '{}'::jsonb) AS state
        FROM ordelo_wa_subscription s
        WHERE destination = p_sender AND stopped_at IS NULL AND expires_at > now()
          AND (p_order_number IS NULL OR s.order_number = p_order_number)
          AND ordelo_wa_progress_enabled(s.order_number)
        ORDER BY expires_at DESC LIMIT 5
    ) scoped;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_stage_progress(p_order_number text DEFAULT NULL)
RETURNS SETOF uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    binding record;
    snapshot jsonb;
BEGIN
    UPDATE ordelo_wa_delivery SET outcome = 'unconfirmed'
        WHERE outcome = 'attempted' AND attempted_at < now() - interval '5 minutes';

    FOR binding IN SELECT * FROM ordelo_wa_subscription s
        WHERE s.stopped_at IS NULL AND s.expires_at > now()
          AND (p_order_number IS NULL OR s.order_number = p_order_number)
          AND ordelo_wa_progress_enabled(s.order_number)
        ORDER BY s.id FOR UPDATE
    LOOP
        snapshot := ordelo_wa_progress_state(binding.order_number);
        IF snapshot IS DISTINCT FROM binding.staged_state THEN
            UPDATE ordelo_wa_delivery SET outcome = 'superseded'
                WHERE subscription_id = binding.id AND outcome = 'pending';
            UPDATE ordelo_wa_subscription SET staged_state = snapshot WHERE id = binding.id;
            INSERT INTO ordelo_wa_delivery(subscription_id, progress) VALUES (binding.id, snapshot);
        END IF;
    END LOOP;

    RETURN QUERY SELECT d.id FROM ordelo_wa_delivery d
        JOIN ordelo_wa_subscription s ON s.id = d.subscription_id
        WHERE d.outcome = 'pending' AND s.stopped_at IS NULL AND s.expires_at > now()
          AND (p_order_number IS NULL OR s.order_number = p_order_number)
          AND ordelo_wa_progress_enabled(s.order_number)
        ORDER BY d.created_at LIMIT 50;
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_claim(p_ticket uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    binding record;
    candidate record;
BEGIN
    SELECT s.* INTO binding FROM ordelo_wa_subscription s
        JOIN ordelo_wa_delivery d ON d.subscription_id = s.id
        WHERE d.id = p_ticket AND d.outcome = 'pending'
        FOR UPDATE OF s;
    IF NOT FOUND OR binding.stopped_at IS NOT NULL OR binding.expires_at <= now()
       OR NOT ordelo_wa_progress_enabled(binding.order_number)
    THEN RETURN NULL; END IF;

    SELECT progress INTO candidate FROM ordelo_wa_delivery
        WHERE id = p_ticket AND outcome = 'pending';
    IF NOT FOUND THEN RETURN NULL; END IF;
    IF candidate.progress IS DISTINCT FROM ordelo_wa_progress_state(binding.order_number) THEN
        UPDATE ordelo_wa_delivery SET outcome = 'superseded' WHERE id = p_ticket;
        RETURN NULL;
    END IF;
    IF EXISTS (SELECT 1 FROM ordelo_wa_delivery
               WHERE subscription_id = binding.id AND outcome = 'attempted') THEN RETURN NULL; END IF;
    UPDATE ordelo_wa_delivery SET outcome = 'attempted', attempted_at = now() WHERE id = p_ticket;
    RETURN candidate.progress || jsonb_build_object('order_number', binding.order_number,
        'destination', binding.destination);
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_finish(p_ticket uuid, p_accepted boolean)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = public AS $$
    UPDATE ordelo_wa_delivery SET outcome = CASE WHEN p_accepted THEN 'accepted' ELSE 'unconfirmed' END
        WHERE id = p_ticket AND outcome = 'attempted';
$$;

-- S3: whether the order page should offer "Show order details in WhatsApp" (a linked chat without details yet).
CREATE OR REPLACE FUNCTION public.ordelo_wa_rich_offer(p_order_number text)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT ordelo_wa_progress_enabled(p_order_number) AND EXISTS (
        SELECT 1 FROM ordelo_wa_subscription s
        WHERE s.order_number = p_order_number AND s.stopped_at IS NULL AND s.expires_at > now()
          AND NOT EXISTS (SELECT 1 FROM ordelo_wa_rich r WHERE r.subscription_id = s.id));
$$;

-- The order page's full grant for this order (internal; same rule as issue_invitation).
CREATE OR REPLACE FUNCTION public.ordelo_wa_full_grant(p_order_number text, p_page_hash bytea)
RETURNS boolean LANGUAGE sql STABLE SET search_path = public AS $$
    SELECT EXISTS (SELECT 1 FROM order_access_grant WHERE order_number = p_order_number
        AND kind = 'page_token' AND detail_level = 'full' AND secret_hash = p_page_hash AND expires_at > now());
$$;

-- Backend: a new code check for the linked chat. Returns the ticket the peer is woken with, or NULL.
CREATE OR REPLACE FUNCTION public.ordelo_wa_rich_start(p_order_number text, p_page_hash bytea)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    sub uuid;
    ticket uuid;
BEGIN
    IF NOT ordelo_wa_rich_offer(p_order_number) OR NOT ordelo_wa_full_grant(p_order_number, p_page_hash)
    THEN RETURN NULL; END IF;
    SELECT id INTO sub FROM ordelo_wa_subscription
        WHERE order_number = p_order_number AND stopped_at IS NULL FOR UPDATE;
    IF (SELECT count(*) FROM ordelo_wa_rich_check WHERE subscription_id = sub
        AND created_at > now() - interval '24 hours') >= 5 THEN RETURN NULL; END IF;
    INSERT INTO ordelo_wa_rich_check(subscription_id, expires_at) VALUES (sub, now() + interval '10 minutes')
        RETURNING ordelo_wa_rich_check.ticket INTO ticket;
    RETURN ticket;
END;
$$;

-- Peer, woken with a ticket: either store the hash of the code it will send, or (after a verified check) take the
-- one-time summary to send. Returns {kind, destination, order_number[, details]} or NULL.
CREATE OR REPLACE FUNCTION public.ordelo_wa_rich_claim(p_ticket uuid, p_code_hash text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    k ordelo_wa_rich_check%ROWTYPE;
    s ordelo_wa_subscription%ROWTYPE;
BEGIN
    SELECT * INTO k FROM ordelo_wa_rich_check WHERE ticket = p_ticket FOR UPDATE;
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT * INTO s FROM ordelo_wa_subscription WHERE id = k.subscription_id;
    IF s.stopped_at IS NOT NULL OR s.expires_at <= now() OR s.destination IS NULL
       OR NOT ordelo_wa_progress_enabled(s.order_number) THEN RETURN NULL; END IF;
    IF k.verified_at IS NOT NULL THEN
        IF k.summary_sent_at IS NOT NULL THEN RETURN NULL; END IF;
        UPDATE ordelo_wa_rich_check SET summary_sent_at = now() WHERE ticket = p_ticket;
        RETURN jsonb_build_object('kind', 'summary', 'destination', s.destination, 'order_number', s.order_number,
            'details', (SELECT details FROM ordelo_wa_rich WHERE subscription_id = s.id));
    END IF;
    IF k.claimed_at IS NOT NULL OR k.expires_at <= now()
       OR p_code_hash IS NULL OR p_code_hash !~ '^[a-f0-9]{64}$' THEN RETURN NULL; END IF;
    UPDATE ordelo_wa_rich_check SET code_hash = decode(p_code_hash, 'hex'), claimed_at = now(),
        expires_at = now() + interval '10 minutes' WHERE ticket = p_ticket;
    RETURN jsonb_build_object('kind', 'code', 'destination', s.destination, 'order_number', s.order_number);
END;
$$;

-- Backend: the code typed on the order page. On a match, stores the backend's details snapshot for the chat.
CREATE OR REPLACE FUNCTION public.ordelo_wa_rich_verify(p_order_number text, p_page_hash bytea, p_code_hash bytea,
    p_details jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    k ordelo_wa_rich_check%ROWTYPE;
BEGIN
    IF NOT ordelo_wa_progress_enabled(p_order_number) OR NOT ordelo_wa_full_grant(p_order_number, p_page_hash)
       OR p_details IS NULL OR jsonb_typeof(p_details) <> 'object' OR pg_column_size(p_details) > 4000
    THEN RETURN jsonb_build_object('result', 'unavailable'); END IF;
    SELECT k2.* INTO k FROM ordelo_wa_rich_check k2 JOIN ordelo_wa_subscription s ON s.id = k2.subscription_id
        WHERE s.order_number = p_order_number AND s.stopped_at IS NULL AND s.expires_at > now()
          AND k2.claimed_at IS NOT NULL AND k2.verified_at IS NULL
        ORDER BY k2.claimed_at DESC LIMIT 1 FOR UPDATE OF k2;
    IF NOT FOUND THEN RETURN jsonb_build_object('result', 'no_code'); END IF;
    IF k.expires_at <= now() THEN RETURN jsonb_build_object('result', 'expired'); END IF;
    IF k.failures >= 5 THEN RETURN jsonb_build_object('result', 'locked'); END IF;
    IF p_code_hash IS DISTINCT FROM k.code_hash THEN
        UPDATE ordelo_wa_rich_check SET failures = failures + 1 WHERE ticket = k.ticket;
        RETURN jsonb_build_object('result', 'wrong_code', 'attempts_left', greatest(0, 4 - k.failures));
    END IF;
    UPDATE ordelo_wa_rich_check SET verified_at = now() WHERE ticket = k.ticket;
    INSERT INTO ordelo_wa_rich(subscription_id, details) VALUES (k.subscription_id, p_details)
        ON CONFLICT (subscription_id) DO UPDATE SET details = EXCLUDED.details, unlocked_at = now();
    RETURN jsonb_build_object('result', 'verified', 'ticket', k.ticket);
END;
$$;

-- Retention (owner decision 7 December 2026). Daily; safe to re-run; touches only rows past their cutoff.
CREATE OR REPLACE FUNCTION public.ordelo_wa_purge()
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    n_destination int;
    n_invitation int;
    n_delivery int;
    n_rich int;
BEGIN
    UPDATE ordelo_wa_subscription SET destination = NULL
        WHERE destination IS NOT NULL
          AND least(coalesce(stopped_at, expires_at), expires_at) < now() - interval '30 days';
    GET DIAGNOSTICS n_destination = ROW_COUNT;
    DELETE FROM ordelo_wa_invitation WHERE expires_at < now() - interval '7 days';
    GET DIAGNOSTICS n_invitation = ROW_COUNT;
    DELETE FROM ordelo_wa_delivery WHERE created_at < now() - interval '90 days';
    GET DIAGNOSTICS n_delivery = ROW_COUNT;
    -- S3: details go with the chat number; checks after a day.
    DELETE FROM ordelo_wa_rich r USING ordelo_wa_subscription s WHERE s.id = r.subscription_id AND s.destination IS NULL;
    GET DIAGNOSTICS n_rich = ROW_COUNT;
    DELETE FROM ordelo_wa_rich_check WHERE created_at < now() - interval '1 day';
    RETURN jsonb_build_object('destinations_cleared', n_destination,
        'invitations_deleted', n_invitation, 'deliveries_deleted', n_delivery, 'details_deleted', n_rich);
END;
$$;

REVOKE ALL ON FUNCTION public.ordelo_wa_purge() FROM PUBLIC, anon, authenticated, service_role;
SELECT cron.schedule('job_ordelo_wa_purge', '40 3 * * *', 'SELECT public.ordelo_wa_purge()');

REVOKE ALL ON FUNCTION public.ordelo_wa_full_grant(text, bytea) FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.ordelo_wa_rich_offer(text), public.ordelo_wa_rich_start(text, bytea),
    public.ordelo_wa_rich_claim(uuid, text), public.ordelo_wa_rich_verify(text, bytea, bytea, jsonb)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.ordelo_wa_rich_offer(text), public.ordelo_wa_rich_start(text, bytea),
    public.ordelo_wa_rich_claim(uuid, text), public.ordelo_wa_rich_verify(text, bytea, bytea, jsonb) TO service_role;
REVOKE ALL ON FUNCTION public.ordelo_wa_progress_enabled(text), public.ordelo_wa_progress_state(text),
    public.ordelo_wa_issue_invitation(text, bytea, bytea), public.ordelo_wa_redeem_invitation(text, text),
    public.ordelo_wa_stop(text), public.ordelo_wa_status(text, text), public.ordelo_wa_stage_progress(text),
    public.ordelo_wa_claim(uuid), public.ordelo_wa_finish(uuid, boolean) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_progress_enabled(text),
    public.ordelo_wa_issue_invitation(text, bytea, bytea), public.ordelo_wa_redeem_invitation(text, text),
    public.ordelo_wa_stop(text), public.ordelo_wa_status(text, text), public.ordelo_wa_stage_progress(text),
    public.ordelo_wa_claim(uuid), public.ordelo_wa_finish(uuid, boolean) TO service_role;
