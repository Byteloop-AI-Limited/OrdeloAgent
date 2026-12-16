-- Worked example: CRMS is already live. Review test results, regular admin memberships,
-- the live confirmation timeout and payment mapping before launch. Live refuses no_members.
-- Obtain approval before changing mode.
-- python -m ordelo_env plan --to live CRMS
-- python -m ordelo_env apply --to live CRMS
SELECT rest_ref, mode FROM public.restaurant_master WHERE rest_ref = 'CRMS';
