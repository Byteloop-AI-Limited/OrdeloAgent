-- Once launch is approved, run:
-- python -m ordelo_env plan --to live CHAI
-- python -m ordelo_env apply --to live CHAI
SELECT rest_ref, mode FROM public.restaurant_master WHERE rest_ref = 'CHAI';
