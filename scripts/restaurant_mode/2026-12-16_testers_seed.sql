-- Seed one active tester per restaurant; no projections before the new mode SQL is installed.
BEGIN;
SELECT pg_advisory_xact_lock(hashtextextended('ordelo.restaurant_mode_testers', 0));
INSERT INTO public.restaurant_admin (phone) VALUES ('447448440754') ON CONFLICT (phone) DO NOTHING;
INSERT INTO public.restaurant_tester_membership (rest_ref, phone, added_by)
SELECT rest_ref, '447448440754', 'migration:2026-12-16' FROM public.restaurant_master
ON CONFLICT (rest_ref, phone) WHERE removed_at IS NULL DO NOTHING;
SELECT rest_ref, phone FROM public.restaurant_tester_membership WHERE removed_at IS NULL ORDER BY rest_ref, added_at, id;
COMMIT;
