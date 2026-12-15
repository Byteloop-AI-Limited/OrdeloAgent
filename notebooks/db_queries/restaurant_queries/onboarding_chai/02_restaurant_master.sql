-- Single initial insert; admins = STRK's current admins (the 3 global testers, STRK being in test mode), per owner D3.
-- Run preflight and require exactly three testers before applying.
INSERT INTO public.restaurant_master
(rest_ref,rest_id,rest_name,rest_email,public_phone,house_number,street_name,city,postcode,lat,lon,admins,
 service_hours_json,delivery_order_cutoff_minutes,takeaway_order_cutoff_minutes,collection_commission,
 auto_accept,rest_stale_active_threads_minutes,restaurant_start_time,restaurant_end_time)
SELECT 'CHAI','CHAI01','The Chai Place','hello@thechaiplace.uk','01689497910','190','High Street','Orpington','BR6 0JW',
 51.377483587715574,0.10017412883614174,
 (SELECT admins FROM public.restaurant_master WHERE rest_ref = 'STRK'),
 '{"mon":[],"tue":[["10:00","21:00"]],"wed":[["10:00","21:00"]],"thu":[["10:00","21:00"]],"fri":[["10:00","22:00"]],"sat":[["10:00","22:00"]],"sun":[["10:00","22:00"]]}'::jsonb,
 15,15,0.1,false,10,10,22
WHERE (SELECT count(*) FROM public.restaurant_admin WHERE is_tester) = 3
  AND EXISTS (SELECT 1 FROM public.ordelo_config WHERE config_key='CHAI_WEB_ORDERING_PAUSED' AND config_value='true')
RETURNING rest_ref,rest_id,mode,city,service_hours_json;
SELECT rest_ref,mode,city,regular_city,cardinality(admins) AS admin_count,service_hours_json,regular_hours_json
FROM public.restaurant_master WHERE rest_ref='CHAI';
