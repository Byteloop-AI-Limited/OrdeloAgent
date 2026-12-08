-- =============================================================================================
-- ordelo_datamodels/notifications/ordelo_wa_receipt.sql
-- Ordelo WhatsApp payment receipt: at most one receipt per paid web order, claimed by the order-event ticket or the
-- invitation redeem, whichever comes first.
-- =============================================================================================
-- LIVE CHECK    New 8 Dec 2026 (plans/ordelo-wa-conversation/agent-run-order-events.md P2). Live by 8 Dec 2026; the claim-table
--                 join (ADR-0030) applied live 8 Dec 2026 ~16:22 UTC with owner approval.
-- OBJECTS       table  ordelo_wa_receipt          order_number PK -> food_order; subscription_id, ticket (NULL for an
--                                                 invitation), kind 'full' | 'summary', claimed_at. One row = sent once.
--               fn     ordelo_wa_receipt_take(uuid, uuid) -> jsonb   internal: claim the row for a live binding and
--                                                 build the payload, or NULL when unpaid or already claimed.
--               fn     ordelo_wa_receipt_claim(uuid) -> jsonb        peer, the event entry: result claimed |
--                                                 already_sent | not_paid | dropped | missing.
-- REQUIRES      notifications/ordelo_wa_progress.sql (ordelo_wa_subscription, ordelo_wa_order_event,
--                 ordelo_wa_invitation, ordelo_wa_progress_enabled, ordelo_wa_progress_state), food_order (with
--                 final_order_value, service_charge, delivery_fee, small_order_fee), order_item (modifications),
--                 restaurant_master, order_access_grant, order_customer_event, ordering/ordelo_wa_entry.sql,
--                 ordering/web_order_request.sql.
-- HOW TO RUN    Supabase SQL editor, whole file, one transaction. Idempotent (IF NOT EXISTS, CREATE OR REPLACE).
--                 Apply BEFORE the ordelo_wa_progress.sql that makes ordelo_wa_redeem_invitation call
--                 ordelo_wa_receipt_take (plpgsql resolves it only at run time, so the reverse order fails every
--                 paid-order redeem until this file is applied). Order: this file, then the P2-PEER code, then
--                 ordelo_wa_progress.sql. An older peer ignores 'receipt', so redeem would use up the once-only row.
-- SIDE EFFECTS  none (no pg_cron job; rows live and die with their food_order).
-- HOW IT FITS   Payment authorised -> staged order-event ticket -> peer ordelo_wa_order_event_claim -> peer
--                 ordelo_wa_receipt_claim(ticket) -> payment receipt sent directly (no model), then the event run.
--               Invitation redeemed after payment -> ordelo_wa_redeem_invitation stages no ticket, so it calls
--                 ordelo_wa_receipt_take itself and returns the payload under 'receipt'.
--               Both entries INSERT ... ON CONFLICT (order_number) DO NOTHING: the first wins, the other gets nothing.
--               Kind (owner Q17, OA ADR 0016 / RA ADR 0027 amendments of 8 Dec 2026): 'full' when the binding came
--                 from the chat's own ordering link (an ordelo_wa_entry_checkout claim of the order's checkout thread, ADR-0030, and
--                 the same destination) or from a redeemed invitation of an order whose page grant (not
--                 chat-issued) is 'full' or 'recovered'; otherwise 'summary'.
-- LIFECYCLE     receipt: absent -> claimed (once, never updated); deleted only with its food_order.
-- CALLED BY     restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/progress.py Progress.order_event() ->
--                 ordelo_wa_receipt_claim (P2-PEER, pending); graph.py redeem() -> ordelo_wa_redeem_invitation's
--                 'receipt' key (P2-PEER, pending).
--               sql  notifications/ordelo_wa_progress.sql ordelo_wa_redeem_invitation -> ordelo_wa_receipt_take.
--               No OrdeloAgent Python caller.
-- PYTHON MODEL  none
-- SECURITY      RLS on, no policies; table revoked from PUBLIC, anon, authenticated and service_role.
--                 ordelo_wa_receipt_claim: service_role only (SECURITY DEFINER). ordelo_wa_receipt_take: no role but
--                 the owner. The payload never carries the address, notes, recipient, handover code or an /o/ link.
-- TESTS         tests/sql/test_ordelo_wa_receipt_sql.py (every result, full vs summary, privacy, once-only across
--                 ticket and redeem, unpaid redeem); tests/sql/test_ordelo_wa_sql.py (grant fence).
-- GOTCHAS       Payload shape (keys): order_number, restaurant, mode ('delivery' | 'collection'), kind, state
--                 (ordelo_wa_progress_state), authorised_at (first payment_authorised event, or NULL), town (checkout
--                 storefront slug from web_session_meta, as on the event claim, or NULL; for the Track order URL); kind 'full'
--                 adds items [{product_name, quantity, price (unit), modifications (array)}], service_charge,
--                 delivery_fee, small_order_fee, final_order_value (the held amount). No discount is stored.
--               'Paid' is ordelo_wa_progress_state's rule: payment_status IS DISTINCT FROM 'requires_payment'.
--               ordelo_wa_issue_invitation accepts only a full grant today, so every invitation receipt is 'full';
--                 the invitation does not record its grant, so allowing other grants needs a column there first.
--               A paid order already cancelled when the ticket claims still returns 'claimed'; 'state' says so.
-- SEE ALSO      notifications/ordelo_wa_progress.sql; ordering/ordelo_wa_entry.sql; docs/ordelo-wa-operations.md;
--                 docs/adr/0016-orders-are-found-by-postcode-and-unlocked-by-house.md
-- =============================================================================================
CREATE TABLE IF NOT EXISTS public.ordelo_wa_receipt (
    order_number text PRIMARY KEY REFERENCES public.food_order (order_number) ON DELETE CASCADE,
    subscription_id uuid REFERENCES public.ordelo_wa_subscription (id) ON DELETE SET NULL,
    ticket uuid, -- the order-event ticket that claimed it; NULL when the invitation redeem claimed it (no FK: purged at 90 days)
    kind text NOT NULL CHECK (kind IN ('full', 'summary')),
    claimed_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE public.ordelo_wa_receipt ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.ordelo_wa_receipt FROM PUBLIC, anon, authenticated, service_role;

COMMENT ON TABLE public.ordelo_wa_receipt IS 'One payment receipt per paid web order, sent once to its linked Ordelo chat.';

-- Internal: claim the order's receipt for a live binding and build its payload. NULL when the order is unpaid or the
-- receipt was already claimed (by either entry). Callers check the binding first.
CREATE OR REPLACE FUNCTION public.ordelo_wa_receipt_take (p_subscription_id uuid, p_ticket uuid)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    s ordelo_wa_subscription%ROWTYPE;
    f food_order%ROWTYPE;
    receipt_kind text;
    payload jsonb;
BEGIN
    SELECT
        * INTO s
    FROM
        ordelo_wa_subscription
    WHERE
        id = p_subscription_id;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    SELECT
        * INTO f
    FROM
        food_order
    WHERE
        order_number = s.order_number;
    IF NOT FOUND OR f.payment_status IS NOT DISTINCT FROM 'requires_payment' THEN
        RETURN NULL;
    END IF;
    receipt_kind := CASE WHEN EXISTS (
            SELECT
                1
            FROM
                ordelo_wa_entry e
                JOIN ordelo_wa_entry_checkout c ON c.token_hash = e.token_hash
                JOIN web_order_request r ON r.thread_id = c.thread_id
            WHERE
                r.order_number = s.order_number
                AND e.destination = s.destination)
            OR (EXISTS (
                SELECT
                    1
                FROM
                    ordelo_wa_invitation i
                WHERE
                    i.order_number = s.order_number
                    AND i.redeemed_at IS NOT NULL)
                AND EXISTS (
                    SELECT
                        1
                    FROM
                        order_access_grant g
                    WHERE
                        g.order_number = s.order_number
                        AND g.kind = 'page_token'
                        AND g.source_grant_id IS NULL
                        AND g.detail_level IN ('full', 'recovered'))) THEN
        'full'
    ELSE
        'summary'
    END;
    INSERT INTO ordelo_wa_receipt (order_number, subscription_id, ticket, kind)
        VALUES (s.order_number, s.id, p_ticket, receipt_kind)
    ON CONFLICT (order_number)
        DO NOTHING;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    payload := jsonb_build_object('order_number', f.order_number, 'restaurant', (
            SELECT
                rm.rest_name
            FROM restaurant_master rm
            WHERE
                rm.rest_ref = split_part(f.order_number, '-', 1)), 'mode', CASE WHEN f.action = 'takeaway' THEN
            'collection'
        ELSE
            'delivery'
        END, 'kind', receipt_kind, 'state', ordelo_wa_progress_state (f.order_number) ->> 'state', 'authorised_at', (
            SELECT
                min(e.occurred_at)
            FROM order_customer_event e
            WHERE
                e.order_number = f.order_number
                AND e.event_type = 'payment_authorised'), 'town', (
            SELECT
                m.town_slug
            FROM web_order_request r
            JOIN web_session_meta m USING (thread_id)
        WHERE
            r.order_number = f.order_number));
    IF receipt_kind = 'full' THEN
        payload := payload || jsonb_build_object('items', coalesce((
                SELECT
                    jsonb_agg(jsonb_build_object('product_name', oi.product_name, 'quantity', oi.quantity, 'price', oi.price, 'modifications', coalesce(to_jsonb(oi.modifications), '[]'::jsonb)) ORDER BY oi.ctid)
                FROM order_item oi
                WHERE
                    oi.order_id = f.order_id), '[]'::jsonb), 'service_charge', f.service_charge, 'delivery_fee', f.delivery_fee, 'small_order_fee', f.small_order_fee, 'final_order_value', f.final_order_value);
    END IF;
    RETURN payload;
END;
$$;

-- Peer, the event entry: the payment receipt for the binding behind a claimed order-event ticket, once per order.
CREATE OR REPLACE FUNCTION public.ordelo_wa_receipt_claim (p_ticket uuid)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    s ordelo_wa_subscription%ROWTYPE;
    payload jsonb;
BEGIN
    SELECT
        b.* INTO s
    FROM
        ordelo_wa_subscription b
        JOIN ordelo_wa_order_event q ON q.subscription_id = b.id
    WHERE
        q.id = p_ticket
        AND q.outcome IN ('attempted', 'accepted', 'unconfirmed')
    FOR UPDATE
        OF b;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'missing');
    END IF;
    IF s.stopped_at IS NOT NULL OR s.expires_at <= now() OR s.destination IS NULL OR NOT ordelo_wa_progress_enabled (s.order_number) THEN
        RETURN jsonb_build_object('result', 'dropped');
    END IF;
    IF EXISTS (
        SELECT
            1
        FROM
            ordelo_wa_receipt
        WHERE
            order_number = s.order_number) THEN
    RETURN jsonb_build_object('result', 'already_sent');
END IF;
    payload := ordelo_wa_receipt_take (s.id, p_ticket);
    IF payload IS NOT NULL THEN
        RETURN jsonb_build_object('result', 'claimed') || payload;
    END IF;
    -- take() returns NULL for an unpaid order, or when a concurrent redeem claimed the row first.
    IF EXISTS (
        SELECT
            1
        FROM
            ordelo_wa_receipt
        WHERE
            order_number = s.order_number) THEN
    RETURN jsonb_build_object('result', 'already_sent');
END IF;
    RETURN jsonb_build_object('result', 'not_paid');
END;
$$;

COMMENT ON FUNCTION public.ordelo_wa_receipt_claim (uuid) IS 'Peer: claim the payment receipt for a claimed order-event ticket, at most once per order.';

REVOKE ALL ON FUNCTION public.ordelo_wa_receipt_take (uuid, uuid) FROM PUBLIC, anon, authenticated, service_role;

REVOKE ALL ON FUNCTION public.ordelo_wa_receipt_claim (uuid) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_receipt_claim (uuid) TO service_role;
