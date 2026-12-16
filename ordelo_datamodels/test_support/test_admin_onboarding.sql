-- =============================================================================================
-- ordelo_datamodels/test_support/test_admin_onboarding.sql
-- Live test harness for the admin roster, phone-verified Telegram links, channels and pauses.
-- =============================================================================================
-- LIVE CHECK:   Operator-only; requires ADR 0023 and STRK in closed mode for stages 1–11.
-- OBJECTS       none (test harness, not a migration)
-- REQUIRES      restaurant_admin/admin_roster.sql, restaurant_admin/admin_membership.sql, restaurant_admin/restaurant_mode.sql
-- HOW TO RUN    Supabase SQL editor, one stage at a time. Start with prerequisites and stage 0.
--               Owner only: record STRK's original mode and temporary test hours. With no orders in flight, use
--               SELECT public.restaurant_set_mode('STRK', 'closed'); before stages 1–11 if not already closed.
--               Closed shows regular members without taking orders. Do not switch to live to run this harness.
-- SIDE EFFECTS  Changes only fake STRK memberships (447700900901/903), fake admin links/channels and their STRK pauses.
--               Stage 0 deletes those pauses, unlinks fake people and soft-removes their memberships.
--               Relinking/unlinking revokes fake dashboard sessions. Projection changes can queue cache resets.
--               No bot messages are sent by these stages.
-- HOW IT FITS   Exercises admin onboarding before the manual channel matrix in stage 12.
-- LIFECYCLE     Reset at the start and again after stage 11. Fake people and membership history are retained.
--               Restore the recorded STRK mode through restaurant_set_mode before stage 12 or the fake-order harness.
--               For prior test mode: SELECT public.restaurant_set_mode('STRK', 'test'); (no rider moves).
-- CALLED BY     Owner/operator in the Supabase SQL editor, not by FastAPI or a database job.
-- PYTHON MODEL  none
-- SECURITY      Owner-managed STRK only; fake phones in the Ofcom drama range and fake Telegram IDs.
-- TESTS         tests/sql/test_admin_onboarding_script_sql.py
-- GOTCHAS       Test mode projects the restaurant's testers (ADR 0024), not regular members. Leaving test discards temporary test hours;
--               restore intentional test hours through the mode-aware settings writer after switching back.
--               Leave a non-harness regular member in STRK; the remove RPC refuses to remove the last member.
-- SEE ALSO      docs/live-order-test-harness.md, docs/adr/0023-restaurant-mode-derives-roster-hours-and-city.md
-- =============================================================================================

-- ===== PREREQUISITES CHECK (read only) =====
SELECT
    (SELECT count(*) FROM pg_proc
      WHERE proname IN ('admin_phone_digits', 'admin_recipients', 'admin_for_tuid', 't_admin_link', 't_admin_profile',
                        'admin_set_channels', 'admin_unlink_telegram', 'admin_roster_status', 't_admin_restaurants')) AS functions,       -- 9
    (SELECT to_regclass('public.restaurant_admin') IS NOT NULL)                                                             AS table_exists,    -- true
    (SELECT mode FROM public.restaurant_master WHERE rest_ref = 'STRK') AS strk_mode,  -- closed
    (SELECT count(*) FROM public.restaurant_admin_membership WHERE rest_ref = 'STRK' AND removed_at IS NULL
        AND phone NOT IN ('447700900901', '447700900903')) AS regular_keepers;  -- >= 1

-- ===== STAGE 0: RESET (retains person rows and membership history) =====
DELETE FROM public.pauses WHERE audience = 'rest_admin' AND scope = 'STRK' AND principal IN ('447700900901', '447700900903');
SELECT public.admin_unlink_telegram(phone, 'harness') ->> 'result' AS result
  FROM public.restaurant_admin
 WHERE phone IN ('447700900901', '447700900903') AND tuid IS NOT NULL;
SELECT public.admin_membership_remove('STRK', phone, 'harness') ->> 'result' AS result
  FROM public.restaurant_admin_membership
 WHERE rest_ref = 'STRK' AND phone IN ('447700900901', '447700900903') AND removed_at IS NULL;
SELECT (SELECT count(*) FROM public.restaurant_admin WHERE phone IN ('447700900901', '447700900903') AND tuid IS NOT NULL) AS fake_links_left,
       (SELECT count(*) FROM public.restaurant_admin_membership
         WHERE rest_ref = 'STRK' AND phone IN ('447700900901', '447700900903') AND removed_at IS NULL) AS fake_members_left; -- 0 | 0

-- ===== STAGE 1: a phone that is on NO restaurant's list shares its number: refused, no link written =====
SELECT public.t_admin_link(999000000901, 999000000901, '+44 7700 900901', 'harness_a', 'Harness') ->> 'result' AS result;  -- not_on_roster
SELECT count(*) AS links FROM public.restaurant_admin WHERE phone = '447700900901' AND tuid IS NOT NULL;  -- 0

-- ===== STAGE 2: add a regular member: WhatsApp only, person record created =====
SELECT public.admin_membership_add('STRK', '447700900901', NULL, 'harness') ->> 'result' AS result
  FROM public.restaurant_master WHERE rest_ref = 'STRK' AND mode = 'closed';  -- ok or already_member
SELECT (SELECT count(*) FROM public.admin_recipients('STRK', 'whatsapp') WHERE phone = '447700900901') AS on_whatsapp,   -- 1
       (SELECT count(*) FROM public.admin_recipients('STRK', 'telegram') WHERE phone = '447700900901') AS on_telegram,   -- 0
       (SELECT (e ->> 'linked')::boolean FROM jsonb_array_elements(public.admin_roster_status('STRK')) e WHERE e ->> 'phone' = '447700900901') AS linked; -- false

-- ===== STAGE 3: the admin shares their own number in the restaurant bot: linked, Telegram only (D6) =====
SELECT public.t_admin_link(999000000901, 999000000901, '+44 7700 900901', 'harness_a', 'Harness') AS out;
-- out.result = linked, out.channels = ["telegram"], out.restaurants includes STRK
SELECT (SELECT count(*) FROM public.admin_recipients('STRK', 'whatsapp') WHERE phone = '447700900901') AS on_whatsapp,   -- 0
       (SELECT count(*) FROM public.admin_recipients('STRK', 'telegram') WHERE phone = '447700900901') AS on_telegram,   -- 1
       (SELECT count(*) FROM public.t_alert_destinations('rest_admin', 'STRK') WHERE phone = '447700900901') AS gets_cards; -- 1

-- ===== STAGE 4: the same person runs /start again (refresh): channels kept =====
SELECT public.t_admin_link(999000000901, -100901, '447700900901', 'harness_a2', 'Harness') ->> 'result' AS result;  -- already_linked
SELECT tcid, t_username, channels FROM public.restaurant_admin WHERE phone = '447700900901';  -- -100901 | harness_a2 | {telegram}

-- ===== STAGE 5: a NEW Telegram account shares the same phone (new handset): the link moves =====
SELECT public.t_admin_link(999000000902, 999000000902, '447700900901', 'harness_b', 'Harness') AS out;
-- out.result = relinked, out.previous_tuid = 999000000901, out.previous_username = harness_a2
SELECT public.admin_for_tuid(999000000901, 'STRK') AS old_account, public.admin_for_tuid(999000000902, 'STRK') AS new_account;  -- NULL | 447700900901

-- ===== STAGE 6: that account tries ANOTHER admin's phone: refused =====
SELECT public.admin_membership_add('STRK', '447700900903', NULL, 'harness') ->> 'result' AS result
  FROM public.restaurant_master WHERE rest_ref = 'STRK' AND mode = 'closed';  -- ok or already_member
SELECT public.t_admin_link(999000000902, 999000000902, '447700900903', 'harness_b', 'Harness') AS out;  -- {"result": "tuid_taken", "phone_last4": "0901"}
SELECT channels, tuid, tcid FROM public.restaurant_admin WHERE phone = '447700900903';  -- {whatsapp} | NULL | NULL (untouched)

-- ===== STAGE 7: channels (what /channels and the sys-admin page call) =====
SELECT public.admin_set_channels('447700900901', ARRAY['whatsapp', 'telegram'], 'harness') AS out;  -- {"result": "ok", "channels": ["telegram", "whatsapp"]}
SELECT (SELECT count(*) FROM public.admin_recipients('STRK', 'whatsapp') WHERE phone = '447700900901') AS on_whatsapp,   -- 1
       (SELECT count(*) FROM public.admin_recipients('STRK', 'telegram') WHERE phone = '447700900901') AS on_telegram;   -- 1
SELECT public.admin_set_channels('447700900901', ARRAY['whatsapp'], 'harness') ->> 'result' AS result;  -- ok
SELECT public.admin_set_channels('447700900901', ARRAY[]::text[], 'harness') ->> 'result' AS result;    -- bad_channels
SELECT public.admin_set_channels('447700900901', ARRAY['fax'], 'harness') ->> 'result' AS result;       -- bad_channels
SELECT public.admin_set_channels('447700900904', ARRAY['telegram'], 'harness') ->> 'result' AS result;  -- not_found (no record yet)
SELECT public.admin_set_channels('447700900901', ARRAY['telegram'], 'harness') ->> 'result' AS result;  -- ok (back to Telegram only)

-- ===== STAGE 8: a pause covers EVERY channel (the last-admin guard is proven offline; your own number is not touched here) =====
SELECT public.admin_set_channels('447700900901', ARRAY['whatsapp', 'telegram'], 'harness') ->> 'result' AS result;  -- ok
SELECT public.pause_start('rest_admin', '447700900901', 'STRK', '6h', 'operator', 'harness') ->> 'result' AS result;  -- paused
SELECT (SELECT count(*) FROM public.admin_recipients('STRK', 'whatsapp') WHERE phone = '447700900901') AS on_whatsapp,   -- 0
       (SELECT count(*) FROM public.admin_recipients('STRK', 'telegram') WHERE phone = '447700900901') AS on_telegram,   -- 0
       (SELECT count(*) FROM public.t_order_card_destinations('rest_admin', 'STRK') WHERE phone = '447700900901') AS can_still_tap; -- 1
SELECT public.pause_end('rest_admin', '447700900901', 'STRK', 'operator') ->> 'result' AS result;  -- resumed
SELECT (SELECT count(*) FROM public.admin_recipients('STRK', 'whatsapp') WHERE phone = '447700900901') AS on_whatsapp,   -- 1
       (SELECT count(*) FROM public.admin_recipients('STRK', 'telegram') WHERE phone = '447700900901') AS on_telegram;   -- 1

-- ===== STAGE 9: the operator removes the phone from the list: no authority, no messages, record kept =====
SELECT public.admin_membership_remove('STRK', '447700900901', 'harness') ->> 'result' AS result
  FROM public.restaurant_master WHERE rest_ref = 'STRK' AND mode = 'closed';  -- ok or not_member
SELECT public.t_admin_profile(999000000902) ->> 'result' AS result,  -- not_on_roster
       public.admin_for_tuid(999000000902, 'STRK') AS phone,         -- NULL
       (SELECT count(*) FROM public.restaurant_admin WHERE phone = '447700900901') AS record_kept;  -- 1

-- ===== STAGE 10: re-add the same person, then unlink Telegram (WhatsApp only) =====
SELECT public.admin_membership_add('STRK', '447700900901', NULL, 'harness') ->> 'result' AS result
  FROM public.restaurant_master WHERE rest_ref = 'STRK' AND mode = 'closed';  -- ok or already_member
SELECT public.t_admin_profile(999000000902) ->> 'result' AS result,  -- ok on first run (back without re-linking)
       public.admin_for_tuid(999000000902, 'STRK') AS phone;         -- 447700900901 on first run
SELECT public.admin_unlink_telegram('447700900901', 'harness') ->> 'result' AS result;  -- ok
SELECT channels, tuid FROM public.restaurant_admin WHERE phone = '447700900901';  -- {whatsapp} | NULL
SELECT public.admin_unlink_telegram('447700900901', 'harness') ->> 'result' AS result;  -- not_linked

-- ===== STAGE 11: TRANSITION check (read only, P1/P2 only): an admin with an old claimed invite and NO record keeps Telegram =====
SELECT d.phone, d.label, (ra.phone IS NULL) AS invite_only
  FROM public.t_order_card_destinations('rest_admin', 'STRK') d
  LEFT JOIN public.restaurant_admin ra ON ra.phone = d.phone;
-- After ADR 0023 first fill, regular members have person rows, so expect no invite_only rows for them.

-- ===== STAGE 12: LIVE TELEGRAM with your own phone (manual; needs the P1 code deployed and the restaurant bot menu republished) =====
-- Before: run STAGE 0 again and restore STRK's original mode through restaurant_set_mode.
-- Note your person row so you can restore its settings. Your phone must be on STRK's effective roster.
-- SELECT * FROM public.restaurant_admin WHERE phone = '447448440754';
-- In Telegram: open t.me/OrdeloRestaurantBot?start=admin -> tap "Share my phone number" ->
--   your phone is on STRK's list   -> "You're linked" + the restaurants (row: tuid/tcid set, channels = {telegram})
--   your phone is on no list       -> a friendly refusal, and an ops line to the Ops chat
-- Forwarding someone else's contact must be refused. /whoami shows your Telegram ids and your admin record; /channels changes where
-- you hear from Ordelo. Channel matrix for test_restaurant_notices.sql (run its stages 0-10 once per line):
-- SELECT public.admin_set_channels('447448440754', ARRAY['whatsapp'], 'owner-test');              -- WhatsApp only (like before)
-- SELECT public.admin_set_channels('447448440754', ARRAY['telegram'], 'owner-test');              -- Telegram only (P2: WhatsApp silent)
-- SELECT public.admin_set_channels('447448440754', ARRAY['whatsapp', 'telegram'], 'owner-test');  -- both
-- Undo (puts you back exactly on WhatsApp; no delete):
-- SELECT public.admin_unlink_telegram('447448440754', 'owner-test');
