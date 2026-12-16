-- Single initial insert in mode 'closed' (the column default is 'live', so mode is always set here).
-- admins = CHAI's REAL admin phones: the trigger makes them regular memberships. Do not insert the tester pool.
-- Replace the placeholder before running; the WHERE clause refuses the placeholder and any invalid phone.
-- Closed takes no orders on any channel. 03_test_mode.sql then switches to test once chai_menu exists.
INSERT INTO public.restaurant_master
(rest_ref,rest_id,rest_name,rest_email,public_phone,house_number,street_name,city,postcode,lat,lon,admins,
 service_hours_json,delivery_order_cutoff_minutes,takeaway_order_cutoff_minutes,collection_commission,
 auto_accept,rest_stale_active_threads_minutes,restaurant_start_time,restaurant_end_time,mode)
SELECT 'CHAI','CHAI01','The Chai Place','hello@thechaiplace.uk','01689497910','190','High Street','Orpington','BR6 0JW',
 51.377483587715574,0.10017412883614174,
 a.admins,
 '{"mon":[],"tue":[["10:00","21:00"]],"wed":[["10:00","21:00"]],"thu":[["10:00","21:00"]],"fri":[["10:00","22:00"]],"sat":[["10:00","22:00"]],"sun":[["10:00","22:00"]]}'::jsonb,
 15,15,0.1,false,10,10,22,'closed'
FROM (SELECT ARRAY['<REAL_ADMIN_PHONE>']::text[] AS admins) AS a
WHERE NOT EXISTS (SELECT 1 FROM public.restaurant_master WHERE rest_ref='CHAI')
  AND cardinality(a.admins) > 0
  AND NOT EXISTS (SELECT 1 FROM unnest(a.admins) AS p(phone) WHERE public.admin_phone_digits(p.phone) IS NULL)
RETURNING rest_ref,rest_id,mode,city,service_hours_json;
SELECT rest_ref,mode,city,regular_city,cardinality(admins) AS admin_count,service_hours_json,regular_hours_json
FROM public.restaurant_master WHERE rest_ref='CHAI';
