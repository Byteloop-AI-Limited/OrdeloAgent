-- Primary stop, subject to approval:
-- python -m ordelo_env plan --to closed CHAI
-- python -m ordelo_env apply --to closed CHAI
SELECT rest_ref, mode FROM public.restaurant_master WHERE rest_ref = 'CHAI';
-- Do not delete menu, restaurant, memberships, config or orders without approval.
