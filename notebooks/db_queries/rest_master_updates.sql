select admins, * from restaurant_master where rest_ref='ELAS';
select admins, * from restaurant_master where rest_ref='CHKS';
select admins, * from restaurant_master where rest_ref='SFCS';
select admins, * from restaurant_master where rest_ref='BNAT';
select admins, * from restaurant_master where rest_ref='STRK';

select admins,* from restaurant_master where rest_ref='ELAS';
select admins,* from restaurant_master where rest_ref='SFCS';

select init_delivery('447448440754', 'WREN-AEHO-21');
select * from thread;

-- Adding collection_commission columns to restaurant_master table
ALTER TABLE restaurant_master ADD COLUMN collection_commission DOUBLE PRECISION NULL;
update restaurant_master set collection_commission = 0.04 where rest_ref = 'SFCS';
update restaurant_master set collection_commission = 0.05 where rest_ref = 'BNAT';
-- update restaurant_master set city='Orpington' where rest_ref='WREN';

-- Test Setup - ELAS
-- Direct roster UPDATEs are refused. Use the sys-admin editor or membership RPCs instead.
-- update restaurant_master
-- set admins=Array['dummy'],
--     rest_stale_active_threads_minutes=10,
--     restaurant_start_time=17,
--     restaurant_end_time=21.30,
--     city='dummy'
-- where rest_ref in ('INDI');

-- Test Setup - SFCS
-- RETIRED 12 Dec 2026: direct UPDATEs of admins and service_hours_json are refused (ADR 0023).
-- Use python -m ordelo_env apply --to test <REF> or sysadmin_restaurant_save; see docs/restaurant-mode.md.
-- update restaurant_master 
-- set admins=Array['447919202938'],
-- set admins=Array['447448440754'],
--     rest_stale_active_threads_minutes=10,
--     service_hours_json = '{
--   "mon": [["16:00", "24:00"]],
--   "tue": [["16:00", "24:00"]],
--   "wed": [["16:00", "24:00"]],
--   "thu": [["16:00", "24:00"]],
--   "fri": [["16:00", "24:00"]],
--   "sat": [["16:00", "25:00"]],
--   "sun": [["16:00", "25:00"]]
-- }'::jsonb
-- where rest_ref = 'SFCS';

select * from restaurant_master;
select * from restaurant_master where rest_ref='ELAS';
restaurant_master
-- Direct roster UPDATEs are refused. Use the sys-admin editor or membership RPCs instead.
-- update restaurant_master
-- set admins=Array['447448440754','447446933210', '447919202938'] where rest_ref='ELAS';

-- ELAS lat=51.0726635283769, lon=-1.79717268758398
-- WREN lat=51.3601711280004, lon=0.0907554051501591
update restaurant_master set lat = 51.0726635283769, lon = -1.79717268758398 
 where rest_ref = 'ELAS';
update restaurant_master set lat = 51.3601711280004, lon = 0.0907554051501591
 where rest_ref = 'ELAS';

INSERT INTO restaurant_master (
  admins,
  rest_ref,
  rest_id,
  rest_name,
  rest_email,
  house_number,
  building_name,
  street_name,
  city,
  postcode,
  lat,
  lon,
  dt,
  dtts,
  rest_stale_active_threads_minutes,
  restaurant_start_time,
  restaurant_end_time
)
VALUES (
  ARRAY['447919202938'],
  'CHKS',
  '447914841234',
  'Wings and Things',
  NULL,
  'Mill Stream Approach',
  NULL,
  'Castle St',
  'Salisbury',
  'SP1 3TA',
  51.0726635283769,
  -1.79717268758398,
  '2025-10-17',
  '2025-10-17 20:45:29.547521+00',
  10,
  11,
  21.3
);

INSERT INTO restaurant_master (
  admins,
  rest_ref,
  rest_id,
  rest_name,
  rest_email,
  house_number,
  building_name,
  street_name,
  city,
  postcode,
  lat,
  lon,
  dt,
  dtts,
  rest_stale_active_threads_minutes,
  restaurant_start_time,
  restaurant_end_time
)
VALUES (
  ARRAY['447919202938'],
  'SFCS',
  '447448441234',
  'Southern Fried Chicken',
  'info@sfc-salisbury.co.uk',
  '66',
  NULL,
  'Castle Street',
  'Salisbury',
  'SP1 3TS',
  51.07176126077215, 
  -1.79609677126815,
  '2026-03-09',
  '2026-03-09 20:40:29.547521+00',
  10,
  11,
  21.3
);