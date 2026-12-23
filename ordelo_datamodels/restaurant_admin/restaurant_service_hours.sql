-- =============================================================================================
-- ordelo_datamodels/restaurant_admin/restaurant_service_hours.sql
-- Service hours with one-date overrides (closed all day, early close, special hours) and the restaurant-dashboard editor.
-- =============================================================================================
-- LIVE CHECK    applied to live 2026-12-23 (environment portal phase 1: new and changed functions only; bodies match this file)
--               Dashboard writes stay OFF until the readers are deployed: ordelo_config REST_DASHBOARD_HOURS_EDITS (see
--               GOTCHAS). Owner decision (date overrides): docs/adr/0018-restaurant-dashboard-settings-are-audited-and-enforced-at-order-creation.md
-- OBJECTS       fn     service_hours_day(p_hours jsonb, p_date date, p_use_dates boolean) -> jsonb
--                   The interval list that applies on one London date: its override (marker = []) or the weekday's.
--               fn     service_hours_open(p_hours jsonb, p_at timestamptz, p_use_dates boolean) -> boolean
--                   Open at that moment, with the date-override and overnight-spill rule shared by every reader.
--               fn     restaurant_closed_by_override(p_rest_ref text, p_at timestamptz) -> boolean
--                   true only when a date override closes a time the weekly hours would have open (the order guard).
--               fn     service_hours_valid_day(p_intervals jsonb) -> boolean
--                   An interval list is well formed: [["HH:MM","HH:MM"], ...], start < 24:00, start < end <= 48:00, no overlap.
--               fn     hours_edits_enabled(p_rest_ref text) -> boolean
--                   The rollout gate for dashboard hours writes (ordelo_config REST_DASHBOARD_HOURS_EDITS).
--               fn     rest_admin_edits_regular(p_phone text, p_rest_ref text) -> boolean
--                   The dashboard actor is an active regular admin of the restaurant: their hours edits change the regular hours.
--               fn     rest_admin_hours_change(p_rest_ref text, p_phone text, p_setting text, p_key text, p_value jsonb, p_session uuid) -> boolean
--                   restaurant_setting_change() for a dashboard hours write, on the regular copy for a regular admin.
--               fn     rest_admin_hours_get(p_session_id uuid) -> jsonb
--                   Editable weekly hours, upcoming date overrides, current mode, edit target and gate for the session's restaurant.
--               fn     rest_admin_hours_write_actor(p_session_id uuid) -> TABLE(phone text, rest_ref text)
--                   Lock the restaurant and recheck the session before a dashboard hours write.
--               fn     rest_admin_hours_check(p_rest_ref text, p_date date) -> jsonb
--                   Shared gate and date-window check for date writes; NULL when allowed, else disabled | bad_date.
--               fn     service_hours_cut_day(p_hours jsonb, p_date date, p_from text) -> jsonb
--                   The intervals kept when closing a date from a time: earlier ones, the containing one cut, later ones dropped.
--               fn     service_hours_upcoming_dates(p_hours jsonb, p_today date) -> jsonb
--                   The date overrides from a date on, keyed by date.
--               fn     rest_admin_hours_close_date(p_session_id uuid, p_date date, p_from text) -> jsonb
--                   Close all day (p_from NULL) or from a local time on one date.
--               fn     sysadmin_hours_dates(p_rest_ref text) -> jsonb
--                   Sys-admin read of one restaurant's upcoming date overrides, mode, edit target, last date and edit gate.
--               fn     sysadmin_hours_date_save(p_rest_ref text, p_date date, p_action text, p_intervals jsonb, p_from text, p_by text) -> jsonb
--                   Sys-admin set, close or clear of one date override, with the restaurant's own rules, via 'sys-admin'.
--               fn     rest_admin_hours_set_date(p_session_id uuid, p_date date, p_intervals jsonb) -> jsonb
--                   Special hours for one date ([] = closed all day).
--               fn     rest_admin_hours_clear_date(p_session_id uuid, p_date date) -> jsonb
--                   Remove a date override: the weekly hours apply again.
--               fn     rest_admin_hours_set_weekly(p_session_id uuid, p_day text, p_intervals jsonb) -> jsonb
--                   Change one weekday's editable hours.
-- REQUIRES      core/restaurant_master.sql, core/ordelo_config.sql
--               admin_dashboard/auth_sessions.sql (rest_admin_session_actor)
--               restaurant_admin/admin_membership.sql (restaurant_admin_membership, for rest_admin_edits_regular)
--               restaurant_admin/restaurant_settings.sql (restaurant_setting_change: settings hours_date / hours_weekly)
-- HOW TO RUN    Supabase SQL editor, whole file. Safe to re-run: CREATE OR REPLACE.
--               Apply the REQUIRES files first. No BEGIN/COMMIT: each statement stands alone.
-- SIDE EFFECTS  none (the gate row is created by the operator when enabling)
-- HOW IT FITS   Storage (restaurant_master.service_hours_json), owner-confirmed shape:
--                 {"mon": [["12:00","22:00"]], ..., "sun": [...], "dates": {"2026-12-25": [["00:00","00:01"]],
--                                                                         "2026-12-24": [["12:00","18:00"]]}}
--               A date in "dates" is a London calendar date. Its list REPLACES that weekday's hours for that date only.
--               [["00:00","00:01"]] (the owner's all-day marker) and [] both mean closed all day. Spill-over rule shared by
--               every reader: a date with an override is described ONLY by its own list (yesterday's past-midnight hours do not
--               spill into it); an override's own interval may run past 24:00 into the next day unless that day has an
--               override too. Readers: restaurant-frontend utils/openingHours.ts (resolveServiceHoursForWeek),
--               OrdeloAgent utils_common/web_ordering/availability.py (opening), restaurant-agents
--               services/service_hours/schedule.py (WeeklySchedule.from_dict), and restaurant_closed_by_override() here,
--               which create_food_order_with_items() calls through order_intake_block() (ordering/order_intake_guard.sql)
--               so a closed date also refuses an order from a stale screen. The guard only refuses what an override closed:
--               it never adds the weekly-hours check the database has never made.
--               Early close: keep the earlier intervals of that date, cut the one containing the time, drop later ones.
--               The editor uses regular hours in live/closed. In test it uses the regular hours for an active regular admin
--               (who can open the dashboard in test, auth_sessions.sql; owner decision 2026-12-16: their edits are kept for
--               go-live while the 24-hour test hours stay in force) and the in-force hours for a tester who is not a regular
--               admin. rest_admin_hours_get returns that choice as `target` (regular | current). The order guard still reads
--               only the in-force hours. Every write goes through restaurant_setting_change() (audited undo, with the target).
-- LIFECYCLE     RESULT VOCABULARY (jsonb {result, ...})
--                 rest_admin_hours_get:          ok (+ mode, target regular | current) | not_authorised
--                 rest_admin_hours_close_date / _set_date / _clear_date / _set_weekly:
--                     ok | disabled (gate off) | bad_date (past or > 90 days) | bad_time | bad_intervals | bad_day |
--                     unchanged | not_authorised
--                 sysadmin_hours_dates:          ok (+ rest_ref, mode, target, today, last_date, editable, dates) | not_found
--                 sysadmin_hours_date_save:      ok (+ date, target, intervals) | unchanged | disabled | bad_date | bad_time |
--                     bad_intervals | not_found | bad_payload   (p_action: set | close | clear)
-- CALLED BY     rest_admin_hours_*:
--                 frontend  restaurant-frontend/lib/rest-admin-rpc.ts (app/api/rest-admin/settings/hours/route.ts)
--               sysadmin_hours_dates, sysadmin_hours_date_save:
--                 frontend  restaurant-frontend/app/api/sys-admin/restaurants/[rest_ref]/dates/route.ts (GET, POST)
--               service_hours_cut_day: sql rest_admin_hours_close_date(), sysadmin_hours_date_save()
--               service_hours_upcoming_dates: sql rest_admin_hours_get(), sysadmin_hours_dates()
--               restaurant_closed_by_override:
--                 sql       order_intake_block() (ordering/order_intake_guard.sql)
--               service_hours_day, service_hours_open, service_hours_valid_day, hours_edits_enabled,
--               rest_admin_edits_regular, rest_admin_hours_change:
--                 sql       the functions above
-- PYTHON MODEL  none
-- SECURITY      Every function: REVOKE ALL FROM PUBLIC, anon, authenticated; granted to service_role.
-- TESTS         tests/sql/test_restaurant_service_hours_sql.py
-- GOTCHAS       Deployed readers that predate "dates": restaurant-agents parse_week() RAISES on any non-weekday key, so a
--                 date override on ELAS/CHKS, BNAT or SFCS breaks WhatsApp ordering until restaurant-agents with the new
--                 schedule.py is deployed. The gate REST_DASHBOARD_HOURS_EDITS ('all' or a comma list of rest_refs; absent =
--                 off) must list only restaurants whose every reader is upgraded. The old frontend ignores "dates" (no crash,
--                 but shows weekly hours), so deploy the frontend too before enabling.
--               sysadmin_restaurant_save keeps the editable target's stored "dates" when it replaces weekly hours.
--               The restaurant lock keeps an early-close calculation on the same mode and schedule as its write.
--               The sys-admin functions are not a regular admin's edit: in test mode they change only the in-force hours
--               (target current, discarded when the restaurant leaves test), and the page must say so. They honour the same
--               gate REST_DASHBOARD_HOURS_EDITS: sysadmin_hours_dates shows editable false and a save answers disabled.
-- SEE ALSO      ordering/order_intake_guard.sql, restaurant_admin/restaurant_settings.sql
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- service_hours_day / service_hours_open: the shared reading rule.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.service_hours_day (p_hours jsonb, p_date date, p_use_dates boolean)
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SET search_path = public, pg_temp
    AS $$
    SELECT CASE
        WHEN p_use_dates AND jsonb_typeof(p_hours -> 'dates' -> to_char(p_date, 'YYYY-MM-DD')) = 'array' THEN
            CASE WHEN p_hours -> 'dates' -> to_char(p_date, 'YYYY-MM-DD') = '[["00:00","00:01"]]'::jsonb THEN '[]'::jsonb
                 ELSE p_hours -> 'dates' -> to_char(p_date, 'YYYY-MM-DD') END
        ELSE coalesce(p_hours -> (ARRAY['mon','tue','wed','thu','fri','sat','sun'])[extract(isodow FROM p_date)::int], '[]'::jsonb)
    END
$$;

CREATE OR REPLACE FUNCTION public.service_hours_open (p_hours jsonb, p_at timestamptz, p_use_dates boolean)
    RETURNS boolean
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_local timestamp := p_at AT TIME ZONE 'Europe/London';
    v_day date := v_local::date;
    v_min int := extract(hour FROM v_local)::int * 60 + extract(minute FROM v_local)::int;
    iv jsonb;
    s int;
    e int;
BEGIN
    FOR iv IN SELECT jsonb_array_elements(service_hours_day (p_hours, v_day, p_use_dates)) LOOP
        s := split_part(iv ->> 0, ':', 1)::int * 60 + split_part(iv ->> 0, ':', 2)::int;
        e := split_part(iv ->> 1, ':', 1)::int * 60 + split_part(iv ->> 1, ':', 2)::int;
        IF s <= v_min AND v_min < e THEN
            RETURN TRUE;
        END IF;
    END LOOP;
    -- yesterday's past-midnight hours spill into today, unless today has its own override
    IF p_use_dates AND jsonb_typeof(p_hours -> 'dates' -> to_char(v_day, 'YYYY-MM-DD')) = 'array' THEN
        RETURN FALSE;
    END IF;
    FOR iv IN SELECT jsonb_array_elements(service_hours_day (p_hours, v_day - 1, p_use_dates)) LOOP
        e := split_part(iv ->> 1, ':', 1)::int * 60 + split_part(iv ->> 1, ':', 2)::int;
        IF e > 1440 AND v_min + 1440 < e THEN
            RETURN TRUE;
        END IF;
    END LOOP;
    RETURN FALSE;
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- restaurant_closed_by_override: the order guard's question. Never raises: malformed hours = no opinion (false).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.restaurant_closed_by_override (p_rest_ref text, p_at timestamptz)
    RETURNS boolean
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_hours jsonb;
BEGIN
    SELECT service_hours_json INTO v_hours FROM restaurant_master WHERE rest_ref = upper(p_rest_ref);
    IF v_hours IS NULL OR jsonb_typeof(v_hours -> 'dates') IS DISTINCT FROM 'object' THEN
        RETURN FALSE;
    END IF;
    RETURN service_hours_open (v_hours, p_at, FALSE) AND NOT service_hours_open (v_hours, p_at, TRUE);
EXCEPTION
    WHEN OTHERS THEN
        RETURN FALSE;
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- service_hours_valid_day: [["HH:MM","HH:MM"], ...], minutes 0-59, start < 24:00, start < end <= 48:00, sorted, no overlap.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.service_hours_valid_day (p_intervals jsonb)
    RETURNS boolean
    LANGUAGE plpgsql
    IMMUTABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    iv jsonb;
    s int;
    e int;
    prev_end int := -1;
BEGIN
    IF jsonb_typeof(p_intervals) IS DISTINCT FROM 'array' OR jsonb_array_length(p_intervals) > 6 THEN
        RETURN FALSE;
    END IF;
    FOR iv IN SELECT jsonb_array_elements(p_intervals) LOOP
        IF jsonb_typeof(iv) <> 'array' OR jsonb_array_length(iv) <> 2
            OR NOT (iv ->> 0 ~ '^[0-9]{2}:[0-5][0-9]$' AND iv ->> 1 ~ '^[0-9]{2}:[0-5][0-9]$') THEN
            RETURN FALSE;
        END IF;
        s := split_part(iv ->> 0, ':', 1)::int * 60 + split_part(iv ->> 0, ':', 2)::int;
        e := split_part(iv ->> 1, ':', 1)::int * 60 + split_part(iv ->> 1, ':', 2)::int;
        IF s >= 1440 OR e <= s OR e > 2880 OR s < prev_end THEN
            RETURN FALSE;
        END IF;
        prev_end := e;
    END LOOP;
    RETURN TRUE;
END;
$$;

CREATE OR REPLACE FUNCTION public.hours_edits_enabled (p_rest_ref text)
    RETURNS boolean
    LANGUAGE sql
    STABLE
    SET search_path = public, pg_temp
    AS $$
    SELECT coalesce((
        SELECT btrim(config_value) = 'all'
            OR upper(p_rest_ref) = ANY (SELECT upper(btrim(x)) FROM unnest(string_to_array(config_value, ',')) x)
        FROM ordelo_config WHERE config_key = 'REST_DASHBOARD_HOURS_EDITS'), FALSE)
$$;

-- ---------------------------------------------------------------------------------------------
-- Dashboard RPCs (session-bound; writes audited through restaurant_setting_change).
-- ---------------------------------------------------------------------------------------------
-- rest_admin_edits_regular: an active regular admin edits the regular hours, even while the restaurant is in test.
CREATE OR REPLACE FUNCTION public.rest_admin_edits_regular (p_phone text, p_rest_ref text)
    RETURNS boolean
    LANGUAGE sql
    STABLE
    SET search_path = public, pg_temp
    AS $$
    SELECT EXISTS (SELECT 1 FROM restaurant_admin_membership m
                   WHERE m.phone = p_phone AND m.rest_ref = upper(p_rest_ref) AND m.removed_at IS NULL)
$$;

-- rest_admin_hours_change: the audited write for the dashboard, asking restaurant_setting_target() for the regular
-- copy when the actor is a regular admin (only matters in test). The transaction-local flag is restored afterwards.
CREATE OR REPLACE FUNCTION public.rest_admin_hours_change (p_rest_ref text, p_phone text, p_setting text, p_key text,
    p_value jsonb, p_session uuid)
    RETURNS boolean
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_prev text := current_setting('ordelo.setting_target', true);
    v_changed boolean;
BEGIN
    IF rest_admin_edits_regular (p_phone, p_rest_ref) THEN
        PERFORM set_config('ordelo.setting_target', 'regular', true);
    END IF;
    v_changed := restaurant_setting_change (p_rest_ref, p_setting, p_key, p_value, p_phone, 'dashboard', p_session);
    PERFORM set_config('ordelo.setting_target', coalesce(v_prev, ''), true);
    RETURN v_changed;
END;
$$;

CREATE OR REPLACE FUNCTION public.rest_admin_hours_get (p_session_id uuid)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    a record;
    v_hours jsonb;
    v_mode text;
    v_target text;
    v_today date := (now() AT TIME ZONE 'Europe/London')::date;
BEGIN
    SELECT * INTO a FROM rest_admin_session_actor (p_session_id);
    SELECT mode INTO v_mode FROM restaurant_master WHERE rest_ref = a.rest_ref;
    v_target := CASE WHEN v_mode = 'test' AND NOT rest_admin_edits_regular (a.phone, a.rest_ref) THEN 'current' ELSE 'regular' END;
    SELECT CASE WHEN v_target = 'current' THEN service_hours_json ELSE regular_hours_json END
        INTO v_hours FROM restaurant_master WHERE rest_ref = a.rest_ref;
    RETURN jsonb_build_object(
        'result', 'ok', 'rest_ref', a.rest_ref, 'mode', v_mode, 'target', v_target, 'today', v_today,
        'editable', hours_edits_enabled (a.rest_ref),
        'weekly', (SELECT coalesce(jsonb_object_agg(d, coalesce(v_hours -> d, '[]'::jsonb)), '{}'::jsonb)
                   FROM unnest(ARRAY['mon','tue','wed','thu','fri','sat','sun']) d),
        'dates', service_hours_upcoming_dates (v_hours, v_today));
EXCEPTION
    WHEN invalid_authorization_specification THEN
        RETURN jsonb_build_object('result', 'not_authorised');
END;
$$;

COMMENT ON FUNCTION public.rest_admin_hours_get (uuid) IS 'Read the session restaurant mode, editable hours, edit target and edit gate.';

-- Resolve a dashboard writer and serialize with mode, roster and hours edits before rechecking access.
-- Returns the authorised actor or raises 28000, which the dashboard RPCs map to not_authorised.
CREATE OR REPLACE FUNCTION public.rest_admin_hours_write_actor (p_session_id uuid)
    RETURNS TABLE (phone text, rest_ref text)
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    a record;
BEGIN
    SELECT * INTO a FROM rest_admin_session_actor (p_session_id);
    PERFORM 1 FROM restaurant_master rm WHERE rm.rest_ref = a.rest_ref FOR UPDATE;
    RETURN QUERY SELECT s.phone, s.rest_ref FROM rest_admin_session_actor (p_session_id) s;
END;
$$;
REVOKE ALL ON FUNCTION public.rest_admin_hours_write_actor (uuid) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.rest_admin_hours_write_actor (uuid) TO service_role;
COMMENT ON FUNCTION public.rest_admin_hours_write_actor (uuid) IS 'Lock the restaurant and recheck dashboard access before a service-hours change.';

-- Shared checks for a date write: gate and date window. Returns NULL when allowed, else the refusal.
CREATE OR REPLACE FUNCTION public.rest_admin_hours_check (p_rest_ref text, p_date date)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_today date := (now() AT TIME ZONE 'Europe/London')::date;
BEGIN
    IF NOT hours_edits_enabled (p_rest_ref) THEN
        RETURN jsonb_build_object('result', 'disabled');
    ELSIF p_date IS NULL OR p_date < v_today OR p_date > v_today + 90 THEN
        RETURN jsonb_build_object('result', 'bad_date');
    END IF;
    RETURN NULL;
END;
$$;

-- "Close from a time": the intervals of that date before p_from ('HH:MM', already validated), the one containing it cut
-- at p_from, later ones dropped. Shared by the restaurant's own close and the sys-admin close.
CREATE OR REPLACE FUNCTION public.service_hours_cut_day (p_hours jsonb, p_date date, p_from text)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_cut int := split_part(p_from, ':', 1)::int * 60 + split_part(p_from, ':', 2)::int;
    iv jsonb;
    s int;
    e int;
    v_out jsonb := '[]'::jsonb;
BEGIN
    FOR iv IN SELECT jsonb_array_elements(service_hours_day (p_hours, p_date, TRUE)) LOOP
        s := split_part(iv ->> 0, ':', 1)::int * 60 + split_part(iv ->> 0, ':', 2)::int;
        e := split_part(iv ->> 1, ':', 1)::int * 60 + split_part(iv ->> 1, ':', 2)::int;
        IF s < v_cut THEN  -- keep earlier intervals; cut the one containing the time; drop later ones
            v_out := v_out || jsonb_build_array(jsonb_build_array(iv ->> 0,
                CASE WHEN e > v_cut THEN p_from ELSE iv ->> 1 END));
        END IF;
    END LOOP;
    RETURN v_out;
END;
$$;

-- The date overrides from p_today on, as one object keyed by date. Shared by the restaurant's own read and the sys-admin read.
CREATE OR REPLACE FUNCTION public.service_hours_upcoming_dates (p_hours jsonb, p_today date)
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SET search_path = public, pg_temp
    AS $$
    SELECT coalesce(jsonb_object_agg(k, v ORDER BY k), '{}'::jsonb)
    FROM jsonb_each(CASE WHEN jsonb_typeof(p_hours -> 'dates') = 'object' THEN p_hours -> 'dates' ELSE '{}' END) x (k, v)
    WHERE k >= to_char(p_today, 'YYYY-MM-DD')
$$;

CREATE OR REPLACE FUNCTION public.rest_admin_hours_set_date (p_session_id uuid, p_date date, p_intervals jsonb)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    a record;
    v_refusal jsonb;
    v_value jsonb := CASE WHEN p_intervals = '[]'::jsonb THEN '[["00:00","00:01"]]'::jsonb ELSE p_intervals END;
BEGIN
    SELECT * INTO a FROM rest_admin_hours_write_actor (p_session_id);
    v_refusal := rest_admin_hours_check (a.rest_ref, p_date);
    IF v_refusal IS NOT NULL THEN
        RETURN v_refusal;
    END IF;
    IF NOT service_hours_valid_day (v_value) THEN
        RETURN jsonb_build_object('result', 'bad_intervals');
    END IF;
    IF NOT rest_admin_hours_change (a.rest_ref, a.phone, 'hours_date', to_char(p_date, 'YYYY-MM-DD'), v_value, p_session_id) THEN
        RETURN jsonb_build_object('result', 'unchanged');
    END IF;
    RETURN jsonb_build_object('result', 'ok', 'date', p_date, 'intervals', v_value);
EXCEPTION
    WHEN invalid_authorization_specification THEN
        RETURN jsonb_build_object('result', 'not_authorised');
END;
$$;

CREATE OR REPLACE FUNCTION public.rest_admin_hours_close_date (p_session_id uuid, p_date date, p_from text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    a record;
    v_refusal jsonb;
    v_hours jsonb;
    v_out jsonb := '[]'::jsonb;
BEGIN
    SELECT * INTO a FROM rest_admin_hours_write_actor (p_session_id);
    v_refusal := rest_admin_hours_check (a.rest_ref, p_date);
    IF v_refusal IS NOT NULL THEN
        RETURN v_refusal;
    END IF;
    IF p_from IS NOT NULL THEN
        IF p_from !~ '^([01][0-9]|2[0-3]):[0-5][0-9]$' THEN
            RETURN jsonb_build_object('result', 'bad_time');
        END IF;
        SELECT CASE WHEN mode = 'test' AND NOT rest_admin_edits_regular (a.phone, a.rest_ref) THEN service_hours_json
                    ELSE regular_hours_json END
            INTO v_hours FROM restaurant_master WHERE rest_ref = a.rest_ref;
        v_out := service_hours_cut_day (v_hours, p_date, p_from);
    END IF;
    RETURN rest_admin_hours_set_date (p_session_id, p_date, v_out);
EXCEPTION
    WHEN invalid_authorization_specification THEN
        RETURN jsonb_build_object('result', 'not_authorised');
END;
$$;

CREATE OR REPLACE FUNCTION public.rest_admin_hours_clear_date (p_session_id uuid, p_date date)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    a record;
    v_refusal jsonb;
BEGIN
    SELECT * INTO a FROM rest_admin_hours_write_actor (p_session_id);
    v_refusal := rest_admin_hours_check (a.rest_ref, p_date);
    IF v_refusal IS NOT NULL THEN
        RETURN v_refusal;
    END IF;
    IF NOT rest_admin_hours_change (a.rest_ref, a.phone, 'hours_date', to_char(p_date, 'YYYY-MM-DD'), NULL, p_session_id) THEN
        RETURN jsonb_build_object('result', 'unchanged');
    END IF;
    RETURN jsonb_build_object('result', 'ok', 'date', p_date);
EXCEPTION
    WHEN invalid_authorization_specification THEN
        RETURN jsonb_build_object('result', 'not_authorised');
END;
$$;

CREATE OR REPLACE FUNCTION public.rest_admin_hours_set_weekly (p_session_id uuid, p_day text, p_intervals jsonb)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    a record;
BEGIN
    SELECT * INTO a FROM rest_admin_hours_write_actor (p_session_id);
    IF NOT hours_edits_enabled (a.rest_ref) THEN
        RETURN jsonb_build_object('result', 'disabled');
    ELSIF p_day IS NULL OR p_day NOT IN ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun') THEN
        RETURN jsonb_build_object('result', 'bad_day');
    ELSIF NOT service_hours_valid_day (p_intervals) THEN
        RETURN jsonb_build_object('result', 'bad_intervals');
    END IF;
    IF NOT rest_admin_hours_change (a.rest_ref, a.phone, 'hours_weekly', p_day, p_intervals, p_session_id) THEN
        RETURN jsonb_build_object('result', 'unchanged');
    END IF;
    RETURN jsonb_build_object('result', 'ok', 'day', p_day, 'intervals', p_intervals);
EXCEPTION
    WHEN invalid_authorization_specification THEN
        RETURN jsonb_build_object('result', 'not_authorised');
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- Sys-admin date overrides: the same rules and results as the restaurant's own functions above (same gate, window,
-- validation and cut helpers), found by rest_ref and recorded with via 'sys-admin'. A sys-admin is not a regular admin,
-- so in test mode the edit changes only the in-force hours (target 'current', discarded when the restaurant leaves test);
-- outside test it changes the regular hours (target 'regular'). restaurant_setting_target() is the one rule for the choice.
-- ---------------------------------------------------------------------------------------------
-- sysadmin_hours_dates(p_rest_ref) -> {result: ok | not_found, rest_ref, mode, target, today, last_date, editable, dates}
--   dates: the overrides from today on; last_date: the last date a write accepts. editable is false while the gate
--   REST_DASHBOARD_HOURS_EDITS does not list the restaurant (the dates are still shown; saves answer disabled).
CREATE OR REPLACE FUNCTION public.sysadmin_hours_dates (p_rest_ref text)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_mode text;
    v_target text;
    v_hours jsonb;
    v_today date := (now() AT TIME ZONE 'Europe/London')::date;
BEGIN
    SELECT mode INTO v_mode FROM restaurant_master WHERE rest_ref = p_rest_ref;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    v_target := restaurant_setting_target (p_rest_ref, 'hours_date');
    SELECT CASE WHEN v_target = 'current' THEN service_hours_json ELSE regular_hours_json END
        INTO v_hours FROM restaurant_master WHERE rest_ref = p_rest_ref;
    RETURN jsonb_build_object(
        'result', 'ok', 'rest_ref', p_rest_ref, 'mode', v_mode, 'target', v_target, 'today', v_today,
        'last_date', v_today + 90, 'editable', hours_edits_enabled (p_rest_ref),
        'dates', service_hours_upcoming_dates (v_hours, v_today));
END;
$$;

-- sysadmin_hours_date_save(p_rest_ref, p_date, p_action, p_intervals, p_from, p_by) -> jsonb
--   p_action 'set' (p_intervals; [] = closed all day), 'close' (all day, or from p_from 'HH:MM') or 'clear' (the weekly hours
--   apply again). Results: ok | unchanged | disabled | bad_date | bad_time | bad_intervals | not_found | bad_payload. Checked in
--   that order of the restaurant's own functions: gate and date window first, then the action's input. ok adds date, target
--   and (not for clear) the stored intervals.
CREATE OR REPLACE FUNCTION public.sysadmin_hours_date_save (p_rest_ref text, p_date date, p_action text, p_intervals jsonb,
    p_from text, p_by text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_refusal jsonb;
    v_target text;
    v_hours jsonb;
    v_value jsonb;
    v_key text;
BEGIN
    IF p_action IS NULL OR p_action NOT IN ('set', 'close', 'clear') OR nullif(btrim(p_by), '') IS NULL THEN
        RETURN jsonb_build_object('result', 'bad_payload');
    END IF;
    PERFORM 1 FROM restaurant_master WHERE rest_ref = p_rest_ref FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    v_refusal := rest_admin_hours_check (p_rest_ref, p_date);
    IF v_refusal IS NOT NULL THEN
        RETURN v_refusal;
    END IF;
    v_key := to_char(p_date, 'YYYY-MM-DD');
    v_target := restaurant_setting_target (p_rest_ref, 'hours_date');
    IF p_action = 'set' THEN
        v_value := p_intervals;
    ELSIF p_action = 'close' THEN
        v_value := '[]'::jsonb;
        IF p_from IS NOT NULL THEN
            IF p_from !~ '^([01][0-9]|2[0-3]):[0-5][0-9]$' THEN
                RETURN jsonb_build_object('result', 'bad_time');
            END IF;
            SELECT CASE WHEN v_target = 'current' THEN service_hours_json ELSE regular_hours_json END
                INTO v_hours FROM restaurant_master WHERE rest_ref = p_rest_ref;
            v_value := service_hours_cut_day (v_hours, p_date, p_from);
        END IF;
    END IF;
    IF p_action <> 'clear' THEN
        IF v_value = '[]'::jsonb THEN
            v_value := '[["00:00","00:01"]]'::jsonb;  -- the all-day marker, as the restaurant's own set_date stores it
        END IF;
        IF NOT service_hours_valid_day (v_value) THEN
            RETURN jsonb_build_object('result', 'bad_intervals');
        END IF;
    END IF;
    IF NOT restaurant_setting_change (p_rest_ref, 'hours_date', v_key, v_value, p_by, 'sys-admin', NULL) THEN
        RETURN jsonb_build_object('result', 'unchanged');
    END IF;
    RETURN jsonb_build_object('result', 'ok', 'date', p_date, 'target', v_target)
        || CASE WHEN p_action = 'clear' THEN '{}'::jsonb ELSE jsonb_build_object('intervals', v_value) END;
END;
$$;

REVOKE ALL ON FUNCTION public.service_hours_cut_day (jsonb, date, text), public.service_hours_upcoming_dates (jsonb, date),
    public.sysadmin_hours_dates (text), public.sysadmin_hours_date_save (text, date, text, jsonb, text, text)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.service_hours_cut_day (jsonb, date, text), public.service_hours_upcoming_dates (jsonb, date),
    public.sysadmin_hours_dates (text), public.sysadmin_hours_date_save (text, date, text, jsonb, text, text)
    TO service_role;

COMMENT ON FUNCTION public.service_hours_cut_day (jsonb, date, text) IS 'The intervals of one date kept when closing from a time: earlier ones, the containing one cut, later ones dropped.';
COMMENT ON FUNCTION public.service_hours_upcoming_dates (jsonb, date) IS 'The date overrides of an hours object from a given date on, keyed by date.';
COMMENT ON FUNCTION public.sysadmin_hours_dates (text) IS 'Sys-admin read of one restaurant''s upcoming date overrides, edit target and edit gate.';
COMMENT ON FUNCTION public.sysadmin_hours_date_save (text, date, text, jsonb, text, text) IS 'Sys-admin set, close or clear of one date override with the restaurant''s own rules, audited via sys-admin.';

REVOKE ALL ON FUNCTION public.service_hours_day (jsonb, date, boolean), public.service_hours_open (jsonb, timestamptz, boolean),
    public.restaurant_closed_by_override (text, timestamptz), public.service_hours_valid_day (jsonb),
    public.hours_edits_enabled (text), public.rest_admin_edits_regular (text, text),
    public.rest_admin_hours_change (text, text, text, text, jsonb, uuid),
    public.rest_admin_hours_get (uuid), public.rest_admin_hours_check (text, date),
    public.rest_admin_hours_set_date (uuid, date, jsonb), public.rest_admin_hours_close_date (uuid, date, text),
    public.rest_admin_hours_clear_date (uuid, date), public.rest_admin_hours_set_weekly (uuid, text, jsonb)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.service_hours_day (jsonb, date, boolean), public.service_hours_open (jsonb, timestamptz, boolean),
    public.restaurant_closed_by_override (text, timestamptz), public.service_hours_valid_day (jsonb),
    public.hours_edits_enabled (text), public.rest_admin_edits_regular (text, text),
    public.rest_admin_hours_change (text, text, text, text, jsonb, uuid),
    public.rest_admin_hours_get (uuid), public.rest_admin_hours_check (text, date),
    public.rest_admin_hours_set_date (uuid, date, jsonb), public.rest_admin_hours_close_date (uuid, date, text),
    public.rest_admin_hours_clear_date (uuid, date), public.rest_admin_hours_set_weekly (uuid, text, jsonb)
    TO service_role;
