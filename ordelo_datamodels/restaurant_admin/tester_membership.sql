-- =============================================================================================
-- ordelo_datamodels/restaurant_admin/tester_membership.sql
-- Per-restaurant tester membership and history.
-- =============================================================================================
-- LIVE CHECK    pending approved rollout; do not apply without owner approval.
-- OBJECTS       table  restaurant_tester_membership
--                   Active and removed per-restaurant tester memberships.
--               fn     admin_tester_add(p_rest_ref text, p_phone text, p_name text, p_by text) -> jsonb
--                   Add a tester, creating a person if needed.
--               fn     admin_tester_remove(p_rest_ref text, p_phone text, p_by text) -> jsonb
--                   Soft-remove a tester, protecting the last tester in test mode.
--               fn     admin_testers(p_rest_ref text) -> jsonb
--                   List active testers and history.
-- REQUIRES      core/restaurant_master.sql, restaurant_admin/admin_roster.sql.
-- HOW TO RUN    Apply after REQUIRES and before admin_membership.sql and restaurant_mode.sql.
-- SIDE EFFECTS  Tester writes trigger test-roster projection once restaurant_mode.sql is applied.
-- HOW IT FITS   Test-mode admins are active tester memberships for that restaurant, not global flags.
-- LIFECYCLE     Add: ok | bad_phone | not_found | already_tester. Remove: ok | not_found | not_tester | last_tester.
--               List: ok | not_found; removed rows remain as history.
-- CALLED BY     ordelo/admin_roster.py tester_add, tester_remove, testers; rest_update.py admin-tester;
--               restaurant_admin/restaurant_mode.sql projection.
-- PYTHON MODEL  ordelo/admin_roster.py (tester_add, tester_remove, testers).
-- SECURITY      RLS enabled; table and functions restricted to service_role.
-- TESTS         tests/sql/test_tester_membership_sql.py, tests/ordelo/test_admin_roster.py.
-- GOTCHAS       Writers take the tester advisory lock before the restaurant row lock, matching mode switching.
-- SEE ALSO      restaurant_admin/admin_membership.sql, restaurant_admin/restaurant_mode.sql, docs/restaurant-mode.md.
-- =============================================================================================

-- Tester history; at most one active row per phone and restaurant.
CREATE TABLE IF NOT EXISTS public.restaurant_tester_membership (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    rest_ref text NOT NULL REFERENCES public.restaurant_master (rest_ref) ON DELETE CASCADE,
    phone text NOT NULL REFERENCES public.restaurant_admin (phone) ON DELETE CASCADE,
    added_by text,
    added_at timestamptz NOT NULL DEFAULT now(),
    removed_at timestamptz, -- NULL means active
    removed_by text
);
CREATE UNIQUE INDEX IF NOT EXISTS restaurant_tester_membership_active_uidx
    ON public.restaurant_tester_membership (rest_ref, phone) WHERE removed_at IS NULL;
ALTER TABLE public.restaurant_tester_membership ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.restaurant_tester_membership FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON TABLE public.restaurant_tester_membership TO service_role;
COMMENT ON TABLE public.restaurant_tester_membership IS 'Per-restaurant test admins, including removed membership history.';

-- Atomically add a normalized phone, creating its WhatsApp-only person record if missing.
-- Returns ok, bad_phone, not_found, or already_tester; the latter three write nothing.
CREATE OR REPLACE FUNCTION public.admin_tester_add (p_rest_ref text, p_phone text, p_name text, p_by text)
    RETURNS jsonb LANGUAGE plpgsql SET search_path = public AS $$
DECLARE
    v_phone text := admin_phone_digits (p_phone);
BEGIN
    IF v_phone IS NULL THEN RETURN jsonb_build_object('result', 'bad_phone'); END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('ordelo.restaurant_mode_testers', 0));
    PERFORM 1 FROM restaurant_master WHERE rest_ref = p_rest_ref FOR UPDATE;
    IF NOT FOUND THEN RETURN jsonb_build_object('result', 'not_found'); END IF;
    IF EXISTS (SELECT 1 FROM restaurant_tester_membership WHERE rest_ref = p_rest_ref AND phone = v_phone AND removed_at IS NULL) THEN
        RETURN jsonb_build_object('result', 'already_tester');
    END IF;
    INSERT INTO restaurant_admin (phone, name) VALUES (v_phone, p_name)
    ON CONFLICT (phone) DO UPDATE SET name = EXCLUDED.name, updated_at = now() WHERE EXCLUDED.name IS NOT NULL;
    INSERT INTO restaurant_tester_membership (rest_ref, phone, added_by) VALUES (p_rest_ref, v_phone, p_by);
    RETURN jsonb_build_object('result', 'ok');
END;
$$;
REVOKE ALL ON FUNCTION public.admin_tester_add (text, text, text, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.admin_tester_add (text, text, text, text) TO service_role;
COMMENT ON FUNCTION public.admin_tester_add (text, text, text, text) IS 'Add a tester to one restaurant, creating a person if needed.';

-- Soft-remove an active tester; keep the last tester while the restaurant is in test mode.
-- Returns ok, not_found, not_tester, or last_tester; refusals write nothing.
CREATE OR REPLACE FUNCTION public.admin_tester_remove (p_rest_ref text, p_phone text, p_by text)
    RETURNS jsonb LANGUAGE plpgsql SET search_path = public AS $$
DECLARE
    v_mode text;
    v_id bigint;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('ordelo.restaurant_mode_testers', 0));
    SELECT mode INTO v_mode FROM restaurant_master WHERE rest_ref = p_rest_ref FOR UPDATE;
    IF NOT FOUND THEN RETURN jsonb_build_object('result', 'not_found'); END IF;
    SELECT id INTO v_id FROM restaurant_tester_membership
    WHERE rest_ref = p_rest_ref AND phone = admin_phone_digits (p_phone) AND removed_at IS NULL;
    IF NOT FOUND THEN RETURN jsonb_build_object('result', 'not_tester'); END IF;
    IF v_mode = 'test' AND NOT EXISTS (SELECT 1 FROM restaurant_tester_membership
                                      WHERE rest_ref = p_rest_ref AND removed_at IS NULL AND id <> v_id) THEN
        RETURN jsonb_build_object('result', 'last_tester');
    END IF;
    UPDATE restaurant_tester_membership SET removed_at = now(), removed_by = p_by WHERE id = v_id;
    RETURN jsonb_build_object('result', 'ok');
END;
$$;
REVOKE ALL ON FUNCTION public.admin_tester_remove (text, text, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.admin_tester_remove (text, text, text) TO service_role;
COMMENT ON FUNCTION public.admin_tester_remove (text, text, text) IS 'Remove a tester, protecting the last tester while in test mode.';

-- Return active testers ordered by added_at and id and removed rows newest first.
-- Returns {result, testers, history}; unknown restaurants return not_found with empty arrays.
CREATE OR REPLACE FUNCTION public.admin_testers (p_rest_ref text)
    RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path = public AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM restaurant_master WHERE rest_ref = p_rest_ref) THEN
        RETURN jsonb_build_object('result', 'not_found', 'testers', '[]'::jsonb, 'history', '[]'::jsonb);
    END IF;
    RETURN (SELECT jsonb_build_object('result', 'ok',
        'testers', coalesce(jsonb_agg(jsonb_build_object('phone', t.phone, 'name', a.name,
            'linked', a.tuid IS NOT NULL, 'channels', a.channels, 'added_at', t.added_at, 'added_by', t.added_by)
            ORDER BY t.added_at, t.id) FILTER (WHERE t.removed_at IS NULL), '[]'::jsonb),
        'history', coalesce(jsonb_agg(to_jsonb(t) ORDER BY t.removed_at DESC, t.id DESC)
            FILTER (WHERE t.removed_at IS NOT NULL), '[]'::jsonb))
        FROM restaurant_tester_membership t JOIN restaurant_admin a ON a.phone = t.phone WHERE t.rest_ref = p_rest_ref);
END;
$$;
REVOKE ALL ON FUNCTION public.admin_testers (text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.admin_testers (text) TO service_role;
COMMENT ON FUNCTION public.admin_testers (text) IS 'List active testers and removed history for one restaurant.';
