-- MIGRATION (history; do not edit the statements below)
-- Applied to live: 2026-12-19 00:45 GMT, in ONE transaction: parts A to E, steps 1 to 5, then part F, in that order (stage 1 of
--   plans/web-customer-contact/plan.md). Parts A to E (whole files) and steps 1 to 5 were run from the SQL worktree at commit 038a65e7;
--   part F was run from the main checkout's notebooks/local-testing-using-db-updates/reset_customer_first_interaction.sql with the
--   REVOKE already added (committed 42 s later as 17f64648). Later commits changed only comments in those files. This file was rewritten
--   on 2026-12-19, at the owner's request, from "the targeted statements only" into the full record of that transaction.
-- Current definitions now live in: ordering/order_closed_at.sql (part A)
--   core/customer_master.sql (part B)
--   ordering/customer_contact.sql (part C)
--   restaurant_admin/customer_contact_reveal.sql (part D)
--   restaurant_admin/restaurant_customer_disclosure.sql (part E)
--   delivery/init_delivery.sql, takeaway/init_takeaway.sql (1)
--   restaurant_admin/restaurant_ready_adjust_notices.sql (2)
--   dispatch/delivery_dispatch.sql, dispatch/rider_offer_alert.sql (3)
--   ordering/ordelo_wa_entry.sql (4)
--   ordering/ordelo_wa_profile.sql (5)
--   notebooks/local-testing-using-db-updates/reset_customer_first_interaction.sql (part F)
-- Purpose: Stage 1 of the web customer contact change (ADR 0025, ADR 0026): customer_master.cust_phone with the stage-1 RLS fallback, the
--   order closed_at stamp, the contact projection and the audited Contact customer reveal, postcode-only Ordelo customer labels, the W-id
--   placeholder in init_*, the receipt's can_reveal_contact, customer_postcode in rider offers, the checkout phone prefill, the saved
--   contact, and the operator-only reset helper. It is compatible with the code deployed on 2026-12-19: no signature that deployed code
--   calls changes except remember/forget, whose new trailing parameters have defaults.
-- Left out on purpose: statements of the whole files that changed nothing on live (CREATE TABLE IF NOT EXISTS customer_master, the
--   unchanged restaurant_owns_customer() and outward_postcode() with their comments and grants); the reset file's preview call (default
--   p_apply_reset = false, so it changed nothing).
-- Re-running: every statement is CREATE OR REPLACE / IF NOT EXISTS / DROP ... IF EXISTS / a guarded DO block, so it is safe to re-run. Do
--   not re-apply dispatch/delivery_dispatch.sql or the Ordelo WhatsApp owner files as a whole instead of parts 3 to 5 (see 3 and
--   docs/to-do.md "Commit the live-applied SQL").
-- Grants not written here: Supabase's default privileges grant EXECUTE on every new public function to anon, authenticated and
--   service_role, so after the REVOKEs below service_role still holds EXECUTE on order_summary_stamp_closed_at() and
--   reset_customer_first_interaction(). CREATE OR REPLACE keeps the existing grants of t_receipt_snapshot() (service_role) and of
--   init_delivery(), init_takeaway() and delivery_dispatch_whook_statement() (PUBLIC, anon, authenticated, service_role).
-- Checked 2026-12-19: a throwaway Postgres was built with the PRE-change schema (tests/sql/conftest.py at 076fb3ad, the commit before
--   this work, plus Supabase's default privileges), so cust_phone, closed_at, ordelo_wa_profile.contact, customer_contact_reveal and the
--   policy did not exist; this file was applied once, and every object it touches (pg_get_functiondef, EXECUTE grants, comments,
--   columns, constraints, RLS, policies, triggers, indexes, table grants) then matched the live catalogue, read in a READ ONLY
--   transaction. A second run changed nothing. Only the 4-argument remember/forget exist, both locally and live.
-- The feature files above are the current truth; this file only records the one-off change.

-- ---------------------------------------------------------------------------------------------
-- A. ordering/order_closed_at.sql (new; whole file): delivery_summary.closed_at and takeaway_summary.closed_at, stamped by a
--    BEFORE trigger when the status becomes terminal. Existing orders keep NULL (no backfill).
-- ---------------------------------------------------------------------------------------------

-- ---------------------------------------------------------------------------------------------
-- alter delivery_summary / takeaway_summary ADD COLUMN closed_at
--   When the order's summary status became terminal; NULL while open or when the time is unknown (history).
-- ---------------------------------------------------------------------------------------------
ALTER TABLE public.delivery_summary
    ADD COLUMN IF NOT EXISTS closed_at timestamp with time zone; -- set by trigger_delivery_summary_closed_at

ALTER TABLE public.takeaway_summary
    ADD COLUMN IF NOT EXISTS closed_at timestamp with time zone; -- set by trigger_takeaway_summary_closed_at

COMMENT ON COLUMN public.delivery_summary.closed_at IS 'When status became terminal (completed, timedout, declined); NULL while open or unknown. Stamped by order_summary_stamp_closed_at().';

COMMENT ON COLUMN public.takeaway_summary.closed_at IS 'When status became terminal (completed, declined); NULL while open or unknown. Stamped by order_summary_stamp_closed_at().';

-- ---------------------------------------------------------------------------------------------
-- function order_summary_stamp_closed_at() -> trigger
--   BEFORE INSERT OR UPDATE OF status on either summary. Terminal statuses: completed, timedout, declined.
--   Entering a terminal status (or moving between two) stamps now(); staying in the same one keeps the stamp, even NULL;
--   leaving the terminal set clears it. Data: sets NEW.closed_at only.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.order_summary_stamp_closed_at ()
    RETURNS TRIGGER
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
BEGIN
    IF NEW.status IN ('completed', 'timedout', 'declined') THEN
        IF TG_OP = 'UPDATE' AND OLD.status IS NOT DISTINCT FROM NEW.status THEN
            NEW.closed_at := OLD.closed_at; -- a re-write never moves the stamp, and never invents one for history
        ELSE
            NEW.closed_at := now();
        END IF;
    ELSE
        NEW.closed_at := NULL;
    END IF;
    RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION public.order_summary_stamp_closed_at () FROM PUBLIC, anon, authenticated;

COMMENT ON FUNCTION public.order_summary_stamp_closed_at () IS 'Trigger: stamp summary closed_at when status enters completed/timedout/declined; clear it when status leaves them.';

-- ---------------------------------------------------------------------------------------------
-- trigger trigger_delivery_summary_closed_at / trigger_takeaway_summary_closed_at
--   BEFORE INSERT OR UPDATE OF status FOR EACH ROW -> order_summary_stamp_closed_at().
-- ---------------------------------------------------------------------------------------------
DROP TRIGGER IF EXISTS trigger_delivery_summary_closed_at ON public.delivery_summary;

CREATE TRIGGER trigger_delivery_summary_closed_at
    BEFORE INSERT OR UPDATE OF status ON public.delivery_summary
    FOR EACH ROW
    EXECUTE FUNCTION public.order_summary_stamp_closed_at ();

DROP TRIGGER IF EXISTS trigger_takeaway_summary_closed_at ON public.takeaway_summary;

CREATE TRIGGER trigger_takeaway_summary_closed_at
    BEFORE INSERT OR UPDATE OF status ON public.takeaway_summary
    FOR EACH ROW
    EXECUTE FUNCTION public.order_summary_stamp_closed_at ();

-- ---------------------------------------------------------------------------------------------
-- B. core/customer_master.sql (whole file; only these statements changed live): cust_phone, its CHECK, RLS on with the stage-1
--    fallback policy for anon (non-web rows only; ELAS still uses the anon key), authenticated revoked, the comments.
-- ---------------------------------------------------------------------------------------------

-- The checkout contact phone: digits-only E.164 (no '+'), set by web checkout only. NULL for every existing row.
ALTER TABLE public.customer_master
    ADD COLUMN IF NOT EXISTS cust_phone text;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT
            1
        FROM
            pg_constraint
        WHERE
            conrelid = 'public.customer_master'::regclass
            AND conname = 'customer_master_cust_phone_check') THEN
        ALTER TABLE public.customer_master
            ADD CONSTRAINT customer_master_cust_phone_check CHECK (cust_phone ~ '^[1-9][0-9]{6,14}$');
    END IF;
END
$$;

-- ---------------------------------------------------------------------------------------------
-- Access (stage-1 fallback, plans/web-customer-contact/plan.md §5.1 and §8.1)
--   RLS on. authenticated gets nothing. anon keeps its table grants but one policy limits it to non-web rows.
--   Explicit grants make the intended anon rights independent of Supabase's default privileges.
-- ---------------------------------------------------------------------------------------------
ALTER TABLE public.customer_master ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.customer_master FROM PUBLIC, authenticated;

REVOKE TRUNCATE, REFERENCES, TRIGGER ON public.customer_master FROM anon;

GRANT SELECT, INSERT, UPDATE, DELETE ON public.customer_master TO anon;

DROP POLICY IF EXISTS customer_master_anon_non_web ON public.customer_master;

CREATE POLICY customer_master_anon_non_web ON public.customer_master
    FOR ALL TO anon
        USING (cust_id !~ '^W')
        WITH CHECK (cust_id !~ '^W');

-- ---------------------------------------------------------------------------------------------
-- Database comments (COMMENT ON): the one-line descriptions above, stored in the catalogue so Supabase Studio
-- shows them. Applied to live with the rest of this file on 2026-12-19 (stage 1 of plans/web-customer-contact/plan.md).
-- ---------------------------------------------------------------------------------------------
COMMENT ON TABLE public.customer_master IS 'Customer identity, checkout contact phone and address. cust_id is the customer key (a WhatsApp number or a web W-id, one per order); cust_phone is the checkout contact phone.';

COMMENT ON COLUMN public.customer_master.cust_phone IS 'Checkout contact phone, digits-only E.164 (no +). Set by web checkout only; never copied from a WhatsApp wa_id. Read through order_customer_contact().';

COMMENT ON POLICY customer_master_anon_non_web ON public.customer_master IS 'Stage-1 fallback: anon reaches only non-web rows (cust_id not starting with W) until ELAS uses the service key.';

-- ---------------------------------------------------------------------------------------------
-- C. ordering/customer_contact.sql (new; whole file): customer_display_name, order_customer_contact, rider_customer_contact.
-- ---------------------------------------------------------------------------------------------

-- ---------------------------------------------------------------------------------------------
-- function customer_display_name(p_name text, p_key text) -> text
--   The trimmed name, or NULL when the name is blank, equals the customer key, or looks like a phone number
--   (digits and spaces, 7 or more, optional leading '+'). Pure; reads and writes no tables.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.customer_display_name (p_name text, p_key text)
    RETURNS text
    LANGUAGE sql
    IMMUTABLE
    AS $$
    SELECT
        CASE WHEN nullif(btrim(p_name), '') IS NULL
            OR btrim(p_name) = btrim(coalesce(p_key, ''))
            OR btrim(p_name) ~ '^\+?[0-9 ]{7,}$' THEN
            NULL
        ELSE
            btrim(p_name)
        END
$$;

-- ---------------------------------------------------------------------------------------------
-- function order_customer_contact(p_order_number varchar) -> jsonb
--   {result, name, phone, phone_source}
--     'ok'          a phone exists: phone (digits-only E.164), phone_source 'checkout' | 'whatsapp_number', name (may be NULL)
--     'no_contact'  the order exists but no phone is known (name-only legacy row, BSUID-shaped key, W-id without cust_phone)
--     'not_found'   no such order
--   name, phone and phone_source are JSON null unless result is 'ok'.
--   Joins food_order.recipient to customer_master. Reads food_order, customer_master; writes nothing.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.order_customer_contact (p_order_number varchar)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_key text;
    v_channel text;
    v_name text;
    v_cust_phone text;
    v_phone text;
    v_source text;
BEGIN
    SELECT
        f.recipient,
        f.origin_channel,
        cm.cust_name,
        cm.cust_phone INTO v_key,
        v_channel,
        v_name,
        v_cust_phone
    FROM
        public.food_order f
        LEFT JOIN public.customer_master cm ON cm.cust_id = f.recipient
    WHERE
        f.order_number = p_order_number;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found', 'name', NULL, 'phone', NULL, 'phone_source', NULL);
    END IF;

    IF v_cust_phone IS NOT NULL THEN
        v_phone := v_cust_phone;
        v_source := 'checkout';
    ELSIF v_channel = 'whatsapp' AND v_key ~ '^[1-9][0-9]{6,14}$' THEN
        -- TRANSITIONAL RULE (see header): a WhatsApp customer's digit key is their number. Remove when cust_phone is filled for them.
        v_phone := v_key;
        v_source := 'whatsapp_number';
    END IF;

    IF v_phone IS NULL THEN
        RETURN jsonb_build_object('result', 'no_contact', 'name', NULL, 'phone', NULL, 'phone_source', NULL);
    END IF;
    RETURN jsonb_build_object('result', 'ok', 'name', public.customer_display_name (v_name, v_key), 'phone', v_phone, 'phone_source', v_source);
END
$$;

-- ---------------------------------------------------------------------------------------------
-- function rider_customer_contact(p_dispatch_id bigint, p_rider_id text) -> jsonb
--   For the rider's Contact Customer button. {result, order_number, name, phone, phone_source}
--     'ok'            this rider holds the dispatch (status assigned or pickedup) and order_customer_contact() is ok
--     'not_assigned'  the dispatch exists but belongs to another rider, or is not assigned / pickedup (losing, missed, declined,
--                     completed...): nothing is released
--     'no_contact'    assigned, but the order has no phone (order_number is returned, the rest is null)
--     'not_found'     no such dispatch (never existed, or deleted by a cancel before pickup), or its order is gone
--   Reads delivery_dispatch; calls order_customer_contact(); writes nothing.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.rider_customer_contact (p_dispatch_id bigint, p_rider_id text)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_order text;
    v_rider text;
    v_status text;
    v_contact jsonb;
BEGIN
    SELECT
        d.order_number,
        d.rider_id,
        d.status INTO v_order,
        v_rider,
        v_status
    FROM
        public.delivery_dispatch d
    WHERE
        d.dispatch_id = p_dispatch_id;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found', 'order_number', NULL, 'name', NULL, 'phone', NULL, 'phone_source', NULL);
    END IF;
    IF p_rider_id IS NULL OR v_rider IS DISTINCT FROM p_rider_id OR v_status NOT IN ('assigned', 'pickedup') THEN
        RETURN jsonb_build_object('result', 'not_assigned', 'order_number', NULL, 'name', NULL, 'phone', NULL, 'phone_source', NULL);
    END IF;

    v_contact := public.order_customer_contact (v_order::varchar);
    RETURN jsonb_build_object(
        'result', v_contact ->> 'result',
        'order_number', v_order,
        'name', v_contact -> 'name',
        'phone', v_contact -> 'phone',
        'phone_source', v_contact -> 'phone_source');
END
$$;

COMMENT ON FUNCTION public.customer_display_name (text, text) IS 'Internal: the trimmed name, or NULL when it is blank, equals the key or looks like a phone number.';

COMMENT ON FUNCTION public.order_customer_contact (varchar) IS 'The order''s customer contact {result ok|no_contact|not_found, name, phone, phone_source checkout|whatsapp_number}; ok requires a phone. Service role only.';

COMMENT ON FUNCTION public.rider_customer_contact (bigint, text) IS 'The customer contact for the rider holding that dispatch (assigned or pickedup): {result ok|not_assigned|no_contact|not_found, order_number, name, phone, phone_source}. Service role only.';

REVOKE ALL ON FUNCTION public.customer_display_name (text, text) FROM PUBLIC, anon, authenticated;

REVOKE ALL ON FUNCTION public.order_customer_contact (varchar) FROM PUBLIC, anon, authenticated;

REVOKE ALL ON FUNCTION public.rider_customer_contact (bigint, text) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.customer_display_name (text, text) TO service_role;

GRANT EXECUTE ON FUNCTION public.order_customer_contact (varchar) TO service_role;

GRANT EXECUTE ON FUNCTION public.rider_customer_contact (bigint, text) TO service_role;

-- ---------------------------------------------------------------------------------------------
-- D. restaurant_admin/customer_contact_reveal.sql (new; whole file): the customer_contact_reveal audit table, order_contact_window,
--    t_contact_reveal and t_contact_reveal_delivered.
-- ---------------------------------------------------------------------------------------------

-- ---------------------------------------------------------------------------------------------
-- table customer_contact_reveal
--   One row per Contact customer tap. Never holds the contact itself.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.customer_contact_reveal (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_number text, -- as asked (may not exist when result = not_found)
    rest_ref text, -- the order's restaurant
    bot_key text, -- the Telegram bot that took the tap
    tg_user_id bigint, -- the person who tapped (never the chat)
    admin_phone text, -- the roster phone t_order_admin_phone() matched; NULL when not authorised
    result text NOT NULL CHECK (result IN ('ok', 'not_authorised', 'not_ordelo', 'no_receipt', 'expired', 'no_contact', 'not_found')),
    delivered boolean, -- NULL until t_contact_reveal_delivered(); only for result = ok
    delivered_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS customer_contact_reveal_order ON public.customer_contact_reveal (order_number, created_at);

ALTER TABLE public.customer_contact_reveal ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.customer_contact_reveal FROM PUBLIC, anon, authenticated;

COMMENT ON TABLE public.customer_contact_reveal IS 'Audit of every Contact customer tap (ADR 0026): who, which order, the result and whether the private message was delivered. Never holds the contact.';

-- ---------------------------------------------------------------------------------------------
-- function order_contact_window(p_order_number varchar) -> jsonb
--   {eligible boolean, closes_at timestamptz|null, reason text}. reason:
--     'closed'         terminal status, inside 24 h of closed_at (closes_at = closed_at + 24 h)
--     'closed_expired' terminal status, past closed_at + 24 h
--     'closed_unknown' terminal status with NULL closed_at (not eligible)
--     'open'           not terminal and younger than 48 h (closes_at = order_dtts + 48 h)
--     'open_too_old'   not terminal and 48 h or older
--     'open_unknown_age' not terminal and order_dtts is NULL (not eligible)
--     'not_found'      no summary row for the order
--   Terminal statuses are completed, timedout and declined (ordering/order_closed_at.sql).
--   Reads delivery_summary, takeaway_summary, food_order; writes nothing.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.order_contact_window (p_order_number varchar)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_status text;
    v_closed_at timestamptz;
    v_ordered_at timestamptz;
    v_closes timestamptz;
BEGIN
    SELECT
        coalesce(ds.status, ts.status),
        coalesce(ds.closed_at, ts.closed_at),
        f.order_dtts INTO v_status,
        v_closed_at,
        v_ordered_at
    FROM (
        SELECT
            p_order_number::text AS order_number) q
    LEFT JOIN public.delivery_summary ds ON ds.order_number = q.order_number
    LEFT JOIN public.takeaway_summary ts ON ts.order_number = q.order_number
    LEFT JOIN public.food_order f ON f.order_number = q.order_number;
    IF v_status IS NULL THEN
        RETURN jsonb_build_object('eligible', FALSE, 'closes_at', NULL, 'reason', 'not_found');
    END IF;

    IF v_status IN ('completed', 'timedout', 'declined') THEN
        IF v_closed_at IS NULL THEN
            RETURN jsonb_build_object('eligible', FALSE, 'closes_at', NULL, 'reason', 'closed_unknown');
        END IF;
        v_closes := v_closed_at + interval '24 hours';
        RETURN jsonb_build_object('eligible', now() <= v_closes, 'closes_at', v_closes, 'reason', CASE WHEN now() <= v_closes THEN 'closed' ELSE 'closed_expired' END);
    END IF;

    IF v_ordered_at IS NULL THEN
        RETURN jsonb_build_object('eligible', FALSE, 'closes_at', NULL, 'reason', 'open_unknown_age');
    END IF;
    v_closes := v_ordered_at + interval '48 hours';
    RETURN jsonb_build_object('eligible', now() < v_closes, 'closes_at', v_closes, 'reason', CASE WHEN now() < v_closes THEN 'open' ELSE 'open_too_old' END);
END
$$;

-- ---------------------------------------------------------------------------------------------
-- function t_contact_reveal(p_bot_key text, p_tg_user_id bigint, p_order_number text) -> jsonb
--   {result, audit_id, name, phone, phone_source}
--     result ok | not_authorised | not_ordelo | no_receipt | expired | no_contact | not_found (checks in the order of the header)
--     audit_id      the customer_contact_reveal row written for THIS call (always set)
--     name, phone, phone_source  only when result is 'ok' (phone digits-only E.164, no '+'); JSON null otherwise
--   Reads food_order, delivery_summary, takeaway_summary, t_sent_messages; calls t_order_admin_phone(),
--   order_contact_window(), order_customer_contact(); writes customer_contact_reveal (one row, every path).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_contact_reveal (p_bot_key text, p_tg_user_id bigint, p_order_number text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_found boolean;
    v_storefront text;
    v_rest_ref text;
    v_admin text;
    v_result text;
    v_contact jsonb;
    v_audit bigint;
BEGIN
    SELECT
        TRUE,
        f.storefront,
        coalesce(ds.rest_ref, ts.rest_ref, split_part(f.order_number, '-', 1)) INTO v_found,
        v_storefront,
        v_rest_ref
    FROM
        public.food_order f
        LEFT JOIN public.delivery_summary ds ON ds.order_number = f.order_number
        LEFT JOIN public.takeaway_summary ts ON ts.order_number = f.order_number
    WHERE
        f.order_number = p_order_number;

    IF NOT coalesce(v_found, FALSE) THEN
        v_result := 'not_found';
    ELSE
        v_admin := public.t_order_admin_phone (p_bot_key, p_tg_user_id, v_rest_ref);
        IF v_admin IS NULL THEN
            v_result := 'not_authorised';
        ELSIF v_storefront IS DISTINCT FROM 'ordelo' THEN
            v_result := 'not_ordelo';
        ELSIF NOT EXISTS (
            SELECT
                1
            FROM
                public.t_sent_messages m
            WHERE
                m.subject_type = 'order'
                AND m.subject_ref = p_order_number
                AND m.kind = 'receipt') THEN
            v_result := 'no_receipt';
        ELSIF NOT coalesce((public.order_contact_window (p_order_number::varchar) ->> 'eligible')::boolean, FALSE) THEN
            v_result := 'expired';
        ELSE
            v_contact := public.order_customer_contact (p_order_number::varchar);
            v_result := CASE WHEN v_contact ->> 'result' = 'ok' THEN
                'ok'
            ELSE
                'no_contact'
            END;
        END IF;
    END IF;

    -- Same transaction as the return below: if this INSERT fails, the function raises and nothing is released.
    INSERT INTO public.customer_contact_reveal (order_number, rest_ref, bot_key, tg_user_id, admin_phone, result)
        VALUES (p_order_number, v_rest_ref, p_bot_key, p_tg_user_id, v_admin, v_result)
    RETURNING
        id INTO v_audit;

    RETURN jsonb_build_object('result', v_result, 'audit_id', v_audit, 'name', CASE WHEN v_result = 'ok' THEN
            v_contact -> 'name'
        END, 'phone', CASE WHEN v_result = 'ok' THEN
            v_contact -> 'phone'
        END, 'phone_source', CASE WHEN v_result = 'ok' THEN
            v_contact -> 'phone_source'
        END);
END
$$;

-- ---------------------------------------------------------------------------------------------
-- function t_contact_reveal_delivered(p_audit_id bigint, p_delivered boolean) -> jsonb
--   Record the outcome of the private message that carried the contact. {result ok | not_found}
--     'ok'         the audit row is a result-'ok' row; delivered / delivered_at are set (first outcome wins, a repeat changes nothing)
--     'not_found'  no such row, or the row is a refusal (a refusal released nothing, so has no delivery to record)
--   Writes customer_contact_reveal (delivered, delivered_at) only.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_contact_reveal_delivered (p_audit_id bigint, p_delivered boolean)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
BEGIN
    IF p_delivered IS NULL OR NOT EXISTS (
        SELECT
            1
        FROM
            public.customer_contact_reveal
        WHERE
            id = p_audit_id
            AND result = 'ok') THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    UPDATE
        public.customer_contact_reveal
    SET
        delivered = p_delivered,
        delivered_at = now()
    WHERE
        id = p_audit_id
        AND result = 'ok'
        AND delivered IS NULL;
    RETURN jsonb_build_object('result', 'ok');
END
$$;

COMMENT ON FUNCTION public.order_contact_window (varchar) IS 'Whether the customer contact may still be revealed for the order: {eligible, closes_at, reason}. 24 h after closed_at, or 48 h after the order while still open.';

COMMENT ON FUNCTION public.t_contact_reveal (text, bigint, text) IS 'Contact customer reveal: authorise the tapping admin, check storefront, sent receipt and window, write the audit row, then release name and phone. Service role only.';

COMMENT ON FUNCTION public.t_contact_reveal_delivered (bigint, boolean) IS 'Record whether the private message carrying a revealed contact was delivered (result-ok audit rows only).';

REVOKE ALL ON FUNCTION public.order_contact_window (varchar) FROM PUBLIC, anon, authenticated;

REVOKE ALL ON FUNCTION public.t_contact_reveal (text, bigint, text) FROM PUBLIC, anon, authenticated;

REVOKE ALL ON FUNCTION public.t_contact_reveal_delivered (bigint, boolean) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.order_contact_window (varchar) TO service_role;

GRANT EXECUTE ON FUNCTION public.t_contact_reveal (text, bigint, text) TO service_role;

GRANT EXECUTE ON FUNCTION public.t_contact_reveal_delivered (bigint, boolean) TO service_role;

-- ---------------------------------------------------------------------------------------------
-- E. restaurant_admin/restaurant_customer_disclosure.sql (whole file; only this function changed live): the Ordelo customer_label
--    is the outward delivery postcode only (no name, no W-id).
-- ---------------------------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.restaurant_customer_disclosure (p_order_number varchar)
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
    WITH facts AS (
        SELECT
            f.order_number,
            public.restaurant_owns_customer (f.storefront) AS restaurant_owned,
            ds.order_number IS NOT NULL AS is_delivery,
            f.notes,
            f.kitchen_note,
            cm.postcode,
            ds.customer_name AS delivery_name,
            ds.customer_address,
            ds.customer_id AS delivery_phone,
            ts.customer_name AS takeaway_name
        FROM
            public.food_order f
            LEFT JOIN public.customer_master cm ON cm.cust_id = f.recipient
            LEFT JOIN public.delivery_summary ds ON ds.order_number = f.order_number
            LEFT JOIN public.takeaway_summary ts ON ts.order_number = f.order_number
        WHERE
            f.order_number = p_order_number
    ),
    projected AS (
        SELECT
            *,
            CASE WHEN is_delivery THEN
                public.outward_postcode (postcode)
            END AS outward
        FROM
            facts
    )
    SELECT
        coalesce((
                SELECT
                    jsonb_build_object(
                        'customer_owner', CASE WHEN restaurant_owned THEN 'restaurant' ELSE 'ordelo' END,
                        'customer_label', CASE WHEN restaurant_owned THEN
                            CASE WHEN is_delivery THEN delivery_name ELSE takeaway_name END
                        ELSE
                            outward
                        END,
                        'outward_postcode', CASE WHEN restaurant_owned THEN NULL ELSE outward END,
                        'address', CASE WHEN restaurant_owned AND is_delivery THEN customer_address ELSE NULL END,
                        'phone', CASE WHEN restaurant_owned AND is_delivery THEN delivery_phone ELSE NULL END,
                        'location_url_allowed', restaurant_owned,
                        'notes', CASE WHEN restaurant_owned THEN notes ELSE kitchen_note END,
                        'ordelo_rider_line', NOT restaurant_owned AND is_delivery)
                FROM
                    projected),
            jsonb_build_object(
                'customer_owner', 'ordelo',
                'customer_label', NULL,
                'outward_postcode', NULL,
                'address', NULL,
                'phone', NULL,
                'location_url_allowed', FALSE,
                'notes', NULL,
                'ordelo_rider_line', FALSE))
$$;

COMMENT ON FUNCTION public.restaurant_customer_disclosure (varchar) IS 'Return restaurant-safe customer fields according to storefront ownership.';

REVOKE ALL ON FUNCTION public.restaurant_customer_disclosure (varchar) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.restaurant_customer_disclosure (varchar) TO service_role;

-- ---------------------------------------------------------------------------------------------
-- 1. init_delivery / init_takeaway: a web key (W-id) keeps the key as customer_name (delivery/init_delivery.sql, takeaway/init_takeaway.sql).
--    CREATE OR REPLACE with the unchanged signature: the live grants are kept (no DROP).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.init_delivery (p_cust_id varchar, p_order_number varchar, p_rest_ref varchar DEFAULT NULL)
    RETURNS TABLE (
        order_number varchar,
        rest_id varchar,
        rest_name text,
        rest_lon double precision,
        rest_lat double precision,
        rest_address text,
        town varchar,
        customer_id varchar,
        customer_name text,
        customer_lon double precision,
        customer_lat double precision,
        customer_address text,
        restaurant_confirmation_status varchar,
        restaurant_update_dtts timestamp with time zone,
        restaurant_admin varchar,
        status varchar,
        rest_confirmation_code integer,
        cust_confirmation_code integer,
        rest_prep_time_minutes integer,
        rest_confirmation_method varchar,
        restaurant_msg_id varchar,
        rider_msg_id varchar,
        customer_msg_id varchar,
        pickup_time timestamp with time zone,
        pickup_date date,
        rest_ref varchar,
        dt date,
        dtts timestamp with time zone,
        redispatch_dtts timestamp with time zone
    )
    AS $$
DECLARE
    v_rest_ref varchar;
    v_rest_id varchar(12);
    v_rest_name text;
    v_rest_lon double precision;
    v_rest_lat double precision;
    v_rest_address text;
    v_town varchar(255);
    v_customer_name text;
    v_customer_lon double precision;
    v_customer_lat double precision;
    v_customer_address text;
    v_salt_number integer;
    v_rest_confirmation_code integer;
    v_cust_confirmation_code integer;
    v_created_at timestamp with time zone := CURRENT_TIMESTAMP;
    v_auto_accept boolean;
    v_pickup_minutes integer;
    v_pickup_time timestamp with time zone;
BEGIN
    -- Derive rest_ref from order_number, or use provided value
    v_rest_ref := COALESCE(p_rest_ref, SPLIT_PART(p_order_number, '-', 1));
    -- Fetch restaurant details
    SELECT
        rm.rest_id,
        rm.rest_name,
        rm.lon,
        rm.lat,
        TRIM(CONCAT_WS(' ', rm.house_number, rm.building_name, rm.street_name, rm.city, rm.postcode)),
        rm.city INTO v_rest_id,
        v_rest_name,
        v_rest_lon,
        v_rest_lat,
        v_rest_address,
        v_town
    FROM
        restaurant_master rm
    WHERE
        rm.rest_ref = v_rest_ref;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Restaurant details not found for rest_ref: %', v_rest_ref;
    END IF;
    -- Fetch customer details
    SELECT
        cm.cust_name,
        cm.lon,
        cm.lat,
        TRIM(CONCAT_WS(' ', cm.house_number, cm.building_name, cm.street_name, cm.city, cm.postcode)) INTO v_customer_name,
        v_customer_lon,
        v_customer_lat,
        v_customer_address
    FROM
        customer_master cm
    WHERE
        cm.cust_id = p_cust_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Customer details not found for cust_id: %', p_cust_id;
    END IF;
    -- A web customer key (W-id, ADR 0025) carries the checkout contact in customer_master, which is protected. The summary
    -- is readable with the anon key, so it keeps the W-id placeholder, never the real name. Direct WhatsApp keeps the name.
    IF p_cust_id ~ '^W[A-Z0-9]{11}$' THEN
        v_customer_name := p_cust_id;
    END IF;
    -- Fetch salt from config
    SELECT
        (config_value)::integer INTO v_salt_number
    FROM
        ordelo_config
    WHERE
        config_key = 'CONFIRMATION_CODE_SALT'
    LIMIT 1;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Salt config not found for CONFIRMATION_CODE_SALT';
    END IF;
    -- Generate confirmation codes
    v_rest_confirmation_code := floor(random() * (90 - (v_salt_number - 100) + 1) + (v_salt_number - 100))::int;
    v_cust_confirmation_code := v_salt_number - v_rest_confirmation_code;

    SELECT
        acceptance.auto_accept,
        acceptance.pickup_minutes,
        acceptance.pickup_time INTO v_auto_accept,
        v_pickup_minutes,
        v_pickup_time
    FROM
        public.resolve_initial_restaurant_acceptance (v_rest_ref, 'delivery', v_created_at) AS acceptance;
    -- Insert summary record and return the complete record
    -- Configured auto-accept orders bypass the confirmation workflow with a
    -- non-null pickup_time; all other orders retain the existing flow.
    RETURN QUERY INSERT INTO delivery_summary (order_number, rest_id, rest_name, rest_lon, rest_lat, rest_address, town, customer_id, customer_name, customer_lon, customer_lat, customer_address, restaurant_confirmation_status, restaurant_update_dtts, status, rest_confirmation_code, cust_confirmation_code, rest_prep_time_minutes, rest_confirmation_method, pickup_time, dtts)
        VALUES (p_order_number, v_rest_id, v_rest_name, v_rest_lon, v_rest_lat, v_rest_address, v_town, p_cust_id, v_customer_name, v_customer_lon, v_customer_lat, v_customer_address, CASE WHEN v_auto_accept THEN
                'auto_accept'
            ELSE
                'restaurant_unconfirmed'
            END, CASE WHEN v_auto_accept THEN
                v_created_at
            ELSE
                NULL
            END, CASE WHEN v_auto_accept THEN
                'unassigned'
            ELSE
                'restaurant_unconfirmed'
            END, v_rest_confirmation_code, v_cust_confirmation_code, v_pickup_minutes, CASE WHEN v_auto_accept THEN
                'configured_auto'
            ELSE
                NULL
            END, v_pickup_time, v_created_at)
        -- Explicit list, qualified by table: RETURNING * breaks ("structure of query does not match function result type")
        -- the moment a column is added to delivery_summary, and bare names clash with the RETURNS TABLE output variables.
    RETURNING
        delivery_summary.order_number, delivery_summary.rest_id, delivery_summary.rest_name, delivery_summary.rest_lon, delivery_summary.rest_lat, delivery_summary.rest_address, delivery_summary.town, delivery_summary.customer_id, delivery_summary.customer_name, delivery_summary.customer_lon, delivery_summary.customer_lat, delivery_summary.customer_address, delivery_summary.restaurant_confirmation_status, delivery_summary.restaurant_update_dtts, delivery_summary.restaurant_admin, delivery_summary.status, delivery_summary.rest_confirmation_code, delivery_summary.cust_confirmation_code, delivery_summary.rest_prep_time_minutes, delivery_summary.rest_confirmation_method, delivery_summary.restaurant_msg_id, delivery_summary.rider_msg_id, delivery_summary.customer_msg_id, delivery_summary.pickup_time, delivery_summary.pickup_date, delivery_summary.rest_ref, delivery_summary.dt, delivery_summary.dtts, delivery_summary.redispatch_dtts;
    -- kick off process_delivery; May be add condition on pickup_time
    -- PERFORM process_delivery();
END;
$$
LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION public.init_takeaway (p_cust_id varchar, p_order_number varchar, p_rest_ref varchar DEFAULT NULL)
    RETURNS TABLE (
        order_number varchar,
        rest_id varchar,
        rest_name text,
        rest_address text,
        town varchar,
        customer_id varchar,
        customer_name text,
        restaurant_confirmation_status varchar,
        restaurant_update_dtts timestamp with time zone,
        restaurant_admin varchar,
        status varchar,
        rest_confirmation_code integer,
        rest_prep_time_minutes integer,
        rest_confirmation_method varchar,
        restaurant_msg_id varchar,
        customer_msg_id varchar,
        pickup_time timestamp with time zone,
        pickup_date date,
        rest_ref varchar,
        dt date,
        dtts timestamp with time zone
    )
    AS $$
DECLARE
    v_rest_ref varchar;
    v_rest_id varchar(12);
    v_rest_name text;
    v_rest_address text;
    v_town varchar(255);
    v_customer_name text;
    v_salt_number integer;
    v_rest_confirmation_code integer;
    v_created_at timestamp with time zone := CURRENT_TIMESTAMP;
    v_auto_accept boolean;
    v_pickup_minutes integer;
    v_pickup_time timestamp with time zone;
BEGIN
    v_rest_ref := COALESCE(p_rest_ref, SPLIT_PART(p_order_number, '-', 1));

    SELECT
        rm.rest_id,
        rm.rest_name,
        TRIM(CONCAT_WS(' ', rm.house_number, rm.building_name, rm.street_name, rm.city, rm.postcode)),
        rm.city INTO v_rest_id,
        v_rest_name,
        v_rest_address,
        v_town
    FROM
        restaurant_master rm
    WHERE
        rm.rest_ref = v_rest_ref;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Restaurant details not found for rest_ref: %', v_rest_ref;
    END IF;

    SELECT
        cm.cust_name INTO v_customer_name
    FROM
        customer_master cm
    WHERE
        cm.cust_id = p_cust_id;

    -- A web customer key (W-id, ADR 0025): the summary is anon-readable, so it keeps the placeholder, never cust_name.
    IF NOT FOUND OR v_customer_name IS NULL OR p_cust_id ~ '^W[A-Z0-9]{11}$' THEN
        v_customer_name := p_cust_id;
    END IF;

    SELECT
        (config_value)::integer INTO v_salt_number
    FROM
        ordelo_config
    WHERE
        config_key = 'CONFIRMATION_CODE_SALT'
    LIMIT 1;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Salt config not found for CONFIRMATION_CODE_SALT';
    END IF;

    v_rest_confirmation_code := floor(random() * (90 - (v_salt_number - 100) + 1) + (v_salt_number - 100))::int;

    SELECT
        acceptance.auto_accept,
        acceptance.pickup_minutes,
        acceptance.pickup_time INTO v_auto_accept,
        v_pickup_minutes,
        v_pickup_time
    FROM
        public.resolve_initial_restaurant_acceptance (v_rest_ref, 'takeaway', v_created_at) AS acceptance;

    RETURN QUERY INSERT INTO takeaway_summary (order_number, rest_id, rest_name, rest_address, town, customer_id, customer_name, restaurant_confirmation_status, restaurant_update_dtts, status, rest_confirmation_code, rest_prep_time_minutes, rest_confirmation_method, pickup_time, dtts)
        VALUES (p_order_number, v_rest_id, v_rest_name, v_rest_address, v_town, p_cust_id, v_customer_name, CASE WHEN v_auto_accept THEN
                'auto_accept'
            ELSE
                'restaurant_unconfirmed'
            END, CASE WHEN v_auto_accept THEN
                v_created_at
            ELSE
                NULL
            END, CASE WHEN v_auto_accept THEN
                'pickup_confirmed'
            ELSE
                'restaurant_unconfirmed'
            END, v_rest_confirmation_code, v_pickup_minutes, CASE WHEN v_auto_accept THEN
                'configured_auto'
            ELSE
                NULL
            END, v_pickup_time, v_created_at)
        -- Explicit list, qualified by table: RETURNING * breaks ("structure of query does not match function result type")
        -- the moment a column is added to takeaway_summary, and bare names clash with the RETURNS TABLE output variables.
    RETURNING
        takeaway_summary.order_number, takeaway_summary.rest_id, takeaway_summary.rest_name, takeaway_summary.rest_address, takeaway_summary.town, takeaway_summary.customer_id, takeaway_summary.customer_name, takeaway_summary.restaurant_confirmation_status, takeaway_summary.restaurant_update_dtts, takeaway_summary.restaurant_admin, takeaway_summary.status, takeaway_summary.rest_confirmation_code, takeaway_summary.rest_prep_time_minutes, takeaway_summary.rest_confirmation_method, takeaway_summary.restaurant_msg_id, takeaway_summary.customer_msg_id, takeaway_summary.pickup_time, takeaway_summary.pickup_date, takeaway_summary.rest_ref, takeaway_summary.dt, takeaway_summary.dtts;
END;
$$
LANGUAGE plpgsql;

-- ---------------------------------------------------------------------------------------------
-- 2. t_receipt_snapshot: facts.can_reveal_contact (restaurant_admin/restaurant_ready_adjust_notices.sql). Needs steps A (order_closed_at.sql),
--    B (customer_master.sql), C (customer_contact.sql) and D (customer_contact_reveal.sql) of the apply list live first.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_receipt_snapshot (p_bot_key text, p_order_number text, p_order_type text, p_dispatch_id integer)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public
    AS $$
DECLARE
    v_rest_ref text;
    v_rest_name text;
    v_code integer;
    v_pickup timestamptz;
    v_initial timestamptz;
    v_adj_by text;
    v_ready_at timestamptz;
    v_ready_by text;
    v_disclosure jsonb;
    v_dispatch integer := p_dispatch_id;
    v_rider jsonb;
    v_completed timestamptz;
    f record;
    v_items jsonb;
    v_acc_by text;
    v_acc_at timestamptz;
    v_adj_at timestamptz;
    v_rcs text;
    v_ta_status text;
    v_can_collect boolean := FALSE;
    v_rider_picked_up_at timestamptz;
    v_can_reveal boolean;
BEGIN
    IF p_order_type = 'delivery' THEN
        SELECT
            s.rest_ref,
            s.rest_name,
            s.rest_confirmation_code,
            s.pickup_time,
            s.pickup_time_initial,
            s.pickup_adjusted_by,
            s.ready_at,
            s.ready_by,
            s.restaurant_admin,
            s.restaurant_update_dtts,
            s.pickup_adjusted_at,
            s.restaurant_confirmation_status INTO v_rest_ref,
            v_rest_name,
            v_code,
            v_pickup,
            v_initial,
            v_adj_by,
            v_ready_at,
            v_ready_by,
            v_acc_by,
            v_acc_at,
            v_adj_at,
            v_rcs
        FROM
            public.delivery_summary s
        WHERE
            s.order_number = p_order_number;
        IF NOT FOUND THEN
            RETURN NULL;
        END IF;
        IF v_dispatch IS NULL THEN
            SELECT
                i.dispatch_id INTO v_dispatch
            FROM
                public.delivery_inflight i
            WHERE
                i.order_number = p_order_number;
        END IF;
        SELECT
            jsonb_build_object('id', d.rider_id, 'name', (
                    SELECT
                        m.rider_name
                    FROM public.rider_master m
                    WHERE
                        m.rider_id = d.rider_id LIMIT 1)),
            d.picked_up_at,
            d.delivered_at INTO v_rider, v_rider_picked_up_at, v_completed
        FROM
            public.delivery_dispatch d
        WHERE
            d.dispatch_id = v_dispatch
            AND d.order_number = p_order_number;
    ELSIF p_order_type = 'takeaway' THEN
        SELECT
            s.rest_ref,
            s.rest_name,
            s.rest_confirmation_code,
            s.pickup_time,
            s.ready_at,
            s.ready_by,
            s.restaurant_admin,
            s.restaurant_update_dtts,
            s.restaurant_confirmation_status,
            s.status INTO v_rest_ref,
            v_rest_name,
            v_code,
            v_pickup,
            v_ready_at,
            v_ready_by,
            v_acc_by,
            v_acc_at,
            v_rcs,
            v_ta_status
        FROM
            public.takeaway_summary s
        WHERE
            s.order_number = p_order_number;
        IF NOT FOUND THEN
            RETURN NULL;
        END IF;
        -- P5: a ready takeaway can be marked Collected; once completed, the collected event's time (web orders) is completed_at
        v_can_collect := (v_ta_status = 'pickup_confirmed' AND v_ready_at IS NOT NULL);
        SELECT
            min(e.occurred_at) INTO v_completed
        FROM
            public.order_customer_event e
        WHERE
            e.order_number = p_order_number
            AND e.event_type = 'collected';
    ELSE
        RAISE EXCEPTION 't_receipt_snapshot: bad order type %', p_order_type;
    END IF;

    v_disclosure := public.restaurant_customer_disclosure (p_order_number::varchar);

    SELECT
        * INTO f
    FROM
        public.food_order fo
    WHERE
        fo.order_number = p_order_number;
    SELECT
        COALESCE(jsonb_agg(jsonb_build_object('qty', oi.quantity, 'name', oi.product_name, 'line_total', round((COALESCE(oi.price, 0) * oi.quantity)::numeric, 2), 'mods', COALESCE(to_jsonb (oi.modifications), '[]'::jsonb))
        ORDER BY oi.ctid), '[]'::jsonb) INTO v_items
    FROM
        public.order_item oi
    WHERE
        oi.order_id = f.order_id;

    -- Contact customer button (ADR 0026): an explicitly Ordelo storefront (the same test t_contact_reveal applies), a phone to reveal
    -- and an open window. The admin is not checked here (this is per order); t_contact_reveal checks the tapper on every tap.
    v_can_reveal := coalesce(f.storefront = 'ordelo'
        AND (public.order_customer_contact (p_order_number::varchar) ->> 'result') = 'ok'
        AND (public.order_contact_window (p_order_number::varchar) ->> 'eligible')::boolean, FALSE);

    RETURN jsonb_build_object('status', public.t_receipt_status (p_order_number, p_order_type, v_dispatch), 'rest_ref', v_rest_ref, 'dispatch_id', v_dispatch, 'facts', jsonb_build_object('order_number', p_order_number, 'order_type', p_order_type, 'rest_name', v_rest_name, 'rest_code', v_code, 'pickup_at', v_pickup, 'pickup_initial', v_initial, 'pickup_adjusted_by', CASE WHEN v_adj_by IS NULL THEN
                NULL
            ELSE
                jsonb_build_object('label', public.restaurant_admin_label (v_adj_by), 'phone', v_adj_by)
            END, 'ready_at', v_ready_at, 'ready_by', CASE WHEN v_ready_by IS NULL THEN
                NULL
            ELSE
                jsonb_build_object('label', public.restaurant_admin_label (v_ready_by), 'phone', v_ready_by)
            END, 'rider', v_rider, 'customer', CASE WHEN p_order_type = 'delivery' THEN
                jsonb_build_object('address', v_disclosure -> 'address', 'phone', v_disclosure -> 'phone')
            ELSE
                NULL
            END, 'customer_owner', v_disclosure -> 'customer_owner', 'can_reveal_contact', v_can_reveal, 'customer_label', v_disclosure -> 'customer_label', 'ordelo_rider_line', v_disclosure -> 'ordelo_rider_line', 'items', v_items, 'small_order_fee', f.small_order_fee, 'total', f.total_price, 'notes', v_disclosure -> 'notes', 'pay_at_restaurant', (p_order_type = 'takeaway'
                AND f.payment_status = 'pay_at_rest'), 'completed_at', v_completed, 'accepted_by', CASE WHEN v_acc_by IS NULL THEN
                NULL
            ELSE
                jsonb_build_object('label', public.restaurant_admin_label (v_acc_by), 'phone', v_acc_by)
            END, 'accepted_at', CASE WHEN v_adj_at IS NULL THEN
                v_acc_at
            END, 'accepted_auto', COALESCE(v_rcs = 'auto_accept', FALSE), 'can_collect', v_can_collect, 'rider_picked_up_at', v_rider_picked_up_at), 'destinations', COALESCE((
            SELECT
                jsonb_agg(jsonb_build_object('tcid', d.tcid, 'tuid', d.tuid, 'phone', d.phone, 'label', d.label, 'reply_to', (
                            SELECT
                                m.message_id
                            FROM public.t_sent_messages m
                            WHERE
                                m.bot_key = p_bot_key
                                AND m.tcid = d.tcid
                                AND m.subject_type = 'order'
                                AND m.subject_ref = p_order_number
                                AND m.kind = 'order_card'
                                AND (m.state <> 'closed'
                                    OR m.close_reason = 'edited')
                        ORDER BY m.id DESC LIMIT 1))
        ORDER BY d.tcid)
        FROM public.t_alert_destinations (p_bot_key, v_rest_ref) d), '[]'::jsonb));
END
$$;

-- ---------------------------------------------------------------------------------------------
-- 3. Offer payloads: customer_postcode beside customer_name (dispatch/delivery_dispatch.sql, dispatch/rider_offer_alert.sql). The trigger and
--    the table's grants and RLS are NOT touched; delivery_dispatch.sql must not be re-applied as a whole (it turns RLS on for the table).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.delivery_dispatch_whook_statement ()
    RETURNS TRIGGER
    AS $$
DECLARE
    response json;
    webhook_payload json;
    app_url varchar;
    hook_url varchar;
BEGIN
    PERFORM
        set_config('statement_timeout', '10000', TRUE);
    -- Build payload by joining new_rows with delivery_detail in one query
    SELECT
        json_build_object('bulk_dispatch', json_agg(row_to_json(t))) INTO webhook_payload
    FROM (
        SELECT
            nr.dispatch_id,
            nr.order_number,
            nr.rider_id,
            nr.rider_payout,
            nr.vehicle_type,
            nr.distance,
            summ.pickup_time,
            summ.rest_id,
            summ.rest_name,
            summ.rest_lon,
            summ.rest_lat,
            summ.rest_address,
            summ.town,
            summ.customer_id,
            summ.customer_name,
            summ.customer_lon,
            summ.customer_lat,
            summ.customer_address,
            -- Full delivery postcode for the offer (ADR 0025 D14); customer_name stays until every renderer uses the postcode.
            cm.postcode AS customer_postcode
        FROM
            new_rows nr
            JOIN delivery_detail det ON nr.order_number = det.order_number
                AND det.vehicle_type = nr.vehicle_type
            JOIN delivery_summary summ ON summ.order_number = nr.order_number
            LEFT JOIN customer_master cm ON cm.cust_id = summ.customer_id) t;
    -- Send single HTTP POST for all new rows
    SELECT
        config_value INTO app_url
    FROM
        ordelo_config
    WHERE
        config_key = 'ORDELO_APP_URL';

    IF app_url IS NULL OR length(app_url) = 0 THEN
        app_url := 'https://rider-agent.ordelo.app';
    END IF;
    -- Ensure no trailing slash before appending path
    IF
    RIGHT (app_url,
    1) = '/' THEN
        app_url :=
    LEFT (app_url,
        length(app_url) - 1);
    END IF;
    hook_url := app_url || '/delivery-hooks/delivery-dispatch';

    response := (
        SELECT
            content
        FROM
            http_post (hook_url, webhook_payload::text, 'application/json'));
    RAISE NOTICE 'Response from HTTP POST: %', response;

    RETURN NULL;
END;
$$
LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION public.rider_offer_reminder_snapshot (p_dispatch_id integer)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public
    AS $$
DECLARE
    v_state jsonb;
    v_out jsonb;
BEGIN
    v_state := public.rider_offer_state (p_dispatch_id);
    SELECT
        jsonb_build_object('dispatch_id', d.dispatch_id, 'order_number', d.order_number, 'rider_id', d.rider_id, 'tcid', r.tcid, 'msg_ref', d.channel_msg_ref, 'offer', CASE WHEN s.order_number IS NULL THEN
                NULL
            ELSE
                jsonb_build_object('dispatch_id', d.dispatch_id, 'order_number', d.order_number, 'rider_id', d.rider_id, 'rider_payout', d.rider_payout, 'vehicle_type', d.vehicle_type, 'distance', d.distance, 'pickup_time', s.pickup_time, 'rest_name', s.rest_name, 'rest_address', s.rest_address, 'customer_name', s.customer_name, 'customer_address', s.customer_address, 'customer_postcode', cm.postcode)
            END) INTO v_out
    FROM
        public.delivery_dispatch d
    LEFT JOIN public.delivery_summary s ON s.order_number = d.order_number
    LEFT JOIN public.customer_master cm ON cm.cust_id = s.customer_id
    LEFT JOIN public.rider_master r ON r.rider_id = d.rider_id
WHERE
    d.dispatch_id = p_dispatch_id;
    RETURN v_state || COALESCE(v_out, jsonb_build_object('dispatch_id', p_dispatch_id, 'offer', NULL));
END
$$;

-- ---------------------------------------------------------------------------------------------
-- 4. ordelo_wa_entry_prefill (ordering/ordelo_wa_entry.sql). A new function only.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_entry_prefill (p_thread_id text)
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
    SELECT
        coalesce((
            SELECT
                jsonb_build_object('result', 'ok', 'phone', e.destination)
            FROM
                ordelo_wa_entry_checkout c
                JOIN ordelo_wa_entry e ON e.token_hash = c.token_hash
            WHERE
                c.thread_id = p_thread_id
                AND e.expires_at > now()), jsonb_build_object('result', 'none', 'phone', NULL))
$$;

COMMENT ON FUNCTION public.ordelo_wa_entry_prefill (text) IS 'Backend: the chat number a checkout thread claimed through an unexpired shopping link, for the checkout phone prefill; {result none} otherwise.';

REVOKE ALL ON FUNCTION public.ordelo_wa_entry_prefill (text) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_entry_prefill (text) TO service_role;

-- ---------------------------------------------------------------------------------------------
-- 5. Saved contact and collection (ordering/ordelo_wa_profile.sql). Run these statements together (the Supabase SQL editor runs a script as one
--    transaction): the old 3-argument remember/forget are dropped and the 4-argument ones created in the same step, so a deployed 3-argument
--    call by name never sees a missing function. Only the objects below change; the other profile functions, tables and the cron job are untouched.
-- ---------------------------------------------------------------------------------------------
ALTER TABLE public.ordelo_wa_profile
    ADD COLUMN IF NOT EXISTS contact jsonb;

CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_enabled(p_thread_id text, p_cust_id text)
RETURNS boolean LANGUAGE sql STABLE SET search_path = public AS $$
    SELECT EXISTS (
        SELECT 1 FROM web_session_meta
        WHERE thread_id = p_thread_id AND cust_id = p_cust_id AND expires_at > now()
    );
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_read(p_thread_id text, p_cust_id text)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public AS $$
DECLARE
    chat text := ordelo_wa_profile_session(p_thread_id, p_cust_id);
    how text := ordelo_wa_profile_proof(p_thread_id, p_cust_id);
    p ordelo_wa_profile%ROWTYPE;
    locked_postcode text;
    v_delivery boolean;
BEGIN
    -- "proof": "code" on not_verified tells the storefront to offer the code check.
    IF chat IS NULL THEN RETURN jsonb_build_object('result', 'not_verified', 'proof', 'code'); END IF;
    SELECT * INTO p FROM ordelo_wa_profile WHERE destination = chat;
    SELECT postcode, mode = 'delivery' INTO locked_postcode, v_delivery FROM web_session_meta WHERE thread_id = p_thread_id;
    -- A collection checkout gets the contact only: the address keys are absent and has_address is false (the saved
    -- delivery address stays in the row, untouched). "contact" is always present: the object, or JSON null.
    RETURN jsonb_strip_nulls(jsonb_build_object(
        'result', 'ok',
        'proof', how,
        'version', p.version,
        'has_address', coalesce(v_delivery AND p.address IS NOT NULL, false),
        'has_contact', p.contact IS NOT NULL,
        -- Prefill only for the same full postcode: address() keeps the locked postcode and checks only the sector.
        'address', CASE WHEN v_delivery AND p.address->>'postcode' = locked_postcode THEN p.address END,
        'saved_postcode', CASE WHEN v_delivery AND p.address IS NOT NULL AND p.address->>'postcode' IS DISTINCT FROM locked_postcode
                               THEN p.address->>'postcode' END))
        || jsonb_build_object('contact', p.contact);
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_check_verify(p_thread_id text, p_cust_id text, p_code_hash bytea)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    target ordelo_wa_profile_check%ROWTYPE;
    m web_session_meta%ROWTYPE;
    v_delivery boolean;
BEGIN
    IF NOT ordelo_wa_profile_enabled(p_thread_id, p_cust_id) THEN RETURN jsonb_build_object('result', 'unavailable'); END IF;
    SELECT * INTO target FROM ordelo_wa_profile_check
        WHERE thread_id = p_thread_id AND cust_id = p_cust_id AND claimed_at IS NOT NULL AND verified_at IS NULL
        ORDER BY claimed_at DESC LIMIT 1 FOR UPDATE;
    IF NOT FOUND THEN RETURN jsonb_build_object('result', 'no_code'); END IF;
    IF target.expires_at <= now() THEN RETURN jsonb_build_object('result', 'expired'); END IF;
    IF target.failures >= 5 OR ordelo_wa_profile_locked(target.destination) THEN
        RETURN jsonb_build_object('result', 'locked');
    END IF;
    IF p_code_hash IS DISTINCT FROM target.code_hash THEN
        UPDATE ordelo_wa_profile_check SET failures = failures + 1 WHERE id = target.id;
        RETURN jsonb_build_object('result', 'wrong_code', 'attempts_left', greatest(0, 4 - target.failures));
    END IF;
    UPDATE ordelo_wa_profile_check SET verified_at = now() WHERE id = target.id;
    SELECT * INTO m FROM web_session_meta WHERE thread_id = p_thread_id;
    -- First verified use provisions the profile. A DELIVERY checkout's town/postcode become the last confirmed pair; a
    -- collection checkout only provisions or touches the row, so it never overwrites (or NULLs) the last delivery pair.
    v_delivery := m.mode = 'delivery';
    INSERT INTO ordelo_wa_profile(destination, town_slug, postcode)
        VALUES (target.destination, CASE WHEN v_delivery THEN m.town_slug END, CASE WHEN v_delivery THEN m.postcode END)
    ON CONFLICT (destination) DO UPDATE SET
        town_slug = CASE WHEN v_delivery THEN EXCLUDED.town_slug ELSE ordelo_wa_profile.town_slug END,
        postcode = CASE WHEN v_delivery THEN EXCLUDED.postcode ELSE ordelo_wa_profile.postcode END,
        last_used_at = now();
    RETURN ordelo_wa_profile_read(p_thread_id, p_cust_id) || jsonb_build_object('result', 'verified');
END;
$$;

DROP FUNCTION IF EXISTS public.ordelo_wa_profile_remember(text, text, integer);

DROP FUNCTION IF EXISTS public.ordelo_wa_profile_forget(text, text, integer);

CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_remember(p_thread_id text, p_cust_id text, p_expected_version integer, p_contact jsonb DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    chat text := ordelo_wa_profile_session(p_thread_id, p_cust_id);
    draft jsonb;
    saved jsonb;
    next_version integer;
    v_delivery boolean;
    v_contact jsonb := nullif(p_contact, 'null'::jsonb);
BEGIN
    IF chat IS NULL THEN RETURN jsonb_build_object('result', 'not_verified'); END IF;
    IF v_contact IS NOT NULL THEN
        IF jsonb_typeof(v_contact) <> 'object'
           OR jsonb_typeof(v_contact->'name') IS DISTINCT FROM 'string'
           OR jsonb_typeof(v_contact->'phone') IS DISTINCT FROM 'string'
           OR char_length(btrim(v_contact->>'name')) NOT BETWEEN 1 AND 60
           OR v_contact->>'phone' !~ '^[1-9][0-9]{6,14}$'
        THEN RETURN jsonb_build_object('result', 'invalid_contact'); END IF;
        v_contact := jsonb_build_object('name', btrim(v_contact->>'name'), 'phone', v_contact->>'phone');
    END IF;
    SELECT address, mode = 'delivery' INTO draft, v_delivery FROM web_session_meta WHERE thread_id = p_thread_id;
    IF v_delivery THEN
        IF draft IS NULL OR coalesce(draft->>'street', '') = '' OR coalesce(draft->>'postcode', '') = '' THEN
            RETURN jsonb_build_object('result', 'no_address');
        END IF;
        SELECT jsonb_strip_nulls(jsonb_build_object('flat', draft->'flat', 'building', draft->'building',
            'house_number', draft->'house_number', 'street', draft->'street', 'town', draft->'town',
            'postcode', draft->'postcode')) INTO saved;
    ELSIF v_contact IS NULL THEN
        RETURN jsonb_build_object('result', 'no_contact');
    END IF;
    -- A link-proven chat may have no profile yet (only check_verify provisions one): create it at version 1, the
    -- version the storefront assumes when read returned none. A collection checkout provisions no town/postcode.
    INSERT INTO ordelo_wa_profile(destination, town_slug, postcode)
        SELECT chat, CASE WHEN v_delivery THEN m.town_slug END, CASE WHEN v_delivery THEN m.postcode END
        FROM web_session_meta m WHERE m.thread_id = p_thread_id
    ON CONFLICT (destination) DO NOTHING;
    UPDATE ordelo_wa_profile SET address = CASE WHEN v_delivery THEN saved ELSE address END,
        contact = coalesce(v_contact, contact), version = version + 1, last_used_at = now()
        WHERE destination = chat AND version = p_expected_version
        RETURNING version INTO next_version;
    IF next_version IS NULL THEN
        RETURN jsonb_build_object('result', 'stale',
            'version', (SELECT version FROM ordelo_wa_profile WHERE destination = chat));
    END IF;
    RETURN jsonb_build_object('result', 'saved', 'version', next_version);
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_forget(p_thread_id text, p_cust_id text, p_expected_version integer, p_scope text DEFAULT 'address')
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    chat text := ordelo_wa_profile_session(p_thread_id, p_cust_id);
    next_version integer;
BEGIN
    IF chat IS NULL THEN RETURN jsonb_build_object('result', 'not_verified'); END IF;
    IF p_scope IS NULL OR p_scope NOT IN ('address', 'contact', 'all') THEN RETURN jsonb_build_object('result', 'invalid_scope'); END IF;
    UPDATE ordelo_wa_profile SET
        address = CASE WHEN p_scope IN ('address', 'all') THEN NULL ELSE address END,
        contact = CASE WHEN p_scope IN ('contact', 'all') THEN NULL ELSE contact END,
        version = version + 1, last_used_at = now()
        WHERE destination = chat AND version = p_expected_version
        RETURNING version INTO next_version;
    IF next_version IS NULL THEN
        RETURN jsonb_build_object('result', 'stale',
            'version', (SELECT version FROM ordelo_wa_profile WHERE destination = chat));
    END IF;
    RETURN jsonb_build_object('result', 'forgotten', 'version', next_version);
END;
$$;

REVOKE ALL ON FUNCTION public.ordelo_wa_profile_remember(text, text, integer, jsonb), public.ordelo_wa_profile_forget(text, text, integer, text)
    FROM PUBLIC, anon, authenticated, service_role;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_profile_remember(text, text, integer, jsonb), public.ordelo_wa_profile_forget(text, text, integer, text)
    TO service_role;

-- ---------------------------------------------------------------------------------------------
-- F. notebooks/local-testing-using-db-updates/reset_customer_first_interaction.sql (whole file, run last): the operator reset helper
--    re-created and revoked from PUBLIC, anon and authenticated (the anon key is public; docs/to-do.md, 19 Dec 2026).
-- ---------------------------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.reset_customer_first_interaction(
    p_target_phone text,
    p_apply_reset boolean DEFAULT false
)
RETURNS TABLE (
    table_name text,
    affected_rows bigint,
    action text
)
LANGUAGE plpgsql
AS $reset_customer$
DECLARE
    chat_threads text[];
    checkout_threads text[];
    draft_threads text[];
    linked_orders text[];
    active_orders bigint;
    removed bigint;
    row_scope record;
BEGIN
    IF p_target_phone IS NULL OR p_target_phone !~ '^[1-9][0-9]{6,14}$' THEN
        RAISE EXCEPTION 'Use an international digits-only customer phone';
    END IF;

    IF p_apply_reset THEN
        PERFORM set_config('lock_timeout', '5s', true);
        PERFORM pg_advisory_xact_lock(hashtextextended('ordelo_wa_thread:' || p_target_phone, 0));
    END IF;

    chat_threads := ARRAY(
        SELECT t.thread_id
        FROM public.thread t
        WHERE t.agent = 'ORDELO_WA' AND t.recipient = p_target_phone
    );

    checkout_threads := ARRAY(
        SELECT x.thread_id
        FROM public.ordelo_wa_entry_checkout x
        JOIN public.ordelo_wa_entry e USING (token_hash)
        WHERE e.destination = p_target_phone
        UNION
        SELECT e.claimed_thread_id
        FROM public.ordelo_wa_entry e
        WHERE e.destination = p_target_phone AND e.claimed_thread_id IS NOT NULL
        UNION
        SELECT c.thread_id
        FROM public.ordelo_wa_profile_check c
        WHERE c.destination = p_target_phone AND c.verified_at IS NOT NULL
    );

    -- Use only web threads with an exact link to this number. Committed orders
    -- retain their checkout thread and order request. The editable session is reset.
    draft_threads := ARRAY(
        SELECT t.thread_id
        FROM public.thread t
        WHERE t.agent = 'WEB' AND t.thread_id = ANY(checkout_threads)
    );

    linked_orders := ARRAY(
        SELECT f.order_number
        FROM public.food_order f
        WHERE f.recipient = p_target_phone OR f.thread_id = ANY(chat_threads || draft_threads)
        UNION
        SELECT s.order_number FROM public.ordelo_wa_subscription s WHERE s.destination = p_target_phone
        UNION
        SELECT r.order_number FROM public.web_order_request r WHERE r.thread_id = ANY(draft_threads)
    );

    -- Active orders do NOT block the reset. They are only reported, so the
    -- preview can warn. Order, payment and dispatch rows are retained either way.
    SELECT count(*) INTO active_orders
    FROM public.food_order f
    WHERE f.order_number = ANY(linked_orders)
      AND (
          EXISTS (SELECT 1 FROM public.delivery_inflight i WHERE i.order_number = f.order_number)
          OR (
              f.order_dtts >= now() - interval '48 hours'
              AND COALESCE(public.order_progress(f.order_number, now())->>'display_status', '') NOT IN
                  ('delivered', 'collected', 'cancelled', 'payment_not_completed')
          )
      );

    IF NOT p_apply_reset THEN
        RETURN QUERY
        SELECT 'ORDELO_WA threads'::text, cardinality(chat_threads)::bigint, 'would delete'::text
        UNION ALL
        SELECT 'linked web threads', cardinality(draft_threads)::bigint, 'would delete'
        UNION ALL
        SELECT 'linked orders retained', cardinality(linked_orders)::bigint, 'retained'
        UNION ALL
        SELECT 'WARNING active orders: ' || COALESCE(
                   (SELECT string_agg(f.order_number, ', ' ORDER BY f.order_number)
                    FROM public.food_order f
                    WHERE f.order_number = ANY(linked_orders)
                      AND (
                          EXISTS (SELECT 1 FROM public.delivery_inflight i WHERE i.order_number = f.order_number)
                          OR (
                              f.order_dtts >= now() - interval '48 hours'
                              AND COALESCE(public.order_progress(f.order_number, now())->>'display_status', '') NOT IN
                                  ('delivered', 'collected', 'cancelled', 'payment_not_completed')
                          )
                      )), 'none'),
               active_orders, 'apply will still proceed'
        UNION ALL
        SELECT 'preview only, nothing changed', 0::bigint, 'no-op';
        RETURN;
    END IF;

    -- Exact-key relations, in dependency order. Keep the list explicit.
    FOR row_scope IN
        SELECT * FROM (VALUES
            ('ordelo_wa_profile_check', 'destination = $1 OR (destination IS NULL AND thread_id = ANY($3))'),
            ('ordelo_wa_profile', 'destination = $1'),
            ('ordelo_wa_hold_interaction', 'sender_phone = $1'),
            ('ordelo_wa_marketing_consent', 'sender = $1'),
            ('ordelo_wa_support_case', 'destination = $1'),
            ('ordelo_wa_subscription', 'destination = $1'),
            ('ordelo_wa_entry', 'destination = $1'),
            ('checkpoint_writes', 'thread_id = ANY($2)'),
            ('checkpoint_blobs', 'thread_id = ANY($2)'),
            ('checkpoints', 'thread_id = ANY($2)'),
            ('web_session_meta', 'thread_id = ANY($3)'),
            ('cust_rest_map', 'cust_id = $1'),
            ('customer_master', 'cust_id = $1')
        ) AS scopes(table_name, predicate)
    LOOP
        EXECUTE format('DELETE FROM public.%I WHERE %s', row_scope.table_name, row_scope.predicate)
            USING p_target_phone, chat_threads, draft_threads;
        GET DIAGNOSTICS removed = ROW_COUNT;
        table_name := row_scope.table_name;
        affected_rows := removed;
        action := 'deleted';
        RETURN NEXT;
    END LOOP;

    IF to_regclass('public.ordelo_wa_shopping_claim') IS NOT NULL THEN
        -- Retired claim table is still present on some databases. Its challenge
        -- and browser-scope children cascade with the exact destination's claims.
        EXECUTE 'DELETE FROM public.ordelo_wa_shopping_claim WHERE destination = $1'
            USING p_target_phone;
        GET DIAGNOSTICS removed = ROW_COUNT;
        table_name := 'ordelo_wa_shopping_claim';
        affected_rows := removed;
        action := 'deleted (legacy table)';
        RETURN NEXT;
    END IF;

    DELETE FROM public.thread t
    WHERE t.thread_id = ANY(chat_threads || draft_threads)
      AND NOT EXISTS (SELECT 1 FROM public.food_order f WHERE f.thread_id = t.thread_id)
      AND NOT EXISTS (SELECT 1 FROM public.web_order_request r WHERE r.thread_id = t.thread_id)
      AND NOT EXISTS (SELECT 1 FROM public.web_session_meta w WHERE w.thread_id = t.thread_id);
    GET DIAGNOSTICS removed = ROW_COUNT;
    table_name := 'thread (unreferenced)';
    affected_rows := removed;
    action := 'deleted';
    RETURN NEXT;

    -- Retain IDs used by historical orders, while removing the chat identity
    -- and preventing the allocator from resuming those threads.
    UPDATE public.thread
    SET recipient = NULL, is_active = false, retain_thread = false
    WHERE thread_id = ANY(chat_threads) AND recipient = p_target_phone;
    GET DIAGNOSTICS removed = ROW_COUNT;
    table_name := 'thread (retained and detached)';
    affected_rows := removed;
    action := 'updated';
    RETURN NEXT;
END;
$reset_customer$;

REVOKE ALL ON FUNCTION public.reset_customer_first_interaction(text, boolean) FROM PUBLIC, anon, authenticated;
