-- RETIRED 12 Dec 2026: restaurant mode (ADR 0023) replaced this file; use `python -m ordelo_env` (see docs/local-testing-runbook.md). Direct UPDATEs of admins, service_hours_json and city are refused by the database.

-- -- ============================================================
-- -- Ordelo: Verification Queries
-- -- ============================================================


-- select * from ordelo_config where config_key like '%_APP_URL';

-- select * from rider_master where rider_name = 'Lohith';
-- -- ============================================================
-- -- Ordelo: Test Setup
-- -- ============================================================


-- update rider_master
-- set is_in_shift = true,
--     town = 'dummy',
--     vehicle_type = 'bicycle'
-- where rider_name = 'Lohith';

-- update ordelo_config set config_value = 'https://rider-agent-test.ordelo.app' where config_key = 'ORDELO_APP_URL';

-- -- ============================================================
-- -- Ordelo: Production Setup
-- -- ============================================================

-- update rider_master
-- set is_in_shift = true,
--     town = 'Salisbury',
--     vehicle_type = 'bicycle'
-- where rider_name = 'Lohith';

-- update ordelo_config set config_value = 'https://rider-agent.ordelo.app' where config_key = 'ORDELO_APP_URL';
