-- =============================================================================================
-- ordelo_datamodels/ordering/ordelo_wa_profile.sql
-- Ordelo WhatsApp saved details (S1a): a chat's remembered delivery address, released to a checkout after a code check or a claimed chat link.
-- =============================================================================================
-- LIVE CHECK    Saved contact + collection (web customer contact, ADR 0025 D11; written 2026-12-19) is live since 2026-12-19 00:45 GMT (migrations/2026-12-web-customer-contact.sql): column
--                 contact, ordelo_wa_profile_enabled for both modes, remember(.., p_contact) and forget(.., p_scope) (the old 3-argument
--                 signatures are DROPPED and replaced by the 4-argument ones with a trailing default), read's contact/has_contact keys.
--                 Deployed callers (3 arguments, by name) keep working: the new parameters have defaults.
--                 Apply through migrations/2026-12-web-customer-contact.sql (only the changed objects), not this whole file:
--                 the Ordelo WhatsApp owner files are behind live (docs/to-do.md "Commit the live-applied SQL").
--               New in S1a. Applied to live 7 Dec 2026 ~11:13 UTC with owner approval (12-month profile retention confirmed).
--               Control switches removed (owner, 7 Dec 2026): applied to live ~11:26 UTC (only the *_enabled function changed).
--               Every delivery checkout + claimed-link proof + "proof" field (ADR 0031): applied live
--                 8 Dec 2026 ~16:22 UTC with owner approval (in place, after ordering/ordelo_wa_entry.sql).
-- OBJECTS       table  ordelo_wa_profile         one row per chat (destination): last confirmed delivery town/postcode,
--                                                optional remembered address, optional remembered contact, version, last_used_at.
--               alter  ordelo_wa_profile ADD COLUMN contact   {"name", "phone"} remembered checkout contact (NULL when none).
--               table  ordelo_wa_profile_check   one ownership check per "Use my saved details" press: token hash,
--                                                claiming chat, code hash, failures, verified_at.
--               fn     ordelo_wa_profile_enabled(text, text) -> boolean          a live checkout, delivery or collection (no switch).
--               fn     ordelo_wa_profile_check_start(text, text, bytea) -> boolean  backend: new check for a checkout.
--               fn     ordelo_wa_profile_check_claim(text, text, text) -> boolean   peer: the chat's Send claims it and
--                                                                                 stores the hash of the code it will send.
--               fn     ordelo_wa_profile_check_verify(text, text, bytea) -> jsonb   backend: the typed code.
--               fn     ordelo_wa_profile_locked(text) -> boolean                 internal: 10 wrong codes in 24 h for a chat.
--               fn     ordelo_wa_profile_session(text, text) -> text             internal: the proven chat (code, else claimed link).
--               fn     ordelo_wa_profile_proof(text, text) -> text               internal: 'code' | 'link' | NULL, same precedence.
--               fn     ordelo_wa_profile_read(text, text) -> jsonb                 backend: saved details for a proven checkout,
--                                                                                 with "proof": "code" | "link", "contact", "has_contact".
--               fn     ordelo_wa_profile_town(text) -> text                        peer: saved town slug for the inbound chat.
--               fn     ordelo_wa_profile_remember(text, text, integer, jsonb) -> jsonb   backend: save/replace the address (delivery)
--                                                                                 and/or the contact, from the checkout draft and form.
--               fn     ordelo_wa_profile_forget(text, text, integer, text) -> jsonb      backend: clear the address, the contact or both.
--               fn     ordelo_wa_profile_purge() -> jsonb                         retention, pg_cron 'job_ordelo_wa_profile_purge'.
-- REQUIRES      ordering/web_session_meta.sql, ordering/ordelo_wa_entry.sql (ordelo_wa_entry_checkout), pg_cron.
-- HOW TO RUN    Supabase SQL editor, whole file, one transaction. Idempotent (IF NOT EXISTS, CREATE OR REPLACE,
--                 cron.schedule with an existing name updates in place). New tables only: no lock on existing tables.
-- SIDE EFFECTS  Schedules pg_cron 'job_ordelo_wa_profile_purge' (50 3 * * * UTC): deletes checks older than 1 day and
--                 profiles unused for 12 months (owner, 7 Dec 2026).
-- HOW IT FITS   Two proofs of the chat, then the same read/remember/forget:
--                 link (ADR 0031): a delivery checkout that claimed a chat's shopping link (ordering/ordelo_wa_entry.sql
--                 ordelo_wa_entry_claim -> ordelo_wa_entry_checkout) is proven for that link's chat while the link is
--                 unexpired; read returns "proof": "link" and no code is offered.
--                 code: any other delivery checkout (plain web, expired link) "Use my saved details" -> backend
--                 check_start (token) -> wa.me prefill "ORDELO-ME-<token>" -> one Send -> peer check_claim(token,
--                 sender, code hash) -> peer replies in that chat with a 6-digit code -> customer types it -> backend
--                 check_verify. The code releases the saved address only (no subscription, no Sales credit).
--                 A verified code wins over a link. read returns the remembered address only when its postcode
--                 equals the checkout's locked postcode. Remember/Forget change the saved copy explicitly; placing
--                 or paying for an order never saves anything.
--                 Contact (ADR 0025 D11): the profile also remembers {"name", "phone"}. Both proofs work for a collection checkout
--                 too; a collection session reads and remembers the CONTACT ONLY (read hides the address, remember keeps any saved
--                 address, verify never overwrites the last delivery town/postcode). A delivery remember still needs the address
--                 and stores the contact when one is sent. forget(scope 'address' | 'contact' | 'all') clears what it names.
--                 remember validates the contact in SQL too (name 1-60 chars, phone ^[1-9][0-9]{6,14}$); the backend has
--                 already normalised it (utils_common/web_ordering/contact.py).
-- LIFECYCLE     check: started -> claimed (code sent) -> verified | expired (10 min) | locked (5 wrong codes) -> purged after 1 day.
--               profile: created at first verify, or at the first Remember of a link-proven checkout ->
--                 address remembered/replaced/forgotten (version +1 each) -> purged
--                 12 months after last_used_at.
-- CALLED BY     OrdeloAgent utils_common/ordelo_wa/profile.py: available() -> ordelo_wa_profile_enabled;
--                 start() -> ordelo_wa_profile_check_start; verify() -> ordelo_wa_profile_check_verify;
--                 read() -> ordelo_wa_profile_read; remember() -> ordelo_wa_profile_remember;
--                 forget() -> ordelo_wa_profile_forget (routes in watomation/routers/web_hooks.py /profile/*).
--               restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/progress.py: Progress.reply() -> ordelo_wa_profile_check_claim.
--               restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent: menu routing -> ordelo_wa_profile_town.
--               ordelo_wa_profile_purge: pg_cron only. The link proof reads ordelo_wa_entry_checkout, written by
--                 web_checkout.py start() -> ordelo_wa_entry_claim (ordering/ordelo_wa_entry.sql).
-- PYTHON MODEL  none
-- SECURITY      RLS on, no policies; tables revoked from PUBLIC, anon, authenticated and service_role. RPCs: service_role
--                 only; purge: owner only. Two proofs: (1) the code Ordelo sends to the chat (the unsigned webhook
--                 sender is only a claim, never proof); (2) a claimed shopping link: the link was sent only to that
--                 chat, so holding it proves the chat (ADR 0031, supersedes "code only"). Accepted risk: anyone
--                 holding a forwarded link sees that chat's saved address for a checkout with the same postcode and
--                 can Remember/Forget it during the link's 24 h. Code limits per chat number: 3 codes per hour, 10 per
--                 day; 10 wrong codes in 24 h lock recall for that number. Per check: 5 wrong codes; per checkout: 5.
-- TESTS         tests/sql/test_ordelo_wa_profile_sql.py
-- GOTCHAS       No control switch (owner, 7 Dec 2026): live for every delivery checkout (web or ?via=wa; 8 Dec 2026)
--                 from apply; collection checkouts too since the contact change (before it: never, so applying this file
--                 before the storefront knows about collection makes an old storefront's "enabled" true for collection).
--                 read always carries "contact" (the object or JSON null) and "has_contact"; "has_address" is false for a
--                 collection session whatever the row holds. remember results also include no_contact (collection without a
--                 contact) and invalid_contact; forget adds invalid_scope. Callers on the old 3-argument shape get the old
--                 behaviour (address only, scope 'address').
--                 ordelo_wa_profile_purge deletes the whole row (address and contact) 12 months after last_used_at; a
--                 contact-only row has NULL town_slug/postcode, which ordelo_wa_profile_town already treats as no town. A link proof needs both an unexpired checkout session and an
--                 unexpired entry. "result": "not_verified" (with "proof": "code") is the storefront's code-mode
--                 signal. Only read carries "proof"; remember and forget return a bare {"result": "not_verified"}
--                 (the storefront learns the mode from read). A link-proven chat with no profile row reads without "version"; Remember provisions the
--                 row at version 1 first, so the storefront's version 1 default works. Saved address fields: flat, building,
--                 house_number, street, town, postcode (never instructions or coordinates; the address step
--                 recomputes the pin). Legacy customer_master rows are never read or written.
-- SEE ALSO      notifications/ordelo_wa_progress.sql; ordering/ordelo_wa_entry.sql; restaurant-agents docs/adr 0031;
--                 plans/ordelo-whatsapp-aggregator/decisions.md (S1a mechanics);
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

-- The remembered checkout contact (ADR 0025, D11): {"name": text (1-60 chars), "phone": "<digits-only E.164>"}, validated by
-- ordelo_wa_profile_remember. NULL when none. Held next to the address; each is remembered and forgotten on its own.
ALTER TABLE public.ordelo_wa_profile
    ADD COLUMN IF NOT EXISTS contact jsonb;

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

-- A live, unexpired checkout of either mode (web or ?via=wa). Delivery since 8 Dec 2026; collection since the web customer
-- contact change (ADR 0025 D11: collection can remember a contact). No control switch (owner, 7 Dec 2026).
CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_enabled(p_thread_id text, p_cust_id text)
RETURNS boolean LANGUAGE sql STABLE SET search_path = public AS $$
    SELECT EXISTS (
        SELECT 1 FROM web_session_meta
        WHERE thread_id = p_thread_id AND cust_id = p_cust_id AND expires_at > now()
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

-- Internal: how this checkout proved its chat, 'code' (its newest verified check) before 'link' (the unexpired
-- entry its thread claimed, ordering/ordelo_wa_entry.sql), else NULL. Needs an unexpired delivery session.
CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_proof(p_thread_id text, p_cust_id text)
RETURNS text LANGUAGE sql STABLE SET search_path = public AS $$
    SELECT CASE
        WHEN NOT ordelo_wa_profile_enabled(p_thread_id, p_cust_id) THEN NULL
        WHEN EXISTS (SELECT 1 FROM ordelo_wa_profile_check k
                     WHERE k.thread_id = p_thread_id AND k.cust_id = p_cust_id AND k.verified_at IS NOT NULL)
            THEN 'code'
        WHEN EXISTS (SELECT 1 FROM ordelo_wa_entry_checkout c JOIN ordelo_wa_entry e ON e.token_hash = c.token_hash
                     WHERE c.thread_id = p_thread_id AND e.expires_at > now())
            THEN 'link'
    END;
$$;

-- Internal: the chat this checkout proved (see ordelo_wa_profile_proof for the precedence), else NULL.
-- read, remember and forget all go through it.
CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_session(p_thread_id text, p_cust_id text)
RETURNS text LANGUAGE sql STABLE SET search_path = public AS $$
    SELECT CASE ordelo_wa_profile_proof(p_thread_id, p_cust_id)
        WHEN 'code' THEN (SELECT k.destination FROM ordelo_wa_profile_check k
                          WHERE k.thread_id = p_thread_id AND k.cust_id = p_cust_id AND k.verified_at IS NOT NULL
                          ORDER BY k.verified_at DESC LIMIT 1)
        WHEN 'link' THEN (SELECT e.destination FROM ordelo_wa_entry_checkout c
                          JOIN ordelo_wa_entry e ON e.token_hash = c.token_hash
                          WHERE c.thread_id = p_thread_id AND e.expires_at > now())
    END;
$$;

COMMENT ON FUNCTION public.ordelo_wa_profile_proof(text, text) IS 'Internal: code or link proof of the chat for a saved-details checkout.';
COMMENT ON FUNCTION public.ordelo_wa_profile_session(text, text) IS 'Internal: the chat a saved-details checkout proved (code before link).';

CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_read(p_thread_id text, p_cust_id text)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public AS $$
DECLARE
    chat text := ordelo_wa_profile_session(p_thread_id, p_cust_id);
    how text := ordelo_wa_profile_proof(p_thread_id, p_cust_id);
    p ordelo_wa_profile%ROWTYPE;
    locked_postcode text;
    v_delivery boolean;
BEGIN
    -- "proof": "code" on not_verified tells the storefront to offer the code check.
    IF chat IS NULL THEN RETURN jsonb_build_object('result', 'not_verified', 'proof', 'code'); END IF;
    SELECT * INTO p FROM ordelo_wa_profile WHERE destination = chat;
    SELECT postcode, mode = 'delivery' INTO locked_postcode, v_delivery FROM web_session_meta WHERE thread_id = p_thread_id;
    -- A collection checkout gets the contact only: the address keys are absent and has_address is false (the saved
    -- delivery address stays in the row, untouched). "contact" is always present: the object, or JSON null.
    RETURN jsonb_strip_nulls(jsonb_build_object(
        'result', 'ok',
        'proof', how,
        'version', p.version,
        'has_address', coalesce(v_delivery AND p.address IS NOT NULL, false),
        'has_contact', p.contact IS NOT NULL,
        -- Prefill only for the same full postcode: address() keeps the locked postcode and checks only the sector.
        'address', CASE WHEN v_delivery AND p.address->>'postcode' = locked_postcode THEN p.address END,
        'saved_postcode', CASE WHEN v_delivery AND p.address IS NOT NULL AND p.address->>'postcode' IS DISTINCT FROM locked_postcode
                               THEN p.address->>'postcode' END))
        || jsonb_build_object('contact', p.contact);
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
    v_delivery boolean;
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
    -- First verified use provisions the profile. A DELIVERY checkout's town/postcode become the last confirmed pair; a
    -- collection checkout only provisions or touches the row, so it never overwrites (or NULLs) the last delivery pair.
    v_delivery := m.mode = 'delivery';
    INSERT INTO ordelo_wa_profile(destination, town_slug, postcode)
        VALUES (target.destination, CASE WHEN v_delivery THEN m.town_slug END, CASE WHEN v_delivery THEN m.postcode END)
    ON CONFLICT (destination) DO UPDATE SET
        town_slug = CASE WHEN v_delivery THEN EXCLUDED.town_slug ELSE ordelo_wa_profile.town_slug END,
        postcode = CASE WHEN v_delivery THEN EXCLUDED.postcode ELSE ordelo_wa_profile.postcode END,
        last_used_at = now();
    RETURN ordelo_wa_profile_read(p_thread_id, p_cust_id) || jsonb_build_object('result', 'verified');
END;
$$;

-- Saved details are remembered with the contact the backend validated from the submitted form (ADR 0025 D11), bound to the
-- version. The signatures changed (a trailing defaulted parameter): drop the old ones so there is exactly one function each
-- (PostgREST cannot choose between overloads called by name). A caller that passes no contact / no scope behaves as before.
DROP FUNCTION IF EXISTS public.ordelo_wa_profile_remember(text, text, integer);
DROP FUNCTION IF EXISTS public.ordelo_wa_profile_forget(text, text, integer);

-- remember(thread, cust, expected_version, contact): {result saved | stale | not_verified | no_address | no_contact | invalid_contact}
--   p_contact {"name": 1-60 chars, "phone": ^[1-9][0-9]{6,14}$}, anything else invalid_contact; extra keys are dropped.
--   delivery: needs the checkout's street and postcode (no_address); saves the address and, when given, the contact.
--   collection: needs the contact (no_contact); saves the contact only and keeps any saved address.
CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_remember(p_thread_id text, p_cust_id text, p_expected_version integer, p_contact jsonb DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    chat text := ordelo_wa_profile_session(p_thread_id, p_cust_id);
    draft jsonb;
    saved jsonb;
    next_version integer;
    v_delivery boolean;
    v_contact jsonb := nullif(p_contact, 'null'::jsonb);
BEGIN
    IF chat IS NULL THEN RETURN jsonb_build_object('result', 'not_verified'); END IF;
    IF v_contact IS NOT NULL THEN
        IF jsonb_typeof(v_contact) <> 'object'
           OR jsonb_typeof(v_contact->'name') IS DISTINCT FROM 'string'
           OR jsonb_typeof(v_contact->'phone') IS DISTINCT FROM 'string'
           OR char_length(btrim(v_contact->>'name')) NOT BETWEEN 1 AND 60
           OR v_contact->>'phone' !~ '^[1-9][0-9]{6,14}$'
        THEN RETURN jsonb_build_object('result', 'invalid_contact'); END IF;
        v_contact := jsonb_build_object('name', btrim(v_contact->>'name'), 'phone', v_contact->>'phone');
    END IF;
    SELECT address, mode = 'delivery' INTO draft, v_delivery FROM web_session_meta WHERE thread_id = p_thread_id;
    IF v_delivery THEN
        IF draft IS NULL OR coalesce(draft->>'street', '') = '' OR coalesce(draft->>'postcode', '') = '' THEN
            RETURN jsonb_build_object('result', 'no_address');
        END IF;
        SELECT jsonb_strip_nulls(jsonb_build_object('flat', draft->'flat', 'building', draft->'building',
            'house_number', draft->'house_number', 'street', draft->'street', 'town', draft->'town',
            'postcode', draft->'postcode')) INTO saved;
    ELSIF v_contact IS NULL THEN
        RETURN jsonb_build_object('result', 'no_contact');
    END IF;
    -- A link-proven chat may have no profile yet (only check_verify provisions one): create it at version 1, the
    -- version the storefront assumes when read returned none. A collection checkout provisions no town/postcode.
    INSERT INTO ordelo_wa_profile(destination, town_slug, postcode)
        SELECT chat, CASE WHEN v_delivery THEN m.town_slug END, CASE WHEN v_delivery THEN m.postcode END
        FROM web_session_meta m WHERE m.thread_id = p_thread_id
    ON CONFLICT (destination) DO NOTHING;
    UPDATE ordelo_wa_profile SET address = CASE WHEN v_delivery THEN saved ELSE address END,
        contact = coalesce(v_contact, contact), version = version + 1, last_used_at = now()
        WHERE destination = chat AND version = p_expected_version
        RETURNING version INTO next_version;
    IF next_version IS NULL THEN
        RETURN jsonb_build_object('result', 'stale',
            'version', (SELECT version FROM ordelo_wa_profile WHERE destination = chat));
    END IF;
    RETURN jsonb_build_object('result', 'saved', 'version', next_version);
END;
$$;

-- forget(thread, cust, expected_version, scope): {result forgotten | stale | not_verified | invalid_scope}
--   scope 'address' (default, the old behaviour) | 'contact' | 'all'; each clears only what it names, and bumps the version.
CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_forget(p_thread_id text, p_cust_id text, p_expected_version integer, p_scope text DEFAULT 'address')
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    chat text := ordelo_wa_profile_session(p_thread_id, p_cust_id);
    next_version integer;
BEGIN
    IF chat IS NULL THEN RETURN jsonb_build_object('result', 'not_verified'); END IF;
    IF p_scope IS NULL OR p_scope NOT IN ('address', 'contact', 'all') THEN RETURN jsonb_build_object('result', 'invalid_scope'); END IF;
    UPDATE ordelo_wa_profile SET
        address = CASE WHEN p_scope IN ('address', 'all') THEN NULL ELSE address END,
        contact = CASE WHEN p_scope IN ('contact', 'all') THEN NULL ELSE contact END,
        version = version + 1, last_used_at = now()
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
    RETURN jsonb_build_object('checks_deleted', n_check, 'profiles_deleted', n_profile);
END;
$$;

REVOKE ALL ON FUNCTION public.ordelo_wa_profile_enabled(text, text), public.ordelo_wa_profile_locked(text),
    public.ordelo_wa_profile_check_start(text, text, bytea), public.ordelo_wa_profile_check_claim(text, text, text),
    public.ordelo_wa_profile_session(text, text), public.ordelo_wa_profile_proof(text, text), public.ordelo_wa_profile_read(text, text), public.ordelo_wa_profile_town(text),
    public.ordelo_wa_profile_check_verify(text, text, bytea), public.ordelo_wa_profile_remember(text, text, integer, jsonb),
    public.ordelo_wa_profile_forget(text, text, integer, text), public.ordelo_wa_profile_purge()
    FROM PUBLIC, anon, authenticated, service_role;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_profile_enabled(text, text),
    public.ordelo_wa_profile_check_start(text, text, bytea), public.ordelo_wa_profile_check_claim(text, text, text),
    public.ordelo_wa_profile_read(text, text), public.ordelo_wa_profile_town(text), public.ordelo_wa_profile_check_verify(text, text, bytea),
    public.ordelo_wa_profile_remember(text, text, integer, jsonb), public.ordelo_wa_profile_forget(text, text, integer, text)
    TO service_role;

SELECT cron.schedule('job_ordelo_wa_profile_purge', '50 3 * * *', 'SELECT public.ordelo_wa_profile_purge()');
