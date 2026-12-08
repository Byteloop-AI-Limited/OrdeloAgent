-- =============================================================================================
-- ordelo_datamodels/ordering/ordelo_wa_entry.sql
-- Ordelo WhatsApp auto-updates: a shopping link's opaque entry token links the order it leads to back to the chat.
-- =============================================================================================
-- LIVE CHECK    New 7 Dec 2026 (owner: chat-started orders get updates by default, no "Get updates" step).
--                 Original entry flow live since 7 Dec 2026; the ADR-0029 chat thread column: SQL applied live
--                 7 Dec 2026 22:4x UTC (ADR-0029 cutover).
-- OBJECTS       table  ordelo_wa_entry                       token hash -> chat destination, 24 h; claimed by one checkout.
--               fn     ordelo_wa_entry_create(text, text, text) -> boolean      peer: a shopping link for this chat.
--               fn     ordelo_wa_entry_claim(bytea, text) -> boolean      backend: the first ?via=wa checkout claims it.
--               fn     ordelo_wa_entry_subscribe(text, text) -> boolean   backend, in the order transaction: subscribe
--                                                                          the claiming chat to the new order.
--               fn     ordelo_wa_progress_linked(text) -> boolean         backend: the order already has a chat.
--               fn     ordelo_wa_entry_purge() -> integer                 pg_cron 'job_ordelo_wa_entry_purge' (hourly).
-- REQUIRES      notifications/ordelo_wa_progress.sql (subscription, progress_state, progress_enabled),
--                 ordering/web_session_meta.sql, pg_cron.
-- HOW TO RUN    Supabase SQL editor, whole file, one transaction. Idempotent. The three-argument create signature remains compatible with deployed callers.
-- SIDE EFFECTS  Schedules 'job_ordelo_wa_entry_purge' (23 * * * *): deletes entries a day after they expire.
-- HOW IT FITS   Chat "order" -> peer ordelo_wa_entry_create(token, sender) -> link ...?via=wa&entry=<token> -> the
--                 storefront page's script stores the token in a cookie (link previews run no script) -> the first
--                 ?via=wa checkout started with it calls ordelo_wa_entry_claim -> order creation (same transaction
--                 as the credit row) calls ordelo_wa_entry_subscribe unless the customer unticked "Send order
--                 updates to the WhatsApp chat this link came from" -> claims resolve the destination thread on send.
-- LIFECYCLE     entry: created -> claimed by one checkout (first wins) | expired (24 h) -> purged a day later.
--               The subscription is staged at the order's current state, so an unpaid draft never messages the
--               chat; the first message is the payment confirmation. It expires 23 h 50 m after the chat's message.
-- CALLED BY     restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/links.py: with_entry() ->
--                 ordelo_wa_entry_create. OrdeloAgent utils_common/web_ordering/web_checkout.py: start() ->
--                 ordelo_wa_entry_claim; create() -> ordelo_wa_entry_subscribe. watomation/routers/web_hooks.py
--                 view() -> utils_common/ordelo_wa/progress.py linked() -> ordelo_wa_progress_linked.
-- PYTHON MODEL  none
-- SECURITY      RLS on, no policies; table revoked from PUBLIC, anon, authenticated and service_role; RPCs
--                 service_role only; purge owner only. Only the token's SHA-256 is stored. Residual: someone who
--                 opens a forwarded, never-used link can claim it; checkout shows the opt-out and the chat can STOP.
-- TESTS         tests/sql/test_ordelo_wa_entry_sql.py
-- GOTCHAS       Only ?via=wa checkouts claim (web_session_meta.utm ? 'ordelo_wa_basket'). Credit (ordelo_wa_order)
--                 is unchanged: it still follows the basket marker. A chat with an entry-linked order does not
--                 get the "Get updates on WhatsApp" button; order details (S3) still need the code check.
-- SEE ALSO      notifications/ordelo_wa_progress.sql; ordering/ordelo_wa_hint.sql; docs/ordelo-wa-operations.md
-- =============================================================================================
CREATE TABLE IF NOT EXISTS public.ordelo_wa_entry (
    token_hash bytea PRIMARY KEY,
    destination text NOT NULL CHECK (destination ~ '^[1-9][0-9]{6,14}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    claimed_thread_id text UNIQUE,
    claimed_at timestamptz,
    chat_thread_id text -- legacy column pending cleanup
);

ALTER TABLE public.ordelo_wa_entry
    ADD COLUMN IF NOT EXISTS chat_thread_id text;

ALTER TABLE public.ordelo_wa_entry ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.ordelo_wa_entry FROM PUBLIC, anon, authenticated, service_role;

-- Store the peer-supplied chat thread separately from the browser's checkout thread.
DROP FUNCTION IF EXISTS public.ordelo_wa_entry_create (text, text);

CREATE OR REPLACE FUNCTION public.ordelo_wa_entry_create (p_token_hash text, p_destination text, p_chat_thread_id text DEFAULT NULL)
    RETURNS boolean
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
BEGIN
    IF p_token_hash IS NULL OR p_token_hash !~ '^[a-f0-9]{64}$' OR p_destination IS NULL OR p_destination !~ '^[1-9][0-9]{6,14}$' THEN
        RETURN FALSE;
    END IF;
    INSERT INTO ordelo_wa_entry (token_hash, destination, expires_at)
        VALUES (decode(p_token_hash, 'hex'), p_destination, now() + interval '24 hours')
    ON CONFLICT (token_hash)
        DO NOTHING;
    RETURN FOUND;
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_entry_claim (p_token_hash bytea, p_thread_id text)
    RETURNS boolean
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
BEGIN
    IF NOT EXISTS (
        SELECT
            1
        FROM
            web_session_meta
        WHERE
            thread_id = p_thread_id
            AND expires_at > now()
            AND utm ? 'ordelo_wa_basket') THEN
    RETURN FALSE;
END IF;
    UPDATE
        ordelo_wa_entry
    SET
        claimed_thread_id = p_thread_id,
        claimed_at = now()
    WHERE
        token_hash = p_token_hash
        AND claimed_thread_id IS NULL
        AND expires_at > now();
    RETURN FOUND;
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
    SELECT
        * INTO e
    FROM
        ordelo_wa_entry
    WHERE
        claimed_thread_id = p_thread_id;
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
    INSERT INTO ordelo_wa_subscription (order_number, destination, expires_at, staged_state, sent_state)
        VALUES (p_order_number, e.destination, e.created_at + interval '23 hours 50 minutes', snapshot, snapshot)
    ON CONFLICT (order_number)
WHERE
    stopped_at IS NULL
        DO NOTHING;
    RETURN FOUND;
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_progress_linked (p_order_number text)
    RETURNS boolean
    LANGUAGE sql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
    SELECT
        EXISTS (
            SELECT
                1
            FROM
                ordelo_wa_subscription
            WHERE
                order_number = p_order_number
                AND stopped_at IS NULL
                AND expires_at > now());
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_entry_purge ()
    RETURNS integer
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    n integer;
BEGIN
    DELETE FROM ordelo_wa_entry
    WHERE expires_at < now() - interval '1 day';
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END;
$$;

REVOKE ALL ON FUNCTION public.ordelo_wa_entry_create (text, text, text), public.ordelo_wa_entry_claim (bytea, text), public.ordelo_wa_entry_subscribe (text, text), public.ordelo_wa_progress_linked (text), public.ordelo_wa_entry_purge () FROM PUBLIC, anon, authenticated, service_role;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_entry_create (text, text, text), public.ordelo_wa_entry_claim (bytea, text), public.ordelo_wa_entry_subscribe (text, text), public.ordelo_wa_progress_linked (text) TO service_role;

SELECT
    cron.schedule ('job_ordelo_wa_entry_purge', '23 * * * *', 'SELECT public.ordelo_wa_entry_purge()');
