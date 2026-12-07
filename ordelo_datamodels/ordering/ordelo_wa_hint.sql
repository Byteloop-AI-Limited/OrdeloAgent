-- =============================================================================================
-- ordelo_datamodels/ordering/ordelo_wa_hint.sql
-- Ordelo WhatsApp postcode hints (S6): a postcode sent or pinned in the chat, carried to the storefront by an opaque token.
-- =============================================================================================
-- LIVE CHECK    New in S6. Applied to live 7 Dec 2026 ~11:30 UTC (owner approved the S6 design).
-- OBJECTS       table  ordelo_wa_hint                    token hash -> canonical postcode, 2-hour lifetime.
--               fn     ordelo_wa_hint_create(text, text) -> boolean   peer: store a hint for the link it sends.
--               fn     ordelo_wa_hint_read(bytea) -> text             backend: the postcode for a live hint, else NULL.
--               fn     ordelo_wa_hint_purge() -> integer              pg_cron 'job_ordelo_wa_hint_purge' (hourly).
-- REQUIRES      pg_cron.
-- HOW TO RUN    Supabase SQL editor, whole file, one transaction. Idempotent. New table only: no lock on existing tables.
-- SIDE EFFECTS  Schedules pg_cron 'job_ordelo_wa_hint_purge' (17 * * * *): deletes expired hints.
-- HOW IT FITS   Chat postcode text or location pin -> peer (pin -> postcode via postcodes.io) -> ordelo_wa_hint_create ->
--                 link <storefront>/town?via=wa&hint=<token> -> storefront server -> backend /web/hint ->
--                 ordelo_wa_hint_read -> the postcode box opens pre-filled but unconfirmed; the customer presses Go and
--                 the normal eligibility runs. Nothing is written to the saved-details profile (S1a).
-- LIFECYCLE     created -> readable for 2 hours (any number of reads: WhatsApp link previews also fetch the page)
--                 -> purged within the hour after expiry.
-- CALLED BY     restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/inbound.py: InboundHandler._hinted_link() ->
--                 ordelo_wa_hint_create. OrdeloAgent utils_common/ordelo_wa/hint.py: read() -> ordelo_wa_hint_read
--                 (route POST /web/hint in watomation/routers/web_hooks.py). ordelo_wa_hint_purge: pg_cron only.
-- PYTHON MODEL  none
-- SECURITY      RLS on, no policies; table revoked from PUBLIC, anon, authenticated and service_role. create/read:
--                 service_role only; purge: owner only. Only the token's SHA-256 is stored; the postcode is the
--                 only personal data and never appears in a URL or log.
-- TESTS         tests/sql/test_ordelo_wa_hint_sql.py
-- GOTCHAS       A forwarded link pre-fills the same postcode for whoever opens it, and nothing more. No switch
--                 (owner, 7 Dec 2026): live from deploy.
-- SEE ALSO      ordering/ordelo_wa_profile.sql; plans/ordelo-whatsapp-aggregator/decisions.md (S6)
-- =============================================================================================
CREATE TABLE IF NOT EXISTS public.ordelo_wa_hint (
    token_hash bytea PRIMARY KEY,
    postcode text NOT NULL CHECK (postcode ~ '^[A-Z]{1,2}[0-9][A-Z0-9]? [0-9][A-Z]{2}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL
);
ALTER TABLE public.ordelo_wa_hint ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.ordelo_wa_hint FROM PUBLIC, anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION public.ordelo_wa_hint_create(p_token_hash text, p_postcode text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
    IF p_token_hash IS NULL OR p_token_hash !~ '^[a-f0-9]{64}$'
        OR p_postcode IS NULL OR p_postcode !~ '^[A-Z]{1,2}[0-9][A-Z0-9]? [0-9][A-Z]{2}$'
    THEN RETURN false; END IF;
    INSERT INTO ordelo_wa_hint(token_hash, postcode, expires_at)
        VALUES (decode(p_token_hash, 'hex'), p_postcode, now() + interval '2 hours')
        ON CONFLICT (token_hash) DO NOTHING;
    RETURN FOUND;
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_hint_read(p_token_hash bytea)
RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT postcode FROM ordelo_wa_hint WHERE token_hash = p_token_hash AND expires_at > now();
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_hint_purge()
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    n integer;
BEGIN
    DELETE FROM ordelo_wa_hint WHERE expires_at <= now();
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END;
$$;

REVOKE ALL ON FUNCTION public.ordelo_wa_hint_create(text, text), public.ordelo_wa_hint_read(bytea),
    public.ordelo_wa_hint_purge() FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.ordelo_wa_hint_create(text, text), public.ordelo_wa_hint_read(bytea) TO service_role;

SELECT cron.schedule('job_ordelo_wa_hint_purge', '17 * * * *', 'SELECT public.ordelo_wa_hint_purge()');
