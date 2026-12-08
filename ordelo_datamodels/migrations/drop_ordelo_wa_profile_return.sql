-- MIGRATION (history; do not edit the statements below)
-- Applied to live: 8 Dec 2026 ~16:22 UTC with owner approval (a no-op: no objects existed; verified none remain). Nothing from ordering/ordelo_wa_profile_return.sql was ever applied live, so on
--   live this is a no-op; it cleans isolated and local databases. Apply after ordering/ordelo_wa_profile.sql (whose
--   ordelo_wa_profile_purge() no longer calls ordelo_wa_return_purge()).
-- Current definitions now live in: none. The guest saved-address return preflight (ORDELO-RETURN-) is retired
--   (plans/ordelo-wa-conversation/in-progress-block-and-saved-details.md D1); saved details are released by a claimed
--   shopping link or the code check in ordering/ordelo_wa_profile.sql (restaurant-agents docs/adr 0031).
-- Purpose: drop every object the deleted ordering/ordelo_wa_profile_return.sql created: its seven functions, its two
--   tables and the NOLOGIN ordelo_wa_return_browser_role. Guarded (IF EXISTS) and idempotent; no CASCADE, so an
--   unexpected dependency stops the drop. Callers removed in the same change: OrdeloAgent
--   utils_common/ordelo_wa/profile_return.py and watomation/routers/peer_profile_hooks.py, restaurant-agents
--   apps/ordelo_agg/src/ordelo_wa_agent/profile_return.py, restaurant-frontend /api/web/profile/return/*.

DROP FUNCTION IF EXISTS public.ordelo_wa_return_issue(text, text);
DROP FUNCTION IF EXISTS public.ordelo_wa_return_challenge_claim(text, text, text);
DROP FUNCTION IF EXISTS public.ordelo_wa_return_start(text, text, text);
DROP FUNCTION IF EXISTS public.ordelo_wa_return_verify(uuid, text, text, text);
DROP FUNCTION IF EXISTS public.ordelo_wa_return_confirm(uuid, text, int);
DROP FUNCTION IF EXISTS public.ordelo_wa_return_checkout(uuid, text, text, text, jsonb);
DROP FUNCTION IF EXISTS public.ordelo_wa_return_purge();
-- The never-deployed signed-command store the deleted file also retired.
DROP FUNCTION IF EXISTS public.ordelo_wa_return_reserve(text, timestamptz, text, text);
DROP FUNCTION IF EXISTS public.ordelo_wa_return_execute(text, text, int, text, text, text, text, text);
DROP TABLE IF EXISTS public.ordelo_wa_return_command, public.ordelo_wa_return_nonce;

-- The challenge table references ordelo_wa_return, so it goes first.
DROP TABLE IF EXISTS public.ordelo_wa_return_challenge;
DROP TABLE IF EXISTS public.ordelo_wa_return;

DO $drop_roles$
DECLARE
    role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['ordelo_wa_return_browser_role', 'ordelo_wa_return_command_role'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('REVOKE ALL ON SCHEMA public FROM %I', role_name);
            BEGIN
                EXECUTE format('DROP ROLE %I', role_name);
            EXCEPTION WHEN dependent_objects_still_exist THEN
                RAISE NOTICE '% still has grants in another database; drop it there', role_name;
            END;
        END IF;
    END LOOP;
END;
$drop_roles$;
