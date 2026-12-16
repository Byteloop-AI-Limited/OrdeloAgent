-- Run after the new restaurant_mode.sql; assert the projection and both retained API keys.
BEGIN;
SELECT public.restaurant_mode_project(rest_ref, 'admins') FROM public.restaurant_master WHERE mode = 'test';
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.restaurant_master r WHERE r.mode = 'test' AND r.admins IS DISTINCT FROM
               ARRAY (SELECT t.phone FROM public.restaurant_tester_membership t
                      WHERE t.rest_ref = r.rest_ref AND t.removed_at IS NULL ORDER BY t.added_at, t.id)) THEN
        RAISE EXCEPTION 'Tester roster projection mismatch';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.restaurant_master WHERE rest_ref = 'STRK') OR
       public.admin_memberships('STRK') ->> 'result' IS DISTINCT FROM 'ok' OR
       jsonb_typeof(public.admin_roster_status('STRK')) IS DISTINCT FROM 'array' OR
       jsonb_typeof(public.admin_memberships('STRK') -> 'members') IS DISTINCT FROM 'array' THEN
        RAISE EXCEPTION 'STRK roster APIs are unavailable';
    END IF;
    IF EXISTS (SELECT 1 FROM jsonb_array_elements(public.admin_roster_status('STRK')) x
               WHERE (x ->> 'is_tester')::boolean IS DISTINCT FROM EXISTS (
                   SELECT 1 FROM public.restaurant_tester_membership t WHERE t.rest_ref = 'STRK'
                   AND t.phone = x ->> 'phone' AND t.removed_at IS NULL)) OR
       EXISTS (SELECT 1 FROM jsonb_array_elements(public.admin_memberships('STRK') -> 'members') x
               WHERE (x ->> 'is_tester')::boolean IS DISTINCT FROM EXISTS (
                   SELECT 1 FROM public.restaurant_tester_membership t WHERE t.rest_ref = 'STRK'
                   AND t.phone = x ->> 'phone' AND t.removed_at IS NULL)) THEN
        RAISE EXCEPTION 'STRK tester API mismatch';
    END IF;
END;
$$;
SELECT rest_ref, mode, admins FROM public.restaurant_master WHERE mode = 'test';
COMMIT;
