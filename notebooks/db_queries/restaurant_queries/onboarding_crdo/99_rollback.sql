-- Worked example: CRDO is already live. Primary stop, subject to approval:
-- python -m ordelo_env plan --to closed CRDO
-- python -m ordelo_env apply --to closed CRDO
SELECT rest_ref, mode FROM public.restaurant_master WHERE rest_ref = 'CRDO';
-- Destructive removal needs explicit approval. Check orders, customer maps, web sessions
-- and invites before considering removal of config, menu or restaurant records.
