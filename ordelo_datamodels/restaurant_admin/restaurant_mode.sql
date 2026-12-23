-- =============================================================================================
-- ordelo_datamodels/restaurant_admin/restaurant_mode.sql
-- Project the restaurant mode into the current roster, service hours and city.
-- =============================================================================================
-- LIVE CHECK    applied to live 2026-12-23 (environment portal phase 1: new and changed functions only; bodies match this file)
-- OBJECTS       fn     restaurant_mode_hours(p_mode text, p_regular jsonb) -> jsonb
--                   Resolve the current hours for one mode.
--               fn     restaurant_mode_apply_projection(p_rest_ref text, p_what text, p_mode text) -> void
--                   Internal guarded projection; optionally write a new mode with its derived values.
--               fn     restaurant_mode_project(p_rest_ref text, p_what text) -> void
--                   Reproject admins, place (hours/city), or all.
--               fn     restaurant_mode_master_before_fn() -> trigger
--                   Seed regular values on INSERT; reject direct derived writes on UPDATE.
--               fn     restaurant_mode_master_seed_fn() -> trigger
--                   Seed regular memberships from the INSERT roster, then project all values.
--               fn     restaurant_mode_membership_changed_fn() -> trigger
--                   Project admins after a membership write.
--               fn     restaurant_mode_tester_membership_changed_fn() -> trigger
--                   Project affected admins after tester membership changes.
--               fn     restaurant_mode_queue_reset_fn() -> trigger
--                   Queue cache resets when a projected value changes.
--               trg    restaurant_mode_master_before on restaurant_master
--                   BEFORE INSERT OR UPDATE: seed regular values or protect derived values.
--               trg    restaurant_mode_master_seed on restaurant_master
--                   AFTER INSERT: seed regular memberships and project all values.
--               trg    restaurant_mode_membership_changed on restaurant_admin_membership
--                   AFTER INSERT OR UPDATE OR DELETE: project admins.
--               trg    restaurant_mode_tester_membership_changed on restaurant_tester_membership
--                   AFTER INSERT OR UPDATE OR DELETE: project affected admins.
--               trg    restaurant_mode_queue_reset on restaurant_master
--                   AFTER UPDATE: queue cache resets on an actual derived change.
--               fn     restaurant_mode_test_item() -> jsonb
--                   Canonical TEST3100 values for mode switches and the one-off normalisation script.
--               fn     restaurant_set_mode(p_rest_ref text, p_mode text, p_by text DEFAULT NULL) -> jsonb
--                   Change mode atomically with menu and rider setup.
--               fn     restaurant_mode_pool_state() -> text
--                   How the shared test rider pool fares in restaurant_set_mode's checks: ok | bad_pool | missing_riders.
--               fn     restaurant_mode_options() -> jsonb
--                   Every restaurant with its mode, member and tester counts, menu flag and the reasons each switch is refused.
--               fn     restaurant_mode_basket_has_test_item(p_items jsonb) -> boolean
--                   Check for any item whose product_name is exactly TEST3100.
--               fn     restaurant_mode_intake(p_rest_ref text, p_items jsonb) -> text
--                   Allow or refuse a new order according to the current mode.
-- REQUIRES      core/restaurant_master.sql, core/rider_master.sql, restaurant_admin/admin_roster.sql,
--               restaurant_admin/tester_membership.sql, restaurant_admin/admin_membership.sql,
--               ordering/menu_item_visibility.sql (restaurant_menu_table), ordelo_config and pg_net.
-- HOW TO RUN    Apply after REQUIRES, before deploying callers. Safe to re-run. Existing rows were filled once by
--               migrations/restaurant_mode_p1.sql (history); new restaurants are seeded by the INSERT triggers.
-- SIDE EFFECTS  INSERT seeds regular memberships; mode switch upserts the normalised TEST3100 item and may update riders;
--               projections may queue cache resets. restaurant_mode_test_item() owns the shared canonical values.
--               test_riders in ordelo_config stores the shared JSON list of rider IDs and optional return vehicles.
-- HOW IT FITS   Existing readers still use admins, service_hours_json and city; membership and mode now determine their values.
-- LIFECYCLE     Mode switch: ok | same_mode | no_members | no_testers | not_found | bad_mode | no_regular_city | bad_riders.
--               Intake: ok | mode_closed | test_only | mode_check_failed.
--               restaurant_mode_options (no result string, an array): per restaurant, test_blocked / live_blocked /
--               closed_blocked list the reasons restaurant_set_mode would refuse that target, in the order it checks them:
--               no_members | no_testers | bad_riders | no_regular_city, plus no_menu (set_mode raises an error for it).
--               The restaurant's own mode has an empty list (set_mode says same_mode).
-- CALLED BY     The five triggers above; order_intake_block and create_food_order_with_items;
--               ordelo/restaurant_mode.py: set_mode, called by ordelo_env/adapters/restaurant.py
--               (python -m ordelo_env apply --to live|test|closed <REF>).
--               restaurant_mode_options: ordelo_env/adapters/restaurant.py RestaurantClient.options (the switchboard and
--               GET /sys-admin/env in watomation/routers/sys_admin_env.py); restaurant_mode_pool_state: restaurant_mode_options.
-- PYTHON MODEL  ordelo/restaurant_mode.py (restaurant_set_mode wrapper); ordelo_env/adapters/restaurant.py (options).
-- SECURITY      No new public or authenticated RPCs; explicit service_role grants on callable entry points.
-- TESTS         tests/sql/test_restaurant_mode_sql.py, tests/sql/test_order_intake_guard_sql.py,
--               tests/sql/test_admin_dashboard_sql.py, tests/sql/test_admin_pauses_sql.py
-- GOTCHAS       Test-mode current edits last until the next mode change. Cache resets are queued after actual changes,
--               sent after commit, and queue errors never abort a write. p_by is reserved for the operator caller.
--               restaurant_mode_pool_state repeats restaurant_set_mode's rider-pool checks without the row locks, and
--               restaurant_mode_options repeats its block rules. Change them together; tests/sql/test_restaurant_mode_sql.py
--               compares them reason by reason.
-- SEE ALSO      docs/restaurant-mode.md (operator guide), docs/adr/0023-restaurant-mode-derives-roster-hours-and-city.md,
--               plans/restaurant-mode/PLAN.md
-- =============================================================================================

-- Resolve hours without carrying date overrides into test or closed mode.
CREATE OR REPLACE FUNCTION public.restaurant_mode_hours (p_mode text, p_regular jsonb)
    RETURNS jsonb
    LANGUAGE sql
    IMMUTABLE
    SET search_path = public, pg_temp
    AS $$
    SELECT CASE p_mode
        WHEN 'test' THEN '{"mon":[["00:00","24:00"]],"tue":[["00:00","24:00"]],"wed":[["00:00","24:00"]],"thu":[["00:00","24:00"]],"fri":[["00:00","24:00"]],"sat":[["00:00","24:00"]],"sun":[["00:00","24:00"]]}'::jsonb
        WHEN 'closed' THEN '{"mon":[],"tue":[],"wed":[],"thu":[],"fri":[],"sat":[],"sun":[]}'::jsonb
        ELSE p_regular
    END;
$$;

-- Serialize per restaurant before reading inputs, and scope the bypass to this UPDATE only.
-- This implementation is private to the owner; only restaurant_set_mode supplies p_mode.
CREATE OR REPLACE FUNCTION public.restaurant_mode_apply_projection (p_rest_ref text, p_what text, p_mode text)
    RETURNS void
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_rest restaurant_master%ROWTYPE;
    v_mode text;
    v_admins text[];
    v_hours jsonb;
    v_city text;
    v_guard text := current_setting('ordelo.restaurant_mode_projection', true);
BEGIN
    IF p_what IS NULL OR p_what NOT IN ('admins', 'place', 'all') THEN
        RAISE EXCEPTION 'Unknown restaurant projection scope: %', p_what;
    END IF;
    SELECT * INTO v_rest FROM restaurant_master WHERE rest_ref = p_rest_ref FOR UPDATE;
    IF NOT FOUND THEN
        RETURN;
    END IF;
    v_mode := coalesce(p_mode, v_rest.mode);
    v_admins := v_rest.admins;
    v_hours := v_rest.service_hours_json;
    v_city := v_rest.city;

    IF p_what IN ('admins', 'all') THEN
        IF v_mode = 'test' THEN
            v_admins := ARRAY (SELECT phone FROM restaurant_tester_membership
                               WHERE rest_ref = p_rest_ref AND removed_at IS NULL ORDER BY added_at, id);
        ELSE
            v_admins := ARRAY (SELECT phone FROM restaurant_admin_membership
                               WHERE rest_ref = p_rest_ref AND removed_at IS NULL ORDER BY ord, id);
        END IF;
    END IF;
    IF p_what IN ('place', 'all') THEN
        v_hours := restaurant_mode_hours (v_mode, v_rest.regular_hours_json);
        v_city := CASE WHEN v_mode = 'test' THEN 'dummy' ELSE v_rest.regular_city END;
    END IF;
    IF (v_mode, v_admins, v_hours, v_city) IS NOT DISTINCT FROM
        (v_rest.mode, v_rest.admins, v_rest.service_hours_json, v_rest.city) THEN
        RETURN;
    END IF;

    PERFORM set_config('ordelo.restaurant_mode_projection', 'on', true);
    UPDATE restaurant_master
    SET mode = v_mode,
        mode_since = CASE WHEN v_mode <> v_rest.mode THEN statement_timestamp() ELSE v_rest.mode_since END,
        admins = v_admins,
        service_hours_json = v_hours,
        city = v_city
    WHERE rest_ref = p_rest_ref;
    -- A failing UPDATE unwinds its enclosing subtransaction (and its SET LOCAL) automatically.
    PERFORM set_config('ordelo.restaurant_mode_projection', coalesce(v_guard, ''), true);
END;
$$;

-- Reproject only the requested columns without changing mode. Used by triggers and first fill.
CREATE OR REPLACE FUNCTION public.restaurant_mode_project (p_rest_ref text, p_what text)
    RETURNS void
    LANGUAGE sql
    SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
    SELECT public.restaurant_mode_apply_projection (p_rest_ref, p_what, NULL::text);
$$;

-- Seed saved place on INSERT. On UPDATE, permit only regular place writes outside the guard, and
-- project the changed value directly into NEW (no second UPDATE or recursive trigger).
CREATE OR REPLACE FUNCTION public.restaurant_mode_master_before_fn ()
    RETURNS trigger
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.mode = 'test' THEN
            -- Serialize with tester changes so a test restaurant cannot miss a concurrent flip.
            PERFORM pg_advisory_xact_lock(hashtextextended('ordelo.restaurant_mode_testers', 0));
        END IF;
        NEW.regular_hours_json := coalesce(NEW.regular_hours_json, NEW.service_hours_json);
        NEW.regular_city := coalesce(NEW.regular_city, NEW.city);
        RETURN NEW;
    END IF;
    IF current_setting('ordelo.restaurant_mode_projection', true) = 'on' THEN
        RETURN NEW;
    END IF;
    IF (NEW.mode, NEW.mode_since) IS DISTINCT FROM (OLD.mode, OLD.mode_since) THEN
        RAISE EXCEPTION 'restaurant_master.mode and mode_since are derived; use restaurant_set_mode';
    END IF;
    IF NEW.admins IS DISTINCT FROM OLD.admins THEN
        RAISE EXCEPTION 'restaurant_master.admins is derived; use admin_membership_add, admin_membership_remove or admin_membership_reorder';
    END IF;
    IF (NEW.service_hours_json, NEW.city) IS DISTINCT FROM (OLD.service_hours_json, OLD.city) THEN
        RAISE EXCEPTION 'restaurant_master.service_hours_json and city are derived; use sysadmin_restaurant_save or restaurant_setting_change';
    END IF;
    IF NEW.mode <> 'test' THEN
        IF NEW.regular_hours_json IS DISTINCT FROM OLD.regular_hours_json THEN
            NEW.service_hours_json := restaurant_mode_hours (NEW.mode, NEW.regular_hours_json);
        END IF;
        IF NEW.regular_city IS DISTINCT FROM OLD.regular_city THEN
            NEW.city := NEW.regular_city;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

-- Seed canonical, deduplicated phones in their original order. Existing person records (including
-- links/channels) are left alone. Provision memberships directly because NEW is not yet a regular roster.
CREATE OR REPLACE FUNCTION public.restaurant_mode_master_seed_fn ()
    RETURNS trigger
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_raw text;
    v_phone text;
    v_phones text[] := '{}';
BEGIN
    FOREACH v_raw IN ARRAY coalesce(NEW.admins, '{}'::text[]) LOOP
        v_phone := admin_phone_digits (v_raw);
        IF v_phone IS NULL THEN
            RAISE WARNING 'Skipping invalid admin phone in inserted roster for %', NEW.rest_ref;
        ELSIF NOT (v_phone = ANY (v_phones)) THEN
            v_phones := array_append(v_phones, v_phone);
        END IF;
    END LOOP;
    INSERT INTO restaurant_admin (phone)
    SELECT phone FROM unnest(v_phones) AS p (phone) ORDER BY phone
    ON CONFLICT (phone) DO NOTHING;
    INSERT INTO restaurant_admin_membership (rest_ref, phone, ord)
    SELECT NEW.rest_ref, phone, ord FROM unnest(v_phones) WITH ORDINALITY AS p (phone, ord);
    PERFORM restaurant_mode_project (NEW.rest_ref, 'all');
    RETURN NULL;
END;
$$;

-- A membership may be moved between restaurants by an operator; refresh both sides in that case.
CREATE OR REPLACE FUNCTION public.restaurant_mode_membership_changed_fn ()
    RETURNS trigger
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM restaurant_mode_project (OLD.rest_ref, 'admins');
    ELSE
        IF TG_OP = 'UPDATE' AND OLD.rest_ref IS DISTINCT FROM NEW.rest_ref THEN
            PERFORM restaurant_mode_project (OLD.rest_ref, 'admins');
        END IF;
        PERFORM restaurant_mode_project (NEW.rest_ref, 'admins');
    END IF;
    RETURN NULL;
END;
$$;

-- A tester membership change refreshes only the affected roster(s), never their hours or city.
CREATE OR REPLACE FUNCTION public.restaurant_mode_tester_membership_changed_fn ()
    RETURNS trigger
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM restaurant_mode_project (OLD.rest_ref, 'admins');
    ELSE
        IF TG_OP = 'UPDATE' AND OLD.rest_ref IS DISTINCT FROM NEW.rest_ref THEN
            PERFORM restaurant_mode_project (OLD.rest_ref, 'admins');
        END IF;
        PERFORM restaurant_mode_project (NEW.rest_ref, 'admins');
    END IF;
    RETURN NULL;
END;
$$;

-- pg_net records requests transactionally. A missing endpoint is skipped; queue errors are warnings.
CREATE OR REPLACE FUNCTION public.restaurant_mode_queue_reset_fn ()
    RETURNS trigger
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_base text;
BEGIN
    BEGIN
        SELECT rtrim(config_value, '/') INTO v_base FROM ordelo_config WHERE config_key = 'ORDELO_APP_URL';
        IF nullif(v_base, '') IS NOT NULL THEN
            PERFORM net.http_post (url := v_base || '/internal/cache/reset?rest_ref=' || NEW.rest_ref);
        END IF;
        SELECT rtrim(config_value, '/') INTO v_base FROM ordelo_config WHERE config_key = upper(NEW.rest_ref) || '_APP_URL';
        IF nullif(v_base, '') IS NOT NULL THEN
            PERFORM net.http_post (url := v_base || '/internal/cache/reset?scope=restaurant_master');
        END IF;
    EXCEPTION WHEN OTHERS THEN
        RAISE WARNING 'Could not queue restaurant cache resets for %: %', NEW.rest_ref, SQLERRM;
    END;
    RETURN NULL;
END;
$$;

-- Protect derived columns, and seed saved place on new restaurant rows.
DROP TRIGGER IF EXISTS restaurant_mode_master_before ON public.restaurant_master;
CREATE TRIGGER restaurant_mode_master_before BEFORE INSERT OR UPDATE ON public.restaurant_master
    FOR EACH ROW EXECUTE FUNCTION public.restaurant_mode_master_before_fn ();

-- Populate membership and derive the initial values after the FK target exists.
DROP TRIGGER IF EXISTS restaurant_mode_master_seed ON public.restaurant_master;
CREATE TRIGGER restaurant_mode_master_seed AFTER INSERT ON public.restaurant_master
    FOR EACH ROW EXECUTE FUNCTION public.restaurant_mode_master_seed_fn ();

-- Synchronize admins after regular membership changes.
DROP TRIGGER IF EXISTS restaurant_mode_membership_changed ON public.restaurant_admin_membership;
CREATE TRIGGER restaurant_mode_membership_changed AFTER INSERT OR UPDATE OR DELETE ON public.restaurant_admin_membership
    FOR EACH ROW EXECUTE FUNCTION public.restaurant_mode_membership_changed_fn ();

-- Retire the global flag trigger; synchronize only the affected tester memberships.
DROP TRIGGER IF EXISTS restaurant_mode_tester_changed ON public.restaurant_admin;
DROP FUNCTION IF EXISTS public.restaurant_mode_tester_changed_fn ();
DROP TRIGGER IF EXISTS restaurant_mode_tester_membership_changed ON public.restaurant_tester_membership;
CREATE TRIGGER restaurant_mode_tester_membership_changed AFTER INSERT OR UPDATE OR DELETE ON public.restaurant_tester_membership
    FOR EACH ROW EXECUTE FUNCTION public.restaurant_mode_tester_membership_changed_fn ();

-- Queue resets only when a value read by the caches actually changes.
DROP TRIGGER IF EXISTS restaurant_mode_queue_reset ON public.restaurant_master;
CREATE TRIGGER restaurant_mode_queue_reset AFTER UPDATE ON public.restaurant_master
    FOR EACH ROW WHEN ((NEW.admins, NEW.service_hours_json, NEW.city) IS DISTINCT FROM (OLD.admins, OLD.service_hours_json, OLD.city))
    EXECUTE FUNCTION public.restaurant_mode_queue_reset_fn ();

-- Canonical values shared by the switch and scripts/restaurant_mode/2026-12-16_test3100_normalise.sql.
CREATE OR REPLACE FUNCTION public.restaurant_mode_test_item ()
    RETURNS jsonb
    LANGUAGE sql
    IMMUTABLE
    SET search_path = public, pg_temp
    AS $$
    SELECT '{"title":"TEST3100","sku":"test_3100","description":"Test item","availability":"in stock","price":50.00,"discounted_price":null,"currency":"GBP","category":"Test","sub_category":null,"image_link":null,"addons":{}}'::jsonb;
$$;

-- Switch mode, project all current values, ensure the exact-title test item and move named riders atomically.
-- Return a result for expected validation failures; a database error aborts the entire switch.
DROP FUNCTION IF EXISTS public.restaurant_set_mode (text, text, jsonb, text);
CREATE OR REPLACE FUNCTION public.restaurant_set_mode (p_rest_ref text, p_mode text, p_by text DEFAULT NULL)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_rest restaurant_master%ROWTYPE;
    v_table regclass;
    v_item_exists boolean;
    v_generated_id boolean;
    v_columns text;
    v_item jsonb := restaurant_mode_test_item ();
    v_riders_locked int;
    v_shared_riders jsonb;
    v_move_riders boolean;
BEGIN
    IF p_mode IS NULL OR p_mode NOT IN ('live', 'test', 'closed') THEN
        RETURN jsonb_build_object('result', 'bad_mode');
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('ordelo.restaurant_mode_testers', 0));
    SELECT * INTO v_rest FROM restaurant_master WHERE rest_ref = p_rest_ref FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    IF p_mode = v_rest.mode THEN
        RETURN jsonb_build_object('result', 'same_mode');
    END IF;
    IF p_mode = 'live' AND NOT EXISTS (
        SELECT 1 FROM restaurant_admin_membership WHERE rest_ref = p_rest_ref AND removed_at IS NULL
    ) THEN
        RETURN jsonb_build_object('result', 'no_members');
    END IF;
    IF p_mode = 'test' AND NOT EXISTS (
        SELECT 1 FROM restaurant_tester_membership WHERE rest_ref = p_rest_ref AND removed_at IS NULL
    ) THEN
        RETURN jsonb_build_object('result', 'no_testers');
    END IF;
    v_move_riders := p_mode = 'test' OR v_rest.mode = 'test';
    IF v_move_riders THEN
        BEGIN
            SELECT config_value::jsonb INTO v_shared_riders
            FROM ordelo_config WHERE config_key = 'test_riders';
        EXCEPTION WHEN invalid_text_representation THEN
            RETURN jsonb_build_object('result', 'bad_riders');
        END;
        IF jsonb_typeof(v_shared_riders) IS DISTINCT FROM 'array' THEN
            RETURN jsonb_build_object('result', 'bad_riders');
        END IF;
        IF jsonb_array_length(v_shared_riders) = 0 OR EXISTS (
            SELECT 1 FROM jsonb_array_elements(v_shared_riders) AS r
            WHERE jsonb_typeof(r) <> 'object'
               OR jsonb_typeof(r -> 'rider_id') IS DISTINCT FROM 'string'
               OR (r ->> 'rider_id') !~ '^[0-9]{1,12}$'
               OR r ? 'town'
               OR (r ? 'vehicle_type' AND jsonb_typeof(r -> 'vehicle_type') NOT IN ('null', 'string'))
               OR (r ->> 'vehicle_type' IS NOT NULL AND (btrim(r ->> 'vehicle_type') = '' OR length(r ->> 'vehicle_type') > 15))
        ) OR jsonb_array_length(v_shared_riders) <> (
            SELECT count(DISTINCT r ->> 'rider_id') FROM jsonb_array_elements(v_shared_riders) AS r
        ) THEN
            RETURN jsonb_build_object('result', 'bad_riders');
        END IF;
        IF v_rest.mode = 'test' AND p_mode <> 'test'
            AND (v_rest.regular_city IS NULL OR lower(v_rest.regular_city) = 'dummy') THEN
            RETURN jsonb_build_object('result', 'no_regular_city');
        END IF;
        PERFORM rm.rider_id FROM rider_master rm JOIN jsonb_array_elements(v_shared_riders) AS r
          ON rm.rider_id = r ->> 'rider_id' ORDER BY rm.rider_id FOR UPDATE OF rm;
        GET DIAGNOSTICS v_riders_locked = ROW_COUNT;
        IF v_riders_locked <> jsonb_array_length(v_shared_riders) THEN
            RETURN jsonb_build_object('result', 'bad_riders');
        END IF;
    END IF;
    PERFORM restaurant_mode_apply_projection (p_rest_ref, 'all', p_mode);

    IF p_mode = 'test' THEN
        v_table := restaurant_menu_table (p_rest_ref);
        IF v_table IS NULL THEN
            RAISE EXCEPTION 'Missing menu table for restaurant %', p_rest_ref;
        END IF;
        -- Also prevents concurrent menu writers from inserting between the title check and insert.
        EXECUTE format('LOCK TABLE %s IN SHARE ROW EXCLUSIVE MODE', v_table);
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM %s WHERE title = $1)', v_table)
            INTO v_item_exists USING 'TEST3100';
        -- Menu shapes differ; only assign canonical columns actually present on this table.
        SELECT string_agg(format('%I', a.attname), ', ' ORDER BY a.attnum) INTO v_columns
        FROM pg_attribute a
        WHERE a.attrelid = v_table AND a.attnum > 0 AND NOT a.attisdropped AND v_item ? a.attname;
        IF v_item_exists THEN
            EXECUTE format('UPDATE %1$s SET (%2$s) = (SELECT %2$s FROM jsonb_populate_record(NULL::%1$s, $1)) WHERE title = $2',
                           v_table, v_columns) USING v_item, 'TEST3100';
        ELSE
            SELECT attidentity <> '' OR atthasdef INTO v_generated_id FROM pg_attribute
            WHERE attrelid = v_table AND attname = 'id' AND NOT attisdropped;
            IF v_generated_id THEN
                EXECUTE format('INSERT INTO %1$s (%2$s) SELECT %2$s FROM jsonb_populate_record(NULL::%1$s, $1)',
                               v_table, v_columns) USING v_item;
            ELSE
                EXECUTE format('INSERT INTO %1$s (id, %2$s) SELECT (SELECT coalesce(max(id), 0) + 1 FROM %1$s), %2$s FROM jsonb_populate_record(NULL::%1$s, $1)',
                               v_table, v_columns) USING v_item;
            END IF;
        END IF;

    END IF;
    IF v_move_riders AND p_mode = 'test' THEN
        UPDATE rider_master rm SET town = 'dummy', vehicle_type = 'car', is_in_shift = true
        FROM jsonb_array_elements(v_shared_riders) AS r WHERE rm.rider_id = r ->> 'rider_id';
    ELSIF v_move_riders THEN
        UPDATE rider_master rm SET town = v_rest.regular_city,
            vehicle_type = coalesce(r ->> 'vehicle_type', 'bicycle')
        FROM jsonb_array_elements(v_shared_riders) AS r WHERE rm.rider_id = r ->> 'rider_id';
    END IF;
    RETURN jsonb_build_object('result', 'ok');
END;
$$;

-- How the shared test rider pool would fare in restaurant_set_mode's bad_riders checks: 'ok', 'bad_pool' (not a JSON list of
-- unique, well-formed rider objects; set_mode checks this before the regular city) or 'missing_riders' (a listed rider is not
-- in rider_master; set_mode checks this after the regular city). Read-only copy of those checks (no row locks); the test that
-- compares restaurant_mode_options() with restaurant_set_mode() fails if the two ever disagree.
CREATE OR REPLACE FUNCTION public.restaurant_mode_pool_state ()
    RETURNS text
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_pool jsonb;
BEGIN
    BEGIN
        SELECT config_value::jsonb INTO v_pool FROM ordelo_config WHERE config_key = 'test_riders';
    EXCEPTION WHEN invalid_text_representation THEN
        RETURN 'bad_pool';
    END;
    IF jsonb_typeof(v_pool) IS DISTINCT FROM 'array' THEN
        RETURN 'bad_pool';
    END IF;
    IF jsonb_array_length(v_pool) = 0 OR EXISTS (
        SELECT 1 FROM jsonb_array_elements(v_pool) AS r
        WHERE jsonb_typeof(r) <> 'object'
           OR jsonb_typeof(r -> 'rider_id') IS DISTINCT FROM 'string'
           OR (r ->> 'rider_id') !~ '^[0-9]{1,12}$'
           OR r ? 'town'
           OR (r ? 'vehicle_type' AND jsonb_typeof(r -> 'vehicle_type') NOT IN ('null', 'string'))
           OR (r ->> 'vehicle_type' IS NOT NULL AND (btrim(r ->> 'vehicle_type') = '' OR length(r ->> 'vehicle_type') > 15))
    ) OR jsonb_array_length(v_pool) <> (
        SELECT count(DISTINCT r ->> 'rider_id') FROM jsonb_array_elements(v_pool) AS r
    ) THEN
        RETURN 'bad_pool';
    END IF;
    RETURN CASE WHEN (SELECT count(*) FROM rider_master rm JOIN jsonb_array_elements(v_pool) AS r ON rm.rider_id = r ->> 'rider_id')
                     = jsonb_array_length(v_pool) THEN 'ok' ELSE 'missing_riders' END;
END;
$$;

-- One entry per restaurant for the environment portal: its mode, how many active members and testers it has, whether it
-- has a menu table, and why each switch would be refused. The reasons are the ones restaurant_set_mode returns, in the
-- order it checks them (so the first one is the result it would give), plus no_menu, which it raises as an error for test.
-- The restaurant's own mode has no block list (restaurant_set_mode answers same_mode). Reads only; changes nothing.
-- Leaving test (to live or closed) also moves the shared riders, so it can be blocked by bad_riders or no_regular_city.
-- closed_blocked is not in the plan's list: a restaurant in test can go to closed as well as to live.
CREATE OR REPLACE FUNCTION public.restaurant_mode_options ()
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SET search_path = public, pg_temp
    AS $$
    WITH base AS (
        SELECT rm.rest_ref, rm.rest_name, rm.mode, rm.mode_since, rm.regular_city,
               (SELECT count(*) FROM restaurant_admin_membership m WHERE m.rest_ref = rm.rest_ref AND m.removed_at IS NULL)::int AS members,
               (SELECT count(*) FROM restaurant_tester_membership t WHERE t.rest_ref = rm.rest_ref AND t.removed_at IS NULL)::int AS testers,
               restaurant_menu_table (rm.rest_ref) IS NOT NULL AS has_menu,
               restaurant_mode_pool_state () AS pool
        FROM restaurant_master rm
    ), reasons AS (
        SELECT b.*,
               -- leaving test needs a real regular city to send the riders to
               (b.mode = 'test' AND (b.regular_city IS NULL OR lower(b.regular_city) = 'dummy')) AS no_city
        FROM base b
    )
    SELECT coalesce(jsonb_agg(jsonb_build_object(
        'rest_ref', r.rest_ref, 'rest_name', r.rest_name, 'mode', r.mode, 'mode_since', r.mode_since,
        'regular_city', r.regular_city, 'members', r.members, 'testers', r.testers, 'has_menu', r.has_menu,
        'test_blocked', CASE WHEN r.mode = 'test' THEN '[]'::jsonb ELSE
            (SELECT coalesce(jsonb_agg(x.reason ORDER BY x.n), '[]'::jsonb) FROM (VALUES
                (1, 'no_testers', r.testers = 0), (2, 'bad_riders', r.pool <> 'ok'), (3, 'no_menu', NOT r.has_menu)
            ) AS x (n, reason, hit) WHERE x.hit) END,
        'live_blocked', CASE WHEN r.mode = 'live' THEN '[]'::jsonb ELSE
            (SELECT coalesce(jsonb_agg(x.reason ORDER BY x.n), '[]'::jsonb) FROM (VALUES
                (1, 'no_members', r.members = 0), (2, 'bad_riders', r.mode = 'test' AND r.pool = 'bad_pool'),
                (3, 'no_regular_city', r.no_city), (4, 'bad_riders', r.mode = 'test' AND r.pool = 'missing_riders')
            ) AS x (n, reason, hit) WHERE x.hit) END,
        'closed_blocked', CASE WHEN r.mode <> 'test' THEN '[]'::jsonb ELSE
            (SELECT coalesce(jsonb_agg(x.reason ORDER BY x.n), '[]'::jsonb) FROM (VALUES
                (1, 'bad_riders', r.pool = 'bad_pool'), (2, 'no_regular_city', r.no_city),
                (3, 'bad_riders', r.pool = 'missing_riders')
            ) AS x (n, reason, hit) WHERE x.hit) END
    ) ORDER BY r.rest_ref), '[]'::jsonb)
    FROM reasons r
$$;

-- Shared with payment selection; mirrors order_has_test_item's exact, case-sensitive equality.
CREATE OR REPLACE FUNCTION public.restaurant_mode_basket_has_test_item (p_items jsonb)
    RETURNS boolean
    LANGUAGE sql
    IMMUTABLE
    SET search_path = public, pg_temp
    AS $$
    SELECT EXISTS (SELECT 1 FROM jsonb_array_elements(p_items) AS x WHERE x ->> 'product_name' = 'TEST3100');
$$;

-- Fail closed on mode-check errors; unknown restaurants retain the old fail-open behavior.
CREATE OR REPLACE FUNCTION public.restaurant_mode_intake (p_rest_ref text, p_items jsonb)
    RETURNS text
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_mode text;
BEGIN
    SELECT mode INTO v_mode FROM restaurant_master WHERE rest_ref = upper(nullif(btrim(p_rest_ref), ''));
    IF v_mode = 'closed' THEN
        RETURN 'mode_closed';
    ELSIF v_mode = 'test' AND NOT restaurant_mode_basket_has_test_item (p_items) THEN
        RETURN 'test_only';
    END IF;
    RETURN 'ok';
EXCEPTION WHEN OTHERS THEN
    RETURN 'mode_check_failed';
END;
$$;

REVOKE ALL ON FUNCTION public.restaurant_mode_hours (text, jsonb), public.restaurant_mode_apply_projection (text, text, text),
    public.restaurant_mode_project (text, text), public.restaurant_mode_master_before_fn (), public.restaurant_mode_master_seed_fn (),
    public.restaurant_mode_membership_changed_fn (), public.restaurant_mode_tester_membership_changed_fn (), public.restaurant_mode_queue_reset_fn (),
    public.restaurant_mode_test_item (), public.restaurant_set_mode (text, text, text), public.restaurant_mode_basket_has_test_item (jsonb),
    public.restaurant_mode_intake (text, jsonb), public.restaurant_mode_pool_state (), public.restaurant_mode_options ()
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.restaurant_mode_hours (text, jsonb), public.restaurant_mode_project (text, text),
    public.restaurant_mode_test_item (), public.restaurant_set_mode (text, text, text), public.restaurant_mode_basket_has_test_item (jsonb),
    public.restaurant_mode_intake (text, jsonb), public.restaurant_mode_pool_state (), public.restaurant_mode_options () TO service_role;

COMMENT ON FUNCTION public.restaurant_mode_hours (text, jsonb) IS 'Return the current weekly and date hours for one restaurant mode.';
COMMENT ON FUNCTION public.restaurant_mode_apply_projection (text, text, text) IS 'Project selected current values, optionally changing mode in the same guarded update.';
COMMENT ON FUNCTION public.restaurant_mode_project (text, text) IS 'Recompute admins, place or all current values without switching mode.';
COMMENT ON FUNCTION public.restaurant_mode_master_before_fn () IS 'Seed saved regular place on insert and protect derived fields on update.';
COMMENT ON FUNCTION public.restaurant_mode_master_seed_fn () IS 'Seed regular memberships from an inserted roster and project current values.';
COMMENT ON FUNCTION public.restaurant_mode_membership_changed_fn () IS 'Refresh derived admins after a regular membership changes.';
COMMENT ON FUNCTION public.restaurant_mode_tester_membership_changed_fn () IS 'Refresh affected derived rosters after a tester membership changes.';
COMMENT ON FUNCTION public.restaurant_mode_queue_reset_fn () IS 'Queue post-commit cache resets on an actual derived restaurant change.';
COMMENT ON FUNCTION public.restaurant_mode_test_item () IS 'Return the canonical TEST3100 menu values shared with one-off normalisation.';
COMMENT ON FUNCTION public.restaurant_set_mode (text, text, text) IS 'Atomically switch mode, require testers for test, upsert the normalised TEST3100 and move the shared rider pool on every test entry/exit.';
COMMENT ON FUNCTION public.restaurant_mode_pool_state () IS 'Read-only check of the shared test rider pool: ok, bad_pool or missing_riders.';
COMMENT ON FUNCTION public.restaurant_mode_options () IS 'Per restaurant: mode, counts, menu flag and the reasons restaurant_set_mode would refuse each target (read only).';
COMMENT ON FUNCTION public.restaurant_mode_basket_has_test_item (jsonb) IS 'Whether a basket contains a product_name exactly equal to TEST3100.';
COMMENT ON FUNCTION public.restaurant_mode_intake (text, jsonb) IS 'Evaluate the restaurant mode for a new order; fail closed on lookup errors.';
COMMENT ON TRIGGER restaurant_mode_master_before ON public.restaurant_master IS 'Seed regular place and protect derived columns.';
COMMENT ON TRIGGER restaurant_mode_master_seed ON public.restaurant_master IS 'Seed memberships and project the inserted restaurant.';
COMMENT ON TRIGGER restaurant_mode_membership_changed ON public.restaurant_admin_membership IS 'Refresh affected derived rosters.';
COMMENT ON TRIGGER restaurant_mode_tester_membership_changed ON public.restaurant_tester_membership IS 'Refresh affected rosters after tester membership changes.';
COMMENT ON TRIGGER restaurant_mode_queue_reset ON public.restaurant_master IS 'Queue cache resets only after a derived value changed.';
