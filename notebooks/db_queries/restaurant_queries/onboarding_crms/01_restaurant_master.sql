-- =============================================================================
-- CRMS onboarding · 01 · first restaurant_master INSERT
-- First INSERT only: seeds regular hours, regular city and admin memberships.
-- New restaurants are inserted in mode 'closed' (the column default is 'live'). Once the menu exists,
-- 03_prod_test_enable.sql switches closed to test (adds TEST3100).
-- Do not re-run this upsert for an existing restaurant: changing admins, service_hours_json
-- or city in ON CONFLICT DO UPDATE is refused. Use admin_membership_add/remove and
-- the settings writers (or the sys-admin editor) instead.
-- Web ordering also needs the backend RESTAURANTS registry deployed, and the storefront lists CRMS only
-- once its frontend entry has towns.
-- =============================================================================
BEGIN;

INSERT INTO public.restaurant_master (
  rest_ref, rest_id, rest_name, rest_email, admins,
  house_number, building_name, street_name, city, postcode, lat, lon,
  rest_stale_active_threads_minutes,
  restaurant_start_time, restaurant_end_time,           -- legacy WhatsApp columns (h.mm floats)
  service_hours_json,                                    -- what the web path actually enforces
  delivery_order_cutoff_minutes, takeaway_order_cutoff_minutes,
  collection_commission, auto_accept, mode
)
VALUES (
  'CRMS',
  '447595246457',
  'Creams Orpington',
  'admin@byteloop.ai',
  ARRAY['447448440754'],          -- Initial regular member; change through membership RPCs before launch
  'Unit 75 & 77',
  'The Walnuts Shopping Centre',
  'High St.',
  'Orpington',
  'BR6 0TW',
  51.37657021668398,
  0.1010799851892783,
  10,
  11,
  23.59,                          -- legacy column, not read by the web path. 23.59 keeps the 0-24 h.mm convention
  '{
    "mon": [["11:00", "24:00"]],
    "tue": [["11:00", "24:00"]],
    "wed": [["11:00", "24:00"]],
    "thu": [["11:00", "24:00"]],
    "fri": [["11:00", "24:00"]],
    "sat": [["11:00", "24:00"]],
    "sun": [["11:00", "24:00"]]
  }'::jsonb,                      -- 11am to midnight. With the 15-minute cutoff the last web order is 23:45
  15,
  15,
  0.10,                           -- 10% collection commission
  FALSE,                          -- manual Accept/Decline by the admins over Ordelo WhatsApp
  'closed'                        -- never live on insert; 03 switches closed to test
)
ON CONFLICT (rest_ref) DO UPDATE
SET rest_id                           = EXCLUDED.rest_id,
    rest_name                         = EXCLUDED.rest_name,
    rest_email                        = EXCLUDED.rest_email,
    admins                            = EXCLUDED.admins,
    house_number                      = EXCLUDED.house_number,
    building_name                     = EXCLUDED.building_name,
    street_name                       = EXCLUDED.street_name,
    city                              = EXCLUDED.city,
    postcode                          = EXCLUDED.postcode,
    lat                               = EXCLUDED.lat,
    lon                               = EXCLUDED.lon,
    rest_stale_active_threads_minutes = EXCLUDED.rest_stale_active_threads_minutes,
    restaurant_start_time             = EXCLUDED.restaurant_start_time,
    restaurant_end_time               = EXCLUDED.restaurant_end_time,
    service_hours_json                = EXCLUDED.service_hours_json,
    delivery_order_cutoff_minutes     = EXCLUDED.delivery_order_cutoff_minutes,
    takeaway_order_cutoff_minutes     = EXCLUDED.takeaway_order_cutoff_minutes,
    collection_commission             = EXCLUDED.collection_commission,
    auto_accept                       = EXCLUDED.auto_accept;

-- Verify before COMMIT: expect exactly 1 row with the values above.
SELECT rest_ref, rest_id, rest_name, admins, city, postcode, lat, lon, auto_accept,
       service_hours_json, delivery_order_cutoff_minutes, takeaway_order_cutoff_minutes,
       collection_commission
FROM public.restaurant_master WHERE rest_ref = 'CRMS';

COMMIT;   -- change to ROLLBACK for a dry run
