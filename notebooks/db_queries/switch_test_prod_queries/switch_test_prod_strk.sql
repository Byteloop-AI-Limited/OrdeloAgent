-- RETIRED 12 Dec 2026: restaurant mode (ADR 0023) replaced this file; use `python -m ordelo_env` (see docs/local-testing-runbook.md). Direct UPDATEs of admins, service_hours_json and city are refused by the database.

-- -- ============================================================
-- -- STRK: Verification Queries
-- -- ============================================================

-- select admins, city, * from restaurant_master;
-- select admins, city, * from restaurant_master where city='dummy';

-- select * from ordelo_config where config_key like '%STRK_APP_URL';
-- select * from strk_menu where title='TEST3101' and sku='test_3101';
-- select * from rider_master where rider_name in ('lohith', 'Rahul', 'Bloop');
-- select * from rider_master where is_in_shift = true;
-- -- ============================================================
-- -- STRK: Test Setup
-- -- ============================================================
-- DO $$
-- BEGIN
--     UPDATE restaurant_master
--     SET admins = ARRAY['447919202938','447448440754','447446933210'],
--         rest_stale_active_threads_minutes = 10,
--         city = 'dummy',
--         service_hours_json = '{
--             "mon": [["00:00", "24:00"]],
--             "tue": [["00:00", "24:00"]],
--             "wed": [["00:00", "24:00"]],
--             "thu": [["00:00", "24:00"]],
--             "fri": [["00:00", "24:00"]],
--             "sat": [["00:00", "25:00"]],
--             "sun": [["00:00", "21:00"]]
--         }'::jsonb
--     WHERE rest_ref = 'STRK';

--     INSERT INTO strk_menu (
--         id, title, sku, description, availability, price, currency,
--         branch_link, branch_name, category, addons
--     )
--     SELECT
--         (SELECT COALESCE(MAX(id), 0) + 1 FROM strk_menu),
--         'TEST3100', 'test_3100', 'Test item', 'in stock', 10.00, 'GBP',
--         'https://strikersbar.com/', 'Orpington', 'Star Burgers', '{}'::jsonb
--     WHERE NOT EXISTS (SELECT 1 FROM strk_menu WHERE sku = 'test_3101');

--     update rider_master
--     set is_in_shift = true,
--         town = 'dummy',
--         vehicle_type = 'car'
--     where rider_name in ('lohith', 'lohithNwg','Rahul');
--
--     -- Cache reset call.
--     PERFORM ordelo_post('ORDELO_APP_URL', '/internal/cache/reset');

-- END;
-- $$;



-- -- ============================================================
-- -- STRK: Production Setup
-- -- ============================================================
-- -- '447446933210' - Rh
-- -- '447919202938' - Bl
-- -- '447448440754' - lb

-- DO $$
-- BEGIN
--     UPDATE restaurant_master
--     SET admins = ARRAY['447446933210', '447919202938', '447448440754'],
--         rest_stale_active_threads_minutes = 10,
--         city = 'Orpington',
--         service_hours_json = '{
--             "mon": [["11:30", "14:00"], ["16:00", "23:00"]],
--             "tue": [["11:30", "14:00"], ["16:00", "23:00"]],
--             "wed": [["11:30", "14:00"], ["16:00", "23:00"]],
--             "thu": [["11:30", "14:00"], ["16:00", "23:00"]],
--             "fri": [["11:30", "14:00"], ["16:00", "24:00"]],
--             "sat": [["11:30", "14:00"], ["16:00", "24:00"]],
--             "sun": [["11:30", "14:00"], ["16:00", "23:00"]]
--         }'::jsonb
--     WHERE rest_ref = 'STRK';

--     DELETE FROM strk_menu
--     WHERE title = 'TEST3101';

--     UPDATE rider_master
--     SET is_in_shift = true,
--         town = 'Orpington',
--         vehicle_type = 'bicycle'
--     where rider_name in ('lohith', 'lohithNwg');

--     -- Cache reset call.
--     PERFORM ordelo_post('ORDELO_APP_URL', '/internal/cache/reset');

-- END;
-- $$;
