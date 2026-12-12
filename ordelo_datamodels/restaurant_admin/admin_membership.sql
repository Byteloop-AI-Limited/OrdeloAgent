-- =============================================================================================
-- ordelo_datamodels/restaurant_admin/admin_membership.sql
-- Ordered regular restaurant-admin memberships, membership history and operator-owned person fields.
-- =============================================================================================
-- LIVE CHECK    applied to live 2026-12-12 (ADR 0023 rollout, drift check clean for these objects)
-- OBJECTS       table  restaurant_admin_membership
--                   One active row per restaurant and phone; removed rows record prior membership.
--               fn     admin_membership_add(p_rest_ref text, p_phone text, p_name text, p_by text, p_position int DEFAULT NULL) -> jsonb
--                   Add a regular member at a 1-based position, creating the person if needed.
--               fn     admin_membership_remove(p_rest_ref text, p_phone text, p_by text) -> jsonb
--                   Soft remove an active member; keep at least one regular member in live and closed modes.
--               fn     admin_membership_reorder(p_rest_ref text, p_phones text[], p_by text) -> jsonb
--                   Set the order of exactly the active members.
--               fn     admin_set_name(p_phone text, p_name text, p_by text) -> jsonb
--                   Set or clear the operator name for an existing admin record.
--               fn     admin_set_tester(p_phone text, p_is_tester boolean, p_by text) -> jsonb
--                   Change an existing admin record's global tester flag.
--               fn     admin_memberships(p_rest_ref text) -> jsonb
--                   List active regular members in order plus removed membership rows.
-- REQUIRES      core/restaurant_master.sql, restaurant_admin/admin_roster.sql
-- HOW TO RUN    Apply after the REQUIRES files. Re-runnable. Existing restaurants were filled once by
--               migrations/restaurant_mode_p1.sql (history); new restaurants are seeded by the INSERT trigger.
-- SIDE EFFECTS  Writes ordered membership rows and operator-owned fields; each write re-projects
--               restaurant_master.admins through restaurant_mode.sql triggers.
-- HOW IT FITS   ADR 0023: memberships are the authority for the regular admin roster; restaurant_master.admins becomes
--               a derived projection (restaurant_mode.sql). The global tester pool is tracked separately on restaurant_admin.
-- LIFECYCLE     Add appends or inserts; remove retains the old row; re-add creates a new row and keeps the person record.
-- CALLED BY     python    ordelo/admin_roster.py: membership_add, membership_remove, membership_reorder, set_name,
--                         set_tester, memberships (one wrapper per RPC)
--               sql       restaurant_settings.sql sysadmin_restaurant_save() (add/remove/reorder/names in one save)
--               frontend  restaurant-frontend/app/api/sys-admin/restaurants/[rest_ref]/route.ts GET (admin_memberships)
--               test      test_support/test_admin_onboarding.sql, test_support/test_rider_pauses_and_locations.sql
-- PYTHON MODEL  ordelo/admin_roster.py (MembershipOutcome, MembershipsOutcome)
-- SECURITY      RLS on with no policies; tables and RPCs restricted to service_role (and owner).
-- TESTS         tests/sql/test_admin_membership_sql.py, tests/sql/test_admin_roster_regression_sql.py
-- GOTCHAS       Membership mutations lock the restaurant row before reading order or mode. History ord is the position
--               at removal, not a position in today's list. p_by is reserved on reorder and setters (no audit row).
-- SEE ALSO      docs/restaurant-mode.md, docs/adr/0023-restaurant-mode-derives-roster-hours-and-city.md, restaurant_admin/admin_roster.sql
-- =============================================================================================

-- Regular membership history. Only active rows (removed_at IS NULL) take part in the current regular roster.
CREATE TABLE IF NOT EXISTS public.restaurant_admin_membership (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    rest_ref text NOT NULL REFERENCES public.restaurant_master (rest_ref) ON DELETE CASCADE, -- a deleted restaurant takes its history
    phone text NOT NULL REFERENCES public.restaurant_admin (phone) ON DELETE CASCADE, -- a deleted person takes theirs
    ord int NOT NULL, -- 1-based position; retained at removal
    added_by text,
    added_at timestamptz NOT NULL DEFAULT now(),
    removed_at timestamptz, -- NULL for an active membership
    removed_by text
);
COMMENT ON TABLE public.restaurant_admin_membership IS 'Ordered regular restaurant-admin memberships, including removed membership history (ADR 0023).';

-- A phone can join a restaurant again after removal, but can never hold two active memberships there.
CREATE UNIQUE INDEX IF NOT EXISTS restaurant_admin_membership_active_uidx
    ON public.restaurant_admin_membership (rest_ref, phone) WHERE removed_at IS NULL;
ALTER TABLE public.restaurant_admin_membership ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.restaurant_admin_membership FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON TABLE public.restaurant_admin_membership TO service_role;

-- Add a regular member by normalized phone, creating a WhatsApp-only person if needed. A non-NULL name
-- updates an existing person on successful add. Position is clamped to 1..n+1; NULL appends.
-- Returns {result: ok, position} or {result: bad_phone | not_found | already_member} without writes.
CREATE OR REPLACE FUNCTION public.admin_membership_add (p_rest_ref text, p_phone text, p_name text, p_by text, p_position int DEFAULT NULL)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
DECLARE
    v_phone text := admin_phone_digits (p_phone);
    v_end int;
    v_position int;
BEGIN
    IF v_phone IS NULL THEN
        RETURN jsonb_build_object('result', 'bad_phone');
    END IF;
    PERFORM 1 FROM restaurant_master WHERE rest_ref = p_rest_ref FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    IF EXISTS (SELECT 1 FROM restaurant_admin_membership
               WHERE rest_ref = p_rest_ref AND phone = v_phone AND removed_at IS NULL) THEN
        RETURN jsonb_build_object('result', 'already_member');
    END IF;

    INSERT INTO restaurant_admin (phone, name) VALUES (v_phone, p_name)
    ON CONFLICT (phone) DO UPDATE SET name = EXCLUDED.name, updated_at = now()
    WHERE EXCLUDED.name IS NOT NULL;

    SELECT count(*) + 1 INTO v_end FROM restaurant_admin_membership
    WHERE rest_ref = p_rest_ref AND removed_at IS NULL;
    v_position := least(v_end, greatest(1, coalesce(p_position, v_end)));
    UPDATE restaurant_admin_membership SET ord = ord + 1
    WHERE rest_ref = p_rest_ref AND removed_at IS NULL AND ord >= v_position;
    INSERT INTO restaurant_admin_membership (rest_ref, phone, ord, added_by)
    VALUES (p_rest_ref, v_phone, v_position, p_by);
    RETURN jsonb_build_object('result', 'ok', 'position', v_position);
END;
$$;
REVOKE ALL ON FUNCTION public.admin_membership_add (text, text, text, text, int) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.admin_membership_add (text, text, text, text, int) TO service_role;
COMMENT ON FUNCTION public.admin_membership_add (text, text, text, text, int) IS 'Add a regular admin membership at a 1-based position, creating the person if needed.';

-- Soft remove the active membership for this phone, keeping its position in history and closing the gap in the active list.
-- Both the membership check and the last-member guard run under the same restaurant lock as every membership writer.
-- Returns {result: ok | not_found | not_member | last_member}; not_found = unknown restaurant; an invalid phone is not_member.
CREATE OR REPLACE FUNCTION public.admin_membership_remove (p_rest_ref text, p_phone text, p_by text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
DECLARE
    v_mode text;
    v_id bigint;
    v_ord int;
BEGIN
    SELECT mode INTO v_mode FROM restaurant_master WHERE rest_ref = p_rest_ref FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    SELECT id, ord INTO v_id, v_ord FROM restaurant_admin_membership
    WHERE rest_ref = p_rest_ref AND phone = admin_phone_digits (p_phone) AND removed_at IS NULL;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_member');
    END IF;
    IF v_mode IN ('live', 'closed') AND NOT EXISTS (
        SELECT 1 FROM restaurant_admin_membership
        WHERE rest_ref = p_rest_ref AND removed_at IS NULL AND id <> v_id
    ) THEN
        RETURN jsonb_build_object('result', 'last_member');
    END IF;

    UPDATE restaurant_admin_membership SET removed_at = now(), removed_by = p_by WHERE id = v_id;
    UPDATE restaurant_admin_membership SET ord = ord - 1
    WHERE rest_ref = p_rest_ref AND removed_at IS NULL AND ord > v_ord;
    RETURN jsonb_build_object('result', 'ok');
END;
$$;
REVOKE ALL ON FUNCTION public.admin_membership_remove (text, text, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.admin_membership_remove (text, text, text) TO service_role;
COMMENT ON FUNCTION public.admin_membership_remove (text, text, text) IS 'Soft remove a regular member, refusing to remove the last one in live or closed mode.';

-- Reorder active members to match the input's canonical phones. The supplied array must contain each member once.
-- Returns {result: ok | not_found | mismatch}. Reads and updates active rows only; p_by is reserved for future audit.
CREATE OR REPLACE FUNCTION public.admin_membership_reorder (p_rest_ref text, p_phones text[], p_by text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
BEGIN
    PERFORM 1 FROM restaurant_master WHERE rest_ref = p_rest_ref FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    IF p_phones IS NULL OR array_ndims(p_phones) > 1
        OR cardinality(p_phones) <> (SELECT count(DISTINCT phone) FROM unnest(p_phones) AS p (phone))
        OR cardinality(p_phones) <> (SELECT count(*) FROM restaurant_admin_membership
                                   WHERE rest_ref = p_rest_ref AND removed_at IS NULL)
        OR EXISTS (SELECT 1 FROM restaurant_admin_membership
                   WHERE rest_ref = p_rest_ref AND removed_at IS NULL AND NOT (phone = ANY (p_phones))) THEN
        RETURN jsonb_build_object('result', 'mismatch');
    END IF;

    UPDATE restaurant_admin_membership m SET ord = p.ord::int
    FROM unnest(p_phones) WITH ORDINALITY AS p (phone, ord)
    WHERE m.rest_ref = p_rest_ref AND m.removed_at IS NULL AND m.phone = p.phone AND m.ord <> p.ord;
    RETURN jsonb_build_object('result', 'ok');
END;
$$;
REVOKE ALL ON FUNCTION public.admin_membership_reorder (text, text[], text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.admin_membership_reorder (text, text[], text) TO service_role;
COMMENT ON FUNCTION public.admin_membership_reorder (text, text[], text) IS 'Set the order of exactly the active regular members.';

-- Set or clear the operator name on the normalized phone's person record. p_by is reserved for future audit.
-- Returns {result: ok | not_found}; does not create a record or edit any Telegram fields.
CREATE OR REPLACE FUNCTION public.admin_set_name (p_phone text, p_name text, p_by text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
BEGIN
    UPDATE restaurant_admin SET name = p_name, updated_at = now() WHERE phone = admin_phone_digits (p_phone);
    RETURN jsonb_build_object('result', CASE WHEN FOUND THEN 'ok' ELSE 'not_found' END);
END;
$$;
REVOKE ALL ON FUNCTION public.admin_set_name (text, text, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.admin_set_name (text, text, text) TO service_role;
COMMENT ON FUNCTION public.admin_set_name (text, text, text) IS 'Set or clear the operator name for an existing admin record.';

-- Set the global tester flag on the normalized phone's person record. p_by is reserved for future audit.
-- Returns {result: ok | not_found}; does not create a record or edit any Telegram fields.
CREATE OR REPLACE FUNCTION public.admin_set_tester (p_phone text, p_is_tester boolean, p_by text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
BEGIN
    UPDATE restaurant_admin SET is_tester = p_is_tester, updated_at = now() WHERE phone = admin_phone_digits (p_phone);
    RETURN jsonb_build_object('result', CASE WHEN FOUND THEN 'ok' ELSE 'not_found' END);
END;
$$;
REVOKE ALL ON FUNCTION public.admin_set_tester (text, boolean, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.admin_set_tester (text, boolean, text) TO service_role;
COMMENT ON FUNCTION public.admin_set_tester (text, boolean, text) IS 'Change the global tester flag for an existing admin record.';

-- Read a restaurant's active regular memberships in ord order, with current person fields, and raw removed rows
-- newest first. Returns {result: ok, members: [...], history: [...]} (empty arrays when no rows match), or
-- {result: not_found} with empty arrays for an unknown restaurant.
CREATE OR REPLACE FUNCTION public.admin_memberships (p_rest_ref text)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public
    AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM restaurant_master WHERE rest_ref = p_rest_ref) THEN
        RETURN jsonb_build_object('result', 'not_found', 'members', '[]'::jsonb, 'history', '[]'::jsonb);
    END IF;
    RETURN (
        SELECT jsonb_build_object(
            'result', 'ok',
            'members', coalesce(jsonb_agg(jsonb_build_object(
                'phone', m.phone, 'ord', m.ord, 'name', ra.name, 'is_tester', ra.is_tester,
                'linked', ra.tuid IS NOT NULL, 'channels', ra.channels, 'added_at', m.added_at, 'added_by', m.added_by
            ) ORDER BY m.ord) FILTER (WHERE m.removed_at IS NULL), '[]'::jsonb),
            'history', coalesce(jsonb_agg(to_jsonb(m) ORDER BY m.removed_at DESC, m.id DESC)
                                FILTER (WHERE m.removed_at IS NOT NULL), '[]'::jsonb)
        )
        FROM restaurant_admin_membership m
        JOIN restaurant_admin ra ON ra.phone = m.phone
        WHERE m.rest_ref = p_rest_ref
    );
END;
$$;
REVOKE ALL ON FUNCTION public.admin_memberships (text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.admin_memberships (text) TO service_role;
COMMENT ON FUNCTION public.admin_memberships (text) IS 'List active regular members in order and removed membership history for one restaurant.';
