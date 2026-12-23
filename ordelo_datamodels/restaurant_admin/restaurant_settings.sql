-- =============================================================================================
-- ordelo_datamodels/restaurant_admin/restaurant_settings.sql
-- Restaurant-dashboard settings: the audited write path, the acceptance policy (auto-accept + default pickup minutes),
-- the sys-admin save, change list and undo.
-- =============================================================================================
-- LIVE CHECK    applied to live 2026-12-23 (environment portal phase 1: new and changed functions only; bodies match this file)
-- OBJECTS       table  restaurant_settings_audit
--                   One row per changed setting: actor, channel, mode, target, old -> new, and its undo.
--               fn     restaurant_setting_target(p_rest_ref text, p_setting text) -> text
--                   Which copy an hours/city edit changes: 'current' (in-force, test mode) or 'regular'.
--               fn     restaurant_setting_value(p_rest_ref text, p_setting text, p_key text) -> jsonb
--                   The editable value of one audited setting (NULL = not set / inherited).
--               fn     restaurant_setting_write(p_rest_ref text, p_setting text, p_key text, p_value jsonb) -> void
--                   Store one audited setting value (internal; only restaurant_setting_change calls it).
--               fn     restaurant_setting_change(p_rest_ref text, p_setting text, p_key text, p_new jsonb, p_by text, p_via text, p_session uuid) -> boolean
--                   Write one setting and its audit row in the caller's transaction; false when nothing changed.
--               fn     restaurant_default_pickup_minutes(p_rest_ref text, p_kind text) -> TABLE(minutes integer, inherited boolean)
--                   The effective default pickup minutes (restaurant key, else global), as order creation resolves them.
--               fn     restaurant_acceptance_state(p_rest_ref text) -> jsonb
--                   Auto-accept, both default pickup times (own or inherited) and a version for stale-edit checks.
--               fn     restaurant_acceptance_apply(p_rest_ref text, p_auto_accept boolean, p_delivery_minutes integer, p_collection_minutes integer, p_version text, p_by text, p_via text, p_session uuid) -> jsonb
--                   Validate and apply the acceptance policy atomically, audited.
--               fn     rest_admin_acceptance_get(p_session_id uuid) -> jsonb
--                   Restaurant dashboard read of the acceptance policy, bound to the signed-in session.
--               fn     rest_admin_acceptance_set(p_session_id uuid, p_auto_accept boolean, p_delivery_minutes integer, p_collection_minutes integer, p_version text) -> jsonb
--                   Restaurant dashboard write of the acceptance policy, bound to the signed-in session.
--               fn     restaurant_settings_changes(p_rest_ref text, p_limit integer) -> jsonb
--                   Sys-admin: recent audited changes of one restaurant, newest first.
--               fn     restaurant_setting_revert(p_audit_id bigint, p_by text) -> jsonb
--                   Sys-admin undo of one change when its mode and target value still match.
--               fn     sysadmin_restaurant_save(p_rest_ref text, p_payload jsonb, p_by text) -> jsonb
--                   Save weekly hours, city, ordered memberships, names and/or the stale-thread timeout atomically.
--               fn     sysadmin_config_save(p_rest_ref text, p_updates jsonb, p_by text) -> jsonb
--                   Save a restaurant's own <REF>_ ordelo_config keys atomically, audited as setting 'config'.
-- REQUIRES      core/restaurant_master.sql
--               core/ordelo_config.sql
--               admin_dashboard/auth_sessions.sql (rest_admin_session_actor)
--               restaurant_admin/admin_membership.sql (membership writers)
--               restaurant_admin/restaurant_mode.sql (required at runtime for projection)
-- HOW TO RUN    Supabase SQL editor, whole file. Safe to re-run: CREATE ... IF NOT EXISTS / CREATE OR REPLACE.
--               Apply the REQUIRES files first. No BEGIN/COMMIT: each statement stands alone.
-- SIDE EFFECTS  Creates/upgrades restaurant_settings_audit; saves can change place, memberships and person names.
-- HOW IT FITS   Any admin on a restaurant's admins[] list may change that restaurant's operating settings from the
--                 restaurant dashboard (owner decision O6). The browser never sends a rest_ref or phone: the frontend passes the
--                 session id its middleware stamped, rest_admin_session_actor() re-derives (phone, rest_ref) and re-checks
--                 membership. Audited settings go through restaurant_setting_change(), which writes the value and its audit
--                 row together. Sys-admin lists changes and can undo an unchanged value in the same mode.
--               Hours and city edit regular_* in live/closed, or the in-force columns in test. Weekly sys-admin saves
--               replace the editable weekly schedule and keep its stored date overrides.
--               restaurant_setting_target() is the one rule. A caller may ask for the regular copy in test by setting the
--               transaction-local 'ordelo.setting_target' = 'regular' around restaurant_setting_change(): the restaurant
--               dashboard does this for a regular admin (rest_admin_hours_change, restaurant_service_hours.sql; owner
--               decision 2026-12-16: a real admin's hours edit in test is kept for go-live), and restaurant_setting_revert()
--               does it to undo a change on the target it was audited against.
--               Settings (setting / key):
--                 auto_accept / -                 restaurant_master.auto_accept
--                 delivery_pickup_minutes / -     ordelo_config <REST>_DEFAULT_DELIVERY_PICKUP_TIME (NULL = inherit global)
--                 collection_pickup_minutes / -   ordelo_config <REST>_DEFAULT_COLLECTION_PICKUP_TIME (NULL = inherit global)
--                 hours_date / YYYY-MM-DD         editable hours -> 'dates' -> key (restaurant_service_hours.sql)
--                 hours_weekly / mon..sun or -    editable hours -> key, or the whole weekly schedule (excluding dates)
--                 city / -                        editable city
--                 menu_hidden / item_key          menu_item_hidden row present                       (ordering/menu_item_visibility.sql)
--                 config / config_key             ordelo_config.config_value of one existing key (update only, never insert;
--                                                 never a *_APP_URL key). Written only by sysadmin_config_save.
--               Order creation reads the policy at creation time (ADR 0001), so a change affects new orders only.
-- LIFECYCLE     RESULT VOCABULARY (jsonb {result, ...})
--                 rest_admin_acceptance_get:  ok | not_authorised
--                 rest_admin_acceptance_set / restaurant_acceptance_apply:
--                                             ok | stale | bad_minutes | needs_defaults | not_found | not_authorised
--                 restaurant_setting_revert:  ok | not_found | already_reverted | mode_changed | changed_since | not_revertible
--                 sysadmin_restaurant_save:    ok | not_found | bad_payload | last_member | bad_phone
--                 sysadmin_config_save:        ok (+ changed: [keys]) | not_found | bad_payload | not_owned | read_only |
--                                              unknown_key | bad_minutes   (these add the offending key) | needs_defaults
--                 restaurant_setting_revert also refuses a 'config' change on an *_APP_URL key (not_revertible).
-- CALLED BY     rest_admin_acceptance_get, rest_admin_acceptance_set:
--                 frontend  restaurant-frontend/lib/rest-admin-rpc.ts (app/api/rest-admin/settings/acceptance/route.ts)
--               restaurant_acceptance_apply:
--                 sql       rest_admin_acceptance_set()
--                 frontend  restaurant-frontend/app/api/sys-admin/restaurants/[rest_ref]/acceptance/route.ts (via 'sys-admin')
--               restaurant_settings_changes, restaurant_setting_revert:
--                 frontend  restaurant-frontend/app/api/sys-admin/restaurants/[rest_ref]/changes/ (route.ts, [id]/revert)
--               sysadmin_restaurant_save:
--                 frontend  restaurant-frontend/app/api/sys-admin/restaurants/[rest_ref]/route.ts PATCH
--               sysadmin_config_save:
--                 frontend  restaurant-frontend/app/api/sys-admin/restaurants/[rest_ref]/config/route.ts PATCH
--               restaurant_setting_change:
--                 sql       restaurant_acceptance_apply(), restaurant_setting_revert(), sysadmin_restaurant_save(),
--                           sysadmin_config_save(), rest_admin_hours_*(), rest_admin_menu_*()
--               restaurant_setting_target:
--                 sql       restaurant_setting_value(), restaurant_setting_write(), restaurant_setting_change();
--                           restaurant_setting_revert() and rest_admin_hours_change() (restaurant_service_hours.sql) set
--                           the 'ordelo.setting_target' flag it reads
--               restaurant_default_pickup_minutes:
--                 python    utils_common/order_management/restaurant_decision.py: default_pickup_minutes()
--                           calls restaurant_default_pickup_minutes() for delivery and takeaway timeout hooks.
-- PYTHON MODEL  none (the restaurant-frontend server also calls these RPCs with the service-role key)
-- SECURITY      Table: RLS on, no policies, REVOKE ALL FROM anon, authenticated. Every function: REVOKE ALL FROM PUBLIC, anon,
--               authenticated; granted to service_role (helpers too: nested SECURITY INVOKER calls run as the caller).
-- TESTS         tests/sql/test_restaurant_settings_sql.py
-- GOTCHAS       restaurant_default_pickup_minutes() repeats the lookup inside resolve_initial_restaurant_acceptance() instead of
--                 that live order-creation function being changed; tests/sql/test_restaurant_settings_sql.py asserts they
--                 agree for every case. Change both together.
--               A setting row change locks restaurant_master FOR UPDATE: changes to one restaurant are serialised.
--               The audit table stores old and new values as typed, so sysadmin_config_save refuses (read_only) a key whose name
--               says it holds a secret (token, secret, password, credential, API key). Never store one under another name.
--               A restaurant's pickup-minutes key that has no ordelo_config row is unknown_key in sysadmin_config_save (it never
--               inserts); the restaurant's own acceptance settings create it.
-- SEE ALSO      restaurant_admin/resolve_initial_restaurant_acceptance.sql, docs/adr/0001-configured-restaurant-auto-accept.md
--               docs/adr/0018-restaurant-dashboard-settings-are-audited-and-enforced-at-order-creation.md
--               docs/adr/0023-restaurant-mode-derives-roster-hours-and-city.md
--               docs/restaurant-mode.md (how hours, city and admins are applied in each mode)
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- table restaurant_settings_audit: one row per changed setting.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.restaurant_settings_audit (
    id bigserial PRIMARY KEY,
    rest_ref text NOT NULL,
    setting text NOT NULL,
    setting_key text,                      -- the date, weekday or item for keyed settings; NULL otherwise
    old_value jsonb,                       -- NULL = was not set / inherited
    new_value jsonb,
    by_who text NOT NULL,                  -- the admin phone, or 'sys-admin:<phone>', or 'operator'
    via text NOT NULL,                     -- dashboard | sys-admin | telegram | operator
    session_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    reverted_by bigint REFERENCES public.restaurant_settings_audit (id)
);
ALTER TABLE public.restaurant_settings_audit
    ADD COLUMN IF NOT EXISTS target text CHECK (target IN ('regular', 'current')), -- NULL for pre-mode audit rows
    ADD COLUMN IF NOT EXISTS mode text CHECK (mode IN ('live', 'test', 'closed')); -- mode at the time of the change
COMMENT ON TABLE public.restaurant_settings_audit IS 'Audited setting changes and their undo, including the edited target and restaurant mode.';
COMMENT ON COLUMN public.restaurant_settings_audit.target IS 'Regular or in-force current setting; legacy NULL is regular.';
COMMENT ON COLUMN public.restaurant_settings_audit.mode IS 'Restaurant mode at the time of the change; legacy NULL is live.';
CREATE INDEX IF NOT EXISTS restaurant_settings_audit_rest_idx ON public.restaurant_settings_audit (rest_ref, created_at DESC);
ALTER TABLE public.restaurant_settings_audit ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.restaurant_settings_audit FROM anon, authenticated;
GRANT ALL ON TABLE public.restaurant_settings_audit TO service_role;
GRANT USAGE ON SEQUENCE public.restaurant_settings_audit_id_seq TO service_role;

-- ---------------------------------------------------------------------------------------------
-- function restaurant_setting_target(p_rest_ref, p_setting) -> text
--   'current' only for hours/city of a restaurant in test, unless the caller set ordelo.setting_target = 'regular'
--   for this transaction; else 'regular'. The one rule for value, write, audit and undo.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.restaurant_setting_target (p_rest_ref text, p_setting text)
    RETURNS text
    LANGUAGE sql
    STABLE
    SET search_path = public, pg_temp
    AS $$
    SELECT CASE WHEN p_setting IN ('hours_date', 'hours_weekly', 'city')
                     AND coalesce(current_setting('ordelo.setting_target', true), '') <> 'regular'
                     AND EXISTS (SELECT 1 FROM restaurant_master WHERE rest_ref = p_rest_ref AND mode = 'test')
                THEN 'current' ELSE 'regular' END
$$;

-- ---------------------------------------------------------------------------------------------
-- function restaurant_setting_value(p_rest_ref, p_setting, p_key) -> jsonb
--   The editable value of one audited setting; NULL when unset (inherited, no override, not hidden).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.restaurant_setting_value (p_rest_ref text, p_setting text, p_key text)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v jsonb;
    raw text;
BEGIN
    CASE p_setting
    WHEN 'auto_accept' THEN
        SELECT to_jsonb(rm.auto_accept) INTO v FROM restaurant_master rm WHERE rm.rest_ref = p_rest_ref;
    WHEN 'delivery_pickup_minutes', 'collection_pickup_minutes' THEN
        SELECT config_value INTO raw FROM ordelo_config
        WHERE config_key = upper(p_rest_ref) || CASE p_setting WHEN 'delivery_pickup_minutes' THEN '_DEFAULT_DELIVERY_PICKUP_TIME'
                                                                ELSE '_DEFAULT_COLLECTION_PICKUP_TIME' END;
        v := CASE WHEN btrim(coalesce(raw, '')) ~ '^[1-9][0-9]{0,3}$' THEN to_jsonb(btrim(raw)::integer) END;
    WHEN 'hours_date', 'hours_weekly' THEN
        SELECT CASE WHEN restaurant_setting_target (p_rest_ref, p_setting) = 'current' THEN service_hours_json
                    ELSE coalesce(regular_hours_json, '{}'::jsonb) END
            INTO v FROM restaurant_master WHERE rest_ref = p_rest_ref;
        v := CASE WHEN p_setting = 'hours_date' THEN v -> 'dates' -> p_key
                  WHEN p_key IS NULL THEN v - 'dates'
                  ELSE v -> p_key END;
    WHEN 'city' THEN
        SELECT to_jsonb(CASE WHEN restaurant_setting_target (p_rest_ref, p_setting) = 'current' THEN city ELSE regular_city END)
            INTO v FROM restaurant_master WHERE rest_ref = p_rest_ref;
    WHEN 'menu_hidden' THEN
        EXECUTE 'SELECT CASE WHEN EXISTS (SELECT 1 FROM menu_item_hidden WHERE rest_ref = $1 AND item_key = $2)
                 THEN to_jsonb(true) END' INTO v USING p_rest_ref, p_key;
    WHEN 'config' THEN
        -- The raw text of one ordelo_config row, as a JSON string; NULL when the row is missing or its value is NULL.
        SELECT to_jsonb(config_value) INTO v FROM ordelo_config WHERE config_key = p_key;
    ELSE
        RAISE EXCEPTION 'unknown restaurant setting %', p_setting USING ERRCODE = '22023';
    END CASE;
    RETURN CASE WHEN v = 'null'::jsonb THEN NULL ELSE v END;
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- function restaurant_setting_write(p_rest_ref, p_setting, p_key, p_value) -> void   (internal)
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.restaurant_setting_write (p_rest_ref text, p_setting text, p_key text, p_value jsonb)
    RETURNS void
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_key text;
    v_target text;
    v_hours jsonb;
    v_city text;
    v_guard text;
BEGIN
    CASE p_setting
    WHEN 'auto_accept' THEN
        UPDATE restaurant_master SET auto_accept = coalesce((p_value)::boolean, FALSE) WHERE rest_ref = p_rest_ref;
    WHEN 'delivery_pickup_minutes', 'collection_pickup_minutes' THEN
        v_key := upper(p_rest_ref) || CASE p_setting WHEN 'delivery_pickup_minutes' THEN '_DEFAULT_DELIVERY_PICKUP_TIME'
                                                     ELSE '_DEFAULT_COLLECTION_PICKUP_TIME' END;
        IF p_value IS NULL OR p_value = 'null'::jsonb THEN
            -- Inherit the global default: the restaurant key is cleared (kept as a row, empty, so it is never deleted).
            UPDATE ordelo_config SET config_value = '', updated_at = now() WHERE config_key = v_key;
        ELSE
            INSERT INTO ordelo_config (config_key, config_value, description)
                VALUES (v_key, (p_value)::text, 'Default pickup minutes for configured auto-accept (restaurant dashboard)')
            ON CONFLICT (config_key) DO UPDATE SET config_value = EXCLUDED.config_value, updated_at = now();
        END IF;
    WHEN 'hours_date', 'hours_weekly', 'city' THEN
        PERFORM 1 FROM restaurant_master WHERE rest_ref = p_rest_ref FOR UPDATE;
        IF NOT FOUND THEN
            RETURN;
        END IF;
        v_target := restaurant_setting_target (p_rest_ref, p_setting);
        SELECT CASE WHEN v_target = 'current' THEN service_hours_json ELSE regular_hours_json END
            INTO v_hours FROM restaurant_master WHERE rest_ref = p_rest_ref;
        IF p_setting = 'city' THEN
            v_city := p_value #>> '{}';
        ELSIF p_setting = 'hours_date' THEN
            IF p_value IS NULL OR p_value = 'null'::jsonb THEN
                v_hours := v_hours #- ARRAY['dates', p_key];
                IF v_hours -> 'dates' = '{}'::jsonb THEN
                    v_hours := v_hours - 'dates';
                END IF;
            ELSE
                IF jsonb_typeof(v_hours -> 'dates') IS DISTINCT FROM 'object' THEN
                    v_hours := jsonb_set(coalesce(v_hours, '{}'::jsonb), '{dates}', '{}'::jsonb);
                END IF;
                v_hours := jsonb_set(v_hours, ARRAY['dates', p_key], p_value);
            END IF;
        ELSIF p_key IS NULL THEN
            -- Whole weekly replacement (sys-admin/undo): dates are not part of this setting.
            v_hours := coalesce(p_value, '{}'::jsonb) - 'dates'
                || CASE WHEN jsonb_typeof(v_hours -> 'dates') = 'object'
                        THEN jsonb_build_object('dates', v_hours -> 'dates') ELSE '{}'::jsonb END;
        ELSIF p_value IS NULL OR p_value = 'null'::jsonb THEN
            v_hours := v_hours - p_key;
        ELSE
            v_hours := jsonb_set(coalesce(v_hours, '{}'::jsonb), ARRAY[p_key], p_value);
        END IF;
        IF v_target = 'current' THEN
            -- Same scoped bypass as restaurant_mode_apply_projection; errors unwind the local setting.
            v_guard := current_setting('ordelo.restaurant_mode_projection', true);
            PERFORM set_config('ordelo.restaurant_mode_projection', 'on', true);
            IF p_setting = 'city' THEN
                UPDATE restaurant_master SET city = v_city WHERE rest_ref = p_rest_ref;
            ELSE
                UPDATE restaurant_master SET service_hours_json = v_hours WHERE rest_ref = p_rest_ref;
            END IF;
            PERFORM set_config('ordelo.restaurant_mode_projection', coalesce(v_guard, ''), true);
        ELSIF p_setting = 'city' THEN
            UPDATE restaurant_master SET regular_city = v_city WHERE rest_ref = p_rest_ref;
        ELSE
            UPDATE restaurant_master SET regular_hours_json = v_hours WHERE rest_ref = p_rest_ref;
        END IF;
    WHEN 'menu_hidden' THEN
        IF p_value IS NULL OR p_value = 'null'::jsonb OR p_value = 'false'::jsonb THEN
            EXECUTE 'DELETE FROM menu_item_hidden WHERE rest_ref = $1 AND item_key = $2' USING p_rest_ref, p_key;
        ELSE
            EXECUTE 'INSERT INTO menu_item_hidden (rest_ref, item_key) VALUES ($1, $2) ON CONFLICT DO NOTHING'
                USING p_rest_ref, p_key;
        END IF;
    WHEN 'config' THEN
        -- Update only, never insert; the *_APP_URL keys steer the whole deployment and are never written from here.
        IF p_key IS NULL OR right(upper(p_key), 8) = '_APP_URL' THEN
            RAISE EXCEPTION 'config key % cannot be written here', p_key USING ERRCODE = '22023';
        END IF;
        UPDATE ordelo_config SET config_value = p_value #>> '{}', updated_at = now() WHERE config_key = p_key;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'unknown config key %', p_key USING ERRCODE = '22023';
        END IF;
    ELSE
        RAISE EXCEPTION 'unknown restaurant setting %', p_setting USING ERRCODE = '22023';
    END CASE;
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- function restaurant_setting_change(...) -> boolean
--   The ONE audited write: lock the restaurant, compare, write, audit. Returns false when the value is unchanged.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.restaurant_setting_change (p_rest_ref text, p_setting text, p_key text, p_new jsonb,
    p_by text, p_via text, p_session uuid)
    RETURNS boolean
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_old jsonb;
    v_new jsonb := CASE WHEN p_new = 'null'::jsonb THEN NULL ELSE p_new END;
    v_mode text;
    v_target text;
BEGIN
    SELECT mode INTO v_mode FROM restaurant_master WHERE rest_ref = p_rest_ref FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'unknown restaurant %', p_rest_ref USING ERRCODE = '22023';
    END IF;
    v_old := restaurant_setting_value (p_rest_ref, p_setting, p_key);
    IF v_old IS NOT DISTINCT FROM v_new THEN
        RETURN FALSE;
    END IF;
    v_target := restaurant_setting_target (p_rest_ref, p_setting);
    PERFORM restaurant_setting_write (p_rest_ref, p_setting, p_key, v_new);
    INSERT INTO restaurant_settings_audit (rest_ref, setting, setting_key, old_value, new_value, by_who, via, session_id, target, mode)
        VALUES (p_rest_ref, p_setting, p_key, v_old, v_new, p_by, p_via, p_session, v_target, v_mode);
    RETURN TRUE;
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- function restaurant_default_pickup_minutes(p_rest_ref, p_kind) -> TABLE(minutes, inherited)
--   p_kind 'delivery' | 'takeaway'. The same lookup as resolve_initial_restaurant_acceptance(): a positive whole-minute
--   restaurant key, else the global DEFAULT_* key; minutes NULL when neither is valid (auto-accept would then RAISE).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.restaurant_default_pickup_minutes (p_rest_ref text, p_kind text)
    RETURNS TABLE (minutes integer, inherited boolean)
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_suffix text := CASE p_kind WHEN 'delivery' THEN 'DELIVERY' WHEN 'takeaway' THEN 'COLLECTION' END;
    raw text;
BEGIN
    IF v_suffix IS NULL THEN
        RAISE EXCEPTION 'unsupported order kind %', p_kind USING ERRCODE = '22023';
    END IF;
    SELECT config_value INTO raw FROM ordelo_config WHERE config_key = upper(p_rest_ref) || '_DEFAULT_' || v_suffix || '_PICKUP_TIME' LIMIT 1;
    IF btrim(coalesce(raw, '')) ~ '^[1-9][0-9]*$' AND length(btrim(raw)) <= 9 THEN
        RETURN QUERY SELECT btrim(raw)::integer, FALSE;
        RETURN;
    END IF;
    SELECT config_value INTO raw FROM ordelo_config WHERE config_key = 'DEFAULT_' || v_suffix || '_PICKUP_TIME' LIMIT 1;
    IF btrim(coalesce(raw, '')) ~ '^[1-9][0-9]*$' AND length(btrim(raw)) <= 9 THEN
        RETURN QUERY SELECT btrim(raw)::integer, TRUE;
        RETURN;
    END IF;
    RETURN QUERY SELECT NULL::integer, TRUE;
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- function restaurant_acceptance_state(p_rest_ref) -> jsonb
--   {result: ok | not_found, auto_accept, delivery: {minutes, inherited, own}, collection: {...}, version}
--   own = the restaurant's own key (NULL when inherited); version = md5 of the three stored values.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.restaurant_acceptance_state (p_rest_ref text)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_auto jsonb := restaurant_setting_value (p_rest_ref, 'auto_accept', NULL);
    v_del jsonb := restaurant_setting_value (p_rest_ref, 'delivery_pickup_minutes', NULL);
    v_col jsonb := restaurant_setting_value (p_rest_ref, 'collection_pickup_minutes', NULL);
    d record;
    c record;
BEGIN
    IF v_auto IS NULL THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    SELECT * INTO d FROM restaurant_default_pickup_minutes (p_rest_ref, 'delivery');
    SELECT * INTO c FROM restaurant_default_pickup_minutes (p_rest_ref, 'takeaway');
    RETURN jsonb_build_object(
        'result', 'ok', 'rest_ref', p_rest_ref, 'auto_accept', v_auto,
        'delivery', jsonb_build_object('minutes', d.minutes, 'inherited', d.inherited, 'own', v_del),
        'collection', jsonb_build_object('minutes', c.minutes, 'inherited', c.inherited, 'own', v_col),
        'version', md5(jsonb_build_array(v_auto, v_del, v_col)::text));
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- function restaurant_acceptance_apply(...) -> jsonb
--   Minutes: whole 1-180, or NULL to inherit the global default. p_version must equal the state's version (stale edit
--   guard). Enabling auto-accept needs both effective defaults (ADR 0001: order creation would RAISE otherwise).
--   Returns the new state on ok.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.restaurant_acceptance_apply (p_rest_ref text, p_auto_accept boolean, p_delivery_minutes integer,
    p_collection_minutes integer, p_version text, p_by text, p_via text, p_session uuid)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_state jsonb;
    v_del integer;
    v_col integer;
BEGIN
    PERFORM 1 FROM restaurant_master WHERE rest_ref = p_rest_ref FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    v_state := restaurant_acceptance_state (p_rest_ref);
    IF p_version IS DISTINCT FROM v_state ->> 'version' THEN
        RETURN jsonb_build_object('result', 'stale', 'state', v_state);
    END IF;
    IF p_auto_accept IS NULL OR (p_delivery_minutes IS NOT NULL AND p_delivery_minutes NOT BETWEEN 1 AND 180)
        OR (p_collection_minutes IS NOT NULL AND p_collection_minutes NOT BETWEEN 1 AND 180) THEN
        RETURN jsonb_build_object('result', 'bad_minutes');
    END IF;
    PERFORM restaurant_setting_change (p_rest_ref, 'delivery_pickup_minutes', NULL, to_jsonb(p_delivery_minutes), p_by, p_via, p_session);
    PERFORM restaurant_setting_change (p_rest_ref, 'collection_pickup_minutes', NULL, to_jsonb(p_collection_minutes), p_by, p_via, p_session);
    SELECT minutes INTO v_del FROM restaurant_default_pickup_minutes (p_rest_ref, 'delivery');
    SELECT minutes INTO v_col FROM restaurant_default_pickup_minutes (p_rest_ref, 'takeaway');
    IF p_auto_accept AND (v_del IS NULL OR v_col IS NULL) THEN
        RAISE EXCEPTION 'needs_defaults' USING ERRCODE = 'P0001';
    END IF;
    PERFORM restaurant_setting_change (p_rest_ref, 'auto_accept', NULL, to_jsonb(p_auto_accept), p_by, p_via, p_session);
    RETURN jsonb_build_object('result', 'ok', 'state', restaurant_acceptance_state (p_rest_ref));
EXCEPTION
    WHEN raise_exception THEN
        IF SQLERRM = 'needs_defaults' THEN
            RETURN jsonb_build_object('result', 'needs_defaults');  -- the block's writes are rolled back
        END IF;
        RAISE;
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- rest_admin_acceptance_get / _set: the restaurant dashboard's session-bound wrappers.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.rest_admin_acceptance_get (p_session_id uuid)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    a record;
BEGIN
    SELECT * INTO a FROM rest_admin_session_actor (p_session_id);
    RETURN restaurant_acceptance_state (a.rest_ref);
EXCEPTION
    WHEN invalid_authorization_specification THEN
        RETURN jsonb_build_object('result', 'not_authorised');
END;
$$;

CREATE OR REPLACE FUNCTION public.rest_admin_acceptance_set (p_session_id uuid, p_auto_accept boolean, p_delivery_minutes integer,
    p_collection_minutes integer, p_version text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    a record;
BEGIN
    SELECT * INTO a FROM rest_admin_session_actor (p_session_id);
    RETURN restaurant_acceptance_apply (a.rest_ref, p_auto_accept, p_delivery_minutes, p_collection_minutes, p_version,
                                        a.phone, 'dashboard', p_session_id);
EXCEPTION
    WHEN invalid_authorization_specification THEN
        RETURN jsonb_build_object('result', 'not_authorised');
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- function restaurant_settings_changes(p_rest_ref, p_limit) -> jsonb   (sys-admin)
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.restaurant_settings_changes (p_rest_ref text, p_limit integer)
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SET search_path = public, pg_temp
    AS $$
    SELECT coalesce(jsonb_agg(to_jsonb(x) ORDER BY x.created_at DESC, x.id DESC), '[]'::jsonb)
    FROM (
        SELECT a.id, a.setting, a.setting_key, a.old_value, a.new_value, a.by_who, a.via, a.created_at, a.target, a.mode,
               a.reverted_by, EXISTS (SELECT 1 FROM restaurant_settings_audit r WHERE r.reverted_by = a.id) AS is_undo
        FROM restaurant_settings_audit a
        WHERE a.rest_ref = upper(p_rest_ref)
        ORDER BY a.created_at DESC, a.id DESC
        LIMIT least(greatest(coalesce(p_limit, 50), 1), 200)
    ) x
$$;

-- ---------------------------------------------------------------------------------------------
-- function restaurant_setting_revert(p_audit_id, p_by) -> jsonb   (sys-admin)
--   Re-apply the old value only in the same mode and while the audited target still contains the change's new
--   value. It reads and writes the audited target (a regular admin's test-mode hours edit is audited 'regular'). The undo is itself audited (via 'sys-admin'), and the reverted row records it in reverted_by.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.restaurant_setting_revert (p_audit_id bigint, p_by text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    a restaurant_settings_audit%ROWTYPE;
    v_cur jsonb;
    v_undo bigint;
    v_mode text;
    v_prev text := current_setting('ordelo.setting_target', true);
BEGIN
    SELECT * INTO a FROM restaurant_settings_audit WHERE id = p_audit_id FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    SELECT mode INTO v_mode FROM restaurant_master WHERE rest_ref = a.rest_ref FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    ELSIF v_mode <> coalesce(a.mode, 'live') THEN
        RETURN jsonb_build_object('result', 'mode_changed');
    ELSIF a.reverted_by IS NOT NULL THEN
        RETURN jsonb_build_object('result', 'already_reverted');
    ELSIF a.setting NOT IN ('auto_accept', 'delivery_pickup_minutes', 'collection_pickup_minutes', 'hours_date',
                            'hours_weekly', 'city', 'menu_hidden', 'config')
        OR (a.setting = 'config' AND right(upper(coalesce(a.setting_key, '')), 8) = '_APP_URL') THEN
        RETURN jsonb_build_object('result', 'not_revertible');
    END IF;
    -- The lock freezes the mode through both read and write, so they use the audited column. Outside test there is
    -- only the regular copy, so a 'current' row there (never written) is not revertible.
    IF coalesce(a.target, 'regular') = 'current' AND v_mode <> 'test' THEN
        RETURN jsonb_build_object('result', 'not_revertible');
    END IF;
    PERFORM set_config('ordelo.setting_target', coalesce(a.target, 'regular'), true);
    v_cur := restaurant_setting_value (a.rest_ref, a.setting, a.setting_key);
    IF v_cur IS DISTINCT FROM a.new_value
        OR (a.setting = 'auto_accept' AND (a.old_value)::boolean
            AND EXISTS (SELECT 1 FROM restaurant_default_pickup_minutes (a.rest_ref, 'delivery') WHERE minutes IS NULL
                        UNION ALL SELECT 1 FROM restaurant_default_pickup_minutes (a.rest_ref, 'takeaway') WHERE minutes IS NULL)) THEN
        PERFORM set_config('ordelo.setting_target', coalesce(v_prev, ''), true);
        RETURN jsonb_build_object('result', 'changed_since', 'current', v_cur);
    END IF;
    PERFORM restaurant_setting_change (a.rest_ref, a.setting, a.setting_key, a.old_value, p_by, 'sys-admin', NULL);
    PERFORM set_config('ordelo.setting_target', coalesce(v_prev, ''), true);
    SELECT max(id) INTO v_undo FROM restaurant_settings_audit WHERE rest_ref = a.rest_ref AND setting = a.setting
        AND setting_key IS NOT DISTINCT FROM a.setting_key;
    UPDATE restaurant_settings_audit SET reverted_by = v_undo WHERE id = a.id;
    RETURN jsonb_build_object('result', 'ok', 'undo_id', v_undo);
END;
$$;

COMMENT ON FUNCTION public.restaurant_setting_target (text, text) IS 'Which copy an hours/city edit changes: current (test, unless the caller asked for regular) or regular.';
COMMENT ON FUNCTION public.restaurant_setting_value (text, text, text) IS 'Read one setting from its editable target in the current mode.';
COMMENT ON FUNCTION public.restaurant_setting_write (text, text, text, jsonb) IS 'Write a setting to its editable target; use restaurant_setting_change for the audit.';
COMMENT ON FUNCTION public.restaurant_setting_change (text, text, text, jsonb, text, text, uuid) IS 'Lock the restaurant and audit an actual setting change in its mode and target.';
COMMENT ON FUNCTION public.restaurant_setting_revert (bigint, text) IS 'Undo an unchanged audited target only in the same restaurant mode.';

-- Apply one sys-admin PATCH under the same restaurant lock as mode changes. The payload is a JSON object of
-- optional fields. Names affect active regular members only, after applying the supplied roster (if any).
-- Returns {result: ok, restaurant: {...}} or not_found | bad_payload | bad_phone | last_member without writes.
CREATE OR REPLACE FUNCTION public.sysadmin_restaurant_save (p_rest_ref text, p_payload jsonb, p_by text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_hours jsonb;
    v_city text;
    v_stale numeric;
    v_raw jsonb;
    v_day jsonb;
    v_pair jsonb;
    v_name jsonb;
    v_key text;
    v_phone text;
    v_names jsonb := '{}'::jsonb;
    v_phones text[] := '{}';
    v_members text[];
    v_ord int;
    v_result text;
    v_out jsonb;
BEGIN
    IF jsonb_typeof(p_payload) IS DISTINCT FROM 'object' OR nullif(btrim(p_by), '') IS NULL THEN
        RETURN jsonb_build_object('result', 'bad_payload');
    END IF;
    IF p_payload - ARRAY['service_hours_json', 'city', 'admins', 'names', 'rest_stale_active_threads_minutes'] <> '{}'::jsonb THEN
        RETURN jsonb_build_object('result', 'bad_payload');
    END IF;
    IF p_payload ? 'service_hours_json' THEN
        IF jsonb_typeof(p_payload -> 'service_hours_json') <> 'object' THEN
            RETURN jsonb_build_object('result', 'bad_payload');
        END IF;
        -- Keep the existing editor's structural validation (e.g. 25:00 remains valid).
        -- Ignore any dates in the submitted object; the audited writer merges stored dates under lock.
        v_hours := (p_payload -> 'service_hours_json') - 'dates';
        FOR v_day IN SELECT value FROM jsonb_each(v_hours) LOOP
            IF jsonb_typeof(v_day) <> 'array' THEN
                RETURN jsonb_build_object('result', 'bad_payload');
            END IF;
            FOR v_pair IN SELECT value FROM jsonb_array_elements(v_day) LOOP
                IF jsonb_typeof(v_pair) <> 'array' THEN
                    RETURN jsonb_build_object('result', 'bad_payload');
                END IF;
                IF jsonb_array_length(v_pair) <> 2 OR jsonb_typeof(v_pair -> 0) <> 'string'
                    OR jsonb_typeof(v_pair -> 1) <> 'string' THEN
                    RETURN jsonb_build_object('result', 'bad_payload');
                END IF;
            END LOOP;
        END LOOP;
    END IF;
    IF p_payload ? 'city' THEN
        v_city := nullif(btrim(p_payload ->> 'city'), '');
        IF jsonb_typeof(p_payload -> 'city') <> 'string' OR v_city IS NULL THEN
            RETURN jsonb_build_object('result', 'bad_payload');
        END IF;
    END IF;
    IF p_payload ? 'rest_stale_active_threads_minutes' THEN
        IF jsonb_typeof(p_payload -> 'rest_stale_active_threads_minutes') <> 'number' THEN
            RETURN jsonb_build_object('result', 'bad_payload');
        END IF;
        v_stale := (p_payload ->> 'rest_stale_active_threads_minutes')::numeric;
        IF v_stale <> trunc(v_stale) OR v_stale NOT BETWEEN 0 AND 2147483647 THEN
            RETURN jsonb_build_object('result', 'bad_payload');
        END IF;
    END IF;
    IF p_payload ? 'admins' THEN
        IF jsonb_typeof(p_payload -> 'admins') <> 'array' THEN
            RETURN jsonb_build_object('result', 'bad_payload');
        END IF;
        FOR v_raw IN SELECT value FROM jsonb_array_elements(p_payload -> 'admins') LOOP
            v_phone := admin_phone_digits (v_raw #>> '{}');
            IF jsonb_typeof(v_raw) <> 'string' OR v_phone IS NULL THEN
                RETURN jsonb_build_object('result', 'bad_phone');
            END IF;
            IF NOT (v_phone = ANY (v_phones)) THEN
                v_phones := array_append(v_phones, v_phone);
            END IF;
        END LOOP;
    END IF;
    IF p_payload ? 'names' THEN
        IF jsonb_typeof(p_payload -> 'names') <> 'object' THEN
            RETURN jsonb_build_object('result', 'bad_payload');
        END IF;
        FOR v_key, v_name IN SELECT key, value FROM jsonb_each(p_payload -> 'names') LOOP
            v_phone := admin_phone_digits (v_key);
            IF v_phone IS NULL THEN
                RETURN jsonb_build_object('result', 'bad_phone');
            ELSIF jsonb_typeof(v_name) NOT IN ('string', 'null') OR v_names ? v_phone THEN
                RETURN jsonb_build_object('result', 'bad_payload');
            END IF;
            v_names := v_names || jsonb_build_object(v_phone, v_name);
        END LOOP;
    END IF;

    PERFORM 1 FROM restaurant_master WHERE rest_ref = p_rest_ref FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    IF p_payload ? 'admins' OR p_payload ? 'names' THEN
        v_members := ARRAY (SELECT phone FROM restaurant_admin_membership
                            WHERE rest_ref = p_rest_ref AND removed_at IS NULL ORDER BY ord, id);
        IF NOT (p_payload ? 'admins') THEN
            v_phones := v_members;
        END IF;
        IF v_names - v_phones <> '{}'::jsonb THEN
            RETURN jsonb_build_object('result', 'bad_payload');
        END IF;
    END IF;

    IF v_hours IS NOT NULL THEN
        PERFORM restaurant_setting_change (p_rest_ref, 'hours_weekly', NULL, v_hours, p_by, 'sys-admin', NULL);
    END IF;
    IF v_city IS NOT NULL THEN
        PERFORM restaurant_setting_change (p_rest_ref, 'city', NULL, to_jsonb(v_city), p_by, 'sys-admin', NULL);
    END IF;
    IF v_stale IS NOT NULL THEN
        UPDATE restaurant_master SET rest_stale_active_threads_minutes = v_stale::integer WHERE rest_ref = p_rest_ref;
    END IF;

    IF p_payload ? 'admins' THEN
        -- Add first so replacing the last member doesn't transiently leave a live/closed restaurant without one.
        FOR v_phone, v_ord IN SELECT phone, ord FROM unnest(v_phones) WITH ORDINALITY AS p (phone, ord) LOOP
            IF NOT (v_phone = ANY (v_members)) THEN
                v_result := admin_membership_add (p_rest_ref, v_phone, NULL, p_by, v_ord) ->> 'result';
                IF v_result IS DISTINCT FROM 'ok' THEN
                    RAISE EXCEPTION 'Unexpected membership add result: %', v_result;
                END IF;
            END IF;
        END LOOP;
        FOREACH v_phone IN ARRAY v_members LOOP
            IF NOT (v_phone = ANY (v_phones)) THEN
                v_result := admin_membership_remove (p_rest_ref, v_phone, p_by) ->> 'result';
                IF v_result = 'last_member' THEN
                    RAISE SQLSTATE 'P0A03' USING MESSAGE = 'last_member';
                ELSIF v_result IS DISTINCT FROM 'ok' THEN
                    RAISE EXCEPTION 'Unexpected membership remove result: %', v_result;
                END IF;
            END IF;
        END LOOP;
        v_result := admin_membership_reorder (p_rest_ref, v_phones, p_by) ->> 'result';
        IF v_result IS DISTINCT FROM 'ok' THEN
            RAISE EXCEPTION 'Unexpected membership reorder result: %', v_result;
        END IF;
    END IF;
    FOR v_phone, v_name IN SELECT key, value FROM jsonb_each(v_names) ORDER BY key LOOP
        v_result := admin_set_name (v_phone, v_name #>> '{}', p_by) ->> 'result';
        IF v_result IS DISTINCT FROM 'ok' THEN
            RAISE EXCEPTION 'Unexpected admin name result: %', v_result;
        END IF;
    END LOOP;

    SELECT to_jsonb(r) INTO v_out FROM (
        SELECT rest_ref, rest_name, admins, mode, mode_since, city, regular_city,
               service_hours_json, regular_hours_json, rest_stale_active_threads_minutes
        FROM restaurant_master WHERE rest_ref = p_rest_ref
    ) r;
    RETURN jsonb_build_object('result', 'ok', 'restaurant', v_out);
EXCEPTION
    WHEN SQLSTATE 'P0A03' THEN
        -- Entering this handler rolls back the entire save, including audit rows and queued cache resets.
        RETURN jsonb_build_object('result', 'last_member');
END;
$$;
REVOKE ALL ON FUNCTION public.sysadmin_restaurant_save (text, jsonb, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.sysadmin_restaurant_save (text, jsonb, text) TO service_role;
COMMENT ON FUNCTION public.sysadmin_restaurant_save (text, jsonb, text) IS 'Save sys-admin restaurant edits atomically against the mode at lock acquisition.';

-- ---------------------------------------------------------------------------------------------
-- function sysadmin_config_save(p_rest_ref, p_updates, p_by) -> jsonb   (sys-admin)
--   p_updates: a flat object of config_key -> string value. Results: {result: ok, changed: [keys]} or
--   not_found | bad_payload | not_owned | read_only | unknown_key | bad_minutes (+ key), or needs_defaults (auto-accept is on
--   and the change would leave no default pickup minutes: order creation would then fail). All or nothing: every key is checked
--   before the first write, in key order, and the first refusal is returned.
--   A key belongs to the restaurant when it starts with '<REST_REF>_' (left() against the prefix: LIKE would treat '_' as a
--   wildcard) and no longer restaurant ref also owns it (AB_C_x is AB_C's, not AB's). Keys ending in _APP_URL (any case)
--   and keys named like a secret are read_only. A key with no ordelo_config row is unknown_key: this never inserts. The two default pickup-minutes keys go
--   to their own settings (whole minutes 1-180, or '' to inherit the global default, else bad_minutes); every other key is
--   the audited setting 'config'. Unchanged values write nothing and are not listed in changed. Every change is audited with
--   via 'sys-admin' and can be undone by restaurant_setting_revert (never an _APP_URL key).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.sysadmin_config_save (p_rest_ref text, p_updates jsonb, p_by text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_ref text;
    v_prefix text;
    v_key text;
    v_val jsonb;
    v_text text;
    v_setting text;
    v_new jsonb;
    v_changed jsonb := '[]'::jsonb;
BEGIN
    IF jsonb_typeof(p_updates) IS DISTINCT FROM 'object' OR nullif(btrim(p_by), '') IS NULL THEN
        RETURN jsonb_build_object('result', 'bad_payload');
    END IF;
    FOR v_key, v_val IN SELECT key, value FROM jsonb_each(p_updates) ORDER BY key LOOP
        IF v_key = '' OR jsonb_typeof(v_val) <> 'string' THEN
            RETURN jsonb_build_object('result', 'bad_payload', 'key', v_key);
        END IF;
    END LOOP;
    SELECT rest_ref INTO v_ref FROM restaurant_master WHERE rest_ref = p_rest_ref FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    v_prefix := upper(v_ref) || '_';
    -- Pass 1 checks every key and writes nothing; pass 2 writes. A returned result does not roll back earlier writes.
    FOR v_pass IN 1..2 LOOP
        FOR v_key, v_val IN SELECT key, value FROM jsonb_each(p_updates) ORDER BY key LOOP
            v_text := v_val #>> '{}';
            v_setting := CASE v_key WHEN v_prefix || 'DEFAULT_DELIVERY_PICKUP_TIME' THEN 'delivery_pickup_minutes'
                                    WHEN v_prefix || 'DEFAULT_COLLECTION_PICKUP_TIME' THEN 'collection_pickup_minutes'
                                    ELSE 'config' END;
            IF v_pass = 1 THEN
                IF right(upper(v_key), 8) = '_APP_URL'
                    OR v_key ~* '(TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_?KEY)' THEN
                    RETURN jsonb_build_object('result', 'read_only', 'key', v_key);
                ELSIF left(v_key, length(v_prefix)) <> v_prefix OR EXISTS (
                    SELECT 1 FROM restaurant_master o
                    WHERE o.rest_ref <> v_ref AND length(o.rest_ref) > length(v_ref)
                      AND left(v_key, length(o.rest_ref) + 1) = upper(o.rest_ref) || '_') THEN
                    RETURN jsonb_build_object('result', 'not_owned', 'key', v_key);
                ELSIF NOT EXISTS (SELECT 1 FROM ordelo_config WHERE config_key = v_key) THEN
                    RETURN jsonb_build_object('result', 'unknown_key', 'key', v_key);
                ELSIF v_setting <> 'config' AND btrim(v_text) <> ''
                    AND NOT (btrim(v_text) ~ '^[1-9][0-9]{0,2}$' AND btrim(v_text)::integer <= 180) THEN
                    RETURN jsonb_build_object('result', 'bad_minutes', 'key', v_key);
                END IF;
            ELSE
                v_new := CASE WHEN v_setting = 'config' THEN v_val
                              WHEN btrim(v_text) = '' THEN NULL
                              ELSE to_jsonb(btrim(v_text)::integer) END;
                IF restaurant_setting_change (v_ref, v_setting, CASE WHEN v_setting = 'config' THEN v_key END, v_new,
                                              p_by, 'sys-admin', NULL) THEN
                    v_changed := v_changed || to_jsonb(v_key);
                END IF;
            END IF;
        END LOOP;
    END LOOP;
    -- The same guard as restaurant_acceptance_apply, for the same reason.
    IF (v_changed ? (v_prefix || 'DEFAULT_DELIVERY_PICKUP_TIME') OR v_changed ? (v_prefix || 'DEFAULT_COLLECTION_PICKUP_TIME'))
        AND restaurant_setting_value (v_ref, 'auto_accept', NULL) = 'true'::jsonb
        AND ((SELECT minutes FROM restaurant_default_pickup_minutes (v_ref, 'delivery')) IS NULL
             OR (SELECT minutes FROM restaurant_default_pickup_minutes (v_ref, 'takeaway')) IS NULL) THEN
        RAISE EXCEPTION 'needs_defaults' USING ERRCODE = 'P0001';
    END IF;
    RETURN jsonb_build_object('result', 'ok', 'changed', v_changed);
EXCEPTION
    WHEN raise_exception THEN
        IF SQLERRM = 'needs_defaults' THEN
            RETURN jsonb_build_object('result', 'needs_defaults');  -- the block's writes are rolled back
        END IF;
        RAISE;
END;
$$;
REVOKE ALL ON FUNCTION public.sysadmin_config_save (text, jsonb, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.sysadmin_config_save (text, jsonb, text) TO service_role;
COMMENT ON FUNCTION public.sysadmin_config_save (text, jsonb, text) IS 'Save a restaurant''s own <REF>_ config keys atomically and audited; never an _APP_URL key, never inserts.';

REVOKE ALL ON FUNCTION public.restaurant_setting_target (text, text), public.restaurant_setting_value (text, text, text), public.restaurant_setting_write (text, text, text, jsonb),
    public.restaurant_setting_change (text, text, text, jsonb, text, text, uuid),
    public.restaurant_default_pickup_minutes (text, text), public.restaurant_acceptance_state (text),
    public.restaurant_acceptance_apply (text, boolean, integer, integer, text, text, text, uuid),
    public.rest_admin_acceptance_get (uuid), public.rest_admin_acceptance_set (uuid, boolean, integer, integer, text),
    public.restaurant_settings_changes (text, integer), public.restaurant_setting_revert (bigint, text)
    FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.restaurant_setting_target (text, text), public.restaurant_setting_value (text, text, text), public.restaurant_setting_write (text, text, text, jsonb),
    public.restaurant_setting_change (text, text, text, jsonb, text, text, uuid),
    public.restaurant_default_pickup_minutes (text, text), public.restaurant_acceptance_state (text),
    public.restaurant_acceptance_apply (text, boolean, integer, integer, text, text, text, uuid),
    public.rest_admin_acceptance_get (uuid), public.rest_admin_acceptance_set (uuid, boolean, integer, integer, text),
    public.restaurant_settings_changes (text, integer), public.restaurant_setting_revert (bigint, text)
    TO service_role;
