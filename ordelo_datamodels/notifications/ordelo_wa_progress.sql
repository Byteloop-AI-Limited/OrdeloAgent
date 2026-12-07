-- =============================================================================================
-- ordelo_datamodels/notifications/ordelo_wa_progress.sql
-- Ordelo WhatsApp progress: one-time invitations, order-scoped chat subscriptions, a peer-only delivery queue, retention.
-- =============================================================================================
-- LIVE CHECK    Matches live as of 7 Dec 2026 (all applies guarded by a live diff): S4 progress; W2 retention; S5 ordinary
--                 web-order opt-in (order_number FKs -> food_order); control switches removed (progress_enabled has no
--                 config switch); S3 rich details; milestones (accepted,
--                 looking_for_rider, rider, rider_changed, cancellation reason/payment; claim sends the newest) 7 Dec
--                 (migrations/ordelo_wa_progress_milestones_pre/post.sql). ordelo_config rows
--                 ORDELO_WA_PROGRESS_MODE / _WEB_OPTIN_MODE are no longer read (docs/to-do.md).
-- OBJECTS       table  ordelo_wa_invitation    one row per order: hashed one-use invitation, 10-minute lifetime.
--               table  ordelo_wa_subscription  order -> chat (destination); one active per order; 23 h 50 m window.
--               table  ordelo_wa_delivery      peer-only queue: pending -> attempted -> accepted | unconfirmed, or superseded.
--               table  ordelo_wa_rich_check    S3: one code check per 'Show order details in WhatsApp' press (ticket, code hash).
--               table  ordelo_wa_rich          S3: a chat's unlocked details (items, total, restaurant, phone), backend snapshot.
--               table  ordelo_wa_private       ADR-0027: proof per binding for the full order-page link and the handover
--                                              code (source grant, link sent, dispatch whose code was released).
--               alter  ordelo_wa_rich_check.page_grant_id (the full grant that started the check).
--               alter  order_access_grant.source_grant_id, subscription_id (lineage of a chat-issued full grant).
--               trig   ordelo_wa_subscription_expire_chat_grants: a stopped or purged binding expires its chat grants.
--               alter  ordelo_wa_subscription.destination DROP NOT NULL (NULL once purged).
--               alter  ordelo_wa_invitation / ordelo_wa_subscription order_number FK -> food_order (was ordelo_wa_order; S5).
--               fn     ordelo_wa_progress_enabled(text) -> boolean   true for every web order (no switch, owner 7 Dec).
--               fn     ordelo_wa_progress_state(text) -> jsonb       latest milestone from committed order facts: state,
--                                              pickup, collection, rider (current dispatch), rider_changed, reason, payment.
--               fn     ordelo_wa_issue_invitation(text, bytea, bytea) -> boolean
--               fn     ordelo_wa_redeem_invitation(text, text) -> jsonb
--               fn     ordelo_wa_stop(text) -> void
--               fn     ordelo_wa_status(text, text) -> jsonb
--               fn     ordelo_wa_stage_progress(text) -> setof uuid    tickets for pending deliveries.
--               fn     ordelo_wa_claim(uuid) -> jsonb                   one claim per ticket.
--               fn     ordelo_wa_finish(uuid, boolean) -> void
--               fn     ordelo_wa_rich_offer(text) -> boolean           a live binding without private-access proof yet.
--               fn     ordelo_wa_rich_start(text, bytea, boolean) -> uuid  backend: a check bound to the starting grant;
--                                              true = private link and handover code (false: summary only).
--               fn     ordelo_wa_rich_claim(uuid, text) -> jsonb       S3 peer: store the code hash, or take the one-time summary.
--               fn     ordelo_wa_rich_verify(text, bytea, bytea, jsonb) -> jsonb  backend: the typed code; summary + proof.
--               fn     ordelo_wa_private_link_claim(uuid, text) -> jsonb  peer: mint the chat's full page grant, once.
--               fn     ordelo_wa_handover_claim(uuid) -> jsonb         peer: the handover code, once per current dispatch.
--               fn     ordelo_wa_full_grant(text, bytea) -> boolean    internal (checkout full grants only).
--               fn     ordelo_wa_full_grant_id(text, bytea) -> bigint  internal.
--               fn     ordelo_wa_expire_chat_grants() -> trigger       internal.
--               fn     ordelo_wa_purge() -> jsonb                       retention, daily.
-- REQUIRES      ordering/ordelo_wa_order.sql, food_order, order_item, order_access_grant, delivery_summary,
--                 takeaway_summary, delivery_dispatch, order_customer_event, web_payment_release, ordelo_config, order_has_test_item(), pg_cron.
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
--               milestones: awaiting_payment -> waiting_for_restaurant -> accepted -> preparing (collection) |
--                 looking_for_rider -> rider_assigned (per dispatch) -> on_its_way -> delivered; ready_for_collection ->
--                 collected; cancelled (reason no_rider | not_answered | restaurant_declined; payment release_pending |
--                 refund_pending | released | refunded, paid orders only). An unpaid draft stays silent.
--               delivery: pending -> superseded | attempted -> accepted | unconfirmed (attempted > 5 min) -> purged after 90 days.
--               rich check: started -> claimed (code sent) -> verified (details stored, summary sent once) | expired | locked
--                 (5 wrong codes); 5 checks a day per chat; purged after 1 day. Details: deleted with the chat number (30 days).
--               private proof: verified -> link sent (once) -> handover code sent per current dispatch (assigned or picked
--                 up, summary 'assigned', delivery only); deleted with the chat number. Chat-issued grant: expires at the
--                 earlier of the source grant and the binding, or at once on STOP, replacement or purge.
-- CALLED BY     OrdeloAgent utils_common/ordelo_wa/progress.py: available() -> ordelo_wa_progress_enabled;
--                 invite() -> ordelo_wa_issue_invitation; wake_pending() -> ordelo_wa_stage_progress
--                 (from watomation/routers/sweep_hooks.py customer_outbox_sweep).
--               restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/progress.py: Progress.reply() -> ordelo_wa_stop,
--                 ordelo_wa_redeem_invitation, ordelo_wa_status; Progress.deliver() -> ordelo_wa_claim, ordelo_wa_finish.
--               S3: utils_common/ordelo_wa/progress.py details_offered() -> ordelo_wa_rich_offer, details_start() ->
--                 ordelo_wa_rich_start, details_verify() -> ordelo_wa_rich_verify; restaurant-agents progress.py
--                 Progress.details(ticket) -> ordelo_wa_rich_claim (POST /details-wake), then
--                 ordelo_wa_private_link_claim and ordelo_wa_handover_claim; Progress.deliver(ticket) ->
--                 ordelo_wa_handover_claim after each progress send (the rider-assigned wake).
--               utils_common/web_ordering/order_access.py verify() reads source_grant_id (chat_issued).
--               ordelo_wa_purge: pg_cron 'job_ordelo_wa_purge' only, no Python caller.
-- PYTHON MODEL  none
-- SECURITY      RLS on, no policies. Tables revoked from PUBLIC, anon, authenticated and service_role: queue and
--                 destination are reachable only through the SECURITY DEFINER RPCs. RPCs execute: service_role only.
--                 ordelo_wa_purge: no role but the owner (pg_cron). The random delivery ticket is an operation-specific claim.
-- TESTS         tests/sql/test_ordelo_wa_sql.py (grant fence, retention, scope, repair, STOP, S5 opt-in, rich details,
--                 private link and handover code,
--                 no credit for ordinary orders, upgrade from the live S4 shape: tests/sql/fixtures/ordelo_wa_progress_s4.sql)
--               tests/watomation/routers/test_sweep_hooks.py (both queues isolated)
-- GOTCHAS       Unsigned webhook sender is a claim. Ambiguous provider attempts are never repeated.
--                 A purged destination is NULL; stop, status and claim never match it.
--                 One active chat per order and 10-minute invitations (owner, 7 Dec); restaurant WhatsApp orders are excluded.
--                 The backend's direct Postgres role owns these objects; only its code keeps it off the claim path.
-- SEE ALSO      ordering/ordelo_wa_order.sql; admin_dashboard/ordelo_wa_sales.sql; docs/ordelo-wa-operations.md;
--                 ordering/ordelo_wa_entry.sql; plans/ordelo-whatsapp-aggregator/README.md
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

-- Private order access (owner, ADR-0027): a check is bound to the full page grant that started it; a verified check
-- records explicit proof for the full order-page link and the delivery handover code (ordelo_wa_private). Chat-issued
-- page grants carry their lineage (source grant, subscription) and expire with the binding (trigger below).
ALTER TABLE public.ordelo_wa_rich_check ADD COLUMN IF NOT EXISTS page_grant_id bigint
    REFERENCES public.order_access_grant (id) ON DELETE CASCADE;
-- Only a check started for the expanded purpose grants the new privileges; a summary-only check (an older order
-- page) keeps its original meaning.
ALTER TABLE public.ordelo_wa_rich_check ADD COLUMN IF NOT EXISTS private boolean NOT NULL DEFAULT false;
ALTER TABLE public.order_access_grant ADD COLUMN IF NOT EXISTS source_grant_id bigint
    REFERENCES public.order_access_grant (id) ON DELETE CASCADE;
ALTER TABLE public.order_access_grant ADD COLUMN IF NOT EXISTS subscription_id uuid
    REFERENCES public.ordelo_wa_subscription (id) ON DELETE CASCADE;
CREATE INDEX IF NOT EXISTS order_access_grant_subscription
    ON public.order_access_grant (subscription_id) WHERE subscription_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS public.ordelo_wa_private (
    subscription_id uuid PRIMARY KEY REFERENCES public.ordelo_wa_subscription ON DELETE CASCADE,
    ticket uuid NOT NULL UNIQUE,      -- the verified check's wake ticket (checks are purged after a day; no FK)
    page_grant_id bigint NOT NULL REFERENCES public.order_access_grant (id) ON DELETE CASCADE,
    proved_at timestamptz NOT NULL DEFAULT now(),
    link_sent_at timestamptz,
    code_dispatch_id bigint,          -- the dispatch whose handover code was released; never the code itself
    code_sent_at timestamptz
);

ALTER TABLE public.ordelo_wa_invitation ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ordelo_wa_subscription ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ordelo_wa_delivery ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ordelo_wa_rich_check ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ordelo_wa_rich ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ordelo_wa_private ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.ordelo_wa_invitation, public.ordelo_wa_subscription, public.ordelo_wa_delivery,
    public.ordelo_wa_rich_check, public.ordelo_wa_rich, public.ordelo_wa_private
    FROM PUBLIC, anon, authenticated, service_role;

-- No control switch (owner, 7 Dec 2026): progress is offered on every web order, Ordelo-credited (?via=wa) or
-- ordinary (S5), from the moment the code is deployed. Restaurant WhatsApp orders keep their own channel.
CREATE OR REPLACE FUNCTION public.ordelo_wa_progress_enabled(p_order_number text)
RETURNS boolean LANGUAGE sql STABLE SET search_path = public AS $$
    SELECT EXISTS (SELECT 1 FROM food_order WHERE order_number = p_order_number AND origin_channel = 'web');
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_progress_state(p_order_number text)
RETURNS jsonb LANGUAGE sql STABLE SET search_path = public AS $$
    -- Latest accurate customer milestone from committed facts only (plans/ordelo-wa-conversation/order-updates.md).
    -- Release needs a completed release job or release evidence, never the cancel attempt; capture needs its event.
    -- 'rider' (current dispatch) makes a reassignment a new snapshot even when the gap was never staged.
    WITH facts AS (
        SELECT f.action, f.payment_status IS DISTINCT FROM 'requires_payment' AS authorised,
               d.status AS d_status, t.status AS t_status, t.ready_at,
               coalesce(d.restaurant_confirmation_status, t.restaurant_confirmation_status) AS confirmation,
               coalesce(d.pickup_time, t.pickup_time) AS pickup,
               d.redispatch_dtts IS NOT NULL AS redispatched,
               dd.dispatch_id, dd.status AS dd_status,
               r.order_number IS NOT NULL AS release_job,
               (r.completed_at IS NOT NULL OR ev.released) AS released,
               coalesce(ev.captured, false) AS captured,
               coalesce(ev.no_rider, false) AS no_rider_event,
               coalesce(ev.declined, false) AS declined_event
        FROM food_order f
        LEFT JOIN delivery_summary d USING (order_number)
        LEFT JOIN takeaway_summary t USING (order_number)
        LEFT JOIN web_payment_release r USING (order_number)
        LEFT JOIN LATERAL (
            SELECT dispatch_id, status FROM delivery_dispatch WHERE order_number = f.order_number
              AND status IN ('assigned','pickedup','completed')
            ORDER BY dispatch_id DESC LIMIT 1
        ) dd ON true
        LEFT JOIN LATERAL (
            SELECT bool_or(e.event_type = 'payment_released' OR e.data->'payload'->>'payment_cancelled' = 'true') AS released,
                   bool_or(e.event_type = 'payment_captured') AS captured,
                   bool_or(e.event_type = 'no_rider_found') AS no_rider,
                   bool_or(e.event_type = 'restaurant_declined') AS declined
            FROM order_customer_event e WHERE e.order_number = f.order_number
              AND e.event_type IN ('payment_released','payment_captured','no_rider_found','restaurant_declined')
        ) ev ON true
        WHERE f.order_number = p_order_number
    ), current_state AS (
        SELECT *, CASE
            WHEN coalesce(d_status, t_status) IN ('declined','timedout','cancelled')
              OR (authorised AND (release_job OR no_rider_event OR declined_event)) THEN 'cancelled'
            WHEN d_status = 'completed' THEN 'delivered'
            WHEN t_status = 'completed' THEN 'collected'
            WHEN dd_status = 'pickedup' THEN 'on_its_way'
            WHEN dd_status = 'assigned' OR d_status = 'assigned' THEN 'rider_assigned'
            WHEN ready_at IS NOT NULL THEN 'ready_for_collection'
            WHEN pickup IS NOT NULL AND action = 'delivery' THEN 'looking_for_rider'
            WHEN pickup IS NOT NULL THEN 'preparing'
            WHEN confirmation IN ('restaurant_accept','auto_accept','restaurant_pickuptime_adjusted') THEN 'accepted'
            WHEN authorised THEN 'waiting_for_restaurant'
            ELSE 'awaiting_payment'
        END AS state
        FROM facts
    )
    SELECT jsonb_strip_nulls(jsonb_build_object('state', state, 'pickup',
        CASE WHEN state IN ('preparing','looking_for_rider','rider_assigned')
             THEN to_char(pickup AT TIME ZONE 'Europe/London', 'HH24:MI') END,
        'collection', action = 'takeaway',
        'rider', CASE WHEN state = 'rider_assigned' THEN dispatch_id END,
        'rider_changed', CASE WHEN state IN ('looking_for_rider','rider_assigned') AND redispatched THEN true END,
        'reason', CASE WHEN state = 'cancelled' THEN CASE
            WHEN d_status = 'timedout' OR no_rider_event THEN 'no_rider'
            WHEN confirmation = 'auto_decline' THEN 'not_answered'
            WHEN coalesce(d_status, t_status) = 'declined' OR declined_event THEN 'restaurant_declined' END END,
        'payment', CASE WHEN state = 'cancelled' AND authorised THEN CASE
            WHEN released AND captured THEN 'refunded' WHEN released THEN 'released'
            WHEN captured THEN 'refund_pending' ELSE 'release_pending' END END))
    FROM current_state;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_issue_invitation(
    p_order_number text, p_page_hash bytea, p_invite_hash bytea
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
    IF NOT ordelo_wa_progress_enabled(p_order_number) OR NOT ordelo_wa_full_grant(p_order_number, p_page_hash)
    THEN RETURN false; END IF;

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
    current jsonb;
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
    IF EXISTS (SELECT 1 FROM ordelo_wa_delivery
               WHERE subscription_id = binding.id AND outcome = 'attempted') THEN RETURN NULL; END IF;
    current := ordelo_wa_progress_state(binding.order_number);
    IF candidate.progress IS DISTINCT FROM current THEN
        -- The order moved on after staging (a missed or late wake): send the newest milestone on this ticket,
        -- unless it is what this chat was last staged (another pending ticket already carries it).
        IF current IS NOT DISTINCT FROM binding.staged_state OR current IS NULL THEN
            UPDATE ordelo_wa_delivery SET outcome = 'superseded' WHERE id = p_ticket;
            RETURN NULL;
        END IF;
        UPDATE ordelo_wa_delivery SET outcome = 'superseded'
            WHERE subscription_id = binding.id AND outcome = 'pending' AND id <> p_ticket;
        UPDATE ordelo_wa_subscription SET staged_state = current WHERE id = binding.id;
        UPDATE ordelo_wa_delivery SET progress = current WHERE id = p_ticket;
        candidate.progress := current;
    END IF;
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

-- The order page's full grant for this order, issued at checkout (internal). A chat-issued grant (source_grant_id set)
-- never counts: it cannot start a chat check or an invitation, so it never extends its own proof or lifetime.
CREATE OR REPLACE FUNCTION public.ordelo_wa_full_grant_id(p_order_number text, p_page_hash bytea)
RETURNS bigint LANGUAGE sql STABLE SET search_path = public AS $$
    SELECT id FROM order_access_grant WHERE order_number = p_order_number
        AND kind = 'page_token' AND detail_level = 'full' AND secret_hash = p_page_hash AND expires_at > now()
        AND source_grant_id IS NULL;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_full_grant(p_order_number text, p_page_hash bytea)
RETURNS boolean LANGUAGE sql STABLE SET search_path = public AS $$
    SELECT ordelo_wa_full_grant_id(p_order_number, p_page_hash) IS NOT NULL;
$$;

-- Whether the order page offers the chat check: a live binding without private-access proof yet. A legacy summary
-- (ordelo_wa_rich) alone does not count, so it leaves the offer available. No order-state rule: a terminal order with
-- a live binding can still receive its full link (the handover code has its own rule).
CREATE OR REPLACE FUNCTION public.ordelo_wa_rich_offer(p_order_number text)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT ordelo_wa_progress_enabled(p_order_number) AND EXISTS (
        SELECT 1 FROM ordelo_wa_subscription s
        WHERE s.order_number = p_order_number AND s.stopped_at IS NULL AND s.expires_at > now()
          AND s.destination IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM ordelo_wa_private p WHERE p.subscription_id = s.id));
$$;

-- Backend: a new code check for the linked chat, bound to the starting full grant. p_private: the expanded purpose
-- (private link and handover code); an older backend's two-argument call stays summary-only. Returns the wake
-- ticket, or NULL. One signature only (the backend calls it by direct SQL, so overloads would be ambiguous).
DROP FUNCTION IF EXISTS public.ordelo_wa_rich_start(text, bytea);
CREATE OR REPLACE FUNCTION public.ordelo_wa_rich_start(p_order_number text, p_page_hash bytea,
    p_private boolean DEFAULT false)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    sub uuid;
    grant_id bigint;
    ticket uuid;
BEGIN
    grant_id := ordelo_wa_full_grant_id(p_order_number, p_page_hash);
    IF grant_id IS NULL OR NOT ordelo_wa_rich_offer(p_order_number) THEN RETURN NULL; END IF;
    SELECT id INTO sub FROM ordelo_wa_subscription
        WHERE order_number = p_order_number AND stopped_at IS NULL FOR UPDATE;
    IF (SELECT count(*) FROM ordelo_wa_rich_check WHERE subscription_id = sub
        AND created_at > now() - interval '24 hours') >= 5 THEN RETURN NULL; END IF;
    INSERT INTO ordelo_wa_rich_check(subscription_id, expires_at, page_grant_id, private)
        VALUES (sub, now() + interval '10 minutes', grant_id, coalesce(p_private, false))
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
    -- the starting grant must still be valid when the code goes out
    IF k.page_grant_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM order_access_grant WHERE id = k.page_grant_id AND expires_at > now()) THEN RETURN NULL; END IF;
    UPDATE ordelo_wa_rich_check SET code_hash = decode(p_code_hash, 'hex'), claimed_at = now(),
        expires_at = now() + interval '10 minutes' WHERE ticket = p_ticket;
    RETURN jsonb_build_object('kind', 'code', 'destination', s.destination, 'order_number', s.order_number);
END;
$$;

-- Backend: the code typed on the order page, checked against the challenge that this same full grant started.
-- On a match, in one transaction: the check is consumed, the details snapshot stored (summary), and explicit proof
-- for the full order-page link and the handover code recorded (ordelo_wa_private).
CREATE OR REPLACE FUNCTION public.ordelo_wa_rich_verify(p_order_number text, p_page_hash bytea, p_code_hash bytea,
    p_details jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    k ordelo_wa_rich_check%ROWTYPE;
    grant_id bigint;
BEGIN
    grant_id := ordelo_wa_full_grant_id(p_order_number, p_page_hash);
    IF NOT ordelo_wa_progress_enabled(p_order_number) OR grant_id IS NULL
       OR p_details IS NULL OR jsonb_typeof(p_details) <> 'object' OR pg_column_size(p_details) > 4000
    THEN RETURN jsonb_build_object('result', 'unavailable'); END IF;
    SELECT k2.* INTO k FROM ordelo_wa_rich_check k2 JOIN ordelo_wa_subscription s ON s.id = k2.subscription_id
        WHERE s.order_number = p_order_number AND s.stopped_at IS NULL AND s.expires_at > now()
          AND s.destination IS NOT NULL
          AND k2.page_grant_id = grant_id AND k2.claimed_at IS NOT NULL AND k2.verified_at IS NULL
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
    IF k.private THEN
        INSERT INTO ordelo_wa_private(subscription_id, ticket, page_grant_id)
            VALUES (k.subscription_id, k.ticket, grant_id)
            ON CONFLICT (subscription_id) DO NOTHING;
    END IF;
    RETURN jsonb_build_object('result', 'verified', 'ticket', k.ticket);
END;
$$;

-- Peer, after a verified check (same wake ticket): mint the chat-issued full page grant from the hash of a token the
-- peer generated, once. The raw token never reaches the database or the backend. Expiry: the earlier of the source
-- grant and the binding; the binding trigger below expires it on STOP, replacement or purge.
-- Returns {kind:'link', destination, order_number} or NULL.
CREATE OR REPLACE FUNCTION public.ordelo_wa_private_link_claim(p_ticket uuid, p_token_hash text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    p ordelo_wa_private%ROWTYPE;
    s ordelo_wa_subscription%ROWTYPE;
    g order_access_grant%ROWTYPE;
BEGIN
    IF p_ticket IS NULL OR p_token_hash IS NULL OR p_token_hash !~ '^[a-f0-9]{64}$' THEN RETURN NULL; END IF;
    SELECT * INTO p FROM ordelo_wa_private WHERE ticket = p_ticket FOR UPDATE;
    IF NOT FOUND OR p.link_sent_at IS NOT NULL THEN RETURN NULL; END IF;
    SELECT * INTO s FROM ordelo_wa_subscription WHERE id = p.subscription_id;
    IF s.stopped_at IS NOT NULL OR s.expires_at <= now() OR s.destination IS NULL
       OR NOT ordelo_wa_progress_enabled(s.order_number) THEN RETURN NULL; END IF;
    SELECT * INTO g FROM order_access_grant WHERE id = p.page_grant_id AND expires_at > now()
        AND source_grant_id IS NULL AND order_number = s.order_number;
    IF NOT FOUND THEN RETURN NULL; END IF;
    INSERT INTO order_access_grant(order_number, kind, secret_hash, detail_level, expires_at, source_grant_id,
                                   subscription_id)
        VALUES (s.order_number, 'page_token', decode(p_token_hash, 'hex'), 'full', least(g.expires_at, s.expires_at),
                g.id, s.id);
    UPDATE ordelo_wa_private SET link_sent_at = now() WHERE subscription_id = p.subscription_id;
    RETURN jsonb_build_object('kind', 'link', 'destination', s.destination, 'order_number', s.order_number);
END;
$$;

-- Peer: release the delivery handover code for the CURRENT dispatch, at most once per dispatch. Reached from the
-- details wake (proof ticket) and after an order-progress send (delivery ticket); both converge on the proof row lock.
-- Eligible only with live proof (binding active, source grant valid), a delivery order whose summary is 'assigned'
-- and an assigned or picked-up dispatch (the latest such). The code is read here and never stored.
-- Returns {kind:'handover', destination, order_number, code} or NULL.
CREATE OR REPLACE FUNCTION public.ordelo_wa_handover_claim(p_ticket uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    p ordelo_wa_private%ROWTYPE;
    s ordelo_wa_subscription%ROWTYPE;
    d record;
    code integer;
BEGIN
    IF p_ticket IS NULL THEN RETURN NULL; END IF;
    SELECT pr.* INTO p FROM ordelo_wa_private pr
        WHERE pr.ticket = p_ticket
           OR pr.subscription_id = (SELECT dl.subscription_id FROM ordelo_wa_delivery dl
                                    WHERE dl.id = p_ticket AND dl.outcome IN ('attempted', 'accepted', 'unconfirmed'))
        FOR UPDATE OF pr;
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT * INTO s FROM ordelo_wa_subscription WHERE id = p.subscription_id;
    IF s.stopped_at IS NOT NULL OR s.expires_at <= now() OR s.destination IS NULL
       OR NOT ordelo_wa_progress_enabled(s.order_number) THEN RETURN NULL; END IF;
    IF NOT EXISTS (SELECT 1 FROM order_access_grant WHERE id = p.page_grant_id AND expires_at > now()) THEN
        RETURN NULL;
    END IF;
    -- Each rider offer is its own row: the current assignment is the latest assigned or picked-up one. A redispatch
    -- reopens the summary (status 'unassigned'), so the summary check below rejects a stale assignment.
    SELECT dd.dispatch_id, dd.status INTO d FROM delivery_dispatch dd
        WHERE dd.order_number = s.order_number AND dd.status IN ('assigned', 'pickedup')
        ORDER BY dd.dispatch_id DESC LIMIT 1;
    IF NOT FOUND OR p.code_dispatch_id IS NOT DISTINCT FROM d.dispatch_id THEN RETURN NULL; END IF;
    SELECT ds.cust_confirmation_code INTO code FROM delivery_summary ds JOIN food_order f USING (order_number)
        WHERE ds.order_number = s.order_number AND ds.status = 'assigned' AND f.action = 'delivery';
    IF code IS NULL THEN RETURN NULL; END IF;
    UPDATE ordelo_wa_private SET code_dispatch_id = d.dispatch_id, code_sent_at = now()
        WHERE subscription_id = p.subscription_id;
    RETURN jsonb_build_object('kind', 'handover', 'destination', s.destination, 'order_number', s.order_number,
        'code', code::text);
END;
$$;

-- A chat-issued page grant lives only as long as its binding: STOP, replacement (the old binding is stopped first)
-- and the retention purge (destination cleared) all expire it, whichever code path writes the subscription.
CREATE OR REPLACE FUNCTION public.ordelo_wa_expire_chat_grants()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
    UPDATE order_access_grant SET expires_at = now()
        WHERE subscription_id = NEW.id AND expires_at > now();
    RETURN NULL;
END;
$$;
DROP TRIGGER IF EXISTS ordelo_wa_subscription_expire_chat_grants ON public.ordelo_wa_subscription;
CREATE TRIGGER ordelo_wa_subscription_expire_chat_grants
    AFTER UPDATE OF stopped_at, destination ON public.ordelo_wa_subscription
    FOR EACH ROW WHEN (NEW.stopped_at IS NOT NULL OR NEW.destination IS NULL)
    EXECUTE FUNCTION public.ordelo_wa_expire_chat_grants();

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
    DELETE FROM ordelo_wa_private p USING ordelo_wa_subscription s
        WHERE s.id = p.subscription_id AND s.destination IS NULL;
    DELETE FROM ordelo_wa_rich_check WHERE created_at < now() - interval '1 day';
    RETURN jsonb_build_object('destinations_cleared', n_destination,
        'invitations_deleted', n_invitation, 'deliveries_deleted', n_delivery, 'details_deleted', n_rich);
END;
$$;

REVOKE ALL ON FUNCTION public.ordelo_wa_purge() FROM PUBLIC, anon, authenticated, service_role;
SELECT cron.schedule('job_ordelo_wa_purge', '40 3 * * *', 'SELECT public.ordelo_wa_purge()');

REVOKE ALL ON FUNCTION public.ordelo_wa_full_grant(text, bytea), public.ordelo_wa_full_grant_id(text, bytea),
    public.ordelo_wa_expire_chat_grants() FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.ordelo_wa_private_link_claim(uuid, text), public.ordelo_wa_handover_claim(uuid)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.ordelo_wa_private_link_claim(uuid, text), public.ordelo_wa_handover_claim(uuid)
    TO service_role;
REVOKE ALL ON FUNCTION public.ordelo_wa_rich_offer(text), public.ordelo_wa_rich_start(text, bytea, boolean),
    public.ordelo_wa_rich_claim(uuid, text), public.ordelo_wa_rich_verify(text, bytea, bytea, jsonb)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.ordelo_wa_rich_offer(text), public.ordelo_wa_rich_start(text, bytea, boolean),
    public.ordelo_wa_rich_claim(uuid, text), public.ordelo_wa_rich_verify(text, bytea, bytea, jsonb) TO service_role;
REVOKE ALL ON FUNCTION public.ordelo_wa_progress_enabled(text), public.ordelo_wa_progress_state(text),
    public.ordelo_wa_issue_invitation(text, bytea, bytea), public.ordelo_wa_redeem_invitation(text, text),
    public.ordelo_wa_stop(text), public.ordelo_wa_status(text, text), public.ordelo_wa_stage_progress(text),
    public.ordelo_wa_claim(uuid), public.ordelo_wa_finish(uuid, boolean) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_progress_enabled(text),
    public.ordelo_wa_issue_invitation(text, bytea, bytea), public.ordelo_wa_redeem_invitation(text, text),
    public.ordelo_wa_stop(text), public.ordelo_wa_status(text, text), public.ordelo_wa_stage_progress(text),
    public.ordelo_wa_claim(uuid), public.ordelo_wa_finish(uuid, boolean) TO service_role;
