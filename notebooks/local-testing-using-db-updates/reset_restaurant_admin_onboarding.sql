-- =============================================================================================
-- Reset / replay Telegram restaurant-admin onboarding
-- =============================================================================================
-- Before running:
--   Find & replace 447448440754 with the target phone (digits only, international format, no '+').
--
-- Purpose:
--   Unlink 447448440754 from the restaurant-admin Telegram bot so you can run the full
--   phone-verified onboarding flow from the start (/start -> "Share my phone number" -> linked).
--
-- How restaurant-admin onboarding works (docs/telegram-layer.md, docs/restaurant-mode.md):
--   1. Eligibility (roster in force):
--      - live / closed restaurant: active row in public.restaurant_admin_membership
--        (added via sys-admin UI or public.admin_membership_add(...)).
--      - test restaurant: global tester flag public.restaurant_admin.is_tester = true
--        (set via public.admin_set_tester('447448440754', true, '...')).
--      - overwatch-only: phone listed in public.ordelo_config (config_key = 'overwatch_list')
--        can link even without a restaurant (gets ops_only / /sysadmin access).
--      NOTE: Direct UPDATEs on restaurant_master.admins are refused by trigger (ADR 0023).
--   2. Fixed bot link (same for every admin, not a secret):
--      https://t.me/OrdeloRestaurantBot?start=admin  (from ordelo_config.TGRAM_REST_ADMIN_BOT_USERNAME)
--   3. In Telegram (private chat): /start -> tap "Share my phone number" (contact.user_id must
--      match sender; typed/forwarded contacts are refused) -> RPC public.t_admin_link() sets
--      tuid/tcid/t_username/t_first_name/t_linked_at and switches channels to '{telegram}'.
--
-- Tables / objects touched when unlinking:
--   - public.restaurant_admin  (via RPC public.admin_unlink_telegram; do NOT hand-edit or DELETE)
--   - public.auth_sessions     (automatically revoked by admin_unlink_telegram via auth_sessions_revoke_phone)
--   - public.t_invites         (OPTIONAL: revoke legacy claimed rest_admin invites so /start shows
--                               the clean first-time prompt instead of the legacy-invite prompt)
--
-- Run ONE STEP AT A TIME in the Supabase SQL editor (service-role / postgres).
-- =============================================================================================


-- ---------------------------------------------------------------------------------------------
-- STEP 1 — Snapshot current state (read-only)
-- ---------------------------------------------------------------------------------------------
-- 1a. Admin person record (note tuid, channels, is_tester, name so you know what is changing):
SELECT phone, name, is_tester, channels, channels_set_by,
       tuid, tcid, t_username, t_first_name, t_linked_at, updated_at
FROM public.restaurant_admin
WHERE phone = '447448440754';

-- 1b. Which restaurants currently have 447448440754 on their ROSTER IN FORCE (admin_roster):
SELECT r.rest_ref, r.rest_name, rm.mode, r.ord, r.channels, r.tuid, r.tcid, r.t_linked_at
FROM public.admin_roster AS r
JOIN public.restaurant_master AS rm ON rm.rest_ref = r.rest_ref
WHERE r.phone = '447448440754'
ORDER BY r.rest_ref;

-- 1c. Regular memberships (drives live / closed rosters; history kept via removed_at):
SELECT rest_ref, phone, ord, added_by, added_at, removed_at, removed_by
FROM public.restaurant_admin_membership
WHERE phone = '447448440754'
ORDER BY rest_ref, added_at DESC;

-- 1d. Overwatch check (an overwatch phone can still link as ops_only even on no restaurant roster):
SELECT public.is_overwatch('447448440754') AS is_overwatch;

-- 1e. Check for any legacy claimed rest_admin invites (NEVER select invite_code):
SELECT bot_key, rest_ref, phone_number, status, telegram_user_id, claimed_at
FROM public.t_invites
WHERE bot_key = 'rest_admin'
  AND (
      phone_number = '447448440754'
      OR telegram_user_id IN (
          SELECT tuid FROM public.restaurant_admin WHERE phone = '447448440754' AND tuid IS NOT NULL
      )
  )
ORDER BY created_at DESC;

-- 1f. Check active restaurant/sys-admin dashboard sessions (admin_unlink_telegram will revoke these):
SELECT id, role, principal_id, scope_ref, wa_number, revoked
FROM public.auth_sessions
WHERE role IN ('rest_admin', 'sys_admin')
  AND wa_number = '447448440754'
  AND NOT revoked;

-- 1g. Confirm the fixed onboarding link from config:
SELECT 'https://t.me/' || config_value || '?start=admin' AS bot_link
FROM public.ordelo_config
WHERE config_key = 'TGRAM_REST_ADMIN_BOT_USERNAME';


-- ---------------------------------------------------------------------------------------------
-- STEP 2 — Unlink Telegram (the official reset RPC)
-- ---------------------------------------------------------------------------------------------
-- Clears tuid, tcid, t_username, t_first_name, t_linked_at on public.restaurant_admin,
-- resets channels to '{whatsapp}', and revokes rest_admin/sys_admin rows in public.auth_sessions.
-- Returns {"result": "ok"} | {"result": "not_linked"} | {"result": "not_found"}.
-- Do NOT delete the restaurant_admin row; unlinking is enough for a fresh t_admin_link() -> 'linked'.
SELECT public.admin_unlink_telegram('447448440754', 'local-test-reset') AS unlink_result;


-- ---------------------------------------------------------------------------------------------
-- STEP 3 — OPTIONAL: Revoke legacy claimed rest_admin invites in public.t_invites
-- ---------------------------------------------------------------------------------------------
-- Why: During the P1/P2 transition, /start falls back to t_linked_restaurants('rest_admin', tuid)
-- when restaurant_admin is unlinked. If an old claimed invite still exists for this Telegram
-- account, /start shows the "old invite link" message instead of the clean first-time greeting.
-- Run this only if Step 1e returned any status = 'claimed' rows for this phone/Telegram user:
UPDATE public.t_invites
SET status = 'revoked'
WHERE bot_key = 'rest_admin'
  AND status = 'claimed'
  AND phone_number = '447448440754'
RETURNING bot_key, rest_ref, phone_number, status, telegram_user_id;

-- If Step 1e showed a claimed invite tied to your telegram_user_id under a DIFFERENT phone_number,
-- revoke that row by telegram_user_id too (replace <TUID> with the value from Step 1a/1e):
-- UPDATE public.t_invites
-- SET status = 'revoked'
-- WHERE bot_key = 'rest_admin'
--   AND status = 'claimed'
--   AND telegram_user_id = <TUID>
-- RETURNING bot_key, rest_ref, phone_number, status, telegram_user_id;


-- ---------------------------------------------------------------------------------------------
-- STEP 4 — Verify the reset before testing in Telegram (read-only)
-- ---------------------------------------------------------------------------------------------
SELECT phone, name, is_tester, channels, channels_set_by,
       tuid, tcid, t_linked_at
FROM public.restaurant_admin
WHERE phone = '447448440754';
-- Expected: tuid IS NULL, tcid IS NULL, t_linked_at IS NULL, channels = {whatsapp}.

-- Also ensure your Telegram user ID (tuid) is NOT linked to a DIFFERENT phone in restaurant_admin
-- (otherwise t_admin_link will return 'tuid_taken'). Replace <TUID> if checking:
-- SELECT phone, tuid, channels FROM public.restaurant_admin WHERE tuid = <TUID>;


-- ---------------------------------------------------------------------------------------------
-- STEP 5 — OPTIONAL: Scenario setup helpers (uncomment only what you need)
-- ---------------------------------------------------------------------------------------------
-- A. Ensure 447448440754 is on a TEST restaurant's roster (global tester pool, ADR 0023):
-- SELECT public.admin_set_tester('447448440754', true, 'local-test-reset');

-- B. Add 447448440754 as a regular member on a LIVE or CLOSED restaurant (e.g. STRK):
-- SELECT public.admin_membership_add('STRK', '447448440754', 'Test Admin', 'local-test-reset');

-- C. Clear an active restaurant-admin alert pause if one was left over from earlier tests:
-- SELECT public.pause_end('rest_admin', '447448440754', 'STRK', 'local-test-reset');

-- D. Inspect a restaurant's full roster status (same view as the sys-admin page):
-- SELECT public.admin_roster_status('STRK');


-- ---------------------------------------------------------------------------------------------
-- STEP 6 — Now run onboarding in Telegram, then verify below (read-only)
-- ---------------------------------------------------------------------------------------------
-- In Telegram (private chat):
--   1. Open https://t.me/OrdeloRestaurantBot?start=admin  (or send /start)
--   2. Tap "Share my phone number"
--   3. Expected reply: "✅ You're linked." with your restaurants, "Order alerts: Telegram",
--      and "Send /demo for a quick practice order."
--   4. Optional: send /whoami and /channels to confirm.
--
-- Verify DB state after linking:
SELECT phone, name, is_tester, channels, channels_set_by,
       tuid, tcid, t_username, t_first_name, t_linked_at
FROM public.restaurant_admin
WHERE phone = '447448440754';
