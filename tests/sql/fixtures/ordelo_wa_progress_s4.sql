-- =============================================================================================
-- DESCRIPTION   One-time progress invitations, order-scoped chat subscriptions and a peer-only delivery queue.
-- LIVE CHECK    Additive expansion. Off unless ORDELO_WA_PROGRESS_MODE is test or on.
-- OBJECTS       tables ordelo_wa_invitation, ordelo_wa_subscription, ordelo_wa_delivery and ordelo_wa_* functions below
-- DOMAIN        Ordelo WhatsApp progress and pickup estimates from current order facts.
-- PARAMETERS    Full order grant at issuance; hashed invitation and claimed sender at redemption.
-- RETURNS       Progress and timing only. The peer never reads private order payloads.
-- VALIDATION    One active subscription per order; one-use invitations; 24 h messaging window.
-- TRIGGERS      none. Existing customer sweep reconciles committed state.
-- CALLED BY     utils_common/ordelo_wa/progress.py; restaurant-agents apps/ordelo_agg/ordelo_wa_agent/progress.py
-- PYTHON MODEL  none
-- SECURITY      RLS, service-role RPCs only. Random delivery ticket is an operation-specific claim.
-- TESTS         tests/sql/test_ordelo_wa_sql.py
-- GOTCHAS       Unsigned webhook sender is a claim. Ambiguous provider attempts are never repeated.
-- SEE ALSO      ordering/ordelo_wa_order.sql; plans/archive/ordelo-whatsapp-aggregator/all-phases.md
-- =============================================================================================
CREATE TABLE IF NOT EXISTS public.ordelo_wa_invitation (
    order_number text PRIMARY KEY REFERENCES public.ordelo_wa_order ON DELETE CASCADE,
    secret_hash bytea NOT NULL UNIQUE,
    expires_at timestamptz NOT NULL,
    redeemed_at timestamptz
);

CREATE TABLE IF NOT EXISTS public.ordelo_wa_subscription (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    order_number text NOT NULL REFERENCES public.ordelo_wa_order ON DELETE CASCADE,
    destination text NOT NULL CHECK (destination ~ '^[1-9][0-9]{6,14}$'),
    expires_at timestamptz NOT NULL,
    stopped_at timestamptz,
    staged_state jsonb
);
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

ALTER TABLE public.ordelo_wa_invitation ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ordelo_wa_subscription ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ordelo_wa_delivery ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.ordelo_wa_invitation, public.ordelo_wa_subscription, public.ordelo_wa_delivery
    FROM PUBLIC, anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION public.ordelo_wa_progress_enabled(p_order_number text)
RETURNS boolean LANGUAGE sql STABLE SET search_path = public AS $$
    SELECT EXISTS (
        SELECT 1 FROM ordelo_wa_order w JOIN food_order f USING (order_number)
        JOIN ordelo_config c ON c.config_key = 'ORDELO_WA_PROGRESS_MODE'
        WHERE w.order_number = p_order_number
          AND (c.config_value = 'on'
               OR (c.config_value = 'test' AND split_part(f.order_number, '-', 1) = 'STRK'
                   AND f.payment_mode = 'test' AND order_has_test_item(f.order_number)
                   AND NOT EXISTS (SELECT 1 FROM order_item i WHERE i.order_id = f.order_id
                                   AND i.product_name IS DISTINCT FROM 'TEST3100')))
    );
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
        SELECT order_number, ordelo_wa_progress_state(order_number)
            || jsonb_build_object('order_number', order_number) AS state
        FROM ordelo_wa_subscription
        WHERE destination = p_sender AND stopped_at IS NULL AND expires_at > now()
          AND (p_order_number IS NULL OR order_number = p_order_number)
          AND ordelo_wa_progress_enabled(order_number)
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

REVOKE ALL ON FUNCTION public.ordelo_wa_progress_enabled(text), public.ordelo_wa_progress_state(text),
    public.ordelo_wa_issue_invitation(text, bytea, bytea), public.ordelo_wa_redeem_invitation(text, text),
    public.ordelo_wa_stop(text), public.ordelo_wa_status(text, text), public.ordelo_wa_stage_progress(text),
    public.ordelo_wa_claim(uuid), public.ordelo_wa_finish(uuid, boolean) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_progress_enabled(text),
    public.ordelo_wa_issue_invitation(text, bytea, bytea), public.ordelo_wa_redeem_invitation(text, text),
    public.ordelo_wa_stop(text), public.ordelo_wa_status(text, text), public.ordelo_wa_stage_progress(text),
    public.ordelo_wa_claim(uuid), public.ordelo_wa_finish(uuid, boolean) TO service_role;
