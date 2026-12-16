-- Last Phase B step; requires explicit owner approval and prior application of the new SQL.
BEGIN;
DROP TRIGGER IF EXISTS restaurant_mode_tester_changed ON public.restaurant_admin;
DROP FUNCTION IF EXISTS public.restaurant_mode_tester_changed_fn();
DROP FUNCTION IF EXISTS public.admin_set_tester(text, boolean, text);
DROP FUNCTION IF EXISTS public.restaurant_set_mode(text, text, jsonb, text);
DO $$
DECLARE
    v_attnum smallint;
BEGIN
    SELECT attnum INTO v_attnum FROM pg_attribute WHERE attrelid = 'public.restaurant_admin'::regclass
      AND attname = 'is_tester' AND NOT attisdropped;
    IF v_attnum IS NOT NULL AND EXISTS (
        SELECT 1 FROM pg_depend d
        WHERE d.refclassid = 'pg_class'::regclass AND d.refobjid = 'public.restaurant_admin'::regclass
          AND d.refobjsubid = v_attnum AND d.classid IN ('pg_proc'::regclass, 'pg_rewrite'::regclass)
    ) THEN
        RAISE EXCEPTION 'A view or function still depends on restaurant_admin.is_tester';
    END IF;
    IF v_attnum IS NOT NULL AND EXISTS (
        SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public' AND p.prokind = 'f' AND p.prosrc ILIKE '%is_tester%'
          AND p.proname NOT IN ('admin_memberships', 'admin_roster_status')
    ) THEN
        RAISE EXCEPTION 'Review remaining public function references to is_tester before dropping the column';
    END IF;
END;
$$;
ALTER TABLE public.restaurant_admin DROP COLUMN IF EXISTS is_tester;
NOTIFY pgrst, 'reload schema';
SELECT NOT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'public.restaurant_admin'::regclass
                   AND attname = 'is_tester' AND NOT attisdropped) AS column_removed;
COMMIT;
