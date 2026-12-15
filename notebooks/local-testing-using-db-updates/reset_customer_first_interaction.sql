-- First-time customer reset for /town/... and the Ordelo WhatsApp agent.
-- Run the entire block in the Supabase SQL editor as the database owner.
-- First run with apply_reset = false and read the Notices. Change it to true only
-- when you intend to erase this test customer's profile and conversation state.
-- Rerun with apply_reset = false to verify the reset before starting a new test.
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
-- PostgreSQL rolls back the entire block if any operation fails.
--
-- Sources: docs/ordelo-wa-operations.md, docs/web-ordering-playground.md,
-- agent_threads/ordelo_wa_threads.sql, ordering/ordelo_wa_profile.sql,
-- ordering/ordelo_wa_entry.sql, notifications/ordelo_wa_progress.sql.

DO $reset_customer$
DECLARE
    target_phone CONSTANT text := '447448440754';
    apply_reset CONSTANT boolean := false;

    chat_threads text[];
    checkout_threads text[];
    draft_threads text[];
    linked_orders text[];
    active_orders bigint;
    removed bigint;
    row_scope record;
BEGIN
    IF target_phone !~ '^[1-9][0-9]{6,14}$' THEN
        RAISE EXCEPTION 'Use an international digits-only customer phone';
    END IF;

    IF apply_reset THEN
        PERFORM set_config('lock_timeout', '5s', true);
        PERFORM pg_advisory_xact_lock(hashtextextended('ordelo_wa_thread:' || target_phone, 0));
    END IF;

    chat_threads := ARRAY(
        SELECT t.thread_id
        FROM public.thread t
        WHERE t.agent = 'ORDELO_WA' AND t.recipient = target_phone
    );

    checkout_threads := ARRAY(
        SELECT x.thread_id
        FROM public.ordelo_wa_entry_checkout x
        JOIN public.ordelo_wa_entry e USING (token_hash)
        WHERE e.destination = target_phone
        UNION
        SELECT e.claimed_thread_id
        FROM public.ordelo_wa_entry e
        WHERE e.destination = target_phone AND e.claimed_thread_id IS NOT NULL
        UNION
        SELECT c.thread_id
        FROM public.ordelo_wa_profile_check c
        WHERE c.destination = target_phone AND c.verified_at IS NOT NULL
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
        WHERE f.recipient = target_phone OR f.thread_id = ANY(chat_threads || draft_threads)
        UNION
        SELECT s.order_number FROM public.ordelo_wa_subscription s WHERE s.destination = target_phone
        UNION
        SELECT r.order_number FROM public.web_order_request r WHERE r.thread_id = ANY(draft_threads)
    );

    -- Protect assigned deliveries at any age and recent nonterminal orders.
    -- An unrecognized recent state counts as active.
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

    RAISE NOTICE 'ORDELO_WA threads: %, linked web threads: %, linked orders retained: %, active order blockers: %',
        cardinality(chat_threads), cardinality(draft_threads), cardinality(linked_orders), active_orders;

    IF apply_reset AND active_orders > 0 THEN
        RAISE EXCEPTION 'Reset blocked by % active order(s)', active_orders;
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
        IF apply_reset THEN
            EXECUTE format('DELETE FROM public.%I WHERE %s', row_scope.table_name, row_scope.predicate)
                USING target_phone, chat_threads, draft_threads;
            GET DIAGNOSTICS removed = ROW_COUNT;
            RAISE NOTICE 'Removed %: %', row_scope.table_name, removed;
        ELSE
            EXECUTE format('SELECT count(*) FROM public.%I WHERE %s', row_scope.table_name, row_scope.predicate)
                INTO removed USING target_phone, chat_threads, draft_threads;
            RAISE NOTICE 'Would remove %: %', row_scope.table_name, removed;
        END IF;
    END LOOP;

    IF to_regclass('public.ordelo_wa_shopping_claim') IS NOT NULL THEN
        -- Retired claim table is still present on some databases. Its challenge
        -- and browser-scope children cascade with the exact destination's claims.
        IF apply_reset THEN
            EXECUTE 'DELETE FROM public.ordelo_wa_shopping_claim WHERE destination = $1' USING target_phone;
            GET DIAGNOSTICS removed = ROW_COUNT;
            RAISE NOTICE 'Removed legacy shopping claims: %', removed;
        ELSE
            EXECUTE 'SELECT count(*) FROM public.ordelo_wa_shopping_claim WHERE destination = $1'
                INTO removed USING target_phone;
            RAISE NOTICE 'Would remove legacy shopping claims: %', removed;
        END IF;
    END IF;

    IF apply_reset THEN
        DELETE FROM public.thread t
        WHERE t.thread_id = ANY(chat_threads || draft_threads)
          AND NOT EXISTS (SELECT 1 FROM public.food_order f WHERE f.thread_id = t.thread_id)
          AND NOT EXISTS (SELECT 1 FROM public.web_order_request r WHERE r.thread_id = t.thread_id)
          AND NOT EXISTS (SELECT 1 FROM public.web_session_meta w WHERE w.thread_id = t.thread_id);
        GET DIAGNOSTICS removed = ROW_COUNT;
        RAISE NOTICE 'Removed unreferenced threads: %', removed;

        -- Retain IDs used by historical orders, while removing the chat identity
        -- and preventing the allocator from resuming those threads.
        UPDATE public.thread
        SET recipient = NULL, is_active = false, retain_thread = false
        WHERE thread_id = ANY(chat_threads) AND recipient = target_phone;
        GET DIAGNOSTICS removed = ROW_COUNT;
        RAISE NOTICE 'Detached retained Ordelo threads: %', removed;
    ELSE
        RAISE NOTICE 'Preview only. No changes made.';
    END IF;
END;
$reset_customer$;
