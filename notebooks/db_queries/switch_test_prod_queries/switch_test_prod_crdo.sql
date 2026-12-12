-- RETIRED 12 Dec 2026: restaurant mode (ADR 0023) replaced this file; use `python -m ordelo_env` (see docs/local-testing-runbook.md). Direct UPDATEs of admins, service_hours_json and city are refused by the database.

-- -- ============================================================
-- -- CRDO (Crispy Dosa, Orpington): Verification Queries
-- -- ============================================================

-- select admins, city, * from restaurant_master where rest_ref='CRDO';
-- select admins, city, * from restaurant_master where city='dummy';

-- select * from ordelo_config where config_key like 'CRDO_%' order by config_key;
-- select * from crdo_menu where title='TEST3100' and sku='test_3100';
-- select * from rider_master where rider_name in ('lohith', 'lohithNwg', 'Rahul');
-- select * from rider_master where is_in_shift = true;
-- -- ============================================================
-- -- CRDO: Test Setup
-- -- ============================================================
-- -- Unpauses CRDO for the test window, points it at the dummy test town,
-- -- opens hours around the clock and adds the TEST3100 item so orders get
-- -- payment_mode='test' and only reach eligible overwatch riders.
-- DO $$
-- BEGIN
--     UPDATE restaurant_master
--     SET admins = ARRAY['447448440754','447345197443','447446933210'],
--         rest_stale_active_threads_minutes = 10,
--         city = 'dummy',
--         service_hours_json = '{
--             "mon": [["10:00", "24:00"]],
--             "tue": [["00:00", "24:00"]],
--             "wed": [["00:00", "24:00"]],
--             "thu": [["00:00", "24:00"]],
--             "fri": [["00:00", "24:00"]],
--             "sat": [["00:00", "25:00"]],
--             "sun": [["00:00", "21:00"]]
--         }'::jsonb
--     WHERE rest_ref = 'CRDO';

--     INSERT INTO crdo_menu (
--         id, title, sku, description, availability, price, currency,
--         branch_link, branch_name, category, addons
--     )
--     SELECT
--         (SELECT COALESCE(MAX(id), 0) + 1 FROM crdo_menu),
--         'TEST3100', 'test_3100', 'Test item', 'in stock', 40.00, 'GBP',
--         'https://crispydosa.com/', 'Orpington', 'Any Timers', '{}'::jsonb
--     WHERE NOT EXISTS (SELECT 1 FROM crdo_menu WHERE sku = 'test_3100');

--     UPDATE ordelo_config
--     SET config_value = 'false'
--     WHERE config_key = 'CRDO_WEB_ORDERING_PAUSED';

--     update rider_master
--     set is_in_shift = true,
--         town = 'dummy',
--         vehicle_type = 'car'
--     where rider_name in ('lohith', 'lohithNwg','Rahul');

--     -- Cache reset call.
--     PERFORM ordelo_post('ORDELO_APP_URL', '/internal/cache/reset');

-- END;
-- $$;




-- -- ============================================================
-- -- CRDO: Production Setup
-- -- ============================================================
-- -- '447753250968' - Priya
-- -- '447506332997' - hyder
-- -- '447345197443' - hyder
-- -- '447570811910' - Shilpe
-- -- Restores the live Orpington configuration and removes the test item.
-- -- To abort a test window instead, also re-pause:
-- --   UPDATE ordelo_config SET config_value = 'true'
-- --   WHERE config_key = 'CRDO_WEB_ORDERING_PAUSED';
-- SELECT * FROM ordelo_config WHERE config_key = 'CRDO_WEB_ORDERING_PAUSED';

-- DO $$
-- BEGIN
--     UPDATE restaurant_master
--     SET admins = ARRAY['447448440754', '447929843965', '447446933210'],
--         rest_stale_active_threads_minutes = 10,
--         city = 'Orpington',
--         service_hours_json = '{
--             "mon": [["10:00", "22:00"]],
--             "tue": [["10:00", "22:00"]],
--             "wed": [["10:00", "22:00"]],
--             "thu": [["10:00", "22:00"]],
--             "fri": [["10:00", "22:00"]],
--             "sat": [["09:00", "22:00"]],
--             "sun": [["09:00", "22:00"]]
--         }'::jsonb
--     WHERE rest_ref = 'CRDO';

--     DELETE FROM crdo_menu
--     WHERE title = 'TEST3100';

--     UPDATE rider_master
--     SET is_in_shift = true,
--         town = 'Orpington',
--         vehicle_type = 'bicycle'
--     where rider_name in ('lohith', 'lohithNwg');

--     -- Cache reset call.
--     PERFORM ordelo_post('ORDELO_APP_URL', '/internal/cache/reset');

-- END;
-- $$;
