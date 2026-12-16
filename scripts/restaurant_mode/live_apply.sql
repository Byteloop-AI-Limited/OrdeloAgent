-- Superseded 2026-12-16; do not re-run after is_tester is dropped.
-- G4, conductor only: psql "$DB_URI" -v ON_ERROR_STOP=1 -X -f scripts/restaurant_mode/live_apply.sql
-- Take a fresh read-only snapshot and coordinate the settings maintenance window first. Output is private.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL statement_timeout = '60s';
SET LOCAL lock_timeout = '10s';

-- Keep the checked baseline stable from snapshot through commit.
LOCK TABLE public.restaurant_master, public.restaurant_admin IN ACCESS EXCLUSIVE MODE;
LOCK TABLE public.t_invites IN SHARE MODE;
CREATE TEMP TABLE mode_before_restaurants ON COMMIT DROP AS
SELECT rest_ref, admins, service_hours_json, city FROM public.restaurant_master;
CREATE TEMP TABLE mode_before_admins ON COMMIT DROP AS
SELECT phone, to_jsonb(a) - 'name' - 'is_tester' AS legacy FROM public.restaurant_admin a;
CREATE TEMP TABLE mode_before_functions ON COMMIT DROP AS
SELECT p.oid FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace;

-- A1–A3 owner files in tests/sql/conftest.py MIGRATION_FILES order.
\ir ../../ordelo_datamodels/core/restaurant_master.sql
\ir ../../ordelo_datamodels/restaurant_admin/admin_roster.sql
\ir ../../ordelo_datamodels/restaurant_admin/admin_membership.sql
\ir ../../ordelo_datamodels/restaurant_admin/restaurant_order_decision.sql
\ir ../../ordelo_datamodels/restaurant_admin/restaurant_settings.sql
\ir ../../ordelo_datamodels/restaurant_admin/restaurant_service_hours.sql
\ir ../../ordelo_datamodels/ordering/order_intake_guard.sql
\ir ../../ordelo_datamodels/ordering/create_food_order_with_items.sql
\ir ../../ordelo_datamodels/restaurant_admin/restaurant_mode.sql
\ir ../../ordelo_datamodels/migrations/restaurant_mode_p1.sql

DO $verify$
DECLARE
    v_ref text;
    v_function regprocedure;
    v_testers constant text[] := ARRAY['447446933210', '447448440754', '447919202938'];
    v_test_hours jsonb;
    v_strk_hours jsonb;
    v_crdo_hours jsonb;
BEGIN
    SELECT jsonb_object_agg(day, '[ ["00:00", "24:00"] ]'::jsonb),
        jsonb_object_agg(day, jsonb_build_array(jsonb_build_array('11:30', '14:00'),
            jsonb_build_array('16:00', CASE WHEN day IN ('fri', 'sat') THEN '24:00' ELSE '23:00' END))),
        jsonb_object_agg(day, jsonb_build_array(jsonb_build_array(
            CASE WHEN day IN ('sat', 'sun') THEN '09:00' ELSE '10:00' END, '22:00')))
    INTO v_test_hours, v_strk_hours, v_crdo_hours
    FROM unnest(ARRAY['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']) AS days (day);

    SELECT coalesce(b.rest_ref, r.rest_ref) INTO v_ref
    FROM pg_temp.mode_before_restaurants b FULL JOIN public.restaurant_master r USING (rest_ref)
    WHERE b.rest_ref IS NULL OR r.rest_ref IS NULL OR r.mode_since IS NULL
        OR (r.rest_ref NOT IN ('STRK', 'CRDO', 'INDI') AND
            (r.mode, r.admins, r.service_hours_json, r.city, r.regular_hours_json, r.regular_city) IS DISTINCT FROM
            ('live'::text, b.admins, b.service_hours_json, b.city, b.service_hours_json, b.city))
    LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION 'G4: live values or restaurant census changed for %', v_ref;
    END IF;

    IF ARRAY(SELECT phone FROM public.restaurant_admin WHERE is_tester ORDER BY phone) IS DISTINCT FROM v_testers THEN
        RAISE EXCEPTION 'G4: global tester pool does not match first fill';
    END IF;
    SELECT e.rest_ref INTO v_ref
    FROM (VALUES ('STRK', 'Orpington', v_strk_hours, ARRAY['447448440754']),
                 ('CRDO', 'Orpington', v_crdo_hours, ARRAY['447448440754']), -- ADR 0023 §7 takes precedence over P18
                 ('INDI', 'dummy', '{}'::jsonb, ARRAY[]::text[])) AS e (rest_ref, city, hours, members)
    LEFT JOIN public.restaurant_master r USING (rest_ref)
    WHERE (r.mode, r.admins, r.service_hours_json, r.city::text, r.regular_city, r.regular_hours_json) IS DISTINCT FROM
          ('test'::text, v_testers, v_test_hours, 'dummy'::text, e.city, e.hours)
        OR ARRAY(SELECT m.phone FROM public.restaurant_admin_membership m
                 WHERE m.rest_ref = e.rest_ref AND m.removed_at IS NULL ORDER BY m.ord) IS DISTINCT FROM e.members
    LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION 'G4: test mode projection, regular place or membership mismatch for %', v_ref;
    END IF;

    SELECT b.rest_ref INTO v_ref
    FROM pg_temp.mode_before_restaurants b
    JOIN public.restaurant_master r USING (rest_ref)
    WHERE r.mode = 'live' AND (
        SELECT count(*) FROM public.restaurant_admin_membership m
        WHERE m.rest_ref = b.rest_ref AND m.removed_at IS NULL
    ) <> (SELECT count(DISTINCT public.admin_phone_digits(raw)) FROM unnest(b.admins) AS a (raw))
    LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION 'G4: wrong live membership count for %', v_ref;
    END IF;

    IF EXISTS (
        SELECT 1 FROM pg_temp.mode_before_admins b LEFT JOIN public.restaurant_admin a USING (phone)
        WHERE a.phone IS NULL OR to_jsonb(a) - 'name' - 'is_tester' IS DISTINCT FROM b.legacy
    ) THEN
        RAISE EXCEPTION 'G4: a pre-existing administrator disappeared or its legacy fields changed';
    END IF;

    IF EXISTS (
        SELECT 1 FROM (VALUES
            ('public.restaurant_master'::regclass, 'restaurant_mode_master_before'),
            ('public.restaurant_master'::regclass, 'restaurant_mode_master_seed'),
            ('public.restaurant_master'::regclass, 'restaurant_mode_queue_reset'),
            ('public.restaurant_admin_membership'::regclass, 'restaurant_mode_membership_changed'),
            ('public.restaurant_admin'::regclass, 'restaurant_mode_tester_changed')
        ) AS expected (relid, trigger_name)
        WHERE NOT EXISTS (SELECT 1 FROM pg_trigger t WHERE t.tgrelid = expected.relid
            AND t.tgname = expected.trigger_name AND t.tgenabled IN ('O', 'A') AND NOT t.tgisinternal)
    ) THEN
        RAISE EXCEPTION 'G4: a required restaurant mode trigger is missing or inactive';
    END IF;

    SELECT p.oid::regprocedure INTO v_function
    FROM pg_proc p LEFT JOIN pg_temp.mode_before_functions b USING (oid)
    WHERE p.pronamespace = 'public'::regnamespace
        AND (b.oid IS NULL OR p.proname ~ '^(restaurant_mode_|admin_membership|admin_set_(name|tester)$)'
             OR p.proname IN ('restaurant_set_mode', 'sysadmin_restaurant_save'))
        AND (has_function_privilege('anon', p.oid, 'EXECUTE')
             OR has_function_privilege('authenticated', p.oid, 'EXECUTE'))
    LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION 'G4: anon/authenticated can execute %', v_function;
    END IF;
END;
$verify$;

SAVEPOINT probe_admins_guard;
DO $probe$
BEGIN
    BEGIN
        -- Test an actual change: the owner trigger checks IS DISTINCT FROM.
        UPDATE public.restaurant_master SET admins = array_append(admins, 'G4 guard probe') WHERE rest_ref = 'STRK'; -- This direct UPDATE is refused by the trigger; the probe asserts that contract.
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM LIKE 'restaurant_master.admins is derived;%' THEN
            RETURN;
        END IF;
        RAISE;
    END;
    RAISE EXCEPTION 'G4: direct admins UPDATE was not refused';
END;
$probe$;
ROLLBACK TO SAVEPOINT probe_admins_guard;
RELEASE SAVEPOINT probe_admins_guard;
COMMIT;
