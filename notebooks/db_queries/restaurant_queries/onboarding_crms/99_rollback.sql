-- Worked example: CRMS is already live. Primary stop, subject to approval:
-- python -m ordelo_env plan --to closed CRMS
-- python -m ordelo_env apply --to closed CRMS
SELECT rest_ref, mode FROM public.restaurant_master WHERE rest_ref = 'CRMS';
-- Destructive removal needs explicit approval. Check orders, customer maps and web sessions
-- before considering removal of config, menu or restaurant records.
