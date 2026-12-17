-- =============================================================================================
-- ordelo_datamodels/notifications/ordelo_wa_progress.sql
-- Ordelo WhatsApp progress: one-time invitations, order-scoped chat subscriptions, a peer-only order-event queue, retention.
-- =============================================================================================
-- LIVE CHECK    Progress, retention and rich details matched live on 7 Dec 2026. ADR-0029 queue and chat links:
--                 SQL applied live 7 Dec 2026 22:4x UTC (ADR-0029 cutover), with migrations/ordelo_wa_order_event_cleanup.sql.
--               8 Dec 2026: ordelo_wa_order_event_claim 'town' key applied live.
--               8 Dec 2026 (P2): ordelo_wa_redeem_invitation 'receipt' key in the repo, NOT yet applied live; apply
--                 notifications/ordelo_wa_receipt.sql first (redeem calls ordelo_wa_receipt_take).
--               14 Dec 2026: unpaid claim/status guard and order-start keys (previous_thread_id, customer_name) applied
--                 live ~18:05 UTC (ordelo_wa_status and ordelo_wa_order_event_claim only).
--               16 Dec 2026: claim restaurant_name and restaurant_phone keys in repo, not yet applied live.
--               8 Dec 2026 (P4): ordelo_wa_progress_state and ordelo_wa_status read order_progress(); NOT yet applied
--                 live. Apply notifications/order_progress.sql first and run its cutover guard (0 rows).
-- OBJECTS       table  ordelo_wa_invitation    one row per order: hashed one-use invitation, 10-minute lifetime.
--               table  ordelo_wa_subscription  order -> chat (destination); one active per order; 23 h 50 m window.
--               table  ordelo_wa_order_event   versioned milestones and customer events for an explicit chat thread.
--               alter  ordelo_wa_subscription.event_version, sent_state; legacy chat_thread_id columns remain nullable.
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
--               fn     ordelo_wa_progress_state(text) -> jsonb       order_progress(n)->'milestone' (P4 adapter): state,
--                                              pickup, collection, rider (current dispatch), rider_changed, reason, payment.
--               fn     ordelo_wa_issue_invitation(text, bytea, bytea) -> boolean
--               fn     ordelo_wa_redeem_invitation(text, text, text) -> jsonb   milestone + order_number; a paid
--                                              order adds 'receipt' (ordelo_wa_receipt_take payload, once per order).
--               fn     ordelo_wa_stop(text) -> void
--               fn     ordelo_wa_stop_order(text, text) -> jsonb  stop one order and supersede pending tickets.
--               fn     ordelo_wa_effective_milestone(uuid) -> jsonb  frozen final progress for a binding.
--               fn     ordelo_wa_status(text, text) -> jsonb          sender-scoped non-unpaid milestone, optional timing and rich details.
--               fn     ordelo_wa_stage_order_events(text) -> setof uuid    up to 50 current pending tickets.
--               fn     ordelo_wa_order_event_claim(uuid) -> jsonb  claimed, superseded, dropped, no_chat or missing;
--                   claimed includes town, previous_thread_id, customer_name, restaurant_name and restaurant_phone (nullable).
--               fn     ordelo_wa_order_event_finish(uuid, boolean) -> void
--               fn     ordelo_wa_rich_offer(text) -> boolean           a live binding without private-access proof yet.
--               fn     ordelo_wa_rich_start(text, bytea, boolean) -> uuid  backend: a check bound to the starting grant;
--                                              true = private link and handover code (false: summary only).
--               fn     ordelo_wa_rich_claim(uuid, text) -> jsonb       S3 peer: store the code hash, or take the one-time summary.
--               fn     ordelo_wa_rich_verify(text, bytea, bytea, jsonb) -> jsonb  backend: the typed code; summary + proof.
--               fn     ordelo_wa_private_link_claim(uuid, text) -> jsonb  peer: mint the chat's full page grant, once.
--               fn     ordelo_wa_handover_claim(uuid, text) -> jsonb   peer: expected dispatch, or deferred late claim.
--               alter  ordelo_wa_subscription.source, share_delivery_code, code_dispatch_id, final_milestone.
--               fn     ordelo_wa_full_grant(text, bytea) -> boolean    internal (checkout full grants only).
--               fn     ordelo_wa_full_grant_id(text, bytea) -> bigint  internal.
--               fn     ordelo_wa_expire_chat_grants() -> trigger       internal.
--               fn     ordelo_wa_purge() -> jsonb                       retention, daily.
-- REQUIRES      ordering/ordelo_wa_order.sql, food_order, order_item, order_access_grant, delivery_summary,
--                 takeaway_summary, delivery_dispatch, order_customer_event, web_payment_release, ordelo_config, order_has_test_item(), thread, pg_cron,
--                 ordering/web_session_meta.sql and web_order_request (claim 'town'), core/customer_master.sql (claim name),
--                 agent_threads/ordelo_wa_threads.sql (destination and current thread),
--                 notifications/ordelo_wa_receipt.sql (redeem -> ordelo_wa_receipt_take; apply that file first),
--                 notifications/order_progress.sql (ordelo_wa_progress_state, ordelo_wa_status; apply that file first),
--                 core/restaurant_master.sql (status public_phone; claim restaurant name and phone).
-- HOW TO RUN    Supabase SQL editor, whole file, one transaction. Idempotent (IF NOT EXISTS, CREATE OR REPLACE,
--                 DROP NOT NULL is a no-op when already nullable, cron.schedule with an existing name updates in place).
-- SIDE EFFECTS  Schedules pg_cron 'job_ordelo_wa_purge' (40 3 * * * UTC). The purge clears destination 30 days after
--                 stop or expiry, deletes invitations 7 days after expiry (used ones also expire 10 minutes after issue),
--                 and deletes order-event rows older than 90 days. It never touches ordelo_wa_order (Sales credit).
-- HOW IT FITS   Credited (?via=wa) orders and ordinary web orders (S5) follow the same path;
--                 opting in never writes ordelo_wa_order, so Sales credit is unchanged.
--               Order page -> invite() issues an invitation; the chat's one Send -> peer redeem_invitation binds the chat.
--                 job_customer_outbox_sweep -> /customer-hooks/outbox-sweep -> wake_pending() POSTs /order-event-wake.
--                 Pending replacements carry events forward. The latest ticket claims the current milestone and
--                 determines whether a WhatsApp update is due. The peer updates the graph and finishes the ticket.
--               An unpaid event claim resolves only the active thread; no active chat drops the ticket without changing
--               subscription state. Other event claims and proof claims use ordelo_wa_thread_for_destination.
--               The legacy chat_thread_id fields and the invitation RPC argument are pending cleanup.
-- LIFECYCLE     invitation: issued -> redeemed | expired -> purged after 7 days.
--               subscription: active -> stopped | expired -> destination cleared after 30 days (row kept).
--                 Entry-linked code sharing requires an explicit per-order choice; invitation bindings require page proof.
--               milestones: awaiting_payment -> waiting_for_restaurant -> accepted -> preparing (collection) |
--                 looking_for_rider -> rider_assigned (per dispatch) -> on_its_way -> delivered; ready_for_collection ->
--                 collected; cancelled (reason no_rider | not_answered | restaurant_declined; payment release_pending |
--                 refund_pending | released | refunded, paid orders only). An unpaid draft stays silent.
--               order event: pending -> superseded | dropped | attempted -> accepted | unconfirmed; purged after 90 days.
--               rich check: started -> claimed (code sent) -> verified (details stored, summary sent once) | expired | locked
--                 (5 wrong codes); 5 checks a day per chat; purged after 1 day. Details: deleted with the chat number (30 days).
--               private proof: verified -> link sent (once) -> handover code sent per current dispatch (assigned or picked
--                 up, summary 'assigned', delivery only); deleted with the chat number. Chat-issued grant: expires at the
--                 earlier of the source grant and the binding, or at once on STOP, replacement or purge.
-- CALLED BY     OrdeloAgent utils_common/ordelo_wa/progress.py: available() -> ordelo_wa_progress_enabled;
--                 invite() -> ordelo_wa_issue_invitation; wake_pending() -> ordelo_wa_stage_order_events
--                 (from watomation/routers/sweep_hooks.py customer_outbox_sweep).
--               restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/progress.py: Progress.status() -> ordelo_wa_status;
--                 Progress.order_event() -> ordelo_wa_order_event_claim, ordelo_wa_order_event_finish
--                 (claim town builds the order-page URL; previous_thread_id and customer_name seed an order-started chat;
--                 Progress._order_event consumes restaurant_name and restaurant_phone for collection contact wording).
--               restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/graph.py: redeem() -> ordelo_wa_redeem_invitation;
--                 its 'receipt' key: RA ordelo_wa_agent progress.py / graph.py redeem (P2-PEER, pending).
--               S3: utils_common/ordelo_wa/progress.py details_offered() -> ordelo_wa_rich_offer, details_start() ->
--                 ordelo_wa_rich_start, details_verify() -> ordelo_wa_rich_verify; restaurant-agents progress.py
--                 Progress.details(ticket) -> ordelo_wa_rich_claim (POST /details-wake), then
--                 ordelo_wa_private_link_claim and Progress._handover() -> ordelo_wa_handover_claim (also
--                 after an order event for an assigned rider or a delivery on its way).
--               utils_common/web_ordering/order_access.py verify() reads source_grant_id (chat_issued).
--               ordelo_wa_purge: pg_cron 'job_ordelo_wa_purge' only, no Python caller.
-- PYTHON MODEL  ordelo_wa_status JSON is read by restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/progress.py (timing.rider_picked_up_at, payment_state, restaurant_phone).
-- SECURITY      RLS on, no policies. Tables revoked from PUBLIC, anon, authenticated and service_role: queue and
--                 destination are reachable only through the SECURITY DEFINER RPCs. RPCs execute: service_role only.
--                 ordelo_wa_purge: no role but the owner (pg_cron). The random order-event ticket is an operation-specific claim.
-- TESTS         tests/sql/test_ordelo_wa_sql.py (grant fence, retention, scope, repair, STOP, S5 opt-in, rich details,
--                 private link and handover code,
--                 no credit for ordinary orders, upgrade from the live S4 shape: tests/sql/fixtures/ordelo_wa_progress_s4.sql)
--               tests/sql/test_ordelo_wa_receipt_sql.py (redeem 'receipt' key, once-only with the ticket claim)
--               tests/sql/test_order_progress_sql.py (milestone byte-identical to the pre-P4 body, cutover guard)
--               tests/sql/test_ordelo_wa_order_event_sql.py (incl. the claim's town slug), tests/utils_common/ordelo_wa/test_progress_wake.py,
--                 tests/watomation/routers/test_sweep_hooks.py
-- GOTCHAS       Ambiguous provider attempts are never repeated. Customer event occurred_at is sent as created_at.
--                 Details/proof claims return NULL for an unlinked or inactive chat without recording a send.
--                 A purged destination is NULL; stop, status and claim never match it.
--                 One active chat per order and 10-minute invitations (owner, 7 Dec); restaurant WhatsApp orders are excluded.
--                 Checkout stores a synthetic W-key in customer_master.cust_name, not a typed name; return NULL for that
--                 placeholder. A distinct nonblank customer_master.cust_name is the order recipient's recorded name.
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
    id uuid PRIMARY KEY DEFAULT gen_random_uuid (),
    order_number text NOT NULL REFERENCES public.food_order (order_number) ON DELETE CASCADE,
    destination text CHECK (destination ~ '^[1-9][0-9]{6,14}$'), -- NULL once purged (ordelo_wa_purge)
    expires_at timestamptz NOT NULL,
    stopped_at timestamptz,
    staged_state jsonb, -- most recent staged milestone, including late changes folded in at claim
    sent_state jsonb, -- latest milestone claimed with update_due, before provider I/O
    chat_thread_id text, -- legacy column pending cleanup
    event_version bigint NOT NULL DEFAULT 0
);

-- Frozen at first final staging; cancelled payment outcomes can only advance.
ALTER TABLE public.ordelo_wa_subscription ADD COLUMN IF NOT EXISTS final_milestone jsonb;
ALTER TABLE public.ordelo_wa_subscription ADD COLUMN IF NOT EXISTS source text NOT NULL DEFAULT 'invitation';
ALTER TABLE public.ordelo_wa_subscription ADD COLUMN IF NOT EXISTS share_delivery_code boolean NOT NULL DEFAULT FALSE;
ALTER TABLE public.ordelo_wa_subscription ADD COLUMN IF NOT EXISTS code_dispatch_id bigint;

-- S5: invitations and subscriptions belong to any eligible web order, not only Ordelo-credited ones.
-- Live tables were created referencing ordelo_wa_order: retarget once (NOT VALID, then VALIDATE), idempotently.
DO $$
DECLARE
    t text;
    c text;
BEGIN
    FOREACH t IN ARRAY ARRAY['ordelo_wa_invitation', 'ordelo_wa_subscription'] LOOP
        FOR c IN
        SELECT
            conname
        FROM
            pg_constraint
        WHERE
            conrelid = ('public.' || t)::regclass
            AND contype = 'f'
            AND confrelid = 'public.ordelo_wa_order'::regclass LOOP
                EXECUTE format('ALTER TABLE public.%I DROP CONSTRAINT %I', t, c);
            END LOOP;
        IF NOT EXISTS (
            SELECT
                1
            FROM
                pg_constraint
            WHERE
                conrelid = ('public.' || t)::regclass
                AND contype = 'f'
                AND confrelid = 'public.food_order'::regclass) THEN
        EXECUTE format('ALTER TABLE public.%I ADD CONSTRAINT %I FOREIGN KEY (order_number) '
                           'REFERENCES public.food_order (order_number) ON DELETE CASCADE NOT VALID', t, t || '_order_number_fkey');
    END IF;
    FOR c IN
    SELECT
        conname
    FROM
        pg_constraint
    WHERE
        conrelid = ('public.' || t)::regclass
        AND contype = 'f'
        AND NOT convalidated LOOP
            EXECUTE format('ALTER TABLE public.%I VALIDATE CONSTRAINT %I', t, c);
        END LOOP;
END LOOP;
END
$$;

-- Live tables predate retention; relaxing NOT NULL lets the purge clear the phone number.
ALTER TABLE public.ordelo_wa_subscription
    ALTER COLUMN destination DROP NOT NULL;

ALTER TABLE public.ordelo_wa_subscription
    ADD COLUMN IF NOT EXISTS chat_thread_id text,
    ADD COLUMN IF NOT EXISTS event_version bigint NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS sent_state jsonb;

CREATE UNIQUE INDEX IF NOT EXISTS ordelo_wa_subscription_active ON public.ordelo_wa_subscription (order_number)
WHERE
    stopped_at IS NULL;

CREATE INDEX IF NOT EXISTS ordelo_wa_subscription_chat ON public.ordelo_wa_subscription (destination)
WHERE
    stopped_at IS NULL;

-- One ticket per order version. The pending batch carries unclaimed events forward when replaced.
CREATE TABLE IF NOT EXISTS public.ordelo_wa_order_event (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid (),
    subscription_id uuid NOT NULL REFERENCES public.ordelo_wa_subscription ON DELETE CASCADE,
    order_number text NOT NULL,
    chat_thread_id text, -- legacy column pending cleanup
    version bigint NOT NULL,
    milestone jsonb NOT NULL,
    events jsonb NOT NULL,
    update_due boolean NOT NULL DEFAULT FALSE, -- decided on claim
    outcome text NOT NULL DEFAULT 'pending' CHECK (outcome IN ('pending', 'attempted', 'accepted', 'unconfirmed', 'superseded', 'dropped')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    attempted_at timestamptz,
    UNIQUE (order_number, version)
);

ALTER TABLE public.ordelo_wa_order_event ALTER COLUMN chat_thread_id DROP NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS ordelo_wa_order_event_pending ON public.ordelo_wa_order_event (subscription_id)
WHERE
    outcome = 'pending';

COMMENT ON TABLE public.ordelo_wa_order_event IS 'Versioned order milestones and customer events for a linked chat.';

-- S3 rich details (owner, 7 Dec 2026): items, total and restaurant phone for a chat, only after the order-page holder
-- types a code that Ordelo sent to that chat. Details are a backend snapshot taken at unlock.
CREATE TABLE IF NOT EXISTS public.ordelo_wa_rich_check (
    ticket uuid PRIMARY KEY DEFAULT gen_random_uuid (),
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
ALTER TABLE public.ordelo_wa_rich_check
    ADD COLUMN IF NOT EXISTS page_grant_id bigint REFERENCES public.order_access_grant (id) ON DELETE CASCADE;

-- Only a check started for the expanded purpose grants the new privileges; a summary-only check (an older order
-- page) keeps its original meaning.
ALTER TABLE public.ordelo_wa_rich_check
    ADD COLUMN IF NOT EXISTS private boolean NOT NULL DEFAULT FALSE;

ALTER TABLE public.order_access_grant
    ADD COLUMN IF NOT EXISTS source_grant_id bigint REFERENCES public.order_access_grant (id) ON DELETE CASCADE;

ALTER TABLE public.order_access_grant
    ADD COLUMN IF NOT EXISTS subscription_id uuid REFERENCES public.ordelo_wa_subscription (id) ON DELETE CASCADE;

CREATE INDEX IF NOT EXISTS order_access_grant_subscription ON public.order_access_grant (subscription_id)
WHERE
    subscription_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS public.ordelo_wa_private (
    subscription_id uuid PRIMARY KEY REFERENCES public.ordelo_wa_subscription ON DELETE CASCADE,
    ticket uuid NOT NULL UNIQUE, -- the verified check's wake ticket (checks are purged after a day; no FK)
    page_grant_id bigint NOT NULL REFERENCES public.order_access_grant (id) ON DELETE CASCADE,
    proved_at timestamptz NOT NULL DEFAULT now(),
    link_sent_at timestamptz,
    code_dispatch_id bigint, -- the dispatch whose handover code was released; never the code itself
    code_sent_at timestamptz
);

-- Preserve existing at-most-once claims when moving the marker to the binding.
UPDATE public.ordelo_wa_subscription s SET code_dispatch_id = p.code_dispatch_id
FROM public.ordelo_wa_private p
WHERE p.subscription_id = s.id AND s.code_dispatch_id IS NULL AND p.code_dispatch_id IS NOT NULL;

ALTER TABLE public.ordelo_wa_invitation ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.ordelo_wa_subscription ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.ordelo_wa_order_event ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.ordelo_wa_rich_check ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.ordelo_wa_rich ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.ordelo_wa_private ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.ordelo_wa_invitation, public.ordelo_wa_subscription, public.ordelo_wa_order_event, public.ordelo_wa_rich_check, public.ordelo_wa_rich, public.ordelo_wa_private FROM PUBLIC, anon, authenticated, service_role;

-- No control switch (owner, 7 Dec 2026): progress is offered on every web order, Ordelo-credited (?via=wa) or
-- ordinary (S5), from the moment the code is deployed. Restaurant WhatsApp orders keep their own channel.
CREATE OR REPLACE FUNCTION public.ordelo_wa_progress_enabled (p_order_number text)
    RETURNS boolean
    LANGUAGE sql
    STABLE
    SET search_path = public
    AS $$
    SELECT
        EXISTS (
            SELECT
                1
            FROM
                food_order
            WHERE
                order_number = p_order_number
                AND origin_channel = 'web');
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_progress_state (p_order_number text)
    RETURNS jsonb LANGUAGE sql STABLE SET search_path = public AS $$
    SELECT public.order_progress(p_order_number)->'milestone';
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_issue_invitation (p_order_number text, p_page_hash bytea, p_invite_hash bytea)
    RETURNS boolean
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
BEGIN
    IF NOT ordelo_wa_progress_enabled (p_order_number) OR NOT ordelo_wa_full_grant (p_order_number, p_page_hash) THEN
        RETURN FALSE;
    END IF;

    PERFORM
        1
    FROM
        ordelo_wa_order
    WHERE
        order_number = p_order_number
    FOR UPDATE;
    IF EXISTS (
        SELECT
            1
        FROM
            ordelo_wa_subscription
        WHERE
            order_number = p_order_number
            AND stopped_at IS NULL
            AND expires_at > now())
        OR (ordelo_wa_progress_state (p_order_number) ->> 'state') IN ('cancelled', 'delivered', 'collected') THEN
        RETURN FALSE;
END IF;

INSERT INTO ordelo_wa_invitation (order_number, secret_hash, expires_at)
    VALUES (p_order_number, p_invite_hash, now() + interval '10 minutes')
ON CONFLICT (order_number)
    DO UPDATE SET
        secret_hash = EXCLUDED.secret_hash,
        expires_at = EXCLUDED.expires_at,
        redeemed_at = NULL;
    RETURN TRUE;
END;
$$;

-- Associate the subscription with the peer-supplied chat thread and return its initial milestone.
DROP FUNCTION IF EXISTS public.ordelo_wa_redeem_invitation (text, text);

CREATE OR REPLACE FUNCTION public.ordelo_wa_redeem_invitation (p_invite_hash text, p_sender text, p_chat_thread_id text DEFAULT NULL)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    target text;
    SNAPSHOT jsonb;
    binding_id uuid;
    receipt jsonb;
BEGIN
    IF p_sender IS NULL OR p_sender !~ '^[1-9][0-9]{6,14}$' OR p_invite_hash IS NULL OR p_invite_hash !~ '^[a-f0-9]{64}$' THEN
        RETURN NULL;
    END IF;
    SELECT
        order_number INTO target
    FROM
        ordelo_wa_invitation
    WHERE
        secret_hash = decode(p_invite_hash, 'hex');
    IF target IS NULL OR NOT ordelo_wa_progress_enabled (target) THEN
        RETURN NULL;
    END IF;

    PERFORM
        1
    FROM
        ordelo_wa_order
    WHERE
        order_number = target
    FOR UPDATE;
    SNAPSHOT := ordelo_wa_progress_state (target);
    IF SNAPSHOT ->> 'state' IN ('cancelled', 'delivered', 'collected') THEN
        RETURN NULL;
    END IF;
    UPDATE
        ordelo_wa_invitation
    SET
        redeemed_at = now()
    WHERE
        order_number = target
        AND secret_hash = decode(p_invite_hash, 'hex')
        AND redeemed_at IS NULL
        AND expires_at > now();
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    UPDATE
        ordelo_wa_subscription
    SET
        stopped_at = now()
    WHERE
        order_number = target
        AND stopped_at IS NULL
        AND expires_at <= now();
    -- sent_state starts at the snapshot the chat already shows, so an event-only ticket does not repeat it.
    INSERT INTO ordelo_wa_subscription (order_number, destination, expires_at, staged_state, sent_state)
        VALUES (target, p_sender, now() + interval '23 hours 50 minutes', snapshot, snapshot)
    ON CONFLICT (order_number)
WHERE
    stopped_at IS NULL
        DO NOTHING;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    -- P2 invitation entry: a paid order gets its payment receipt here (no ticket is staged for this snapshot). Same
    -- once-only ordelo_wa_receipt row as ordelo_wa_receipt_claim; 'receipt' is absent when unpaid or already sent.
    SELECT
        id INTO binding_id
    FROM
        ordelo_wa_subscription
    WHERE
        order_number = target
        AND stopped_at IS NULL;
    receipt := ordelo_wa_receipt_take (binding_id, NULL);
    RETURN SNAPSHOT || jsonb_build_object('order_number', target) || CASE WHEN receipt IS NULL THEN
        '{}'::jsonb
    ELSE
        jsonb_build_object('receipt', receipt)
    END;
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_stop (p_sender text)
    RETURNS void
    LANGUAGE sql
    SECURITY DEFINER
    SET search_path = public
    AS $$
    UPDATE
        ordelo_wa_subscription
    SET
        stopped_at = now()
    WHERE
        destination = p_sender
        AND stopped_at IS NULL;
$$;

-- Stop the active binding before deleting or resetting its underlying order rows.
CREATE OR REPLACE FUNCTION public.ordelo_wa_stop_order (p_order_number text, p_reason text)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    ids uuid[];
BEGIN
    WITH stopped AS (
        UPDATE ordelo_wa_subscription SET stopped_at = now()
        WHERE order_number = p_order_number AND stopped_at IS NULL
        RETURNING id
    ) SELECT array_agg(id) INTO ids FROM stopped;
    UPDATE ordelo_wa_order_event SET outcome = 'superseded'
    WHERE subscription_id = ANY(ids) AND outcome = 'pending';
    RETURN jsonb_build_object('result', 'stopped', 'count', coalesce(array_length(ids, 1), 0));
END;
$$;
REVOKE ALL ON FUNCTION public.ordelo_wa_stop_order(text, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.ordelo_wa_stop_order(text, text) TO service_role;

-- Compute one binding's frozen final state, allowing only forward cancellation payments.
CREATE OR REPLACE FUNCTION public.ordelo_wa_effective_milestone (p_subscription_id uuid)
    RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT CASE
        WHEN s.final_milestone IS NULL THEN fresh.milestone
        WHEN s.final_milestone->>'state' = 'cancelled'
          AND ((s.final_milestone->>'payment' = 'release_pending' AND fresh.milestone->>'payment' = 'released')
            OR (s.final_milestone->>'payment' = 'refund_pending' AND fresh.milestone->>'payment' = 'refunded')
            OR (s.final_milestone->>'payment' = 'released' AND fresh.milestone->>'payment' = 'refunded'))
          THEN jsonb_set(s.final_milestone, '{payment}', fresh.milestone->'payment')
        ELSE s.final_milestone END
    FROM ordelo_wa_subscription s
    CROSS JOIN LATERAL (SELECT ordelo_wa_progress_state(s.order_number) AS milestone) fresh
    WHERE s.id = p_subscription_id;
$$;
REVOKE ALL ON FUNCTION public.ordelo_wa_effective_milestone(uuid) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.ordelo_wa_effective_milestone(uuid) TO service_role;

-- Read up to five current non-unpaid subscriptions for p_sender, optionally filtered by order number.
-- Additive keys: timing.rider_picked_up_at (delivery only, from order_progress), top-level payment_state
-- (order_progress payment.state; absent when null) and restaurant_phone (restaurant_master.public_phone; absent when null). Timing is a read-only projection. The milestone used by the queue keeps its existing shape.
-- Use the first recorded instant for each event type. A completion timestamp also needs the current terminal state.
CREATE OR REPLACE FUNCTION public.ordelo_wa_status (p_sender text, p_order_number text)
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
    WITH scoped AS (
        SELECT
            s.id,
            s.order_number
        FROM
            ordelo_wa_subscription s
            JOIN food_order f ON f.order_number = s.order_number
        WHERE
            f.payment_status IS DISTINCT FROM 'requires_payment'
            AND destination = p_sender
            AND stopped_at IS NULL
            AND expires_at > now()
            AND (p_order_number IS NULL
                OR s.order_number = p_order_number)
            AND ordelo_wa_progress_enabled (s.order_number)
        ORDER BY
            expires_at DESC
        LIMIT 5
    )
    SELECT
        coalesce(jsonb_agg(m.state || jsonb_build_object('order_number', s.order_number)
                || CASE WHEN r.subscription_id IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('details', r.details) END
                || CASE WHEN timing.facts = '{}'::jsonb THEN '{}'::jsonb ELSE jsonb_build_object('timing', timing.facts) END
                || CASE WHEN m.state->>'state' = 'cancelled' THEN CASE WHEN m.state->>'payment' IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('payment_state', m.state->>'payment') END WHEN p.progress->'payment'->>'state' IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('payment_state', p.progress->'payment'->>'state') END
                || CASE WHEN rm.public_phone IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('restaurant_phone', rm.public_phone) END
                ORDER BY s.order_number), '[]'::jsonb)
    FROM
        scoped s
    LEFT JOIN ordelo_wa_rich r ON r.subscription_id = s.id
    LEFT JOIN restaurant_master rm ON rm.rest_ref = split_part(s.order_number, '-', 1)
    CROSS JOIN LATERAL (SELECT public.order_progress(s.order_number) AS progress) p
    CROSS JOIN LATERAL (SELECT ordelo_wa_effective_milestone(s.id) AS state) m
    CROSS JOIN LATERAL (SELECT p.progress->'timing' AS facts) timing;
$$;

COMMENT ON FUNCTION public.ordelo_wa_status (text, text) IS 'Return sender-scoped progress, optional timing and unlocked details without changing event milestones.';

-- Stage the latest milestone and the complete unclaimed event batch for each subscribed order.
CREATE OR REPLACE FUNCTION public.ordelo_wa_stage_order_events (p_order_number text DEFAULT NULL)
    RETURNS SETOF uuid
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    binding ordelo_wa_subscription%ROWTYPE;
    SNAPSHOT jsonb;
    new_events jsonb;
    pending_events jsonb;
    next_version bigint;
BEGIN
    FOR binding IN
    SELECT
        *
    FROM
        ordelo_wa_subscription s
    WHERE
        s.stopped_at IS NULL
        AND s.expires_at > now()
        AND s.destination IS NOT NULL
        AND (p_order_number IS NULL
            OR s.order_number = p_order_number)
        AND ordelo_wa_progress_enabled (s.order_number)
    ORDER BY
        s.id
    FOR UPDATE LOOP
        UPDATE
            ordelo_wa_order_event
        SET
            outcome = 'unconfirmed'
        WHERE
            subscription_id = binding.id
            AND outcome = 'attempted'
            AND attempted_at < now() - interval '5 minutes';
        SNAPSHOT := ordelo_wa_effective_milestone (binding.id);
        IF SNAPSHOT->>'state' IN ('delivered', 'collected', 'cancelled') THEN
            UPDATE ordelo_wa_subscription SET final_milestone = SNAPSHOT WHERE id = binding.id;
        END IF;
        SELECT
            coalesce(jsonb_agg(jsonb_build_object('id', e.id, 'event_key', e.event_key, 'created_at', e.occurred_at)
                ORDER BY e.id), '[]'::jsonb) INTO new_events
        FROM
            order_customer_event e
        WHERE
            e.order_number = binding.order_number
            AND NOT EXISTS (
                SELECT
                    1
                FROM
                    ordelo_wa_order_event q
                WHERE
                    q.order_number = binding.order_number
                    AND q.events @> jsonb_build_array(jsonb_build_object('id', e.id)));

        IF SNAPSHOT IS NOT DISTINCT FROM binding.staged_state AND new_events = '[]'::jsonb THEN
            CONTINUE;
        END IF;

        SELECT
            coalesce(max(version), 0) + 1 INTO next_version
        FROM
            ordelo_wa_order_event
        WHERE
            order_number = binding.order_number;

        SELECT
            coalesce(jsonb_agg(d.event ORDER BY d.event_id), '[]'::jsonb) INTO pending_events
        FROM ( SELECT DISTINCT ON (event_id)
                (event ->> 'id')::bigint AS event_id,
                event
            FROM (
                SELECT
                    jsonb_array_elements(q.events) AS event
                FROM
                    ordelo_wa_order_event q
                WHERE
                    q.subscription_id = binding.id
                    AND q.outcome = 'pending'
                UNION ALL
                SELECT
                    jsonb_array_elements(new_events)) AS combined
            ORDER BY
                event_id) AS d;

        UPDATE
            ordelo_wa_order_event
        SET
            outcome = 'superseded'
        WHERE
            subscription_id = binding.id
            AND outcome = 'pending';
        INSERT INTO ordelo_wa_order_event (subscription_id, order_number, version, milestone, events)
            VALUES (binding.id, binding.order_number, next_version, snapshot, pending_events);
        UPDATE
            ordelo_wa_subscription
        SET
            staged_state = SNAPSHOT,
            event_version = next_version
        WHERE
            id = binding.id;
    END LOOP;

    RETURN QUERY
    SELECT
        q.id
    FROM
        ordelo_wa_order_event q
        JOIN ordelo_wa_subscription s ON s.id = q.subscription_id
    WHERE
        q.outcome = 'pending'
        AND s.stopped_at IS NULL
        AND s.expires_at > now()
        AND s.destination IS NOT NULL
        AND (p_order_number IS NULL
            OR s.order_number = p_order_number)
        AND ordelo_wa_progress_enabled (s.order_number)
    ORDER BY
        q.created_at,
        q.id
    LIMIT 50;
END;
$$;

-- Claim the current ticket once. Resolve the destination via agent_threads/ordelo_wa_threads.sql.
-- Unpaid claims use only an active thread, returning no_chat and dropping the ticket when none exists.
-- Only claimed results include routing data and the order snapshot.
CREATE OR REPLACE FUNCTION public.ordelo_wa_order_event_claim (p_ticket uuid)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    routing jsonb;
    binding ordelo_wa_subscription%ROWTYPE;
    candidate ordelo_wa_order_event%ROWTYPE;
    SNAPSHOT jsonb;
    due boolean;
    v_payment_status text;
    v_previous_thread_id text;
BEGIN
    SELECT
        s.* INTO binding
    FROM
        ordelo_wa_subscription s
        JOIN ordelo_wa_order_event q ON q.subscription_id = s.id
    WHERE
        q.id = p_ticket
    FOR UPDATE
        OF s;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'missing');
    END IF;

    SELECT
        * INTO candidate
    FROM
        ordelo_wa_order_event
    WHERE
        id = p_ticket
    FOR UPDATE;
    IF NOT FOUND OR candidate.outcome NOT IN ('pending', 'superseded') THEN
        RETURN jsonb_build_object('result', 'missing');
    END IF;
    IF candidate.outcome = 'superseded' OR candidate.version < binding.event_version OR EXISTS (
        SELECT
            1
        FROM
            ordelo_wa_order_event q
        WHERE
            q.order_number = candidate.order_number AND q.version > candidate.version) THEN
        UPDATE
            ordelo_wa_order_event
        SET
            outcome = 'superseded'
        WHERE
            id = p_ticket;
        RETURN jsonb_build_object('result', 'superseded');
    END IF;
    IF binding.stopped_at IS NOT NULL OR binding.expires_at <= now() OR binding.destination IS NULL OR NOT ordelo_wa_progress_enabled (binding.order_number) THEN
        UPDATE
            ordelo_wa_order_event
        SET
            outcome = 'dropped'
        WHERE
            id = p_ticket;
        RETURN jsonb_build_object('result', 'dropped');
    END IF;

    SELECT f.payment_status INTO v_payment_status
    FROM food_order f WHERE f.order_number = binding.order_number;
    IF v_payment_status = 'requires_payment' THEN
        routing := ordelo_wa_thread_current(binding.destination);
        IF routing ->> 'result' IS DISTINCT FROM 'active' THEN
            UPDATE ordelo_wa_order_event SET outcome = 'dropped' WHERE id = p_ticket;
            RETURN jsonb_build_object('result', 'no_chat');
        END IF;
        routing := jsonb_build_object('chat_thread_id', routing ->> 'thread_id', 'thread_started', FALSE);
    ELSE
        routing := ordelo_wa_thread_for_destination(binding.destination);
    END IF;
    IF routing IS NULL THEN
        UPDATE
            ordelo_wa_order_event
        SET
            outcome = 'dropped'
        WHERE
            id = p_ticket;
        RETURN jsonb_build_object('result', 'dropped');
    END IF;
    IF (routing ->> 'thread_started')::boolean THEN
        SELECT t.thread_id INTO v_previous_thread_id
        FROM thread t
        WHERE t.agent = 'ORDELO_WA' AND t.recipient = binding.destination AND t.is_active IS FALSE
            AND t.thread_id <> routing ->> 'chat_thread_id'
        ORDER BY t.last_access_dtts DESC NULLS LAST, t.thread_id DESC
        LIMIT 1;
    END IF;
    SNAPSHOT := ordelo_wa_effective_milestone (binding.id);
    due := SNAPSHOT IS DISTINCT FROM binding.sent_state;
    UPDATE
        ordelo_wa_subscription
    SET
        final_milestone = CASE WHEN SNAPSHOT->>'state' IN ('delivered', 'collected', 'cancelled') THEN SNAPSHOT ELSE final_milestone END,
        staged_state = SNAPSHOT,
        sent_state = CASE WHEN due THEN
            SNAPSHOT
        ELSE
            sent_state
        END
    WHERE
        id = binding.id;
    UPDATE
        ordelo_wa_order_event
    SET
        outcome = 'attempted',
        attempted_at = now(),
        milestone = SNAPSHOT,
        update_due = due
    WHERE
        id = p_ticket;

    -- 'town': the storefront town slug from the order's checkout session (web_session_meta.town_slug, checked against
    -- RESTAURANTS at checkout), for the order-page URL /town/{town}/orders/{order}; JSON null without a session row.
    RETURN jsonb_build_object('result', 'claimed', 'ticket', p_ticket, 'subscription_id', binding.id, 'order_number', binding.order_number, 'version', candidate.version, 'milestone', SNAPSHOT, 'dispatch_id', (SELECT dd.dispatch_id FROM delivery_dispatch dd WHERE dd.order_number = binding.order_number AND dd.status IN ('assigned', 'pickedup') ORDER BY dd.dispatch_id DESC LIMIT 1), 'events', candidate.events, 'update_due', due, 'destination', binding.destination, 'town', (
            SELECT
                m.town_slug
            FROM
                web_order_request r
                JOIN web_session_meta m USING (thread_id)
            WHERE
                r.order_number = binding.order_number), 'previous_thread_id', v_previous_thread_id, 'customer_name', (
            SELECT NULLIF(btrim(cm.cust_name), '')
            FROM food_order f JOIN customer_master cm ON cm.cust_id = f.recipient
            WHERE f.order_number = binding.order_number AND cm.cust_name IS DISTINCT FROM cm.cust_id), 'restaurant_name', (
            SELECT rm.rest_name FROM restaurant_master rm
            WHERE rm.rest_ref = split_part(binding.order_number, '-', 1)), 'restaurant_phone', (
            SELECT rm.public_phone FROM restaurant_master rm
            WHERE rm.rest_ref = split_part(binding.order_number, '-', 1))) || routing;
END;
$$;

-- Record the peer's send outcome for an attempted ticket once.
CREATE OR REPLACE FUNCTION public.ordelo_wa_order_event_finish (p_ticket uuid, p_accepted boolean)
    RETURNS void
    LANGUAGE sql
    SECURITY DEFINER
    SET search_path = public
    AS $$
    UPDATE
        ordelo_wa_order_event
    SET
        outcome = CASE WHEN p_accepted THEN
            'accepted'
        ELSE
            'unconfirmed'
        END
    WHERE
        id = p_ticket
        AND outcome = 'attempted';
$$;

-- The order page's full grant for this order, issued at checkout (internal). A chat-issued grant (source_grant_id set)
-- never counts: it cannot start a chat check or an invitation, so it never extends its own proof or lifetime.
CREATE OR REPLACE FUNCTION public.ordelo_wa_full_grant_id (p_order_number text, p_page_hash bytea)
    RETURNS bigint
    LANGUAGE sql
    STABLE
    SET search_path = public
    AS $$
    SELECT
        id
    FROM
        order_access_grant
    WHERE
        order_number = p_order_number
        AND kind = 'page_token'
        AND detail_level = 'full'
        AND secret_hash = p_page_hash
        AND expires_at > now()
        AND source_grant_id IS NULL;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_full_grant (p_order_number text, p_page_hash bytea)
    RETURNS boolean
    LANGUAGE sql
    STABLE
    SET search_path = public
    AS $$
    SELECT
        ordelo_wa_full_grant_id (p_order_number, p_page_hash) IS NOT NULL;
$$;

-- Whether the order page offers the chat check: a live binding without private-access proof yet. A legacy summary
-- (ordelo_wa_rich) alone does not count, so it leaves the offer available. No order-state rule: a terminal order with
-- a live binding can still receive its full link (the handover code has its own rule).
CREATE OR REPLACE FUNCTION public.ordelo_wa_rich_offer (p_order_number text)
    RETURNS boolean
    LANGUAGE sql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
    SELECT
        ordelo_wa_progress_enabled (p_order_number)
        AND EXISTS (
            SELECT
                1
            FROM
                ordelo_wa_subscription s
            WHERE
                s.order_number = p_order_number
                AND s.stopped_at IS NULL
                AND s.expires_at > now()
                AND s.destination IS NOT NULL
                AND NOT EXISTS (
                    SELECT
                        1
                    FROM
                        ordelo_wa_private p
                    WHERE
                        p.subscription_id = s.id));
$$;

-- Backend: a new code check for the linked chat, bound to the starting full grant. p_private: the expanded purpose
-- (private link and handover code); an older backend's two-argument call stays summary-only. Returns the wake
-- ticket, or NULL. One signature only (the backend calls it by direct SQL, so overloads would be ambiguous).
DROP FUNCTION IF EXISTS public.ordelo_wa_rich_start (text, bytea);

CREATE OR REPLACE FUNCTION public.ordelo_wa_rich_start (p_order_number text, p_page_hash bytea, p_private boolean DEFAULT FALSE)
    RETURNS uuid
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    sub uuid;
    grant_id bigint;
    ticket uuid;
BEGIN
    grant_id := ordelo_wa_full_grant_id (p_order_number, p_page_hash);
    IF grant_id IS NULL OR NOT ordelo_wa_rich_offer (p_order_number) THEN
        RETURN NULL;
    END IF;
    SELECT
        id INTO sub
    FROM
        ordelo_wa_subscription
    WHERE
        order_number = p_order_number
        AND stopped_at IS NULL
    FOR UPDATE;
    IF (
        SELECT
            count(*)
        FROM
            ordelo_wa_rich_check
        WHERE
            subscription_id = sub AND created_at > now() - interval '24 hours') >= 5 THEN
        RETURN NULL;
    END IF;
    INSERT INTO ordelo_wa_rich_check (subscription_id, expires_at, page_grant_id, private)
        VALUES (sub, now() + interval '10 minutes', grant_id, coalesce(p_private, FALSE))
    RETURNING
        ordelo_wa_rich_check.ticket INTO ticket;
    RETURN ticket;
END;
$$;

-- Peer, woken with a ticket: either store the hash of the code it will send, or (after a verified check) take the
-- one-time summary to send. Returns {kind, destination, order_number, chat_thread_id, thread_started[, details]} or NULL.
CREATE OR REPLACE FUNCTION public.ordelo_wa_rich_claim (p_ticket uuid, p_code_hash text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    routing jsonb;
    k ordelo_wa_rich_check%ROWTYPE;
    s ordelo_wa_subscription%ROWTYPE;
BEGIN
    SELECT
        * INTO k
    FROM
        ordelo_wa_rich_check
    WHERE
        ticket = p_ticket
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    SELECT
        * INTO s
    FROM
        ordelo_wa_subscription
    WHERE
        id = k.subscription_id;
    IF NOT FOUND OR s.stopped_at IS NOT NULL OR s.expires_at <= now() OR s.destination IS NULL OR NOT ordelo_wa_progress_enabled (s.order_number) THEN
        RETURN NULL;
    END IF;
    IF k.verified_at IS NOT NULL THEN
        IF k.summary_sent_at IS NOT NULL THEN
            RETURN NULL;
        END IF;
        routing := ordelo_wa_thread_for_destination(s.destination);
        IF routing IS NULL THEN
            RETURN NULL;
        END IF;
        UPDATE
            ordelo_wa_rich_check
        SET
            summary_sent_at = now()
        WHERE
            ticket = p_ticket;
        IF (routing ->> 'thread_started')::boolean THEN
            routing := routing || jsonb_build_object('milestone', ordelo_wa_effective_milestone(s.id));
        END IF;
        RETURN jsonb_build_object('kind', 'summary', 'destination', s.destination, 'order_number', s.order_number, 'details', (
                SELECT
                    details
                FROM ordelo_wa_rich
                WHERE
                    subscription_id = s.id)) || routing;
    END IF;
    IF k.claimed_at IS NOT NULL OR k.expires_at <= now() OR p_code_hash IS NULL OR p_code_hash !~ '^[a-f0-9]{64}$' THEN
        RETURN NULL;
    END IF;
    -- the starting grant must still be valid when the code goes out
    IF k.page_grant_id IS NOT NULL AND NOT EXISTS (
        SELECT
            1
        FROM
            order_access_grant
        WHERE
            id = k.page_grant_id AND expires_at > now()) THEN
        RETURN NULL;
    END IF;
    routing := ordelo_wa_thread_for_destination(s.destination);
    IF routing IS NULL THEN
        RETURN NULL;
    END IF;
    UPDATE
        ordelo_wa_rich_check
    SET
        code_hash = decode(p_code_hash, 'hex'),
        claimed_at = now(),
        expires_at = now() + interval '10 minutes'
    WHERE
        ticket = p_ticket;
    IF (routing ->> 'thread_started')::boolean THEN
        routing := routing || jsonb_build_object('milestone', ordelo_wa_effective_milestone(s.id));
    END IF;
    RETURN jsonb_build_object('kind', 'code', 'destination', s.destination, 'order_number', s.order_number) || routing;
END;
$$;

-- Backend: the code typed on the order page, checked against the challenge that this same full grant started.
-- On a match, in one transaction: the check is consumed, the details snapshot stored (summary), and explicit proof
-- for the full order-page link and the handover code recorded (ordelo_wa_private).
CREATE OR REPLACE FUNCTION public.ordelo_wa_rich_verify (p_order_number text, p_page_hash bytea, p_code_hash bytea, p_details jsonb)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    k ordelo_wa_rich_check%ROWTYPE;
    grant_id bigint;
BEGIN
    grant_id := ordelo_wa_full_grant_id (p_order_number, p_page_hash);
    IF NOT ordelo_wa_progress_enabled (p_order_number) OR grant_id IS NULL OR p_details IS NULL OR jsonb_typeof(p_details) <> 'object' OR pg_column_size(p_details) > 4000 THEN
        RETURN jsonb_build_object('result', 'unavailable');
    END IF;
    SELECT
        k2.* INTO k
    FROM
        ordelo_wa_rich_check k2
        JOIN ordelo_wa_subscription s ON s.id = k2.subscription_id
    WHERE
        s.order_number = p_order_number
        AND s.stopped_at IS NULL
        AND s.expires_at > now()
        AND s.destination IS NOT NULL
        AND k2.page_grant_id = grant_id
        AND k2.claimed_at IS NOT NULL
        AND k2.verified_at IS NULL
    ORDER BY
        k2.claimed_at DESC
    LIMIT 1
    FOR UPDATE
        OF k2;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'no_code');
    END IF;
    IF k.expires_at <= now() THEN
        RETURN jsonb_build_object('result', 'expired');
    END IF;
    IF k.failures >= 5 THEN
        RETURN jsonb_build_object('result', 'locked');
    END IF;
    IF p_code_hash IS DISTINCT FROM k.code_hash THEN
        UPDATE
            ordelo_wa_rich_check
        SET
            failures = failures + 1
        WHERE
            ticket = k.ticket;
        RETURN jsonb_build_object('result', 'wrong_code', 'attempts_left', greatest (0, 4 - k.failures));
    END IF;
    UPDATE
        ordelo_wa_rich_check
    SET
        verified_at = now()
    WHERE
        ticket = k.ticket;
    INSERT INTO ordelo_wa_rich (subscription_id, details)
        VALUES (k.subscription_id, p_details)
    ON CONFLICT (subscription_id)
        DO UPDATE SET
            details = EXCLUDED.details,
            unlocked_at = now();
    IF k.private THEN
        INSERT INTO ordelo_wa_private (subscription_id, ticket, page_grant_id)
            VALUES (k.subscription_id, k.ticket, grant_id)
        ON CONFLICT (subscription_id)
            DO NOTHING;
    END IF;
    RETURN jsonb_build_object('result', 'verified', 'ticket', k.ticket);
END;
$$;

-- Peer, after a verified check (same wake ticket): mint the chat-issued full page grant from the hash of a token the
-- peer generated, once. The raw token never reaches the database or the backend. Expiry: the earlier of the source
-- grant and the binding; the binding trigger below expires it on STOP, replacement or purge.
-- Returns {kind:'link', destination, order_number, chat_thread_id, thread_started} or NULL.
CREATE OR REPLACE FUNCTION public.ordelo_wa_private_link_claim (p_ticket uuid, p_token_hash text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    routing jsonb;
    p ordelo_wa_private%ROWTYPE;
    s ordelo_wa_subscription%ROWTYPE;
    g order_access_grant%ROWTYPE;
BEGIN
    IF p_ticket IS NULL OR p_token_hash IS NULL OR p_token_hash !~ '^[a-f0-9]{64}$' THEN
        RETURN NULL;
    END IF;
    -- Lock the binding first, matching the handover claim and STOP paths.
    SELECT s0.* INTO s FROM ordelo_wa_subscription s0
    JOIN ordelo_wa_private p0 ON p0.subscription_id = s0.id
    WHERE p0.ticket = p_ticket FOR UPDATE OF s0;
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT * INTO p FROM ordelo_wa_private WHERE ticket = p_ticket AND subscription_id = s.id FOR UPDATE;
    IF NOT FOUND OR p.link_sent_at IS NOT NULL THEN RETURN NULL; END IF;
    IF NOT FOUND OR s.stopped_at IS NOT NULL OR s.expires_at <= now() OR s.destination IS NULL OR NOT ordelo_wa_progress_enabled (s.order_number) THEN
        RETURN NULL;
    END IF;
    SELECT
        * INTO g
    FROM
        order_access_grant
    WHERE
        id = p.page_grant_id
        AND expires_at > now()
        AND source_grant_id IS NULL
        AND order_number = s.order_number;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    routing := ordelo_wa_thread_for_destination(s.destination);
    IF routing IS NULL THEN
        RETURN NULL;
    END IF;
    INSERT INTO order_access_grant (order_number, kind, secret_hash, detail_level, expires_at, source_grant_id, subscription_id)
        VALUES (s.order_number, 'page_token', decode(p_token_hash, 'hex'), 'full', least (g.expires_at, s.expires_at), g.id, s.id);
    UPDATE
        ordelo_wa_private
    SET
        link_sent_at = now()
    WHERE
        subscription_id = p.subscription_id;
    IF (routing ->> 'thread_started')::boolean THEN
        routing := routing || jsonb_build_object('milestone', ordelo_wa_effective_milestone(s.id));
    END IF;
    RETURN jsonb_build_object('kind', 'link', 'destination', s.destination, 'order_number', s.order_number) || routing;
END;
$$;

-- Peer: release the delivery handover code for the CURRENT dispatch, at most once per dispatch. Reached from the
-- details wake (proof ticket) and after an order-event claim (order-event ticket); both lock the binding first.
-- Entry bindings require consent; invitation bindings require live proof. A late proof ticket defers while an
-- assignment event is pending. Legacy event claims use their ticket's rider; a ticket without one fails closed.
-- Returns {kind:'handover', destination, order_number, chat_thread_id, thread_started, code}, {result:'deferred'} or NULL.
-- The subscription row serializes claims and withdrawal. Lock the selected dispatch and summary too:
-- cancellation/reassignment updates those rows, so an in-flight transition either precedes this read
-- or waits until the claim commits. The expected dispatch rejects a ticket for an older assignment.
-- The single-argument invocation remains valid through the default parameter.
DROP FUNCTION IF EXISTS public.ordelo_wa_handover_claim (uuid);
CREATE OR REPLACE FUNCTION public.ordelo_wa_handover_claim (p_ticket uuid, p_dispatch_id text DEFAULT NULL)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    s ordelo_wa_subscription%ROWTYPE;
    d record;
    routing jsonb;
    code integer;
    event_ticket boolean;
    expected_dispatch text;
BEGIN
    SELECT sub.* INTO s FROM ordelo_wa_subscription sub
    WHERE sub.id = coalesce(
        (SELECT subscription_id FROM ordelo_wa_order_event
         WHERE id = p_ticket AND outcome IN ('attempted', 'accepted', 'unconfirmed')),
        (SELECT subscription_id FROM ordelo_wa_private WHERE ticket = p_ticket))
    FOR UPDATE;
    IF NOT FOUND OR s.stopped_at IS NOT NULL OR s.expires_at <= now()
       OR s.destination IS NULL OR NOT ordelo_wa_progress_enabled(s.order_number) THEN RETURN NULL; END IF;
    IF s.source = 'entry' THEN
        IF NOT s.share_delivery_code THEN RETURN NULL; END IF;
    ELSIF NOT EXISTS (
        SELECT 1 FROM ordelo_wa_private p JOIN order_access_grant g ON g.id = p.page_grant_id
        WHERE p.subscription_id = s.id AND g.expires_at > now()
    ) THEN RETURN NULL; END IF;
    SELECT true, q.milestone->>'rider' INTO event_ticket, expected_dispatch
    FROM ordelo_wa_order_event q
    WHERE q.id = p_ticket AND q.subscription_id = s.id
      AND q.outcome IN ('attempted', 'accepted', 'unconfirmed');
    event_ticket := coalesce(event_ticket, false);
    IF event_ticket AND p_dispatch_id IS NOT NULL AND expected_dispatch IS NOT NULL
       AND p_dispatch_id <> expected_dispatch THEN RETURN NULL; END IF;
    IF event_ticket AND p_dispatch_id IS NULL AND expected_dispatch IS NULL THEN
        -- An old on-the-way event has no dispatch identity; never consume a later assignment.
        RETURN NULL;
    END IF;
    expected_dispatch := coalesce(p_dispatch_id, expected_dispatch);
    IF NOT event_ticket AND p_dispatch_id IS NULL AND EXISTS (
        SELECT 1 FROM ordelo_wa_order_event q
        WHERE q.subscription_id = s.id AND q.outcome IN ('pending', 'attempted')
          AND q.milestone->>'state' IN ('rider_assigned', 'on_its_way')
    ) THEN RETURN jsonb_build_object('result', 'deferred'); END IF;
    SELECT dd.dispatch_id INTO d FROM delivery_dispatch dd
    WHERE dd.order_number = s.order_number AND dd.status IN ('assigned', 'pickedup')
    ORDER BY dd.dispatch_id DESC LIMIT 1 FOR UPDATE;
    IF NOT FOUND OR (expected_dispatch IS NOT NULL AND d.dispatch_id::text <> expected_dispatch)
       OR s.code_dispatch_id IS NOT DISTINCT FROM d.dispatch_id THEN RETURN NULL; END IF;
    SELECT ds.cust_confirmation_code INTO code
    FROM delivery_summary ds JOIN food_order f USING (order_number)
    WHERE ds.order_number = s.order_number AND ds.status = 'assigned' AND f.action = 'delivery'
    FOR UPDATE OF ds;
    IF code IS NULL OR coalesce(ordelo_wa_effective_milestone(s.id)->>'state', '') NOT IN ('rider_assigned', 'on_its_way') THEN RETURN NULL; END IF;
    routing := ordelo_wa_thread_for_destination(s.destination);
    IF routing IS NULL THEN RETURN NULL; END IF;
    UPDATE ordelo_wa_subscription SET code_dispatch_id = d.dispatch_id WHERE id = s.id;
    UPDATE ordelo_wa_private SET code_dispatch_id = d.dispatch_id, code_sent_at = now()
    WHERE subscription_id = s.id;
    IF (routing ->> 'thread_started')::boolean THEN
        routing := routing || jsonb_build_object('milestone', ordelo_wa_effective_milestone(s.id));
    END IF;
    RETURN jsonb_build_object('kind', 'handover', 'destination', s.destination,
        'order_number', s.order_number, 'code', code::text) || routing;
END;
$$;

-- A chat-issued page grant lives only as long as its binding: STOP, replacement (the old binding is stopped first)
-- and the retention purge (destination cleared) all expire it, whichever code path writes the subscription.
CREATE OR REPLACE FUNCTION public.ordelo_wa_expire_chat_grants ()
    RETURNS TRIGGER
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
BEGIN
    UPDATE
        order_access_grant
    SET
        expires_at = now()
    WHERE
        subscription_id = NEW.id
        AND expires_at > now();
    RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS ordelo_wa_subscription_expire_chat_grants ON public.ordelo_wa_subscription;

CREATE TRIGGER ordelo_wa_subscription_expire_chat_grants
    AFTER UPDATE OF stopped_at,
    destination ON public.ordelo_wa_subscription
    FOR EACH ROW
    WHEN (NEW.stopped_at IS NOT NULL OR NEW.destination IS NULL)
    EXECUTE FUNCTION public.ordelo_wa_expire_chat_grants ();

-- Retention (owner decision 7 December 2026). Daily; safe to re-run; touches only rows past their cutoff.
CREATE OR REPLACE FUNCTION public.ordelo_wa_purge ()
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    n_destination int;
    n_invitation int;
    n_delivery int;
    n_rich int;
BEGIN
    UPDATE
        ordelo_wa_subscription
    SET
        destination = NULL
    WHERE
        destination IS NOT NULL
        AND least (coalesce(stopped_at, expires_at), expires_at) < now() - interval '30 days';
    GET DIAGNOSTICS n_destination = ROW_COUNT;
    DELETE FROM ordelo_wa_invitation
    WHERE expires_at < now() - interval '7 days';
    GET DIAGNOSTICS n_invitation = ROW_COUNT;
    DELETE FROM ordelo_wa_order_event
    WHERE created_at < now() - interval '90 days';
    GET DIAGNOSTICS n_delivery = ROW_COUNT;
    -- S3: details go with the chat number; checks after a day.
    DELETE FROM ordelo_wa_rich r USING ordelo_wa_subscription s
    WHERE s.id = r.subscription_id
        AND s.destination IS NULL;
    GET DIAGNOSTICS n_rich = ROW_COUNT;
    DELETE FROM ordelo_wa_private p USING ordelo_wa_subscription s
WHERE s.id = p.subscription_id
    AND s.destination IS NULL;
    DELETE FROM ordelo_wa_rich_check
    WHERE created_at < now() - interval '1 day';
    RETURN jsonb_build_object('destinations_cleared', n_destination, 'invitations_deleted', n_invitation, 'deliveries_deleted', n_delivery, 'details_deleted', n_rich);
END;
$$;

REVOKE ALL ON FUNCTION public.ordelo_wa_purge () FROM PUBLIC, anon, authenticated, service_role;

SELECT
    cron.schedule ('job_ordelo_wa_purge', '40 3 * * *', 'SELECT public.ordelo_wa_purge()');

REVOKE ALL ON FUNCTION public.ordelo_wa_full_grant (text, bytea), public.ordelo_wa_full_grant_id (text, bytea), public.ordelo_wa_expire_chat_grants () FROM PUBLIC, anon, authenticated, service_role;

REVOKE ALL ON FUNCTION public.ordelo_wa_private_link_claim (uuid, text), public.ordelo_wa_handover_claim (uuid, text) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_private_link_claim (uuid, text), public.ordelo_wa_handover_claim (uuid, text) TO service_role;

REVOKE ALL ON FUNCTION public.ordelo_wa_rich_offer (text), public.ordelo_wa_rich_start (text, bytea, boolean), public.ordelo_wa_rich_claim (uuid, text), public.ordelo_wa_rich_verify (text, bytea, bytea, jsonb) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_rich_offer (text), public.ordelo_wa_rich_start (text, bytea, boolean), public.ordelo_wa_rich_claim (uuid, text), public.ordelo_wa_rich_verify (text, bytea, bytea, jsonb) TO service_role;

REVOKE ALL ON FUNCTION public.ordelo_wa_progress_enabled (text), public.ordelo_wa_progress_state (text), public.ordelo_wa_issue_invitation (text, bytea, bytea), public.ordelo_wa_redeem_invitation (text, text, text), public.ordelo_wa_stop (text), public.ordelo_wa_status (text, text), public.ordelo_wa_stage_order_events (text), public.ordelo_wa_order_event_claim (uuid), public.ordelo_wa_order_event_finish (uuid, boolean) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_progress_enabled (text), public.ordelo_wa_issue_invitation (text, bytea, bytea), public.ordelo_wa_redeem_invitation (text, text, text), public.ordelo_wa_stop (text), public.ordelo_wa_status (text, text), public.ordelo_wa_stage_order_events (text), public.ordelo_wa_order_event_claim (uuid), public.ordelo_wa_order_event_finish (uuid, boolean) TO service_role;
