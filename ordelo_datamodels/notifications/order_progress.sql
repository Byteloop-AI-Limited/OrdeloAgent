-- =============================================================================================
-- ordelo_datamodels/notifications/order_progress.sql
-- Order progress: one projection for the order page and the Ordelo chat (P4), and the database change signal that
-- wakes the chat at commit (P3).
-- =============================================================================================
-- LIVE CHECK    Changed 2026-12 (restaurant-agents plans/elas-move-and-delivery-support.md, OA-0): state 'failed', payment never
--                 'refunded'. That change is NOT yet applied live.
--               New 8 Dec 2026 (plans/ordelo-wa-conversation/agent-run-order-events.md P3, P4). NOT yet applied live.
--                 Apply this file BEFORE notifications/ordelo_wa_progress.sql (its ordelo_wa_progress_state adapter
--                 calls order_progress), and run the cutover guard at the end of this file in between (0 rows).
-- OBJECTS       fn     order_progress(text, timestamptz) -> jsonb   the single progress projection: display_status
--                                                (page, 14 values), payment, cancel_reason, pickup_time, confirmation,
--                                                timeline, timing, and milestone (the chat state; never depends on p_at).
--               fn     order_progress_changed() -> trigger   at commit: stage the chat ticket(s) for a web order with
--                                                a live chat binding, and POST each one to the peer with pg_net.
--               trg    order_progress_changed_insert   AFTER INSERT, deferred, on order_customer_event,
--                                                delivery_dispatch and web_payment_release.
--               trg    order_progress_changed_update   AFTER UPDATE, deferred, on food_order (payment_status),
--                                                delivery_summary (status, restaurant_confirmation_status, pickup_time,
--                                                redispatch_dtts), takeaway_summary (status,
--                                                restaurant_confirmation_status, pickup_time, ready_at), delivery_dispatch
--                                                (status) and web_payment_release (completed_at).
-- REQUIRES      food_order (origin_channel, payment_status), order_customer_event, delivery_summary, takeaway_summary,
--                 delivery_dispatch, ordering/web_payment_release.sql, restaurant_admin/restaurant_confirmation_policy.sql,
--                 ordelo_config ('ORDELO_WA_APP_URL'), extension pg_net (net.http_post; 0.14.0 on live).
--               At run time only (plpgsql): notifications/ordelo_wa_progress.sql (ordelo_wa_subscription,
--                 ordelo_wa_stage_order_events).
-- HOW TO RUN    Supabase SQL editor, whole file, one transaction. Idempotent (CREATE OR REPLACE, DROP TRIGGER IF
--                 EXISTS then CREATE CONSTRAINT TRIGGER). Smoke-test pg_net first (docs/ordelo-wa-operations.md).
--                 Cutover order: this file -> cutover guard SELECT (expect 0 rows) -> notifications/ordelo_wa_progress.sql.
-- SIDE EFFECTS  order_progress: none (STABLE read). The signal: every committed change to a watched column of a web
--                 order with a live chat binding stages an ordelo_wa_order_event ticket and queues one pg_net POST per
--                 pending ticket to {ORDELO_WA_APP_URL}/order-event-wake (header X-Ordelo-Event). pg_net sends only
--                 after commit; a rolled-back write queues nothing. No pg_cron job.
-- HOW IT FITS   Page: GET order view -> customer_order_view.get_view() -> order_progress(n) (page keys only) plus the
--                 Python detail-level parts (contact, support, page_path, recovered/full block, handover-code guard).
--               Chat: ordelo_wa_progress_state(n) = order_progress(n)->'milestone'; ordelo_wa_status reads 'timing'.
--               Signal: kitchen, rider, payment or customer-event write -> deferred constraint trigger -> at COMMIT
--                 order_progress_changed() -> ordelo_wa_stage_order_events(order) (compares the milestone with
--                 staged_state; an unchanged order stages nothing) -> net.http_post per pending ticket -> peer
--                 /order-event-wake -> Progress.order_event (claim, version guard, send, finish).
--               The pg_cron minute sweep (job_customer_outbox_sweep -> customer_outbox_sweep -> wake_pending) stays
--                 as recovery only. ADR 0020. The order page stays pull and needs no signal.
-- LIFECYCLE     none (stateless projection and signal; the ticket lifecycle is in notifications/ordelo_wa_progress.sql).
-- CALLED BY     order_progress:
--                 python    utils_common/web_ordering/customer_order_view.py: get_view()
--                 sql       ordelo_wa_progress_state(), ordelo_wa_status() (notifications/ordelo_wa_progress.sql)
--               order_progress_changed:
--                 trigger   order_progress_changed_insert, order_progress_changed_update (this file); no RPC caller.
--               Rollback: ALTER TABLE ... DISABLE TRIGGER order_progress_changed_{insert,update} (operations runbook).
-- PYTHON MODEL  none (get_view() copies the page keys into its dict DTO). timing.rider_picked_up_at and payment.state reach the chat through
--                 ordelo_wa_status, read by restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/progress.py.
-- SECURITY      order_progress: SECURITY DEFINER, STABLE, search_path pinned; EXECUTE for service_role only (revoked
--                 from PUBLIC, anon, authenticated). Output carries no address, notes, contact or handover code.
--               order_progress_changed: SECURITY DEFINER (writes the revoked ordelo_wa_* queue and calls pg_net),
--                 search_path pinned, lock_timeout 200ms; EXECUTE revoked from PUBLIC, anon, authenticated and
--                 service_role (triggers only). Warnings carry the table name and SQLSTATE only: never a phone, URL
--                 or error text.
-- TESTS         tests/sql/test_order_progress_sql.py (14 display statuses, union vocabulary, columns first, milestone
--                 independent of p_at, timing, privacy, permissions, cutover guard byte identity);
--                 tests/sql/test_order_progress_signal_sql.py (stages one ticket and posts once at commit, rollback,
--                 lock timeout, non-web, no binding, bad URL); tests/utils_common/web_ordering/test_web_contract.py
--                 (page adapter and detail-level gating); tests/utils_common/test_customer_notifier.py (no wake).
-- GOTCHAS       milestone is what live chats compare (invariant 8): a changed value for an unfinished order needs a
--                 staged_state/sent_state rewrite in the same migration, or live chats re-send. The 2026-12 change differs only
--                 for a cancelled order that was charged and has release evidence; its binding is already frozen.
--               display_status maps 'accepted' (no pickup time yet) to looking_for_rider / preparing: the page has
--                 14 values and no 'accepted'. Columns come first (Q14); events only for capture and release.
--               Deferred: the signal runs at COMMIT, so it sees the committed facts; inside a force-rolled-back test
--                 transaction use SET CONSTRAINTS ALL IMMEDIATE.
--               Never blocks or rolls back the write: lock_timeout 200ms (function SET, restored on exit, so other
--                 commit-time triggers keep their own timeout) and EXCEPTION WHEN OTHERS -> RAISE WARNING. A lock
--                 timeout leaves nothing staged; the sweep recovers within a minute.
--               The URL must match the Python resolver (utils_common/ordelo_wa/app_url.py): trimmed, trailing '/'
--                 removed, plain https host, no userinfo, path, query or fragment. Otherwise nothing is staged and
--                 nothing is posted (the sweep recovers once the config is fixed).
--               ordelo_wa_stage_order_events returns every pending ticket for the order, so a commit touching two
--                 watched rows of one order can post the same ticket twice; the peer's claim makes that harmless.
--               Existing triggers keep the synchronous http_post until they are next edited (docs/to-do.md).
-- SEE ALSO      docs/adr/0020-order-progress-is-one-projection-woken-by-a-database-signal.md,
--                 notifications/ordelo_wa_progress.sql, notifications/job_customer_outbox_sweep.sql,
--                 docs/ordelo-wa-operations.md
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- Projection (P4)
-- ---------------------------------------------------------------------------------------------
-- order_progress(p_order_number, p_at DEFAULT now()): the one progress projection for a web or WhatsApp order
-- (NULL for an unknown order). Reads food_order, delivery_summary, takeaway_summary, delivery_dispatch,
-- web_payment_release, order_customer_event and restaurant_confirmation_policy(); writes nothing.
-- Returns jsonb (nulls stripped): order_number, origin_channel, mode (delivery | collection), display_status,
-- milestone {state, pickup, collection, rider, rider_changed, reason, payment}, last_event_id, updated_at, placed_at,
-- timeline [{type, at}], payment {state, captured}, cancel_reason, pickup_time {at, is_estimate, updated},
-- confirmation {deadline_at, on_timeout} (decline policy only), timing {placed_at, pickup_at, ready_at,
-- payment_authorised_at, payment_captured_at, rider_picked_up_at, delivered_at, collected_at, failed_at}.
-- rider_picked_up_at: delivery orders only, min(occurred_at) of the food_collected event (insert time, publish can fail
-- silently: approximate). payment.state values: pending, authorised, captured, not_completed, release_pending,
-- refund_pending, released. 'refunded' is retired (2026-12, D11): refunds are made by hand, so a cancelled order that was
-- charged reads refund_pending for good; readers still accept a stored 'refunded'. A failed order keeps captured/authorised.
-- Union vocabulary (Q15): reasons no_rider, not_answered, restaurant_declined, cancelled_by_restaurant; payment
-- release_pending, refund_pending, released. State 'failed' (terminal) carries no reason and no payment. p_at only moves the 35-minute unpaid window of display_status.
CREATE OR REPLACE FUNCTION public.order_progress(p_order_number text, p_at timestamptz DEFAULT now())
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
WITH milestone AS (
    -- Latest accurate customer milestone from committed facts only (plans/ordelo-wa-conversation/order-updates.md).
    -- Release needs a completed release job or release evidence, never the cancel attempt; capture needs its event.
    -- 'rider' (current dispatch) makes a reassignment a new snapshot even when the gap was never staged.
    WITH facts AS (
        SELECT
            f.action,
            f.payment_status IS DISTINCT FROM 'requires_payment' AS authorised,
            d.status AS d_status,
            t.status AS t_status,
            t.ready_at,
            coalesce(d.restaurant_confirmation_status, t.restaurant_confirmation_status) AS confirmation,
            coalesce(d.pickup_time, t.pickup_time) AS pickup,
            d.redispatch_dtts IS NOT NULL AS redispatched,
            dd.dispatch_id,
            dd.status AS dd_status,
            r.order_number IS NOT NULL AS release_job,
            (r.completed_at IS NOT NULL
                OR ev.released) AS released,
            coalesce(ev.captured, FALSE) AS captured,
            coalesce(ev.no_rider, FALSE) AS no_rider_event,
            coalesce(ev.declined, FALSE) AS declined_event
        FROM
            food_order f
        LEFT JOIN delivery_summary d USING (order_number)
        LEFT JOIN takeaway_summary t USING (order_number)
        LEFT JOIN web_payment_release r USING (order_number)
        LEFT JOIN LATERAL (
            SELECT
                dispatch_id, status
            FROM
                delivery_dispatch
            WHERE
                order_number = f.order_number
                AND status IN ('assigned', 'pickedup', 'completed', 'failed')
            ORDER BY
                dispatch_id DESC
            LIMIT 1) dd ON TRUE
        LEFT JOIN LATERAL (
            SELECT
                bool_or(e.event_type = 'payment_released'
                        OR e.data -> 'payload' ->> 'payment_cancelled' = 'true') AS released,
            bool_or(e.event_type = 'payment_captured') AS captured,
            bool_or(e.event_type = 'no_rider_found') AS no_rider,
            bool_or(e.event_type = 'restaurant_declined') AS declined
        FROM
            order_customer_event e
    WHERE
        e.order_number = f.order_number
        AND e.event_type IN ('payment_released', 'payment_captured', 'no_rider_found', 'restaurant_declined')) ev ON TRUE
    WHERE
        f.order_number = p_order_number
),
current_state AS (
    SELECT
        *,
        CASE WHEN d_status = 'failed' THEN
            'failed' -- recorded by operations after pickup; nothing later changes it
        WHEN coalesce(d_status, t_status) IN ('declined', 'timedout', 'cancelled')
            OR (authorised
                AND (release_job
                    OR no_rider_event
                    OR declined_event)) THEN
            'cancelled'
        WHEN d_status = 'completed' THEN
            'delivered'
        WHEN t_status = 'completed' THEN
            'collected'
        WHEN dd_status = 'pickedup' THEN
            'on_its_way'
        WHEN dd_status = 'assigned'
            OR d_status = 'assigned' THEN
            'rider_assigned'
        WHEN ready_at IS NOT NULL THEN
            'ready_for_collection'
        WHEN pickup IS NOT NULL
            AND action = 'delivery' THEN
            'looking_for_rider'
        WHEN pickup IS NOT NULL THEN
            'preparing'
        WHEN confirmation IN ('restaurant_accept', 'auto_accept', 'restaurant_pickuptime_adjusted') THEN
            'accepted'
        WHEN authorised THEN
            'waiting_for_restaurant'
        ELSE
            'awaiting_payment'
        END AS state
    FROM
        facts
)
SELECT
    jsonb_strip_nulls (jsonb_build_object('state', state, 'pickup', CASE WHEN state IN ('preparing', 'looking_for_rider', 'rider_assigned') THEN
                to_char(pickup AT TIME ZONE 'Europe/London', 'HH24:MI')
            END, 'collection', action = 'takeaway', 'rider', CASE WHEN state = 'rider_assigned' THEN
                dispatch_id
            END, 'rider_changed', CASE WHEN state IN ('looking_for_rider', 'rider_assigned')
                AND redispatched THEN
                TRUE
            END, 'reason', CASE WHEN state = 'cancelled' THEN
                CASE WHEN d_status = 'timedout'
                    OR no_rider_event THEN
                    'no_rider'
                WHEN confirmation = 'auto_decline' THEN
                    'not_answered'
                WHEN coalesce(d_status, t_status) = 'declined'
    OR declined_event THEN
                    'restaurant_declined'
            END
            END, 'payment', CASE WHEN state = 'cancelled'
                AND authorised THEN
                -- Charged first: refunds are made by hand outside Ordelo, so no fact here ever proves one (D11).
                CASE WHEN captured THEN
                    'refund_pending'
                WHEN released THEN
                    'released'
                ELSE
                    'release_pending'
            END
            END))
FROM
    current_state
), facts AS (
 SELECT f.order_number, f.action, f.origin_channel, f.order_dtts, f.payment_status,
        coalesce(d.status,t.status) AS status, coalesce(d.restaurant_confirmation_status,t.restaurant_confirmation_status) AS confirmation,
        coalesce(d.pickup_time,t.pickup_time) AS pickup, t.ready_at, d.redispatch_dtts,
        greatest(f.order_dtts,d.restaurant_update_dtts,t.restaurant_update_dtts,d.dtts,t.dtts,d.redispatch_dtts,r.updated_at,ev.last_at) AS updated_at,
        coalesce(d.dtts,t.dtts) AS summary_at, r.order_number IS NOT NULL AS release_job,
        coalesce(r.completed_at IS NOT NULL OR ev.released,false) AS released,
        coalesce(ev.captured,false) AS captured, coalesce(ev.handoff,false) AS handoff,
        coalesce(ev.last_id,0) AS last_id, coalesce(ev.timeline,'[]'::jsonb) AS timeline,
        ev.authorised_at,ev.captured_at,ev.delivered_at,ev.collected_at,ev.failed_at,ev.picked_up_at,
        m.jsonb_strip_nulls AS milestone
 FROM food_order f
 LEFT JOIN delivery_summary d USING(order_number)
 LEFT JOIN takeaway_summary t USING(order_number)
 LEFT JOIN web_payment_release r USING(order_number)
 CROSS JOIN milestone m
 LEFT JOIN LATERAL (
   SELECT bool_or(event_type='payment_released' OR data->'payload'->>'payment_cancelled'='true') AS released,
          bool_or(event_type='payment_captured') AS captured,
          bool_or(event_type='payment_handoff_started') AS handoff,
          max(id) AS last_id, max(occurred_at) AS last_at,
          min(occurred_at) FILTER (WHERE event_type='payment_authorised') AS authorised_at,
          min(occurred_at) FILTER (WHERE event_type='payment_captured') AS captured_at,
          min(occurred_at) FILTER (WHERE event_type='delivered') AS delivered_at,
          min(occurred_at) FILTER (WHERE event_type='collected') AS collected_at,
          min(occurred_at) FILTER (WHERE event_type='delivery_failed') AS failed_at,
          min(occurred_at) FILTER (WHERE event_type='food_collected') AS picked_up_at,
          jsonb_agg(jsonb_build_object('type',event_type,'at',occurred_at) ORDER BY id)
            FILTER (WHERE event_type IN ('payment_authorised','restaurant_accepted','pickup_time_set','pickup_time_updated','rider_assigned','food_collected','rider_near_customer','delivered','delivery_failed','no_rider_found','restaurant_declined','ready_for_collection','collected','payment_captured','payment_released')) AS timeline
   FROM order_customer_event WHERE order_number=f.order_number
 ) ev ON true
 WHERE f.order_number=p_order_number AND f.origin_channel IN ('web','whatsapp')
), projected AS (
 SELECT *, CASE WHEN milestone->>'state'='awaiting_payment' THEN
   CASE WHEN p_at >= order_dtts + interval '35 minutes' THEN 'payment_not_completed'
        WHEN origin_channel='whatsapp' THEN 'confirming_payment'
        WHEN handoff THEN 'payment_in_progress' ELSE 'awaiting_payment' END
   -- The page has no 'accepted' status (14 values): accepted without a pickup time reads as the next step.
   WHEN milestone->>'state'='accepted' THEN CASE WHEN action='delivery' THEN 'looking_for_rider' ELSE 'preparing' END
   ELSE milestone->>'state' END AS display_status
 FROM facts
)
SELECT jsonb_strip_nulls(jsonb_build_object(
 'order_number',order_number,'origin_channel',origin_channel,
 'mode',CASE WHEN action='delivery' THEN 'delivery' ELSE 'collection' END,
 'display_status',display_status,'milestone',milestone,'last_event_id',last_id,
 'updated_at',updated_at,'placed_at',order_dtts,'timeline',timeline,
 'payment',jsonb_build_object('captured',captured,'state',CASE
   WHEN display_status='cancelled' THEN coalesce(milestone->>'payment', CASE WHEN captured THEN 'refund_pending' WHEN released THEN 'released' ELSE 'release_pending' END)
   WHEN captured THEN 'captured' WHEN payment_status IS DISTINCT FROM 'requires_payment' THEN 'authorised'
   WHEN display_status='payment_not_completed' THEN 'not_completed' ELSE 'pending' END),
 'cancel_reason',CASE WHEN display_status='cancelled' THEN coalesce(milestone->>'reason','cancelled_by_restaurant') END,
 'pickup_time',CASE WHEN pickup IS NOT NULL THEN jsonb_build_object('at',pickup,'is_estimate',coalesce(confirmation NOT IN ('restaurant_accept','auto_accept','restaurant_pickuptime_adjusted'),true),'updated',coalesce(confirmation='restaurant_pickuptime_adjusted',false)) END,
 'confirmation',CASE WHEN display_status='waiting_for_restaurant' AND confirmation='restaurant_unconfirmed' AND summary_at IS NOT NULL AND policy.timeout_action='decline' THEN jsonb_build_object('deadline_at',summary_at + policy.timeout_minutes * interval '1 minute','on_timeout','decline') END,
 'timing',jsonb_strip_nulls(jsonb_build_object('placed_at',order_dtts,'pickup_at',pickup,'ready_at',ready_at,'payment_authorised_at',authorised_at,'payment_captured_at',captured_at,'rider_picked_up_at',CASE WHEN action='delivery' THEN picked_up_at END,'delivered_at',CASE WHEN action='delivery' AND display_status='delivered' THEN delivered_at END,'collected_at',CASE WHEN action='takeaway' AND display_status='collected' THEN collected_at END,'failed_at',CASE WHEN display_status='failed' THEN failed_at END))
)) FROM projected LEFT JOIN LATERAL public.restaurant_confirmation_policy(split_part(order_number,'-',1)) policy ON true;
$$;
COMMENT ON FUNCTION public.order_progress (text, timestamptz) IS 'One order progress projection: page display_status and facts plus the chat milestone (independent of p_at); no contact or code.';

REVOKE ALL ON FUNCTION public.order_progress(text,timestamptz) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.order_progress(text,timestamptz) TO service_role;

-- ---------------------------------------------------------------------------------------------
-- Change signal (P3)
-- ---------------------------------------------------------------------------------------------
-- order_progress_changed(): AFTER ROW trigger body for every watched table; each carries order_number directly.
-- Returns at once unless the order is a web order with a live chat binding and ORDELO_WA_APP_URL is a plain https base.
-- Then stages through ordelo_wa_stage_order_events(order_number) and queues net.http_post per returned ticket.
-- Errors (including lock_not_available after 200 ms) become a WARNING; the write always commits.
CREATE OR REPLACE FUNCTION public.order_progress_changed ()
    RETURNS TRIGGER
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    SET lock_timeout = '200ms'
    AS $$
DECLARE
    v_order text := NEW.order_number;
    v_base text;
    v_ticket uuid;
BEGIN
    BEGIN
        IF v_order IS NULL OR NOT EXISTS (
            SELECT
                1
            FROM
                food_order f
            WHERE
                f.order_number = v_order
                AND f.origin_channel = 'web') OR NOT EXISTS (
            SELECT
                1
            FROM
                ordelo_wa_subscription s
            WHERE
                s.order_number = v_order
                AND s.stopped_at IS NULL
                AND s.expires_at > now()
                AND s.destination IS NOT NULL) THEN
            RETURN NULL;
        END IF;
        SELECT
            rtrim(btrim(c.config_value), '/') INTO v_base
        FROM
            ordelo_config c
        WHERE
            c.config_key = 'ORDELO_WA_APP_URL';
        IF v_base IS NULL OR v_base !~ '^https://[^/@?#[:space:]]+$' THEN
            RETURN NULL;
        END IF;
        FOR v_ticket IN
        SELECT
            t
        FROM
            ordelo_wa_stage_order_events (v_order) AS t LOOP
                PERFORM
                    net.http_post (url := v_base || '/order-event-wake', body := '{}'::jsonb, headers := jsonb_build_object('Content-Type', 'application/json', 'X-Ordelo-Event', v_ticket::text));
            END LOOP;
    EXCEPTION
        WHEN OTHERS THEN
            RAISE WARNING 'order_progress_changed skipped table=% sqlstate=%', TG_TABLE_NAME, SQLSTATE;
    END;
    RETURN NULL;
END;
$$;

COMMENT ON FUNCTION public.order_progress_changed () IS 'At commit: stage the Ordelo chat ticket for a bound web order and POST the peer wake with pg_net; never blocks or rolls back the write.';

REVOKE ALL ON FUNCTION public.order_progress_changed () FROM PUBLIC, anon, authenticated, service_role;

DROP TRIGGER IF EXISTS order_progress_changed_insert ON public.order_customer_event;

CREATE CONSTRAINT TRIGGER order_progress_changed_insert
    AFTER INSERT ON public.order_customer_event DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    EXECUTE FUNCTION public.order_progress_changed ();

DROP TRIGGER IF EXISTS order_progress_changed_update ON public.food_order;

CREATE CONSTRAINT TRIGGER order_progress_changed_update
    AFTER UPDATE OF payment_status ON public.food_order DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    WHEN (OLD.payment_status IS DISTINCT FROM NEW.payment_status)
    EXECUTE FUNCTION public.order_progress_changed ();

DROP TRIGGER IF EXISTS order_progress_changed_update ON public.delivery_summary;

CREATE CONSTRAINT TRIGGER order_progress_changed_update
    AFTER UPDATE OF status, restaurant_confirmation_status, pickup_time, redispatch_dtts ON public.delivery_summary DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    WHEN (OLD.status IS DISTINCT FROM NEW.status OR OLD.restaurant_confirmation_status IS DISTINCT FROM NEW.restaurant_confirmation_status OR OLD.pickup_time IS DISTINCT FROM NEW.pickup_time OR OLD.redispatch_dtts IS DISTINCT FROM NEW.redispatch_dtts)
    EXECUTE FUNCTION public.order_progress_changed ();

DROP TRIGGER IF EXISTS order_progress_changed_update ON public.takeaway_summary;

CREATE CONSTRAINT TRIGGER order_progress_changed_update
    AFTER UPDATE OF status, restaurant_confirmation_status, pickup_time, ready_at ON public.takeaway_summary DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    WHEN (OLD.status IS DISTINCT FROM NEW.status OR OLD.restaurant_confirmation_status IS DISTINCT FROM NEW.restaurant_confirmation_status OR OLD.pickup_time IS DISTINCT FROM NEW.pickup_time OR OLD.ready_at IS DISTINCT FROM NEW.ready_at)
    EXECUTE FUNCTION public.order_progress_changed ();

DROP TRIGGER IF EXISTS order_progress_changed_insert ON public.delivery_dispatch;

CREATE CONSTRAINT TRIGGER order_progress_changed_insert
    AFTER INSERT ON public.delivery_dispatch DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    EXECUTE FUNCTION public.order_progress_changed ();

DROP TRIGGER IF EXISTS order_progress_changed_update ON public.delivery_dispatch;

CREATE CONSTRAINT TRIGGER order_progress_changed_update
    AFTER UPDATE OF status ON public.delivery_dispatch DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    WHEN (OLD.status IS DISTINCT FROM NEW.status)
    EXECUTE FUNCTION public.order_progress_changed ();

DROP TRIGGER IF EXISTS order_progress_changed_insert ON public.web_payment_release;

CREATE CONSTRAINT TRIGGER order_progress_changed_insert
    AFTER INSERT ON public.web_payment_release DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    EXECUTE FUNCTION public.order_progress_changed ();

DROP TRIGGER IF EXISTS order_progress_changed_update ON public.web_payment_release;

CREATE CONSTRAINT TRIGGER order_progress_changed_update
    AFTER UPDATE OF completed_at ON public.web_payment_release DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    WHEN (OLD.completed_at IS DISTINCT FROM NEW.completed_at)
    EXECUTE FUNCTION public.order_progress_changed ();

-- =============================================================================================
-- EXAMPLES AND OPERATOR SQL (commented out: applying this file never runs them; copy what you need)
-- =============================================================================================

-- Cutover guard (P4 step 4, plan invariant 8). Run after this file and BEFORE notifications/ordelo_wa_progress.sql,
-- while ordelo_wa_progress_state still has its old body. Compares the old chat milestone with the new
-- order_progress(n)->'milestone' as jsonb text (canonical, so byte for byte) for every active binding.
-- Expect 0 rows. Any row: stop, and either fix the projection or rewrite staged_state and sent_state of those
-- bindings in the same transaction as the swap (as migrations/ordelo_wa_progress_milestones_post.sql did).
-- cutover-guard:begin
-- SELECT
--     s.id AS subscription_id,
--     s.order_number,
--     public.ordelo_wa_progress_state (s.order_number)::text AS old_milestone,
--     (public.order_progress (s.order_number) -> 'milestone')::text AS new_milestone
-- FROM
--     public.ordelo_wa_subscription s
-- WHERE
--     s.stopped_at IS NULL
--     AND s.expires_at > now()
--     AND public.ordelo_wa_progress_state (s.order_number)::text IS DISTINCT FROM (public.order_progress (s.order_number) -> 'milestone')::text
-- ORDER BY
--     s.order_number;
-- cutover-guard:end

-- One order, page and chat side by side:
-- SELECT public.order_progress ('STRK-BDUB-25') -> 'display_status', public.order_progress ('STRK-BDUB-25') -> 'milestone';
