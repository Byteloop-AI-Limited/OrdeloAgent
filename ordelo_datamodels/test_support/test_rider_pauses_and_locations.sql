-- =============================================================================================
-- ordelo_datamodels/test_support/test_rider_pauses_and_locations.sql
-- Live test harness for Telegram rider breaks, location and restaurant-admin pauses (R5–R6).
-- =============================================================================================
-- LIVE CHECK:   Owner-operated; uses the test rider, STRK and only STRK-TEST orders for job/location checks.
-- OBJECTS       none (test harness, not a migration)
-- REQUIRES      migrations/rider_telegram_r5_r6.sql, restaurant_admin/admin_roster.sql, restaurant_admin/restaurant_mode.sql
-- HOW TO RUN    Run prerequisites then one stage at a time in the Supabase SQL editor. Follow the Telegram/WhatsApp
--               steps between stages. For a test job, use test_rider_telegram_jobs.sql and test_restaurant_notices.sql.
-- SIDE EFFECTS  Executable stages only update pauses for 447448440754: reset/cleanup ends open pauses,
--               stages 3 and 8 shorten open pauses. Bot actions and job_pause_sweep send the messages.
--               Optional, commented owner steps add/soft-remove a regular STRK membership, never person rows.
-- HOW IT FITS   Exercises the last-admin guard, reminder and expiry messages, rider shift state and location source.
-- LIFECYCLE     Start at stage 0; stage 10 ends remaining pauses. Undo an optional add only if it returned ok.
-- CALLED BY     Owner/operator in the Supabase SQL editor, not by FastAPI or a database job.
-- PYTHON MODEL  none
-- SECURITY      Use only your own linked test accounts and owner-approved STRK configuration.
-- TESTS         tests/sql/test_rider_pauses_and_locations_script_sql.py
-- GOTCHAS       In test mode STRK uses its own testers (restaurant_tester_membership, ADR 0024; global testers
--               before rollout), so adding a regular member won't affect its active roster.
--               Stage 7 needs two reachable admins on the effective roster for a successful pause; with one,
--               verify the refusal only. Do not change STRK's testers just to test pauses.
-- SEE ALSO      docs/live-order-test-harness.md, docs/telegram-layer.md, docs/adr/0023-restaurant-mode-derives-roster-hours-and-city.md
-- =============================================================================================

-- ===== PREREQUISITES CHECK (read only) =====
SELECT
    (SELECT count(*) FROM pg_proc WHERE proname IN ('pause_options', 'rider_set_shift', 't_alert_destinations', 't_admin_pause',
                                                    't_admin_resume', 't_admin_pause_status', 't_admin_pause_chats'))  AS r5_r6_functions,   -- 7
    (SELECT count(*) FROM cron.job WHERE jobname = 'job_pause_sweep')                                   AS sweep_job,         -- 1
    (SELECT channel || ' / ' || status || ' / ' || town || ' / in_shift ' || is_in_shift
       FROM public.rider_master WHERE rider_id = '447448440754')                                       AS your_rider,        -- telegram / active / dummy / in_shift true
    (SELECT config_value FROM public.ordelo_config WHERE config_key = 'PAUSE_DURATIONS_RIDER')         AS rider_lengths,     -- 6h,1d,3d
    (SELECT coalesce(cardinality(admins), 0) FROM public.restaurant_master WHERE rest_ref = 'STRK')    AS strk_admins,       -- 1 = guard demo only; 2+ = pause can succeed
    (SELECT count(*) FROM public.admin_roster WHERE rest_ref = 'STRK' AND phone = '447448440754'
        AND tuid IS NOT NULL AND tcid IS NOT NULL)                                                     AS your_strk_link;    -- 1

-- ===== STAGE 0: RESET your open pauses (rider and restaurant admin; ends them, deletes nothing) =====
UPDATE public.pauses
   SET ended_at = now(), end_reason = 'operator', announced_at = now()
 WHERE principal = '447448440754'
   AND ended_at IS NULL;
SELECT count(*) AS your_open_pauses FROM public.pauses WHERE principal = '447448440754' AND ended_at IS NULL;  -- 0

-- ===== STAGE 1: /shift in @ByteloopRidersBot (you) =====
-- Expect: "🟢 On: new job offers arrive here. Send /off to take a break."
SELECT status, is_in_shift, channel, public.is_paused('rider', rider_id, NULL) AS paused
  FROM public.rider_master WHERE rider_id = '447448440754';  -- active | true | telegram | false

-- ===== STAGE 2: /off, then tap "6 hours" (you) =====
-- Expect: the question turns into "⏸ On a break until <time>. No new job offers until then. Send /on to come back early."
-- /shift now says "⏸ On a break until <time>". Optional: run test_restaurant_notices.sql STAGE 0-2b: no offer reaches you.
SELECT pause_id, audience, starts_at, ends_at, created_via, created_by
  FROM public.pauses WHERE principal = '447448440754' AND audience = 'rider' AND ended_at IS NULL;  -- one row, ends in 6 h, telegram
SELECT public.is_paused('rider', '447448440754', NULL) AS paused_now;  -- true

-- ===== STAGE 3: the "ends soon" message (moves YOUR open break's end to 2 minutes from now) =====
UPDATE public.pauses
   SET ends_at = now() + interval '2 minutes', reminded_at = NULL
 WHERE principal = '447448440754' AND audience = 'rider' AND ended_at IS NULL;
-- Within a minute (job_pause_sweep runs every minute): "⏰ Your break ends at <time>. Job offers start again after that."
SELECT ends_at, reminded_at FROM public.pauses
 WHERE principal = '447448440754' AND audience = 'rider' ORDER BY pause_id DESC LIMIT 1;  -- reminded_at set after the message

-- ===== STAGE 4: the "back on" message (wait ~3 minutes after STAGE 3) =====
-- Expect: "✅ Your break is over. You're back on and will get job offers again." (no job had to switch you on: is_paused()
-- turned false at ends_at; the sweep only closed the row and sent the message)
SELECT ended_at IS NOT NULL AS closed, end_reason, announced_at IS NOT NULL AS announced
  FROM public.pauses WHERE principal = '447448440754' AND audience = 'rider' ORDER BY pause_id DESC LIMIT 1;  -- true | expired | true
SELECT public.is_paused('rider', '447448440754', NULL) AS paused_now;  -- false

-- ===== STAGE 5: /off (tap "1 day"), then /on (you) =====
-- Expect: "⏸ On a break until <tomorrow ...>", then "✅ Break over: you're back on. New job offers will arrive here."
SELECT end_reason, announced_at IS NOT NULL AS announced
  FROM public.pauses WHERE principal = '447448440754' AND audience = 'rider' ORDER BY pause_id DESC LIMIT 1;  -- resumed | true

-- ===== STAGE 6: a location shared in Telegram (needs a job: test_rider_telegram_jobs.sql STAGE 0-2, you accept) =====
-- Ask for the rider's location: as the customer on WhatsApp after pickup ("where is my rider?", restaurant-agents), or as the
-- STRK admin with POST /wa-request-location (Swagger; location_requested_by 'restaurant_admin', requester_id your phone).
-- Expect in Telegram: "Please share your current location ..." with [📍 Share current location]; tap it; the agent says it
-- was sent; the requester gets the pin labelled as the rider's latest location (source sent as 'whatsapp_current').
SELECT r.status, r.wa_request_message_id, o.source, o.wa_inbound_message_id
  FROM public.wa_location_request r LEFT JOIN public.wa_location_observation o ON o.observation_id = r.observation_id
 WHERE r.rider_id = '447448440754' AND r.order_number LIKE 'STRK-TEST-%' ORDER BY r.wa_location_req_time DESC LIMIT 3;
-- delivered (or fulfilled) | tg:<chat>:<prompt id> | telegram_current | tg:<chat>:<your share id>
-- A live location or a picked place is refused ("Please use the 📍 Share current location button"); a share with no request
-- open gets "Thanks. No location was requested right now."

-- ===== STAGE 7: the restaurant bot: /off and the last-admin guard (you, as STRK admin) =====
-- With ONLY you in STRK.admins: tap any length -> "🔔 Strikers: not paused. You're the only admin left getting its alerts."
-- For a successful pause, use an existing second reachable admin. If STRK is already closed (regular roster),
-- the owner can optionally add an approved second phone via the membership RPC, then run STAGE 10's undo.
--   SELECT public.admin_membership_add('STRK', '<second phone>', NULL, 'pause-harness')
--     FROM public.restaurant_master WHERE rest_ref = 'STRK' AND mode = 'closed';
-- Tap "6 hours" -> "⏸ Strikers: paused until <time>". In closed mode, check the pause using the SELECT below only.
-- If STRK is in test mode and has two reachable testers, run test_restaurant_notices.sql STAGE 0–1: NO new order card in
-- your Telegram, while the other admin still gets alerts and a card already in your chat can still update.
SELECT (SELECT count(*) FROM public.t_alert_destinations('rest_admin', 'STRK') WHERE phone = '447448440754')       AS new_alerts_to_you,  -- 0 while paused
       (SELECT count(*) FROM public.t_order_card_destinations('rest_admin', 'STRK') WHERE phone = '447448440754')  AS may_see_and_tap,    -- >= 1
       public.is_paused('rest_admin', '447448440754', 'STRK')                                                       AS paused;             -- true while paused

-- ===== STAGE 8: the restaurant bot's "starts again soon" and "back on" (moves YOUR open admin pause's end to 2 minutes) =====
UPDATE public.pauses
   SET ends_at = now() + interval '2 minutes', reminded_at = NULL
 WHERE principal = '447448440754' AND audience = 'rest_admin' AND ended_at IS NULL;
-- Within a minute: "⏰ Order alerts for Strikers start again at <time>."; ~3 minutes later: "🔔 Order alerts for Strikers are back on."
-- (/on on the restaurant bot ends it at once instead: "🔔 Strikers: alerts back on")
SELECT scope, ends_at, reminded_at IS NOT NULL AS reminded, end_reason, announced_at IS NOT NULL AS announced
  FROM public.pauses WHERE principal = '447448440754' AND audience = 'rest_admin' ORDER BY pause_id DESC LIMIT 1;

-- ===== STAGE 9: WhatsApp unchanged (read only) =====
-- Who the 11:00 shift question goes to now (the WHERE of enquire_shift_availability()): WhatsApp riders only.
SELECT rider_id, rider_name FROM public.rider_master WHERE status = 'active' AND channel = 'whatsapp' ORDER BY rider_id;  -- you are NOT listed
-- You (a Telegram rider, no job) send "hi" to the Ordelo WhatsApp number -> "Your rider messages are on Telegram now: ..."
-- A WhatsApp rider answering the shift question "Yes" / "No" gets the same texts as before.

-- ===== STAGE 10: CLEAN UP (ends your open pauses; soft-remove only a membership you added in STAGE 7) =====
UPDATE public.pauses
   SET ended_at = now(), end_reason = 'operator', announced_at = now()
 WHERE principal = '447448440754'
   AND ended_at IS NULL;
SELECT count(*) AS your_open_pauses FROM public.pauses WHERE principal = '447448440754' AND ended_at IS NULL;  -- 0
-- Only if the optional add in STAGE 7 returned 'ok' (not 'already_member'):
--   SELECT public.admin_membership_remove('STRK', '<second phone>', 'pause-harness');
