-- =============================================================================================
-- ordelo_datamodels/ordering/ordelo_wa_profile.sql
-- Ordelo WhatsApp saved details (S1a): a chat's remembered delivery address, released to a checkout only after a code check.
-- =============================================================================================
-- LIVE CHECK    New in S1a. Applied to live 7 Dec 2026 ~11:13 UTC with owner approval (12-month profile retention confirmed).
--               Control switches removed (owner, 7 Dec 2026): applied to live ~11:26 UTC (only the *_enabled function changed).
-- OBJECTS       table  ordelo_wa_profile         one row per chat (destination): last confirmed town/postcode,
--                                                optional remembered address, version, last_used_at.
--               table  ordelo_wa_profile_check   one ownership check per "Use my saved details" press: token hash,
--                                                claiming chat, code hash, failures, verified_at.
--               fn     ordelo_wa_profile_enabled(text, text) -> boolean          a live ?via=wa delivery checkout (no switch).
--               fn     ordelo_wa_profile_check_start(text, text, bytea) -> boolean  backend: new check for a checkout.
--               fn     ordelo_wa_profile_check_claim(text, text, text) -> boolean   peer: the chat's Send claims it and
--                                                                                 stores the hash of the code it will send.
--               fn     ordelo_wa_profile_check_verify(text, text, bytea) -> jsonb   backend: the typed code.
--               fn     ordelo_wa_profile_read(text, text) -> jsonb                 backend: saved details for a verified checkout.
--               fn     ordelo_wa_profile_town(text) -> text                        peer: saved town slug for the inbound chat.
--               fn     ordelo_wa_profile_remember(text, text, integer) -> jsonb    backend: save/replace from the checkout draft.
--               fn     ordelo_wa_profile_forget(text, text, integer) -> jsonb      backend: clear the remembered address.
--               fn     ordelo_wa_profile_purge() -> jsonb                         retention, pg_cron 'job_ordelo_wa_profile_purge'.
-- REQUIRES      ordering/web_session_meta.sql, pg_cron.
-- HOW TO RUN    Supabase SQL editor, whole file, one transaction. Idempotent (IF NOT EXISTS, CREATE OR REPLACE,
--                 cron.schedule with an existing name updates in place). New tables only: no lock on existing tables.
-- SIDE EFFECTS  Schedules pg_cron 'job_ordelo_wa_profile_purge' (50 3 * * * UTC): deletes checks older than 1 day and
--                 profiles unused for 12 months (owner, 7 Dec 2026).
-- HOW IT FITS   Checkout page (?via=wa basket, delivery) "Use my saved details" -> backend check_start (token) -> wa.me
--                 prefill "ORDELO-ME-<token>" -> one Send -> peer check_claim(token, sender, code hash) -> peer replies
--                 in that chat with a 6-digit code -> customer types it -> backend check_verify -> read returns the
--                 remembered address only when its postcode equals the checkout's locked postcode. Remember/Forget
--                 change the saved copy explicitly; placing or paying for an order never saves anything.
-- LIFECYCLE     check: started -> claimed (code sent) -> verified | expired (10 min) | locked (5 wrong codes) -> purged after 1 day.
--               profile: created at first verify -> address remembered/replaced/forgotten (version +1 each) -> purged
--                 12 months after last_used_at.
-- CALLED BY     OrdeloAgent utils_common/ordelo_wa/profile.py: available() -> ordelo_wa_profile_enabled;
--                 start() -> ordelo_wa_profile_check_start; verify() -> ordelo_wa_profile_check_verify;
--                 read() -> ordelo_wa_profile_read; remember() -> ordelo_wa_profile_remember;
--                 forget() -> ordelo_wa_profile_forget (routes in watomation/routers/web_hooks.py /profile/*).
--               restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/progress.py: Progress.reply() -> ordelo_wa_profile_check_claim.
--               restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent: menu routing -> ordelo_wa_profile_town.
--               ordelo_wa_profile_purge: pg_cron only.
-- PYTHON MODEL  none
-- SECURITY      RLS on, no policies; tables revoked from PUBLIC, anon, authenticated and service_role. RPCs: service_role
--                 only; purge: owner only. The unsigned webhook sender is a claim, so possession is proved by the code
--                 Ordelo sends to that chat, never by the claim. Limits per chat number: 3 codes per hour, 10 per day;
--                 10 wrong codes in 24 h lock recall for that number. Per check: 5 wrong codes; per checkout: 5 checks.
-- TESTS         tests/sql/test_ordelo_wa_profile_sql.py
-- GOTCHAS       No control switch (owner, 7 Dec 2026): live for every ?via=wa delivery checkout from deploy. Only delivery checkouts on ?via=wa
--                 baskets (web_session_meta.utm ? 'ordelo_wa_basket'). Saved address fields: flat, building,
--                 house_number, street, town, postcode (never instructions or coordinates; the address step
--                 recomputes the pin). Legacy customer_master rows are never read or written.
-- SEE ALSO      notifications/ordelo_wa_progress.sql; plans/ordelo-whatsapp-aggregator/decisions.md (S1a mechanics);
--                 docs/ordelo-wa-operations.md
-- =============================================================================================
CREATE TABLE IF NOT EXISTS public.ordelo_wa_profile (
    destination text PRIMARY KEY CHECK (destination ~ '^[1-9][0-9]{6,14}$'),
    town_slug text,
    postcode text,
    address jsonb,
    version integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.ordelo_wa_profile_check (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    thread_id text NOT NULL,
    cust_id text NOT NULL,
    token_hash bytea NOT NULL UNIQUE,
    destination text CHECK (destination ~ '^[1-9][0-9]{6,14}$'),
    code_hash bytea,
    claimed_at timestamptz,
    failures integer NOT NULL DEFAULT 0,
    verified_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS ordelo_wa_profile_check_session ON public.ordelo_wa_profile_check (thread_id, cust_id);
CREATE INDEX IF NOT EXISTS ordelo_wa_profile_check_chat ON public.ordelo_wa_profile_check (destination, claimed_at);

ALTER TABLE public.ordelo_wa_profile ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ordelo_wa_profile_check ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.ordelo_wa_profile, public.ordelo_wa_profile_check FROM PUBLIC, anon, authenticated, service_role;

-- A live, unexpired delivery checkout on a ?via=wa basket. No control switch (owner, 7 Dec 2026).
CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_enabled(p_thread_id text, p_cust_id text)
RETURNS boolean LANGUAGE sql STABLE SET search_path = public AS $$
    SELECT EXISTS (
        SELECT 1 FROM web_session_meta
        WHERE thread_id = p_thread_id AND cust_id = p_cust_id AND expires_at > now()
          AND mode = 'delivery' AND utm ? 'ordelo_wa_basket'
    );
$$;

-- Wrong codes for this chat in the last 24 hours, across every check.
CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_locked(p_destination text)
RETURNS boolean LANGUAGE sql STABLE SET search_path = public AS $$
    SELECT coalesce(sum(failures), 0) >= 10 FROM ordelo_wa_profile_check
    WHERE destination = p_destination AND claimed_at > now() - interval '24 hours';
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_check_start(p_thread_id text, p_cust_id text, p_token_hash bytea)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
    IF p_token_hash IS NULL OR length(p_token_hash) <> 32 OR NOT ordelo_wa_profile_enabled(p_thread_id, p_cust_id)
    THEN RETURN false; END IF;
    PERFORM 1 FROM web_session_meta WHERE thread_id = p_thread_id FOR UPDATE;
    IF (SELECT count(*) FROM ordelo_wa_profile_check WHERE thread_id = p_thread_id AND cust_id = p_cust_id) >= 5
    THEN RETURN false; END IF;
    INSERT INTO ordelo_wa_profile_check(thread_id, cust_id, token_hash, expires_at)
        VALUES (p_thread_id, p_cust_id, p_token_hash, now() + interval '10 minutes');
    RETURN true;
END;
$$;

-- Peer: the chat's Send. Returns true only when the peer must now send the code to p_sender.
CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_check_claim(p_token_hash text, p_sender text, p_code_hash text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    target ordelo_wa_profile_check%ROWTYPE;
BEGIN
    IF p_sender IS NULL OR p_sender !~ '^[1-9][0-9]{6,14}$'
        OR p_token_hash IS NULL OR p_token_hash !~ '^[a-f0-9]{64}$'
        OR p_code_hash IS NULL OR p_code_hash !~ '^[a-f0-9]{64}$'
    THEN RETURN false; END IF;
    SELECT * INTO target FROM ordelo_wa_profile_check
        WHERE token_hash = decode(p_token_hash, 'hex') AND claimed_at IS NULL AND expires_at > now()
        FOR UPDATE;
    IF NOT FOUND OR NOT ordelo_wa_profile_enabled(target.thread_id, target.cust_id) THEN RETURN false; END IF;
    PERFORM pg_advisory_xact_lock(hashtext('ordelo_wa_profile:' || p_sender));
    IF ordelo_wa_profile_locked(p_sender)
       OR (SELECT count(*) FROM ordelo_wa_profile_check
           WHERE destination = p_sender AND claimed_at > now() - interval '1 hour') >= 3
       OR (SELECT count(*) FROM ordelo_wa_profile_check
           WHERE destination = p_sender AND claimed_at > now() - interval '24 hours') >= 10
    THEN RETURN false; END IF;
    UPDATE ordelo_wa_profile_check SET destination = p_sender, code_hash = decode(p_code_hash, 'hex'),
        claimed_at = now(), expires_at = now() + interval '10 minutes'
        WHERE id = target.id;
    RETURN true;
END;
$$;

-- The verified check for this checkout, if any (internal).
CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_session(p_thread_id text, p_cust_id text)
RETURNS text LANGUAGE sql STABLE SET search_path = public AS $$
    SELECT k.destination FROM ordelo_wa_profile_check k
    JOIN web_session_meta m ON m.thread_id = k.thread_id AND m.cust_id = k.cust_id
    WHERE k.thread_id = p_thread_id AND k.cust_id = p_cust_id AND k.verified_at IS NOT NULL
      AND m.expires_at > now()
      AND ordelo_wa_profile_enabled(p_thread_id, p_cust_id)
    ORDER BY k.verified_at DESC LIMIT 1;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_read(p_thread_id text, p_cust_id text)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public AS $$
DECLARE
    chat text := ordelo_wa_profile_session(p_thread_id, p_cust_id);
    p ordelo_wa_profile%ROWTYPE;
    locked_postcode text;
BEGIN
    IF chat IS NULL THEN RETURN jsonb_build_object('result', 'not_verified'); END IF;
    SELECT * INTO p FROM ordelo_wa_profile WHERE destination = chat;
    SELECT postcode INTO locked_postcode FROM web_session_meta WHERE thread_id = p_thread_id;
    RETURN jsonb_strip_nulls(jsonb_build_object(
        'result', 'ok',
        'version', p.version,
        'has_address', p.address IS NOT NULL,
        -- Prefill only for the same full postcode: address() keeps the locked postcode and checks only the sector.
        'address', CASE WHEN p.address->>'postcode' = locked_postcode THEN p.address END,
        'saved_postcode', CASE WHEN p.address IS NOT NULL AND p.address->>'postcode' IS DISTINCT FROM locked_postcode
                               THEN p.address->>'postcode' END));
END;
$$;

-- Read only the saved town slug for the service's inbound sender. Missing or blank towns return NULL.
-- Browsing does not refresh retention or grant access to the checkout profile.
CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_town(p_sender text)
RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT nullif(btrim(p.town_slug), '')
    FROM ordelo_wa_profile p
    WHERE p.destination = p_sender;
$$;

COMMENT ON FUNCTION public.ordelo_wa_profile_town(text) IS 'Read the inbound chat saved town slug without updating profile retention.';

CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_check_verify(p_thread_id text, p_cust_id text, p_code_hash bytea)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    target ordelo_wa_profile_check%ROWTYPE;
    m web_session_meta%ROWTYPE;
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
    -- First verified use provisions the profile; this checkout's town/postcode become the last confirmed pair.
    INSERT INTO ordelo_wa_profile(destination, town_slug, postcode)
        VALUES (target.destination, m.town_slug, m.postcode)
    ON CONFLICT (destination) DO UPDATE SET town_slug = EXCLUDED.town_slug, postcode = EXCLUDED.postcode,
        last_used_at = now();
    RETURN ordelo_wa_profile_read(p_thread_id, p_cust_id) || jsonb_build_object('result', 'verified');
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_remember(p_thread_id text, p_cust_id text, p_expected_version integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    chat text := ordelo_wa_profile_session(p_thread_id, p_cust_id);
    draft jsonb;
    saved jsonb;
    next_version integer;
BEGIN
    IF chat IS NULL THEN RETURN jsonb_build_object('result', 'not_verified'); END IF;
    SELECT address INTO draft FROM web_session_meta WHERE thread_id = p_thread_id;
    IF draft IS NULL OR coalesce(draft->>'street', '') = '' OR coalesce(draft->>'postcode', '') = '' THEN
        RETURN jsonb_build_object('result', 'no_address');
    END IF;
    SELECT jsonb_strip_nulls(jsonb_build_object('flat', draft->'flat', 'building', draft->'building',
        'house_number', draft->'house_number', 'street', draft->'street', 'town', draft->'town',
        'postcode', draft->'postcode')) INTO saved;
    UPDATE ordelo_wa_profile SET address = saved, version = version + 1, last_used_at = now()
        WHERE destination = chat AND version = p_expected_version
        RETURNING version INTO next_version;
    IF next_version IS NULL THEN
        RETURN jsonb_build_object('result', 'stale',
            'version', (SELECT version FROM ordelo_wa_profile WHERE destination = chat));
    END IF;
    RETURN jsonb_build_object('result', 'saved', 'version', next_version);
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_forget(p_thread_id text, p_cust_id text, p_expected_version integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    chat text := ordelo_wa_profile_session(p_thread_id, p_cust_id);
    next_version integer;
BEGIN
    IF chat IS NULL THEN RETURN jsonb_build_object('result', 'not_verified'); END IF;
    UPDATE ordelo_wa_profile SET address = NULL, version = version + 1, last_used_at = now()
        WHERE destination = chat AND version = p_expected_version
        RETURNING version INTO next_version;
    IF next_version IS NULL THEN
        RETURN jsonb_build_object('result', 'stale',
            'version', (SELECT version FROM ordelo_wa_profile WHERE destination = chat));
    END IF;
    RETURN jsonb_build_object('result', 'forgotten', 'version', next_version);
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_purge()
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    n_check int;
    n_profile int;
BEGIN
    DELETE FROM ordelo_wa_profile_check WHERE created_at < now() - interval '1 day';
    GET DIAGNOSTICS n_check = ROW_COUNT;
    DELETE FROM ordelo_wa_profile WHERE last_used_at < now() - interval '12 months';
    GET DIAGNOSTICS n_profile = ROW_COUNT;
    IF to_regprocedure('public.ordelo_wa_return_purge()') IS NOT NULL THEN
        PERFORM public.ordelo_wa_return_purge();
    END IF;
    RETURN jsonb_build_object('checks_deleted', n_check, 'profiles_deleted', n_profile);
END;
$$;

REVOKE ALL ON FUNCTION public.ordelo_wa_profile_enabled(text, text), public.ordelo_wa_profile_locked(text),
    public.ordelo_wa_profile_check_start(text, text, bytea), public.ordelo_wa_profile_check_claim(text, text, text),
    public.ordelo_wa_profile_session(text, text), public.ordelo_wa_profile_read(text, text), public.ordelo_wa_profile_town(text),
    public.ordelo_wa_profile_check_verify(text, text, bytea), public.ordelo_wa_profile_remember(text, text, integer),
    public.ordelo_wa_profile_forget(text, text, integer), public.ordelo_wa_profile_purge()
    FROM PUBLIC, anon, authenticated, service_role;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_profile_enabled(text, text),
    public.ordelo_wa_profile_check_start(text, text, bytea), public.ordelo_wa_profile_check_claim(text, text, text),
    public.ordelo_wa_profile_read(text, text), public.ordelo_wa_profile_town(text), public.ordelo_wa_profile_check_verify(text, text, bytea),
    public.ordelo_wa_profile_remember(text, text, integer), public.ordelo_wa_profile_forget(text, text, integer)
    TO service_role;

SELECT cron.schedule('job_ordelo_wa_profile_purge', '50 3 * * *', 'SELECT public.ordelo_wa_profile_purge()');
