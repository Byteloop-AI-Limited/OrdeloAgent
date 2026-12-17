-- MIGRATION (history; do not edit the statements below)
-- Applied to live: 17 Dec 2026 (conductor, owner-authorised; dry run with rollback on live first; one handover_claim overload; drift_check clean for these objects).
-- Current definitions now live in: notifications/ordelo_wa_progress.sql and ordering/ordelo_wa_entry.sql.
-- Purpose: frozen final chat progress, order-scoped stop, checkout preferences and dispatch-specific handover.
-- Do not apply until the migration has passed the isolated HEAD-schema upgrade proof.
CREATE TABLE IF NOT EXISTS public.ordelo_wa_checkout_preference (
    order_number text PRIMARY KEY REFERENCES public.food_order(order_number) ON DELETE CASCADE,
    whatsapp_updates boolean NOT NULL,
    share_delivery_code boolean NOT NULL DEFAULT false,
    revision integer NOT NULL DEFAULT 1 CHECK (revision > 0)
);
ALTER TABLE public.ordelo_wa_checkout_preference ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.ordelo_wa_checkout_preference FROM PUBLIC, anon, authenticated, service_role;

-- Apply the structural changes first, then seed only on the first installation.
DO $migration$
DECLARE
    had_source boolean;
    had_final boolean;
BEGIN
    SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid='public.ordelo_wa_subscription'::regclass
                   AND attname='source' AND NOT attisdropped) INTO had_source;
    SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid='public.ordelo_wa_subscription'::regclass
                   AND attname='final_milestone' AND NOT attisdropped) INTO had_final;
    ALTER TABLE public.ordelo_wa_subscription ADD COLUMN IF NOT EXISTS final_milestone jsonb;
    ALTER TABLE public.ordelo_wa_subscription ADD COLUMN IF NOT EXISTS source text NOT NULL DEFAULT 'invitation';
    ALTER TABLE public.ordelo_wa_subscription ADD COLUMN IF NOT EXISTS share_delivery_code boolean NOT NULL DEFAULT FALSE;
    ALTER TABLE public.ordelo_wa_subscription ADD COLUMN IF NOT EXISTS code_dispatch_id bigint;

    IF NOT had_source THEN
        UPDATE public.ordelo_wa_subscription s SET code_dispatch_id = p.code_dispatch_id
        FROM public.ordelo_wa_private p
        WHERE p.subscription_id = s.id AND s.code_dispatch_id IS NULL AND p.code_dispatch_id IS NOT NULL;
        -- A redeemed invitation makes checkout/destination evidence ambiguous: preserve invitation proof.
        UPDATE public.ordelo_wa_subscription s SET source='entry'
        FROM public.web_order_request r
        JOIN public.ordelo_wa_entry_checkout c ON c.thread_id=r.thread_id
        JOIN public.ordelo_wa_entry e ON e.token_hash=c.token_hash
        WHERE r.order_number=s.order_number AND s.destination=e.destination
          AND s.source='invitation' AND s.stopped_at IS NULL
          AND NOT EXISTS (SELECT 1 FROM public.ordelo_wa_invitation i
                          WHERE i.order_number=s.order_number AND i.redeemed_at IS NOT NULL);
    END IF;
    IF NOT had_final THEN
        UPDATE public.ordelo_wa_subscription s SET final_milestone = q.milestone
        FROM (SELECT DISTINCT ON (subscription_id) subscription_id, milestone
              FROM public.ordelo_wa_order_event
              WHERE milestone->>'state' IN ('delivered','collected','cancelled')
              ORDER BY subscription_id, version DESC) q
        WHERE s.id=q.subscription_id AND s.stopped_at IS NULL AND s.expires_at > now()
          AND s.final_milestone IS NULL;
    END IF;
END;
$migration$;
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

CREATE OR REPLACE FUNCTION public.ordelo_wa_entry_subscribe (p_order_number text, p_thread_id text)
    RETURNS boolean
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    e ordelo_wa_entry%ROWTYPE;
    SNAPSHOT jsonb;
BEGIN
    -- Same order-row lock as the preferences RPC, including when no preference row exists yet.
    PERFORM 1 FROM food_order WHERE order_number = p_order_number FOR UPDATE;
    IF EXISTS (SELECT 1 FROM ordelo_wa_checkout_preference
               WHERE order_number = p_order_number AND NOT whatsapp_updates) THEN
        RETURN FALSE;
    END IF;
    SELECT
        en.* INTO e
    FROM
        ordelo_wa_entry_checkout c
        JOIN ordelo_wa_entry en ON en.token_hash = c.token_hash
    WHERE
        c.thread_id = p_thread_id;
    IF NOT FOUND OR NOT ordelo_wa_progress_enabled (p_order_number) OR e.created_at + interval '23 hours 50 minutes' <= now() THEN
        RETURN FALSE;
    END IF;
    UPDATE
        ordelo_wa_subscription
    SET
        stopped_at = now()
    WHERE
        order_number = p_order_number
        AND stopped_at IS NULL
        AND expires_at <= now();
    -- Staged at the current state: nothing is sent until the order moves on (normally its payment).
    SNAPSHOT := ordelo_wa_progress_state (p_order_number);
    INSERT INTO ordelo_wa_subscription (order_number, destination, expires_at, staged_state, sent_state, source)
        VALUES (p_order_number, e.destination, e.created_at + interval '23 hours 50 minutes', snapshot, snapshot, 'entry')
    ON CONFLICT (order_number)
WHERE
    stopped_at IS NULL
        DO NOTHING;
    RETURN FOUND;
END;
$$;
-- The checkout preferences table and grants are installed at the start of this migration.

-- The caller holds its checkout advisory lock. Locking this row also protects direct RPC callers.
-- Result: {result:'saved'|'stale_preferences', preferences:{whatsapp_updates,share_delivery_code,revision}},
-- or {result:'unavailable'} when the order/thread/unpaid ownership check fails.
CREATE OR REPLACE FUNCTION public.ordelo_wa_checkout_preferences(
    p_order_number text, p_thread_id text, p_updates boolean, p_share boolean,
    p_revision integer DEFAULT NULL, p_create boolean DEFAULT false)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    pref ordelo_wa_checkout_preference%ROWTYPE;
    linked boolean;
    delivery boolean;
    wanted_updates boolean;
    wanted_share boolean;
    existing_updates boolean;
    was_updates boolean;
    value jsonb;
BEGIN
    SELECT f.action = 'delivery', EXISTS (
        SELECT 1 FROM ordelo_wa_entry_checkout c JOIN ordelo_wa_entry e ON e.token_hash=c.token_hash
        WHERE c.thread_id=r.thread_id AND e.created_at + interval '23 hours 50 minutes' > now()
    ) INTO delivery, linked
    FROM web_order_request r JOIN food_order f USING (order_number)
    WHERE r.order_number=p_order_number AND r.thread_id=p_thread_id
      AND f.origin_channel='web' AND f.payment_status='requires_payment'
    FOR UPDATE OF f;
    IF NOT FOUND THEN RETURN jsonb_build_object('result','unavailable'); END IF;
    wanted_updates := coalesce(p_updates,false) AND linked;
    wanted_share := coalesce(p_share,false) AND wanted_updates AND delivery;
    SELECT EXISTS(SELECT 1 FROM ordelo_wa_subscription
      WHERE order_number=p_order_number AND stopped_at IS NULL AND expires_at > now())
      INTO existing_updates;
    INSERT INTO ordelo_wa_checkout_preference(order_number, whatsapp_updates, share_delivery_code)
    VALUES (p_order_number, CASE WHEN p_create THEN wanted_updates ELSE existing_updates END,
            CASE WHEN p_create THEN wanted_share ELSE false END)
    ON CONFLICT DO NOTHING;
    SELECT * INTO pref FROM ordelo_wa_checkout_preference WHERE order_number=p_order_number FOR UPDATE;
    value := jsonb_build_object('whatsapp_updates',pref.whatsapp_updates,
        'share_delivery_code',pref.share_delivery_code,'revision',pref.revision);
    IF (pref.whatsapp_updates, pref.share_delivery_code) IS DISTINCT FROM (wanted_updates, wanted_share)
       AND p_revision IS DISTINCT FROM pref.revision THEN
        RETURN jsonb_build_object('result','stale_preferences','preferences',value);
    END IF;
    was_updates := pref.whatsapp_updates;
    -- Record an accepted change before invoking the legacy subscriber; both writes roll back on failure.
    IF (pref.whatsapp_updates, pref.share_delivery_code) IS DISTINCT FROM (wanted_updates,wanted_share) THEN
        UPDATE ordelo_wa_checkout_preference SET whatsapp_updates=wanted_updates,
          share_delivery_code=wanted_share, revision=revision+1
        WHERE order_number=p_order_number RETURNING * INTO pref;
    END IF;
    IF NOT wanted_updates THEN
        PERFORM ordelo_wa_stop_order(p_order_number,'checkout_opt_out');
    ELSE
        IF p_create OR NOT was_updates THEN
            PERFORM ordelo_wa_entry_subscribe(p_order_number,p_thread_id);
        END IF;
        UPDATE ordelo_wa_subscription SET share_delivery_code=wanted_share
        WHERE order_number=p_order_number AND stopped_at IS NULL AND source='entry'
          AND destination=(SELECT e.destination FROM ordelo_wa_entry_checkout c
             JOIN ordelo_wa_entry e ON e.token_hash=c.token_hash WHERE c.thread_id=p_thread_id);
        IF NOT FOUND THEN RAISE EXCEPTION 'checkout binding unavailable'; END IF;
    END IF;
    RETURN jsonb_build_object('result','saved','preferences',jsonb_build_object(
      'whatsapp_updates',pref.whatsapp_updates,'share_delivery_code',pref.share_delivery_code,'revision',pref.revision));
END;
$$;
REVOKE ALL ON FUNCTION public.ordelo_wa_checkout_preferences(text,text,boolean,boolean,integer,boolean) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.ordelo_wa_checkout_preferences(text,text,boolean,boolean,integer,boolean) TO service_role;


REVOKE ALL ON FUNCTION public.ordelo_wa_stop_order(text,text), public.ordelo_wa_effective_milestone(uuid), public.ordelo_wa_handover_claim(uuid,text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.ordelo_wa_stop_order(text,text), public.ordelo_wa_effective_milestone(uuid), public.ordelo_wa_handover_claim(uuid,text) TO service_role;

-- Test helpers stop their binding before touching workflow rows.
CREATE OR REPLACE FUNCTION cleanup_delivery_order (p_order_number text)
    RETURNS text
    AS $$
DECLARE
    v_dispatch_count integer;
    v_detail_count integer;
    v_summary_count integer;
    v_inflight_count integer;
    v_total_count integer;
BEGIN
    PERFORM public.ordelo_wa_stop_order(p_order_number, 'test_cleanup');
    -- Check if order exists
    IF NOT EXISTS (
        SELECT
            1
        FROM
            delivery_summary
        WHERE
            order_number = p_order_number) THEN
    RETURN 'Order ' || p_order_number || ' not found';
END IF;
    -- Delete from delivery_inflight (must be first due to foreign key constraints)
    DELETE FROM delivery_inflight
    WHERE dispatch_id IN (
            SELECT
                dispatch_id
            FROM
                delivery_detail
            WHERE
                order_number = p_order_number);
    GET DIAGNOSTICS v_inflight_count = ROW_COUNT;
    -- Delete from delivery_dispatch
    DELETE FROM delivery_dispatch
    WHERE order_number = p_order_number;
    -- Delete from delivery_detail
    DELETE FROM delivery_detail
    WHERE order_number = p_order_number;
    GET DIAGNOSTICS v_dispatch_count = ROW_COUNT;
    -- Delete from delivery_detail
    DELETE FROM delivery_detail
    WHERE order_number = p_order_number;
    GET DIAGNOSTICS v_detail_count = ROW_COUNT;
    -- Delete from delivery_summary
    DELETE FROM delivery_summary
    WHERE order_number = p_order_number;
    GET DIAGNOSTICS v_summary_count = ROW_COUNT;
    -- Calculate total deletions
    v_total_count := v_inflight_count + v_dispatch_count + v_detail_count + v_summary_count;

    RETURN 'Order ' || p_order_number || ' cleaned up. Deleted: ' || v_summary_count || ' summary, ' || v_detail_count || ' detail, ' || v_dispatch_count || ' dispatch, ' || v_inflight_count || ' inflight records. Total: ' || v_total_count;
END;
$$
LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION test_reset_order_and_dispatch (p_order_number text)
    RETURNS text
    AS $$
DECLARE
    v_inflight_deleted integer;
    v_dispatch_deleted integer;
    v_detail_deleted integer;
    v_summary_updated integer;
BEGIN
    PERFORM public.ordelo_wa_stop_order(p_order_number, 'test_reset');
    -- Delete inflight rows for the order
    DELETE FROM delivery_inflight
    WHERE order_number = p_order_number;
    GET DIAGNOSTICS v_inflight_deleted = ROW_COUNT;
    -- Delete dispatch rows for the order
    DELETE FROM delivery_dispatch
    WHERE order_number = p_order_number;
    GET DIAGNOSTICS v_dispatch_deleted = ROW_COUNT;
    -- Delete delivery detail rows for the order
    DELETE FROM delivery_detail
    WHERE order_number = p_order_number;
    GET DIAGNOSTICS v_detail_deleted = ROW_COUNT;
    -- Reset summary status to unassigned; Bypass rest confirmation
    UPDATE
        delivery_summary
    SET
        status = 'restaurant_unconfirmed',
        restaurant_confirmation_status = 'restaurant_unconfirmed',
        pickup_time = NULL,
        dtts = CURRENT_TIMESTAMP
    WHERE
        order_number = p_order_number;
    GET DIAGNOSTICS v_summary_updated = ROW_COUNT;
    -- Reset summary status to unassigned; Bypass rest confirmation
    -- UPDATE delivery_summary
    -- SET
    -- status = 'unassigned',
    -- restaurant_confirmation_status = 'auto_accept',
    -- pickup_time = current_timestamp + interval '10 minutes',
    -- dtts = current_timestamp
    -- WHERE order_number = p_order_number;
    -- GET DIAGNOSTICS v_summary_updated = ROW_COUNT;
    RETURN format('Order %s reset (inflight deleted=%s, dispatch deleted=%s, detail deleted=%s, summary updated=%s)', p_order_number, v_inflight_deleted, v_dispatch_deleted, v_detail_deleted, v_summary_updated);
END;
$$
LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION test_reset_takeaway_order (p_order_number text)
    RETURNS text
    AS $$
DECLARE
    v_summary_updated integer;
BEGIN
    PERFORM public.ordelo_wa_stop_order(p_order_number, 'test_reset');
    -- Reset takeaway summary status to restaurant_unconfirmed
    UPDATE
        takeaway_summary
    SET
        status = 'restaurant_unconfirmed',
        restaurant_confirmation_status = 'restaurant_unconfirmed',
        pickup_time = NULL,
        dtts = CURRENT_TIMESTAMP
    WHERE
        order_number = p_order_number;
    GET DIAGNOSTICS v_summary_updated = ROW_COUNT;

    RETURN format('Takeaway order %s reset (summary updated=%s)', p_order_number, v_summary_updated);
END;
$$
LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION clear_dispatch ()
    RETURNS void
    AS $$
DECLARE
    v_order_number text;
BEGIN
    SELECT order_number INTO v_order_number FROM delivery_dispatch ORDER BY dtts DESC LIMIT 1;
    IF v_order_number IS NOT NULL THEN
        PERFORM public.ordelo_wa_stop_order(v_order_number, 'test_clear_dispatch');
        DELETE FROM delivery_dispatch WHERE order_number = v_order_number;
    END IF;
END;
$$
LANGUAGE plpgsql;

