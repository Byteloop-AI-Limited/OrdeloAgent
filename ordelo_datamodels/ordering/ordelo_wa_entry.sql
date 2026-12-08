-- =============================================================================================
-- ordelo_datamodels/ordering/ordelo_wa_entry.sql
-- Ordelo WhatsApp auto-updates: a shopping link's opaque entry token links the orders it leads to back to the chat.
-- =============================================================================================
-- LIVE CHECK    New 7 Dec 2026 (owner: chat-started orders get updates by default, no "Get updates" step).
--                 Original entry flow live since 7 Dec 2026; the ADR-0029 chat thread column: SQL applied live
--                 7 Dec 2026 22:4x UTC (ADR-0029 cutover). Every-checkout claims (ordelo_wa_entry_checkout) and
--                 ordelo_wa_entry_destination (ADR-0030): applied live 8 Dec 2026 ~16:22 UTC with owner approval
--                 (in place, before ordering/ordelo_wa_profile.sql); 9 legacy claims backfilled.
-- OBJECTS       table  ordelo_wa_entry                       token hash -> chat destination, 24 h.
--               table  ordelo_wa_entry_checkout              one row per checkout thread that claimed an entry
--                                                            (many checkouts per entry; CASCADE with the entry).
--               fn     ordelo_wa_entry_create(text, text, text) -> boolean      peer: a shopping link for this chat.
--               fn     ordelo_wa_entry_claim(bytea, text) -> boolean      backend: every ?via=wa checkout claims it.
--               fn     ordelo_wa_entry_subscribe(text, text) -> boolean   backend, in the order transaction: subscribe
--                                                                          the claiming chat to the new order.
--               fn     ordelo_wa_entry_destination(text) -> text          peer: the chat a link belongs to (expired
--                                                                          rows included) for the in-progress block.
--               fn     ordelo_wa_progress_linked(text) -> boolean         backend: the order already has a chat.
--               fn     ordelo_wa_entry_purge() -> integer                 pg_cron 'job_ordelo_wa_entry_purge' (hourly).
-- REQUIRES      notifications/ordelo_wa_progress.sql (subscription, progress_state, progress_enabled),
--                 ordering/web_session_meta.sql, pg_cron.
-- HOW TO RUN    Supabase SQL editor, whole file, one transaction. Idempotent (the claim backfill is
--                 ON CONFLICT DO NOTHING). Apply before ordering/ordelo_wa_profile.sql, which reads
--                 ordelo_wa_entry_checkout. The three-argument create signature remains compatible with deployed callers.
-- SIDE EFFECTS  Schedules 'job_ordelo_wa_entry_purge' (23 * * * *): deletes entries a day after they expire; their
--                 claim rows go with them (ON DELETE CASCADE). Backfills ordelo_wa_entry_checkout from
--                 ordelo_wa_entry.claimed_thread_id.
-- HOW IT FITS   Chat "order" -> peer ordelo_wa_entry_create(token, sender) -> link ...?via=wa&entry=<token> -> the
--                 storefront page's script stores the token in a cookie (link previews run no script) and asks the
--                 backend /web/entry/status -> peer /entry-status -> ordelo_wa_entry_destination -> the chat's
--                 current thread decides "order in progress" (ADR 0030). Every ?via=wa checkout started with the
--                 token calls ordelo_wa_entry_claim -> order creation (same transaction as the credit row) calls
--                 ordelo_wa_entry_subscribe unless the customer unticked "Send order updates to the WhatsApp chat
--                 this link came from" -> claims resolve the destination thread on send. A claim also proves the
--                 chat for saved details (ordering/ordelo_wa_profile.sql, ADR 0031).
-- LIFECYCLE     entry: created -> claimed by every checkout during its 24 h (one ordelo_wa_entry_checkout row each;
--                 claimed_thread_id keeps the first, for compatibility) | expired (24 h, no new claims) -> purged a
--                 day later, with its claim rows. The subscription is staged at the order's current state, so an
--                 unpaid draft never messages the chat; the first message is the payment confirmation. It expires
--                 23 h 50 m after the link was created, so a late re-claim can lose it before the order ends (ADR 0030).
-- CALLED BY     restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/links.py: with_entry() ->
--                 ordelo_wa_entry_create. restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/runner.py:
--                 ThreadDatabase.entry_destination() -> ordelo_wa_entry_destination (peer POST /entry-status, reached
--                 from OrdeloAgent utils_common/ordelo_wa/entry.py status() via POST /web/entry/status and start()).
--                 OrdeloAgent utils_common/web_ordering/web_checkout.py: start() -> _claim_entry() ->
--                 ordelo_wa_entry_claim; create() -> _subscribe_chat() -> ordelo_wa_entry_subscribe.
--                 watomation/routers/web_hooks.py view() -> utils_common/ordelo_wa/progress.py linked() ->
--                 ordelo_wa_progress_linked. ordering/ordelo_wa_profile.sql ordelo_wa_profile_session reads
--                 ordelo_wa_entry_checkout.
-- PYTHON MODEL  none
-- SECURITY      RLS on, no policies; both tables revoked from PUBLIC, anon, authenticated and service_role. RPCs
--                 service_role only; ordelo_wa_entry_destination and purge owner only (the peer's pool connects as
--                 the owner, as for ordelo_wa_thread_current). Only the token's SHA-256 is stored; the destination
--                 never leaves the database and the peer. Residual (accepted, ADR 0031): anyone holding the link,
--                 forwarded or not, can claim it during its 24 h, subscribe the chat to their order and see the
--                 chat's saved address; checkout shows the opt-out and the chat can STOP.
-- TESTS         tests/sql/test_ordelo_wa_entry_sql.py
-- GOTCHAS       Only ?via=wa checkouts claim (web_session_meta.utm ? 'ordelo_wa_basket'). Credit (ordelo_wa_order)
--                 is unchanged: it still follows the basket marker. A chat with an entry-linked order does not
--                 get the "Get updates on WhatsApp" button; order details (S3) still need the code check.
--                 ordelo_wa_entry_destination ignores expiry on purpose: an old link opened during an in-progress
--                 order is still blocked until the purge. One checkout thread claims at most one entry (thread_id
--                 is the key). claimed_thread_id/claimed_at are legacy (first claim only); drop them once the claim
--                 table has been live for 24 h (docs/to-do.md).
-- SEE ALSO      notifications/ordelo_wa_progress.sql; ordering/ordelo_wa_profile.sql; ordering/ordelo_wa_hint.sql;
--                 docs/ordelo-wa-operations.md; restaurant-agents docs/adr 0030, 0031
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

-- One row per checkout thread that claimed an entry: every ?via=wa checkout started with the token during its
-- 24 h claims it (no first-wins). ordelo_wa_entry_subscribe and ordelo_wa_profile_session find the entry here.
CREATE TABLE IF NOT EXISTS public.ordelo_wa_entry_checkout (
    thread_id text PRIMARY KEY, -- the checkout's web thread (web_session_meta.thread_id)
    token_hash bytea NOT NULL REFERENCES public.ordelo_wa_entry (token_hash) ON DELETE CASCADE,
    claimed_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ordelo_wa_entry_checkout_token ON public.ordelo_wa_entry_checkout (token_hash);

ALTER TABLE public.ordelo_wa_entry_checkout ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.ordelo_wa_entry_checkout FROM PUBLIC, anon, authenticated, service_role;

COMMENT ON TABLE public.ordelo_wa_entry_checkout IS 'Checkout threads that claimed an Ordelo WA shopping link (many per link).';

-- Backfill the first-wins claims made before the claim table existed. Idempotent.
INSERT INTO public.ordelo_wa_entry_checkout (thread_id, token_hash, claimed_at)
SELECT
    claimed_thread_id,
    token_hash,
    claimed_at
FROM
    public.ordelo_wa_entry
WHERE
    claimed_thread_id IS NOT NULL
ON CONFLICT
    DO NOTHING;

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

-- Backend, when a ?via=wa checkout starts with the token: record the claim (one per checkout thread, many per
-- entry). Returns true when this thread holds a claim on this entry. false: not a live ?via=wa checkout, the entry
-- is unknown or expired, or the thread already claimed another entry. claimed_thread_id/claimed_at keep the first
-- claim for compatibility with deployed readers.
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
    IF NOT EXISTS (
        SELECT
            1
        FROM
            ordelo_wa_entry
        WHERE
            token_hash = p_token_hash
            AND expires_at > now()) THEN
    RETURN FALSE;
END IF;
    INSERT INTO ordelo_wa_entry_checkout (thread_id, token_hash)
        VALUES (p_thread_id, p_token_hash)
    ON CONFLICT (thread_id)
        DO NOTHING;
    IF NOT EXISTS (
        SELECT
            1
        FROM
            ordelo_wa_entry_checkout
        WHERE
            thread_id = p_thread_id
            AND token_hash = p_token_hash) THEN
    RETURN FALSE;
END IF;
    -- Compatibility: the first claim still fills the legacy columns (claimed_thread_id is UNIQUE).
    UPDATE
        ordelo_wa_entry
    SET
        claimed_thread_id = p_thread_id,
        claimed_at = now()
    WHERE
        token_hash = p_token_hash
        AND claimed_thread_id IS NULL
        AND NOT EXISTS (
            SELECT
                1
            FROM
                ordelo_wa_entry
            WHERE
                claimed_thread_id = p_thread_id);
    RETURN TRUE;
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
    INSERT INTO ordelo_wa_subscription (order_number, destination, expires_at, staged_state, sent_state)
        VALUES (p_order_number, e.destination, e.created_at + interval '23 hours 50 minutes', snapshot, snapshot)
    ON CONFLICT (order_number)
WHERE
    stopped_at IS NULL
        DO NOTHING;
    RETURN FOUND;
END;
$$;

-- Peer (POST /entry-status): the chat destination of a shopping link, from the SHA-256 hex of its token. Any row
-- still present counts, expired or not (the purge removes rows a day after expiry), so an old link opened while the
-- chat has an order in progress is still blocked. NULL for a malformed or unknown hash. Never raises.
CREATE OR REPLACE FUNCTION public.ordelo_wa_entry_destination (p_token_hash text)
    RETURNS text
    LANGUAGE plpgsql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
BEGIN
    IF p_token_hash IS NULL OR p_token_hash !~ '^[a-f0-9]{64}$' THEN
        RETURN NULL;
    END IF;
    RETURN (
        SELECT
            destination
        FROM
            ordelo_wa_entry
        WHERE
            token_hash = decode(p_token_hash, 'hex'));
END;
$$;

COMMENT ON FUNCTION public.ordelo_wa_entry_destination (text) IS 'Peer: chat destination of a shopping link token hash (expired rows included); NULL when unknown.';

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

REVOKE ALL ON FUNCTION public.ordelo_wa_entry_create (text, text, text), public.ordelo_wa_entry_claim (bytea, text), public.ordelo_wa_entry_subscribe (text, text), public.ordelo_wa_entry_destination (text), public.ordelo_wa_progress_linked (text), public.ordelo_wa_entry_purge () FROM PUBLIC, anon, authenticated, service_role;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_entry_create (text, text, text), public.ordelo_wa_entry_claim (bytea, text), public.ordelo_wa_entry_subscribe (text, text), public.ordelo_wa_progress_linked (text) TO service_role;

SELECT
    cron.schedule ('job_ordelo_wa_entry_purge', '23 * * * *', 'SELECT public.ordelo_wa_entry_purge()');
