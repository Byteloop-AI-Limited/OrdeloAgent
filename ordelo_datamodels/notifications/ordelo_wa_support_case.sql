-- =============================================================================================
-- ordelo_datamodels/notifications/ordelo_wa_support_case.sql
-- Customer support cases from WhatsApp (Ordelo chat and restaurant apps): one open case per order (or chat) and category.
-- =============================================================================================
-- LIVE CHECK    New 2026-12 (plans/ordelo-wa-support-release, phase 3). The restaurant-app part and 'refused_delivery' (restaurant-agents
--               plans/elas-move-and-delivery-support.md, OA-0) are not applied to live yet.
-- OBJECTS       table  ordelo_wa_support_case
--                          One row per escalation: case_key, order_number (NULL for a chat with no order), destination,
--                          category, summary, status open|closed, reminder clock, the one-time alert ticket, delivery counters.
--               index  ordelo_wa_support_case_open_uq
--                          UNIQUE (case_key) WHERE status = 'open': one open case per key; a closed case allows a new one.
--               fn     ordelo_wa_support_recipients() -> TABLE(name text, tcid bigint)
--                          internal: overwatch admins with a linked Telegram chat and the telegram channel, read fresh.
--               fn     support_case_category_ok(p_category text) -> boolean
--                          internal: the category list both raise RPCs accept.
--               fn     support_case_open(p_order_number text, p_destination text, p_category text, p_summary text) -> jsonb
--                          internal: insert or remind an authorised case and queue the alert.
--               fn     ordelo_wa_support_raise(p_sender text, p_order_number text, p_category text, p_summary text) -> jsonb
--                          result: raised | reminded | recent | unavailable | no_access | invalid
--               fn     restaurant_support_raise(p_brands text[], p_recipient text, p_order_number text, p_category text, p_summary text) -> jsonb
--                          result: raised | reminded | recent | unavailable | no_access | invalid
--               fn     ordelo_wa_support_claim(p_ticket uuid) -> jsonb
--                          result: claimed (case + recipients) | not_found. One-time.
--               fn     ordelo_wa_support_record(p_case_id uuid, p_ok int, p_failed int) -> jsonb
--                          result: recorded | not_found
--               fn     ordelo_wa_support_close(p_case_id uuid) -> jsonb
--                          result: closed | not_open
--               fn     ordelo_wa_support_purge() -> integer
--                          delete cases older than 30 days; returns the number deleted.
-- REQUIRES      restaurant_admin/admin_roster.sql (restaurant_admin, is_overwatch), core/ordelo_config.sql,
--               core/restaurant_master.sql, notifications/ordelo_wa_progress.sql (ordelo_wa_subscription),
--               notifications/order_progress.sql (order_progress; plpgsql, resolved at run time),
--               ordering/restaurant_order_owned.sql (plpgsql, resolved at run time),
--               extension pg_net (net.http_post).
-- HOW TO RUN    Supabase SQL editor, whole file. Idempotent (IF NOT EXISTS, CREATE OR REPLACE). No BEGIN/COMMIT.
--               Apply before the peer code and the OrdeloAgent route that call it.
-- SIDE EFFECTS  (re-alert: while recipients_ok = 0 a repeat raise re-alerts after 1 minute instead of 5; a failed POST keeps the case.)
--               raise / reminder queue one pg_net POST to {ORDELO_APP_URL}/customer-support/overwatch-alert (header
--               X-Ordelo-Support: <ticket>, empty JSON body); pg_net sends it after the transaction commits, so the ticket
--               is always visible to the claim. ordelo_wa_support_purge() deletes rows; no cron job in this phase.
-- HOW IT FITS   Peer tool escalate_to_overwatch -> ordelo_wa_support_raise, or a restaurant app's support tool ->
--                 restaurant_support_raise (service role, direct RPC) -> support_case_open records or reminds
--                 the case and queues the alert -> OrdeloAgent /customer-support/overwatch-alert answers 204 at once ->
--                 background task ordelo_wa_support_claim(ticket) -> one Telegram message per recipient with the rest_admin
--                 bot (@OrdeloRestaurantBot) -> ordelo_wa_support_record(case_id, ok, failed).
--               The random one-time ticket is the only authority (same as X-Ordelo-Event); there is no signing scheme.
--               Deviation from the shared brief: app_hook_post() cannot set a header, so the POST uses net.http_post like
--                 order_progress_changed(), with the same base URL rule as app_hook_post (ORDELO_APP_URL, default
--                 https://agent.ordelo.app).
-- LIFECYCLE     case: open -> closed (operator SQL via ordelo_wa_support_close); deleted by ordelo_wa_support_purge.
--               A reminder is allowed when coalesce(last_reminder_at, raised_at) is 5 minutes old; sooner is 'recent'.
-- CALLED BY     ordelo_wa_support_raise: restaurant-agents peer support_tools.py (escalate_to_overwatch), directly over RPC.
--               restaurant_support_raise: restaurant-agents restaurant_agent_runtime/rest_agent/order_support/, directly over RPC.
--               ordelo_wa_support_claim, ordelo_wa_support_record: utils_common/ordelo_wa/support.py (OrdeloAgent).
--               ordelo_wa_support_close, ordelo_wa_support_purge: operator SQL; no Python caller yet.
-- PYTHON MODEL  utils_common/ordelo_wa/support.py (claim and record wrappers; raise is the peer's).
-- SECURITY      RLS on, no policies; table and functions revoked from PUBLIC, anon, authenticated; EXECUTE to service_role.
--               ordelo_wa_support_recipients, support_case_category_ok and support_case_open are for the owner only. The alert carries no phone number, link, address,
--               code or transcript. Functions are SECURITY DEFINER with a pinned search_path.
-- TESTS         tests/sql/test_ordelo_wa_support_case_sql.py, tests/sql/test_restaurant_support_sql.py
-- GOTCHAS       No retry if the pg_net POST is lost: the customer can ask again after 5 minutes and gets a reminder.
--               Retention follows ordelo_wa_subscription (docs/ordelo-wa-operations.md: 30 days).
--               Summary is stored trimmed to 300 characters and is customer text: send it as plain text only.
--               Purge has no cron schedule yet (listed in the phase 3 report).
-- SEE ALSO      notifications/ordelo_wa_progress.sql, notifications/order_progress.sql (the pg_net header pattern),
--               platform/app_hook_post.sql, docs/ordelo-wa-operations.md
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- table ordelo_wa_support_case
--   case_key = coalesce(order_number, 'chat:' || destination) || ':' || category.
--   alert_ticket is set when an alert is queued and cleared by ordelo_wa_support_claim, so a ticket claims once.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.ordelo_wa_support_case (
    case_id uuid PRIMARY KEY DEFAULT gen_random_uuid (),
    case_key text NOT NULL,
    order_number text, -- NULL for a chat with no order
    destination text NOT NULL, -- the verified WhatsApp sender
    category text NOT NULL CONSTRAINT ordelo_wa_support_case_category_check CHECK (category IN ('human_request', 'cancellation_request', 'missing_delivery', 'late_delivery', 'wrong_or_missing_items', 'food_quality', 'address_change', 'refund_request', 'payment_issue', 'restaurant_unreachable', 'refused_delivery', 'other')),
    summary text, -- customer text, at most 300 characters
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    raised_at timestamptz NOT NULL DEFAULT now(),
    last_reminder_at timestamptz,
    closed_at timestamptz,
    alert_ticket uuid, -- pending one-time alert ticket
    alert_kind text CHECK (alert_kind IN ('raise', 'reminder')),
    recipients_ok integer NOT NULL DEFAULT 0,
    recipients_failed integer NOT NULL DEFAULT 0
);

-- 'refused_delivery' joined later (2026-12): CREATE TABLE IF NOT EXISTS never changes an installed CHECK, so it is replaced here.
ALTER TABLE public.ordelo_wa_support_case DROP CONSTRAINT IF EXISTS ordelo_wa_support_case_category_check;

ALTER TABLE public.ordelo_wa_support_case ADD CONSTRAINT ordelo_wa_support_case_category_check CHECK (category IN ('human_request', 'cancellation_request', 'missing_delivery', 'late_delivery', 'wrong_or_missing_items', 'food_quality', 'address_change', 'refund_request', 'payment_issue', 'restaurant_unreachable', 'refused_delivery', 'other'));

CREATE UNIQUE INDEX IF NOT EXISTS ordelo_wa_support_case_open_uq ON public.ordelo_wa_support_case (case_key)
WHERE
    status = 'open';

CREATE UNIQUE INDEX IF NOT EXISTS ordelo_wa_support_case_ticket_uq ON public.ordelo_wa_support_case (alert_ticket)
WHERE
    alert_ticket IS NOT NULL;

COMMENT ON TABLE public.ordelo_wa_support_case IS 'Ordelo WhatsApp support: one overwatch escalation per order (or chat) and category while open.';

ALTER TABLE public.ordelo_wa_support_case ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.ordelo_wa_support_case FROM PUBLIC, anon, authenticated;

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_support_recipients() -> TABLE(name text, tcid bigint)
--   Who receives the alert: restaurant_admin rows that are overwatch (is_overwatch(phone), read fresh from
--   ordelo_config), have a Telegram chat (tcid) and chose the telegram channel. One row per chat. Fresh SQL on every
--   call; never the one-hour Python cache. Internal: the RPCs below call it.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_support_recipients ()
    RETURNS TABLE (
        name text,
        tcid bigint
    )
    LANGUAGE sql
    STABLE
    SET search_path = public
    AS $$
    SELECT DISTINCT ON (a.tcid)
        coalesce(nullif(btrim(a.name), ''), nullif(btrim(a.t_first_name), ''), 'overwatch') AS name,
        a.tcid
    FROM
        public.restaurant_admin a
    WHERE
        public.is_overwatch (a.phone)
        AND a.tcid IS NOT NULL
        AND 'telegram' = ANY (a.channels)
    ORDER BY
        a.tcid,
        a.phone
$$;

COMMENT ON FUNCTION public.ordelo_wa_support_recipients () IS 'Overwatch admins with a linked Telegram chat and the telegram channel, read fresh. Internal.';

-- ---------------------------------------------------------------------------------------------
-- function support_case_category_ok(p_category text) -> boolean
--   Internal: true for a category a case may have (the same list as the table CHECK). NULL -> false.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.support_case_category_ok (p_category text)
    RETURNS boolean
    LANGUAGE sql
    IMMUTABLE
    SET search_path = public
    AS $$
    SELECT
        coalesce(p_category IN ('human_request', 'cancellation_request', 'missing_delivery', 'late_delivery', 'wrong_or_missing_items', 'food_quality', 'address_change', 'refund_request', 'payment_issue', 'restaurant_unreachable', 'refused_delivery', 'other'), FALSE)
$$;

COMMENT ON FUNCTION public.support_case_category_ok (text) IS 'Internal: true for a support-case category.';

-- ---------------------------------------------------------------------------------------------
-- function support_case_open(p_order_number text, p_destination text, p_category text, p_summary text) -> jsonb
--   Internal: record or remind a case and queue the Overwatch alert. The caller has already checked the category and that
--   the customer may act on the order (ordelo_wa_support_raise, restaurant_support_raise); this function trusts both.
--   result  unavailable  no eligible recipient; nothing written
--           raised       a new open case was inserted; alert_kind 'raise' queued. {case_id, recipients, raised_at}
--           reminded     an open case existed and its last alert (or raise) is 5 minutes old or more; one conditional
--                        UPDATE set last_reminder_at and queued alert_kind 'reminder'. {case_id, recipients, raised_at}
--           recent       an open case exists and was alerted less than 5 minutes ago. {case_id, raised_at, last_reminder_at}
--   Concurrency: the partial unique index makes the second concurrent insert wait for the first and then do nothing; the
--   conditional UPDATE then finds the clock just set, so exactly one caller wins and the other gets 'recent'.
--   Writes ordelo_wa_support_case; queues one pg_net POST (sent after commit). Reads restaurant_admin, ordelo_config.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.support_case_open (p_order_number text, p_destination text, p_category text, p_summary text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_order text := p_order_number;
    v_sender text := p_destination;
    v_summary text := left(nullif(btrim(p_summary), ''), 300);
    v_key text;
    v_recipients integer;
    v_case public.ordelo_wa_support_case;
    v_ticket uuid;
    v_kind text;
    v_base text;
    v_try integer := 0;
BEGIN
    SELECT
        count(*) INTO v_recipients
    FROM
        public.ordelo_wa_support_recipients ();
    IF v_recipients = 0 THEN
        RETURN jsonb_build_object('result', 'unavailable');
    END IF;
    v_key := coalesce(v_order, 'chat:' || v_sender) || ':' || p_category;
    SELECT
        rtrim(btrim(c.config_value), '/') INTO v_base
    FROM
        public.ordelo_config c
    WHERE
        c.config_key = 'ORDELO_APP_URL';
    v_base := coalesce(nullif(v_base, ''), 'https://agent.ordelo.app');
    LOOP
        v_try := v_try + 1;
        v_ticket := gen_random_uuid ();
        INSERT INTO public.ordelo_wa_support_case (case_key, order_number, destination, category, summary, alert_ticket, alert_kind)
            VALUES (v_key, v_order, v_sender, p_category, v_summary, v_ticket, 'raise')
        ON CONFLICT (case_key)
            WHERE status = 'open' DO NOTHING
        RETURNING * INTO v_case;
        IF FOUND THEN
            v_kind := 'raised';
            EXIT;
        END IF;
        v_ticket := gen_random_uuid ();
        UPDATE
            public.ordelo_wa_support_case
        SET
            last_reminder_at = now(),
            alert_ticket = v_ticket,
            alert_kind = 'reminder'
        WHERE
            case_key = v_key
            AND status = 'open'
            AND (coalesce(last_reminder_at, raised_at) <= now() - interval '5 minutes'
                -- no recipient has received an alert yet (OrdeloAgent down, every send failed): re-alert after 1 minute
                OR (recipients_ok = 0 AND coalesce(last_reminder_at, raised_at) <= now() - interval '1 minute'))
        RETURNING * INTO v_case;
        IF FOUND THEN
            v_kind := 'reminded';
            EXIT;
        END IF;
        SELECT
            * INTO v_case
        FROM
            public.ordelo_wa_support_case
        WHERE
            case_key = v_key
            AND status = 'open';
        IF FOUND THEN
            RETURN jsonb_build_object('result', 'recent', 'case_id', v_case.case_id, 'raised_at', v_case.raised_at, 'last_reminder_at', v_case.last_reminder_at);
        END IF;
        -- the open case was closed between the statements: try the insert again (once more at most)
        IF v_try >= 3 THEN
            RETURN jsonb_build_object('result', 'unavailable');
        END IF;
    END LOOP;
    BEGIN
        PERFORM
            net.http_post (url := v_base || '/customer-support/overwatch-alert', body := '{}'::jsonb, headers := jsonb_build_object('Content-Type', 'application/json', 'X-Ordelo-Support', v_ticket::text));
    EXCEPTION
        WHEN OTHERS THEN
            -- keep the case: a repeat request re-alerts after 1 minute while recipients_ok = 0
            RAISE WARNING 'support_case_open: alert post failed for case %: %', v_case.case_id, SQLERRM;
    END;
    RETURN jsonb_build_object('result', v_kind, 'case_id', v_case.case_id, 'recipients', v_recipients, 'raised_at', v_case.raised_at);
END;
$$;

COMMENT ON FUNCTION public.support_case_open (text, text, text, text) IS 'Internal: record or remind an authorised support case and queue the Overwatch alert. result: raised | reminded | recent | unavailable.';

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_support_raise(p_sender text, p_order_number text, p_category text, p_summary text DEFAULT NULL) -> jsonb
--   The Ordelo chat's escalation. A case may have no order (p_order_number NULL).
--   result  invalid      unknown category or empty sender; nothing written
--           no_access    p_order_number given and p_sender has no active subscription to it (stopped_at IS NULL,
--                        expires_at > now()); nothing written
--           unavailable | raised | reminded | recent   see support_case_open
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_support_raise (p_sender text, p_order_number text, p_category text, p_summary text DEFAULT NULL)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_order text := nullif(btrim(p_order_number), '');
    v_sender text := nullif(btrim(p_sender), '');
BEGIN
    IF v_sender IS NULL OR NOT public.support_case_category_ok (p_category) THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    IF v_order IS NOT NULL AND NOT EXISTS (
        SELECT
            1
        FROM
            public.ordelo_wa_subscription s
        WHERE
            s.destination = v_sender
            AND s.order_number = v_order
            AND s.stopped_at IS NULL
            AND s.expires_at > now()) THEN
        RETURN jsonb_build_object('result', 'no_access');
    END IF;
    RETURN public.support_case_open (v_order, v_sender, p_category, p_summary);
END;
$$;

COMMENT ON FUNCTION public.ordelo_wa_support_raise (text, text, text, text) IS 'Record or remind a customer escalation to overwatch and queue the Telegram alert. result: raised | reminded | recent | unavailable | no_access | invalid.';

-- ---------------------------------------------------------------------------------------------
-- function restaurant_support_raise(p_brands text[], p_recipient text, p_order_number text, p_category text, p_summary text DEFAULT NULL) -> jsonb
--   A restaurant app's escalation for one of its own WhatsApp orders. p_brands: the brands the app answers for.
--   result  invalid      unknown category or empty recipient; nothing written
--           no_access    no order given, or not this customer's order (restaurant_order_owned); nothing written. There is no
--                        case without an order here, unlike the Ordelo chat.
--           unavailable | raised | reminded | recent   see support_case_open
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.restaurant_support_raise (p_brands text[], p_recipient text, p_order_number text, p_category text, p_summary text DEFAULT NULL)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_order text := nullif(btrim(p_order_number), '');
    v_recipient text := nullif(btrim(p_recipient), '');
BEGIN
    IF v_recipient IS NULL OR NOT public.support_case_category_ok (p_category) THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    IF NOT public.restaurant_order_owned (p_brands, v_recipient, v_order) THEN
        RETURN jsonb_build_object('result', 'no_access');
    END IF;
    RETURN public.support_case_open (v_order, v_recipient, p_category, p_summary);
END;
$$;

COMMENT ON FUNCTION public.restaurant_support_raise (text[], text, text, text, text) IS 'A restaurant app records or reminds an escalation for its own WhatsApp order. result: raised | reminded | recent | unavailable | no_access | invalid.';

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_support_claim(p_ticket uuid) -> jsonb
--   Exchange the one-time alert ticket for what OrdeloAgent needs to send. Clears alert_ticket atomically
--   (UPDATE ... WHERE alert_ticket = p_ticket AND status = 'open' RETURNING), so a ticket claims once.
--   result  claimed    {case: {case_id, order_number, category, summary, kind, raised_at, last_reminder_at,
--                              stage (order_progress display_status or NULL), restaurant (rest_name or NULL)},
--                       recipients: [{name, tcid}]} -- recipients read fresh; may be empty
--           not_found  unknown, used or closed-case ticket
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_support_claim (p_ticket uuid)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_case public.ordelo_wa_support_case;
    v_stage text;
    v_rest text;
BEGIN
    IF p_ticket IS NULL THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    UPDATE
        public.ordelo_wa_support_case
    SET
        alert_ticket = NULL
    WHERE
        alert_ticket = p_ticket
        AND status = 'open'
    RETURNING * INTO v_case;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    IF v_case.order_number IS NOT NULL THEN
        BEGIN
            v_stage := public.order_progress (v_case.order_number) ->> 'display_status';
        EXCEPTION
            WHEN OTHERS THEN
                v_stage := NULL;
        END;
        SELECT
            m.rest_name INTO v_rest
        FROM
            public.restaurant_master m
        WHERE
            m.rest_ref = upper(split_part(v_case.order_number, '-', 1));
    END IF;
    RETURN jsonb_build_object('result', 'claimed', 'case', jsonb_build_object('case_id', v_case.case_id, 'order_number', v_case.order_number, 'category', v_case.category, 'summary', v_case.summary, 'kind', v_case.alert_kind, 'raised_at', v_case.raised_at, 'last_reminder_at', v_case.last_reminder_at, 'stage', v_stage, 'restaurant', v_rest), 'recipients', coalesce((
            SELECT
                jsonb_agg(jsonb_build_object('name', r.name, 'tcid', r.tcid) ORDER BY r.tcid)
            FROM public.ordelo_wa_support_recipients () r), '[]'::jsonb));
END;
$$;

COMMENT ON FUNCTION public.ordelo_wa_support_claim (uuid) IS 'Claim a one-time alert ticket: the case, its stage and restaurant, and the overwatch Telegram recipients. result: claimed | not_found.';

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_support_record(p_case_id uuid, p_ok int, p_failed int) -> jsonb
--   Add the Telegram send outcome to the case counters (negative values count as 0). result: recorded | not_found.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_support_record (p_case_id uuid, p_ok integer, p_failed integer)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
BEGIN
    UPDATE
        public.ordelo_wa_support_case
    SET
        recipients_ok = recipients_ok + greatest(coalesce(p_ok, 0), 0),
        recipients_failed = recipients_failed + greatest(coalesce(p_failed, 0), 0)
    WHERE
        case_id = p_case_id;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    RETURN jsonb_build_object('result', 'recorded');
END;
$$;

COMMENT ON FUNCTION public.ordelo_wa_support_record (uuid, integer, integer) IS 'Add Telegram send counts to a support case. result: recorded | not_found.';

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_support_close(p_case_id uuid) -> jsonb
--   Operator SQL: close an open case (status closed, closed_at now, pending alert ticket dropped), so the same
--   order and category can be raised again. result: closed | not_open.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_support_close (p_case_id uuid)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
BEGIN
    UPDATE
        public.ordelo_wa_support_case
    SET
        status = 'closed',
        closed_at = now(),
        alert_ticket = NULL
    WHERE
        case_id = p_case_id
        AND status = 'open';
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_open');
    END IF;
    RETURN jsonb_build_object('result', 'closed');
END;
$$;

COMMENT ON FUNCTION public.ordelo_wa_support_close (uuid) IS 'Operator SQL: close an open support case. result: closed | not_open.';

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_support_purge() -> integer
--   Delete cases raised more than 30 days ago (the ordelo_wa_subscription retention, docs/ordelo-wa-operations.md). Returns
--   how many. Not scheduled in this phase.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_support_purge ()
    RETURNS integer
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    n integer;
BEGIN
    DELETE FROM public.ordelo_wa_support_case
    WHERE raised_at < now() - interval '30 days';
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END;
$$;

COMMENT ON FUNCTION public.ordelo_wa_support_purge () IS 'Delete support cases older than 30 days; returns the count. No cron job yet.';

REVOKE ALL ON FUNCTION public.ordelo_wa_support_recipients (), public.support_case_category_ok (text), public.support_case_open (text, text, text, text) FROM PUBLIC, anon, authenticated, service_role;

REVOKE ALL ON FUNCTION public.ordelo_wa_support_raise (text, text, text, text), public.restaurant_support_raise (text[], text, text, text, text), public.ordelo_wa_support_claim (uuid), public.ordelo_wa_support_record (uuid, integer, integer), public.ordelo_wa_support_close (uuid), public.ordelo_wa_support_purge () FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_support_raise (text, text, text, text), public.restaurant_support_raise (text[], text, text, text, text), public.ordelo_wa_support_claim (uuid), public.ordelo_wa_support_record (uuid, integer, integer), public.ordelo_wa_support_close (uuid), public.ordelo_wa_support_purge () TO service_role;
