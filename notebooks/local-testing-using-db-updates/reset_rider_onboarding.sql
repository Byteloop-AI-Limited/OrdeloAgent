-- =============================================================================================
-- Reset / replay Telegram rider onboarding
-- =============================================================================================
-- Before running:
--   Find & replace <PHONE_NUMBER> with the target phone (digits only, international format, no '+').
--
-- Purpose:
--   Unlink <PHONE_NUMBER> from @ByteloopRidersBot so you can re-test rider onboarding from the
--   start (common join link with verified contact share, OR personal one-time ri_... invite link).
--
-- How rider onboarding works (docs/telegram-layer.md, t_rider_onboarding.sql, t_rider_invites.sql):
--   Path 1 — Common join link (verified contact share):
--     https://t.me/ByteloopRidersBot?start=join
--     /start -> bot sends "Share my phone number" button (contact.user_id == sender) ->
--     RPC public.t_rider_link():
--       - Existing rider with tuid IS NULL -> 'linked' (channel='telegram', is_in_shift=true,
--         phone_verified=true). If town or vehicle_type is 'TBD', asks Town -> Vehicle buttons
--         via t_rider_set_profile() (status stays 'inactive' until an operator activates).
--       - Unknown phone (no rider_master row) -> 'registered' (inserts inactive/TBD row, asks
--         Town -> Vehicle buttons, stays 'inactive' until operator sets status='active').
--   Path 2 — Personal one-time invite link (skips phone share):
--     Operator runs:  python scripts/create_rider_invite.py <PHONE_NUMBER>
--     (calls public.t_rider_invite_issue('<PHONE_NUMBER>') -> https://t.me/ByteloopRidersBot?start=ri_...)
--     Rider opens link -> /start ri_... -> RPC public.t_rider_invite_claim():
--       - Links rider_master immediately (phone_verified stays false on a fresh link), marks
--         t_invites row 'claimed', queues WhatsApp overwatch alert (job_rider_invite_alerts).
--       - If town or vehicle_type is 'TBD', sets status='inactive' and invite_profile_update_id,
--         prompts Town -> Vehicle buttons via t_rider_set_invite_profile(), and AUTO-ACTIVATES
--         (status='active') on the final choice.
--   Path 3 — Web onboarding form (separate from Telegram linking):
--     Storefront sign-up writes to public.rider_registrations; operators review & add to rider_master.
--
-- Tables / objects touched when unlinking:
--   - public.rider_master   (clear Telegram link columns; optional: set town/vehicle_type='TBD'
--                            and status='inactive' to also replay the Town/Vehicle picker)
--   - public.auth_sessions  (automatically revoked by trigger_rider_dashboard_revoke_link when
--                            tuid / phone_verified / t_linked_at changes on rider_master)
--   - public.t_invites      (via RPC public.t_rider_invite_revoke('<PHONE_NUMBER>') if a pending
--                            personal invite exists; claimed invites stay as audit trail)
--   - public.delivery_inflight (read-only safety guard: NEVER unlink while on an active job)
--
-- NOTE: Do NOT DELETE the rider_master row for a real/shared test rider (keeps history safe;
--       use Option B below to replay the Town/Vehicle picker without deleting the row).
--
-- Run ONE STEP AT A TIME in the Supabase SQL editor (service-role / postgres).
-- =============================================================================================


-- ---------------------------------------------------------------------------------------------
-- STEP 1 — Snapshot current state (read-only) — SAVE THESE VALUES SO YOU CAN RESTORE AFTERWARD
-- ---------------------------------------------------------------------------------------------
-- 1a. Rider record (record original rider_name, town, vehicle_type, status, is_in_shift, channel, tuid):
SELECT id, rider_id, rider_name, town, vehicle_type, status, is_in_shift,
       channel, tuid, tcid, t_username, t_first_name, t_linked_at,
       phone_verified, invite_profile_update_id
FROM public.rider_master
WHERE rider_id = '<PHONE_NUMBER>';

-- 1b. Safety check: MUST return 0 rows before unlinking (never unlink an inflight rider):
SELECT *
FROM public.delivery_inflight
WHERE rider_id = '<PHONE_NUMBER>';

-- 1c. Pending / claimed personal rider invites in t_invites (NEVER select invite_code):
SELECT bot_key, phone_number, status, created_at, claimed_at,
       telegram_user_id, rider_claim_update_id, rider_alert_result, rider_alert_next_at
FROM public.t_invites
WHERE bot_key = 'rider'
  AND phone_number = '<PHONE_NUMBER>'
ORDER BY created_at DESC
LIMIT 10;

-- 1d. Active rider dashboard sessions (the rider_master trigger will revoke these on unlink):
SELECT id, role, principal_id, wa_number, revoked
FROM public.auth_sessions
WHERE role = 'rider'
  AND principal_id = '<PHONE_NUMBER>'
  AND NOT revoked;

-- 1e. Optional: check any active rider pause or web registration rows:
SELECT public.pause_current('rider', '<PHONE_NUMBER>', NULL) AS current_pause;

SELECT id, rider_id, full_name, phone, phone_verified, area, vehicle_type,
       manual_onboard, rider_status_active, inserted_at
FROM public.rider_registrations
WHERE rider_id = '<PHONE_NUMBER>'
   OR regexp_replace(coalesce(phone, ''), '\D', '', 'g') = '<PHONE_NUMBER>'
ORDER BY inserted_at DESC;


-- ---------------------------------------------------------------------------------------------
-- STEP 2 — Revoke any pending personal rider invite (safe no-op if none pending)
-- ---------------------------------------------------------------------------------------------
-- Returns {"result": "ok"} | {"result": "no_pending"}. Claimed rows are left intact as audit trail.
SELECT public.t_rider_invite_revoke('<PHONE_NUMBER>') AS revoke_pending_invite;


-- ---------------------------------------------------------------------------------------------
-- STEP 3A — OPTION A (Standard unlink: keep town, vehicle_type, status)
-- ---------------------------------------------------------------------------------------------
-- Use this to test:
--   - Common link (?start=join -> Share phone -> t_rider_link() returns 'linked', channel='telegram',
--     is_in_shift=true; skips town/vehicle picker because profile is already complete).
--   - Personal invite (?start=ri_... -> t_rider_invite_claim() links without phone share and keeps
--     existing town/vehicle/status).
-- Guarded so it does nothing if <PHONE_NUMBER> is currently on an inflight delivery.
-- trigger_rider_dashboard_revoke_link automatically revokes rider rows in public.auth_sessions.
UPDATE public.rider_master AS r
SET tuid = NULL,
    tcid = NULL,
    t_username = NULL,
    t_first_name = NULL,
    t_linked_at = NULL,
    phone_verified = FALSE,
    invite_profile_update_id = NULL,
    channel = 'whatsapp',
    is_in_shift = FALSE
WHERE r.rider_id = '<PHONE_NUMBER>'
  AND NOT EXISTS (
      SELECT 1
      FROM public.delivery_inflight AS d
      WHERE d.rider_id = r.rider_id
  )
RETURNING r.rider_id, r.rider_name, r.status, r.town, r.vehicle_type,
          r.channel, r.is_in_shift, r.tuid IS NOT NULL AS telegram_linked;


-- ---------------------------------------------------------------------------------------------
-- STEP 3B — OPTION B (Full onboarding replay: unlink AND reset town/vehicle to 'TBD' & 'inactive')
-- ---------------------------------------------------------------------------------------------
-- Uncomment and run INSTEAD of Step 3A when you ALSO want to replay the Town -> Vehicle picker:
--   - Common link (?start=join -> Share phone): picks Town & Vehicle via t_rider_set_profile(),
--     stays status = 'inactive' ("Byteloop will activate your account").
--   - Personal invite (?start=ri_...): picks Town & Vehicle via t_rider_set_invite_profile(),
--     and AUTO-ACTIVATES to status = 'active' on the final tap!
-- Remember to restore your original town, vehicle_type, status and is_in_shift in Step 6 afterwards.
--
-- UPDATE public.rider_master AS r
-- SET tuid = NULL,
--     tcid = NULL,
--     t_username = NULL,
--     t_first_name = NULL,
--     t_linked_at = NULL,
--     phone_verified = FALSE,
--     invite_profile_update_id = NULL,
--     channel = 'whatsapp',
--     is_in_shift = FALSE,
--     town = 'TBD',
--     vehicle_type = 'TBD',
--     status = 'inactive'
-- WHERE r.rider_id = '<PHONE_NUMBER>'
--   AND NOT EXISTS (
--       SELECT 1
--       FROM public.delivery_inflight AS d
--       WHERE d.rider_id = r.rider_id
--   )
-- RETURNING r.rider_id, r.rider_name, r.status, r.town, r.vehicle_type,
--           r.channel, r.is_in_shift, r.tuid IS NOT NULL AS telegram_linked;


-- ---------------------------------------------------------------------------------------------
-- STEP 4 — Verify the reset before testing in Telegram (read-only)
-- ---------------------------------------------------------------------------------------------
SELECT rider_id, rider_name, town, vehicle_type, status, is_in_shift,
       channel, tuid, tcid, phone_verified, invite_profile_update_id
FROM public.rider_master
WHERE rider_id = '<PHONE_NUMBER>';
-- Expected: tuid IS NULL, tcid IS NULL, phone_verified = false,
--           invite_profile_update_id IS NULL, channel = 'whatsapp'.

-- Also make sure your Telegram user ID (tuid) is NOT linked to a DIFFERENT rider_id
-- (otherwise t_rider_link / t_rider_invite_claim will return 'tuid_taken'). Replace <TUID>:
-- SELECT rider_id, rider_name, tuid, channel FROM public.rider_master WHERE tuid = <TUID>;


-- ---------------------------------------------------------------------------------------------
-- STEP 5 — Run onboarding in Telegram, then verify below
-- ---------------------------------------------------------------------------------------------
-- Path 1 (common link / phone share):
--   Open https://t.me/ByteloopRidersBot?start=join -> tap "Share my phone number"
--
-- Path 2 (personal one-time invite, skips phone share):
--   In terminal (venv active, PYTHONPATH="$PWD"):
--     python scripts/create_rider_invite.py <PHONE_NUMBER>
--   Open the printed https://t.me/ByteloopRidersBot?start=ri_... URL in Telegram and tap Start.
--   (Tip: do not print/commit the ri_... code; it is a bearer secret.)
--
-- Verify DB state after onboarding:
SELECT rider_id, rider_name, town, vehicle_type, status, is_in_shift,
       channel, tuid, tcid, t_username, t_first_name, t_linked_at,
       phone_verified, invite_profile_update_id
FROM public.rider_master
WHERE rider_id = '<PHONE_NUMBER>';

SELECT bot_key, phone_number, status, claimed_at, telegram_user_id,
       rider_claim_update_id, rider_alert_result, rider_alert_next_at
FROM public.t_invites
WHERE bot_key = 'rider'
  AND phone_number = '<PHONE_NUMBER>'
ORDER BY created_at DESC
LIMIT 5;


-- ---------------------------------------------------------------------------------------------
-- STEP 6 — OPTIONAL: Restore operational fields after testing (uncomment & fill from Step 1a)
-- ---------------------------------------------------------------------------------------------
-- If you used Option B (or need to re-activate after common-link sign-up):
-- UPDATE public.rider_master
-- SET status = 'active',
--     town = '<ORIGINAL_TOWN>',          -- e.g. 'Salisbury' or 'dummy'
--     vehicle_type = '<ORIGINAL_VEHICLE>', -- e.g. 'car' or 'bicycle'
--     is_in_shift = TRUE
-- WHERE rider_id = '<PHONE_NUMBER>'
-- RETURNING rider_id, status, town, vehicle_type, is_in_shift, channel, tuid;
