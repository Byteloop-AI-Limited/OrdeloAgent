-- First-time customer reset for /town/... and the Ordelo WhatsApp agent.
-- Create the function once, then call it with a phone number and an explicit
-- apply flag. The default call is preview-only:
--
--   SELECT * FROM public.reset_customer_first_interaction('447448440754');
--   SELECT * FROM public.reset_customer_first_interaction('447448440754', true);
--
-- The second call deletes customer profile/conversation state even if the
-- customer has an active order (the order rows themselves are kept). It is not run
-- by executing this file: CREATE FUNCTION only defines the routine.
--
-- Close open checkouts and pause messages from this test account while it runs.
-- For a clean storefront visit, open a new private browser session and type the
-- plain /town/<town> URL. This drops cookies, local/session storage, old checkout
-- keys and WhatsApp-link claims. Send a new message in the Ordelo WhatsApp chat.
--
-- Scope: ORDELO_WA chat history and per-phone state, proven/claimed web drafts,
-- and the legacy customer profile and restaurant mappings keyed to this phone.
-- Subscription cascades remove chat event tickets, unlocked details and grants
-- tied to that subscription. The reset intentionally retains order, payment,
-- dispatch and support-provider history, order-specific W customer snapshots,
-- other agents' chats and the phone's separate rider/admin identities.
-- A plain guest checkout uses synthetic W IDs, so a phone number alone cannot
-- find its anonymous drafts. Old device/provider messages or logs can still exist.
-- The reset call runs in one transaction; any error rolls back its changes.
--
-- Sources: docs/ordelo-wa-operations.md, docs/web-ordering-playground.md,
-- agent_threads/ordelo_wa_threads.sql, ordering/ordelo_wa_profile.sql,
-- ordering/ordelo_wa_entry.sql, notifications/ordelo_wa_progress.sql.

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

-- Preview first (changes nothing, warns about active orders). Then run the same
-- call with TRUE to apply; active orders do not block it.
SELECT * FROM public.reset_customer_first_interaction('447448440754');

-- Optional follow-up inspection:
-- SELECT * FROM public.ordelo_wa_profile WHERE destination = '447448440754';

-- Operator-only: the anon key is public, so never leave this callable by it (docs/to-do.md, 19 Dec 2026).
REVOKE ALL ON FUNCTION public.reset_customer_first_interaction(text, boolean) FROM PUBLIC, anon, authenticated;
