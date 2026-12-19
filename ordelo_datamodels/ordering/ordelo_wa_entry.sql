-- =============================================================================================
-- ordelo_datamodels/ordering/ordelo_wa_entry.sql
-- Ordelo WhatsApp auto-updates: a shopping link's opaque entry token links the orders it leads to back to the chat.
-- =============================================================================================
-- LIVE CHECK    ordelo_wa_entry_prefill (web customer contact, D10; written 2026-12-19) is live since 2026-12-19 00:45 GMT (migrations/2026-12-web-customer-contact.sql): a new function
--                 only, nothing existing changes, so it may be applied before the code that calls it. Apply it through
--                 migrations/2026-12-web-customer-contact.sql, not this whole file (the Ordelo WhatsApp owner files are behind live:
--                 docs/to-do.md "Commit the live-applied SQL").
--               New 7 Dec 2026 (owner: chat-started orders get updates by default, no "Get updates" step).
--                 Original entry flow live since 7 Dec 2026; the ADR-0029 chat thread column: SQL applied live
--                 7 Dec 2026 22:4x UTC (ADR-0029 cutover). Every-checkout claims (ordelo_wa_entry_checkout) and
--                 ordelo_wa_entry_destination (ADR-0030): applied live 8 Dec 2026 ~16:22 UTC with owner approval
--                 (in place, before ordering/ordelo_wa_profile.sql); 9 legacy claims backfilled.
-- OBJECTS       table  ordelo_wa_entry                       token hash -> chat destination, 24 h.
--               table  ordelo_wa_checkout_preference         per-order updates, explicit code sharing and revision.
--               fn     ordelo_wa_checkout_preferences(text,text,boolean,boolean,integer,boolean) -> jsonb
--                                                            validate checkout, reconcile preferences and binding.
--               table  ordelo_wa_entry_checkout              one row per checkout thread that claimed an entry
--                                                            (many checkouts per entry; CASCADE with the entry).
--               fn     ordelo_wa_entry_create(text, text, text) -> boolean      peer: a shopping link for this chat.
--               fn     ordelo_wa_entry_claim(bytea, text) -> boolean      backend: every ?via=wa checkout claims it.
--               fn     ordelo_wa_entry_subscribe(text, text) -> boolean   backend, in the order transaction: subscribe
--                                                                          the claiming chat to the new order.
--               fn     ordelo_wa_entry_destination(text) -> text          peer: the chat a link belongs to (expired
--                                                                          rows included) for the in-progress block.
--               fn     ordelo_wa_entry_prefill(text) -> jsonb             backend: the chat number this checkout thread
--                                                                          claimed (unexpired only), for the phone prefill.
--               fn     ordelo_wa_progress_linked(text) -> boolean         backend: the order already has a chat.
--               fn     ordelo_wa_entry_purge() -> integer                 pg_cron 'job_ordelo_wa_entry_purge' (hourly).
-- REQUIRES      notifications/ordelo_wa_progress.sql (subscription, progress_state, progress_enabled, stop_order),
--                 ordering/web_order_request.sql, food_order,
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
--                 ordelo_wa_entry_claim; create() -> ordelo_wa_checkout_preferences -> ordelo_wa_entry_subscribe;
--                 pending_quote() reads ordelo_wa_checkout_preference.
--                 OrdeloAgent utils_common/web_ordering/web_checkout.py: start() -> ordelo_wa_entry_prefill (the phone
--                 field of a chat-started checkout is prefilled with the verified chat number, ADR 0025 D10).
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

-- Legacy deployed checkout caller: this can create a binding, but never grants or changes
-- share_delivery_code (default FALSE); only ordelo_wa_checkout_preferences can grant it.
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

-- Per-order checkout preferences, separate from the replaceable subscription.
CREATE TABLE IF NOT EXISTS public.ordelo_wa_checkout_preference (
    order_number text PRIMARY KEY REFERENCES public.food_order(order_number) ON DELETE CASCADE,
    whatsapp_updates boolean NOT NULL,
    share_delivery_code boolean NOT NULL DEFAULT false,
    revision integer NOT NULL DEFAULT 1 CHECK (revision > 0)
);
ALTER TABLE public.ordelo_wa_checkout_preference ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.ordelo_wa_checkout_preference FROM PUBLIC, anon, authenticated, service_role;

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

-- Backend, when a checkout starts (D10, ADR 0025): the chat number to prefill into the checkout's phone field.
-- {result:'ok', phone:'<digits>'} only when THIS checkout thread successfully claimed an entry (ordelo_wa_entry_checkout)
-- and that entry has not expired; otherwise {result:'none', phone:null}. This is NOT ordelo_wa_entry_destination, which
-- deliberately returns expired entries for the in-progress block. The phone is only a prefill: the customer can edit it,
-- and editing never changes the chat that gets order updates. Reads only; never raises.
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
