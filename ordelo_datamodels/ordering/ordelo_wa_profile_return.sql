-- =============================================================================================
-- ordelo_datamodels/ordering/ordelo_wa_profile_return.sql
-- Prove WhatsApp possession and an exact full postcode before showing a pre-checkout saved address.
-- =============================================================================================
-- LIVE CHECK    Pending isolated verification and deployment. Not applied live (7 Dec 2026).
-- OBJECTS       table ordelo_wa_return              One short-lived continuation, destination and browser binding.
--               table ordelo_wa_return_challenge    Browser-bound challenge and verified profile version.
--               fn    ordelo_wa_return_issue(text, text) -> jsonb
--               fn    ordelo_wa_return_challenge_claim(text, text, text) -> jsonb
--               fn    ordelo_wa_return_start(text, text, text) -> uuid
--               fn    ordelo_wa_return_verify(uuid, text, text, text) -> jsonb
--               fn    ordelo_wa_return_confirm(uuid, text, int) -> jsonb
--               fn    ordelo_wa_return_checkout(uuid, text, text, text, jsonb) -> jsonb
--               fn    ordelo_wa_return_purge() -> void
-- REQUIRES      ordering/ordelo_wa_profile.sql, ordering/web_session_meta.sql
-- HOW TO RUN    Apply in a transaction before deploying the peer or OrdeloAgent code that calls it. Idempotent; it
--               also retires the never-deployed signed-command store (reserve/execute, _command, _nonce, the inbox
--               column and ordelo_wa_return_command_role) if an isolated database still has it.
-- SIDE EFFECTS  Defines the NOLOGIN ordelo_wa_return_browser_role. Existing profile purge prunes expired state.
-- HOW IT FITS   The peer issues a continuation and claims a browser challenge by calling the two peer RPCs directly
--               with its service-role REST client. Only the guest browser path (scoped role) can verify or apply.
-- LIFECYCLE     Ten-minute continuation (5 per chat per hour), bounded code attempts, one browser wins, one checkout
--               receives the draft.
-- CALLED BY     ordelo_wa_return_issue, ordelo_wa_return_challenge_claim:
--                 restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/profile_return.py (service-role REST rpc).
--               ordelo_wa_return_start/verify/confirm/checkout:
--                 utils_common/ordelo_wa/profile_return.py start/verify/confirm/checkout
--                 (routes /web/profile/return/* in watomation/routers/peer_profile_hooks.py, ORDELO_WEB_KEY).
--               ordelo_wa_return_purge: ordering/ordelo_wa_profile.sql ordelo_wa_profile_purge().
-- PYTHON MODEL  None
-- SECURITY      RLS with no table grants. Peer RPCs: EXECUTE for service_role only. Browser RPCs: EXECUTE for
--               ordelo_wa_return_browser_role only. Secrets stored as digests only.
-- TESTS         tests/sql/test_ordelo_wa_profile_return_sql.py, tests/utils_common/ordelo_wa/test_profile_return.py
-- GOTCHAS       Every digest is plain sha256 lowercase hex, no key: p_token_hash = sha256(continuation token),
--               p_challenge_hash = sha256(the bare token after "ORDELO-RETURN-", prefix excluded),
--               p_code_hash = sha256(the 6-digit code). Code and postcode must both match. No profile data on any
--               refusal; malformed input returns {"result": "invalid"}.
-- SEE ALSO      plans/ordelo-wa-conversation/agent-and-threads.md, ordering/ordelo_wa_profile.sql,
--               docs/ordelo-wa-operations.md "Discovery and guest saved-address preflight"
-- =============================================================================================
-- Retire the signed-command store (never deployed live).
DROP FUNCTION IF EXISTS public.ordelo_wa_return_reserve(text, timestamptz, text, text);
DROP FUNCTION IF EXISTS public.ordelo_wa_return_execute(text, text, int, text, text, text, text, text);
DROP TABLE IF EXISTS public.ordelo_wa_return_command, public.ordelo_wa_return_nonce;
DO $retire$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ordelo_wa_return_command_role') THEN
        REVOKE ALL ON SCHEMA public FROM ordelo_wa_return_command_role;
        BEGIN
            DROP ROLE ordelo_wa_return_command_role;
        EXCEPTION WHEN dependent_objects_still_exist THEN
            RAISE NOTICE 'ordelo_wa_return_command_role still has grants in another database; drop it there';
        END;
    END IF;
END;
$retire$;

DO $roles$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ordelo_wa_return_browser_role') THEN
        CREATE ROLE ordelo_wa_return_browser_role NOLOGIN NOINHERIT;
    END IF;
END;
$roles$;

CREATE TABLE IF NOT EXISTS public.ordelo_wa_return (
    token_hash text PRIMARY KEY,
    destination text NOT NULL CHECK (destination ~ '^[1-9][0-9]{6,14}$'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL,
    browser_hash text,
    applied_at timestamptz,
    checkout_id text
);

-- The inbox column only served the signed inbox pin; dropping it also drops the old (inbox, destination, created_at) index.
ALTER TABLE public.ordelo_wa_return DROP COLUMN IF EXISTS inbox;
CREATE INDEX IF NOT EXISTS ordelo_wa_return_chat ON public.ordelo_wa_return (destination, created_at);

CREATE TABLE IF NOT EXISTS public.ordelo_wa_return_challenge (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    resume_hash text NOT NULL REFERENCES public.ordelo_wa_return (token_hash) ON DELETE CASCADE,
    browser_hash text NOT NULL,
    token_hash text UNIQUE NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL,
    claimed_at timestamptz,
    invalidated_at timestamptz,
    code_hash text,
    failures integer NOT NULL DEFAULT 0,
    verified_version integer,
    verified_postcode text
);

CREATE INDEX IF NOT EXISTS ordelo_wa_return_challenge_scope ON public.ordelo_wa_return_challenge (resume_hash, browser_hash, created_at);

ALTER TABLE public.ordelo_wa_return ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ordelo_wa_return_challenge ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.ordelo_wa_return, public.ordelo_wa_return_challenge
    FROM PUBLIC, anon, authenticated, service_role, ordelo_wa_return_browser_role;
GRANT USAGE ON SCHEMA public TO ordelo_wa_return_browser_role;

-- Peer: store a new continuation digest for this chat (5 per chat per hour).
CREATE OR REPLACE FUNCTION public.ordelo_wa_return_issue(p_sender text, p_token_hash text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    ts timestamptz := clock_timestamp();
BEGIN
    IF p_sender IS NULL OR p_sender !~ '^[1-9][0-9]{6,14}$'
        OR p_token_hash IS NULL OR p_token_hash !~ '^[a-f0-9]{64}$' THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    PERFORM pg_advisory_xact_lock(hashtext('ordelo_wa_profile:' || p_sender));
    IF (SELECT count(*) FROM public.ordelo_wa_return
        WHERE destination = p_sender AND created_at > ts - interval '1 hour') >= 5 THEN
        RETURN jsonb_build_object('result', 'limited');
    END IF;
    INSERT INTO public.ordelo_wa_return (token_hash, destination, expires_at)
        VALUES (p_token_hash, p_sender, ts + interval '10 minutes')
        ON CONFLICT (token_hash) DO NOTHING;
    IF NOT FOUND THEN RETURN jsonb_build_object('result', 'invalid'); END IF;
    RETURN jsonb_build_object('result', 'issued');
END;
$$;

-- Peer: the chat that sent ORDELO-RETURN-<token> claims that browser challenge and stores the code digest.
CREATE OR REPLACE FUNCTION public.ordelo_wa_return_challenge_claim(
    p_sender text, p_challenge_hash text, p_code_hash text
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    ts timestamptz := clock_timestamp();
    challenge public.ordelo_wa_return_challenge%ROWTYPE;
    claims_hour int;
    claims_day int;
    legacy_hour int;
    legacy_day int;
BEGIN
    IF p_sender IS NULL OR p_sender !~ '^[1-9][0-9]{6,14}$'
        OR p_challenge_hash IS NULL OR p_challenge_hash !~ '^[a-f0-9]{64}$'
        OR p_code_hash IS NULL OR p_code_hash !~ '^[a-f0-9]{64}$' THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    PERFORM pg_advisory_xact_lock(hashtext('ordelo_wa_profile:' || p_sender));
    PERFORM FROM public.ordelo_wa_return c
        JOIN public.ordelo_wa_return_challenge k ON k.resume_hash = c.token_hash
        WHERE k.token_hash = p_challenge_hash AND c.destination = p_sender
          AND c.expires_at > ts AND c.browser_hash IS NULL FOR UPDATE OF c;
    IF NOT FOUND THEN RETURN jsonb_build_object('result', 'invalid'); END IF;
    SELECT * INTO challenge FROM public.ordelo_wa_return_challenge
        WHERE token_hash = p_challenge_hash AND claimed_at IS NULL AND invalidated_at IS NULL
          AND expires_at > ts FOR UPDATE;
    IF NOT FOUND THEN RETURN jsonb_build_object('result', 'invalid'); END IF;
    SELECT count(*) FILTER (WHERE k.claimed_at > ts - interval '1 hour'), count(*)
    INTO claims_hour, claims_day FROM public.ordelo_wa_return_challenge k
        JOIN public.ordelo_wa_return c ON c.token_hash = k.resume_hash
        WHERE c.destination = p_sender AND k.claimed_at > ts - interval '24 hours';
    SELECT count(*) FILTER (WHERE claimed_at > ts - interval '1 hour'), count(*)
    INTO legacy_hour, legacy_day FROM public.ordelo_wa_profile_check
        WHERE destination = p_sender AND claimed_at > ts - interval '24 hours';
    IF public.ordelo_wa_profile_locked(p_sender)
        OR claims_hour + legacy_hour >= 3 OR claims_day + legacy_day >= 10 THEN
        RETURN jsonb_build_object('result', 'limited');
    END IF;
    UPDATE public.ordelo_wa_return_challenge SET claimed_at = ts, code_hash = p_code_hash WHERE id = challenge.id;
    RETURN jsonb_build_object('result', 'claimed');
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_return_start(
    p_resume_hash text, p_browser_hash text, p_token_hash text
) RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    ts timestamptz := clock_timestamp();
    target public.ordelo_wa_return%ROWTYPE;
    challenge_id uuid;
BEGIN
    SELECT * INTO target FROM public.ordelo_wa_return WHERE token_hash = p_resume_hash
        AND browser_hash IS NULL AND expires_at > ts FOR UPDATE;
    IF NOT FOUND THEN RETURN NULL; END IF;
    IF (SELECT count(*) FROM public.ordelo_wa_return_challenge WHERE resume_hash = p_resume_hash) >= 5 THEN
        RETURN NULL;
    END IF;
    UPDATE public.ordelo_wa_return_challenge SET invalidated_at = ts
        WHERE resume_hash = p_resume_hash AND browser_hash = p_browser_hash AND invalidated_at IS NULL;
    INSERT INTO public.ordelo_wa_return_challenge (resume_hash, browser_hash, token_hash, expires_at)
        VALUES (p_resume_hash, p_browser_hash, p_token_hash, target.expires_at) RETURNING id INTO challenge_id;
    RETURN challenge_id;
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_return_verify(
    p_id uuid, p_browser_hash text, p_code_hash text, p_postcode text
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    ts timestamptz := clock_timestamp();
    target public.ordelo_wa_return%ROWTYPE;
    challenge public.ordelo_wa_return_challenge%ROWTYPE;
    saved public.ordelo_wa_profile%ROWTYPE;
    destination_key text;
BEGIN
    SELECT c.destination INTO destination_key FROM public.ordelo_wa_return c
        JOIN public.ordelo_wa_return_challenge k ON k.resume_hash = c.token_hash
        WHERE k.id = p_id AND k.browser_hash = p_browser_hash;
    IF NOT FOUND THEN RETURN jsonb_build_object('result', 'expired'); END IF;
    PERFORM pg_advisory_xact_lock(hashtext('ordelo_wa_profile:' || destination_key));
    SELECT c.* INTO target FROM public.ordelo_wa_return c
        JOIN public.ordelo_wa_return_challenge k ON k.resume_hash = c.token_hash
        WHERE k.id = p_id AND k.browser_hash = p_browser_hash AND c.expires_at > ts
          AND (c.browser_hash IS NULL OR c.browser_hash = p_browser_hash)
          AND c.applied_at IS NULL FOR UPDATE OF c;
    IF NOT FOUND THEN RETURN jsonb_build_object('result', 'expired'); END IF;
    SELECT * INTO challenge FROM public.ordelo_wa_return_challenge WHERE id = p_id
        AND browser_hash = p_browser_hash AND expires_at > ts AND invalidated_at IS NULL FOR UPDATE;
    IF NOT FOUND OR challenge.claimed_at IS NULL THEN RETURN jsonb_build_object('result', 'invalid'); END IF;
    IF challenge.failures >= 5 OR
        (SELECT COALESCE(sum(failures), 0) FROM public.ordelo_wa_profile_check
            WHERE destination = target.destination AND claimed_at > ts - interval '24 hours')
        + (SELECT COALESCE(sum(k.failures), 0) FROM public.ordelo_wa_return_challenge k
            JOIN public.ordelo_wa_return c ON c.token_hash = k.resume_hash
            WHERE c.destination = target.destination AND k.claimed_at > ts - interval '24 hours') >= 10 THEN
        RETURN jsonb_build_object('result', 'locked');
    END IF;
    SELECT * INTO saved FROM public.ordelo_wa_profile WHERE destination = target.destination FOR SHARE;
    IF challenge.code_hash IS DISTINCT FROM p_code_hash OR saved.address IS NULL
        OR p_postcode IS NULL OR p_postcode !~ '^[A-Z]{1,2}[0-9][A-Z0-9]? [0-9][A-Z]{2}$'
        OR p_postcode IS DISTINCT FROM saved.address ->> 'postcode'
        OR (challenge.verified_version IS NOT NULL AND challenge.verified_version <> saved.version) THEN
        UPDATE public.ordelo_wa_return_challenge SET failures = failures + 1 WHERE id = p_id;
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    UPDATE public.ordelo_wa_return SET browser_hash = p_browser_hash WHERE token_hash = target.token_hash;
    UPDATE public.ordelo_wa_return_challenge SET verified_version = saved.version, verified_postcode = p_postcode
        WHERE id = p_id;
    UPDATE public.ordelo_wa_return_challenge SET invalidated_at = ts
        WHERE resume_hash = target.token_hash AND id <> p_id AND invalidated_at IS NULL;
    RETURN jsonb_build_object('result', 'verified', 'version', saved.version, 'address', saved.address);
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_return_confirm(p_id uuid, p_browser_hash text, p_version int)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    ts timestamptz := clock_timestamp();
    target public.ordelo_wa_return%ROWTYPE;
    challenge public.ordelo_wa_return_challenge%ROWTYPE;
    saved public.ordelo_wa_profile%ROWTYPE;
BEGIN
    SELECT c.* INTO target FROM public.ordelo_wa_return c
        JOIN public.ordelo_wa_return_challenge k ON k.resume_hash = c.token_hash
        WHERE k.id = p_id AND c.browser_hash = p_browser_hash AND c.expires_at > ts
          AND c.checkout_id IS NULL FOR UPDATE OF c;
    IF NOT FOUND THEN RETURN jsonb_build_object('result', 'expired'); END IF;
    SELECT * INTO challenge FROM public.ordelo_wa_return_challenge WHERE id = p_id AND browser_hash = p_browser_hash
        AND verified_version = p_version AND invalidated_at IS NULL AND expires_at > ts FOR UPDATE;
    IF NOT FOUND THEN RETURN jsonb_build_object('result', 'invalid'); END IF;
    SELECT * INTO saved FROM public.ordelo_wa_profile WHERE destination = target.destination
        AND version = p_version FOR SHARE;
    IF NOT FOUND OR saved.address IS NULL OR challenge.verified_postcode IS DISTINCT FROM saved.address ->> 'postcode' THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    UPDATE public.ordelo_wa_return SET applied_at = COALESCE(applied_at, ts) WHERE token_hash = target.token_hash;
    RETURN jsonb_build_object('result', 'confirmed', 'address', saved.address);
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_return_checkout(
    p_id uuid, p_browser_hash text, p_thread_id text, p_cust_id text, p_snapshot jsonb
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    ts timestamptz := clock_timestamp();
    target public.ordelo_wa_return%ROWTYPE;
    challenge public.ordelo_wa_return_challenge%ROWTYPE;
    saved public.ordelo_wa_profile%ROWTYPE;
BEGIN
    SELECT c.* INTO target FROM public.ordelo_wa_return c
        JOIN public.ordelo_wa_return_challenge k ON k.resume_hash = c.token_hash
        WHERE k.id = p_id AND c.browser_hash = p_browser_hash AND c.applied_at IS NOT NULL
          AND c.expires_at > ts AND (c.checkout_id IS NULL OR c.checkout_id = p_thread_id) FOR UPDATE OF c;
    IF NOT FOUND THEN RETURN jsonb_build_object('result', 'invalid'); END IF;
    SELECT * INTO challenge FROM public.ordelo_wa_return_challenge
        WHERE id = p_id AND browser_hash = p_browser_hash AND verified_version IS NOT NULL
          AND invalidated_at IS NULL AND expires_at > ts;
    IF NOT FOUND THEN RETURN jsonb_build_object('result', 'invalid'); END IF;
    PERFORM FROM public.web_session_meta WHERE thread_id = p_thread_id AND cust_id = p_cust_id
        AND mode = 'delivery' AND expires_at > ts AND postcode = challenge.verified_postcode FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    SELECT * INTO saved FROM public.ordelo_wa_profile WHERE destination = target.destination
        AND version = challenge.verified_version FOR SHARE;
    IF NOT FOUND OR saved.address IS NULL OR challenge.verified_postcode IS DISTINCT FROM saved.address ->> 'postcode' THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    UPDATE public.ordelo_wa_return SET checkout_id = p_thread_id WHERE token_hash = target.token_hash;
    IF p_snapshot IS NOT NULL THEN
        IF p_snapshot ->> 'postcode' IS DISTINCT FROM challenge.verified_postcode THEN
            RETURN jsonb_build_object('result', 'invalid');
        END IF;
        UPDATE public.web_session_meta SET address = p_snapshot
            WHERE thread_id = p_thread_id AND cust_id = p_cust_id AND address IS NULL;
        IF NOT FOUND THEN RETURN jsonb_build_object('result', 'unchanged'); END IF;
    END IF;
    RETURN jsonb_build_object('result', 'bound', 'address', saved.address);
END;
$$;

REVOKE ALL ON FUNCTION public.ordelo_wa_return_issue(text, text),
    public.ordelo_wa_return_challenge_claim(text, text, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.ordelo_wa_return_issue(text, text),
    public.ordelo_wa_return_challenge_claim(text, text, text) TO service_role;
REVOKE ALL ON FUNCTION public.ordelo_wa_return_start(text, text, text), public.ordelo_wa_return_verify(uuid, text, text, text),
    public.ordelo_wa_return_confirm(uuid, text, int), public.ordelo_wa_return_checkout(uuid, text, text, text, jsonb)
    FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.ordelo_wa_return_start(text, text, text),
    public.ordelo_wa_return_verify(uuid, text, text, text), public.ordelo_wa_return_confirm(uuid, text, int),
    public.ordelo_wa_return_checkout(uuid, text, text, text, jsonb) TO ordelo_wa_return_browser_role;

CREATE OR REPLACE FUNCTION public.ordelo_wa_return_purge()
RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    DELETE FROM public.ordelo_wa_return WHERE expires_at < now() - interval '24 hours';
END;
$$;
REVOKE ALL ON FUNCTION public.ordelo_wa_return_purge() FROM PUBLIC, anon, authenticated, service_role;
