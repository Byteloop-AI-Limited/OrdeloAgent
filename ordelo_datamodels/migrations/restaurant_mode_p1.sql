-- MIGRATION (history; do not edit the statements below)
-- Applied to live: 2026-12-12 02:27 UTC via scripts/restaurant_mode/live_apply.sql
-- Current definitions now live in: core/restaurant_master.sql, restaurant_admin/admin_roster.sql,
--   restaurant_admin/admin_membership.sql and restaurant_admin/restaurant_mode.sql.
-- Purpose: seed regular rosters and place, test modes and testers (ADR 0023 section 7), and names (plan P15).
-- Requires: A1-A3 owner files; run via scripts/restaurant_mode/live_apply.sql for locks and rollout assertions.
-- Safety: mode_since marks rows already filled; re-running does not restore removed memberships, reset
--   tester flags, re-seed operator-cleared names, or overwrite current edits made in test mode.
-- VERIFY: review the notices and the G4 assertions before committing. Output contains personal data.

DO $first_fill$
DECLARE
    v_testers constant text[] := ARRAY['447446933210', '447448440754', '447919202938'];
    -- Service-hours literals copied verbatim from the Production Setup blocks of
    -- notebooks/db_queries/switch_test_prod_queries/switch_test_prod_{strk,crdo}.sql.
    v_strk_hours constant jsonb := '{
            "mon": [["11:30", "14:00"], ["16:00", "23:00"]],
            "tue": [["11:30", "14:00"], ["16:00", "23:00"]],
            "wed": [["11:30", "14:00"], ["16:00", "23:00"]],
            "thu": [["11:30", "14:00"], ["16:00", "23:00"]],
            "fri": [["11:30", "14:00"], ["16:00", "24:00"]],
            "sat": [["11:30", "14:00"], ["16:00", "24:00"]],
            "sun": [["11:30", "14:00"], ["16:00", "23:00"]]
        }'::jsonb;
    v_crdo_hours constant jsonb := '{
            "mon": [["10:00", "22:00"]],
            "tue": [["10:00", "22:00"]],
            "wed": [["10:00", "22:00"]],
            "thu": [["10:00", "22:00"]],
            "fri": [["10:00", "22:00"]],
            "sat": [["09:00", "22:00"]],
            "sun": [["09:00", "22:00"]]
        }'::jsonb;
    v_before jsonb;
    v_members jsonb;
    v_name_sources jsonb;
    v_guard text;
    v_row record;
    v_count int;
    v_issues int := 0;
BEGIN
    SELECT jsonb_agg(jsonb_build_object('rest_ref', rest_ref, 'admins', admins,
            'service_hours_json', service_hours_json, 'city', city) ORDER BY rest_ref)
    INTO v_before
    FROM public.restaurant_master
    WHERE mode_since IS NULL;
    IF v_before IS NULL THEN
        RAISE NOTICE 'Restaurant mode first fill: already filled; no row changes.';
        RETURN;
    END IF;

    RAISE NOTICE 'Roster issues: restaurant | original position | raw entry | issue';
    FOR v_row IN
        SELECT b.rest_ref, a.pos, a.raw, p.phone,
            row_number() OVER (PARTITION BY b.rest_ref, p.phone ORDER BY a.pos) AS occurrence
        FROM jsonb_to_recordset(v_before) AS b (rest_ref text, admins text[])
        CROSS JOIN LATERAL unnest(b.admins) WITH ORDINALITY AS a (raw, pos)
        CROSS JOIN LATERAL (SELECT public.admin_phone_digits(a.raw) AS phone) AS p
        ORDER BY b.rest_ref, a.pos
    LOOP
        IF v_row.phone IS NULL OR v_row.occurrence > 1 THEN
            RAISE NOTICE '% | % | % | %', v_row.rest_ref, v_row.pos, to_jsonb(v_row.raw),
                CASE WHEN v_row.phone IS NULL THEN 'invalid' ELSE 'duplicate of ' || v_row.phone END;
            v_issues := v_issues + 1;
        END IF;
    END LOOP;

    -- ADR 0023 section 7 specifies one member each for STRK and CRDO (as opposed to plan P18).
    WITH sources AS (
        SELECT b.rest_ref, p.phone, min(a.pos) AS first_pos
        FROM jsonb_to_recordset(v_before) AS b (rest_ref text, admins text[])
        CROSS JOIN LATERAL unnest(CASE
            WHEN b.rest_ref IN ('STRK', 'CRDO') THEN ARRAY['447448440754']
            WHEN b.rest_ref = 'INDI' THEN ARRAY[]::text[] ELSE b.admins END) WITH ORDINALITY AS a (raw, pos)
        CROSS JOIN LATERAL (SELECT public.admin_phone_digits(a.raw) AS phone) AS p
        WHERE p.phone IS NOT NULL
        GROUP BY b.rest_ref, p.phone
    ), positions AS (
        SELECT rest_ref, phone, row_number() OVER (PARTITION BY rest_ref ORDER BY first_pos)::int AS ord
        FROM sources
    )
    SELECT coalesce(jsonb_agg(to_jsonb(positions)), '[]'::jsonb) INTO v_members FROM positions;

    INSERT INTO public.restaurant_admin (phone, channels, is_tester)
    SELECT phone, ARRAY['whatsapp'], phone = ANY (v_testers)
    FROM (
        SELECT phone FROM jsonb_to_recordset(v_members) AS m (phone text)
        UNION SELECT unnest(v_testers)
    ) AS people
    ORDER BY phone
    ON CONFLICT (phone) DO NOTHING;
    GET DIAGNOSTICS v_count = ROW_COUNT;
    RAISE NOTICE 'Created % administrator rows; % invalid/duplicate roster entries reported.', v_count, v_issues;

    UPDATE public.restaurant_admin
    SET is_tester = true
    WHERE phone = ANY (v_testers) AND NOT is_tester;

    -- Bypass only the guard on writing initial mode and its timestamp; projection owns all derived place/roster writes.
    v_guard := current_setting('ordelo.restaurant_mode_projection', true);
    PERFORM set_config('ordelo.restaurant_mode_projection', 'on', true);
    UPDATE public.restaurant_master r
    SET mode = CASE WHEN r.rest_ref IN ('STRK', 'CRDO', 'INDI') THEN 'test' ELSE 'live' END,
        mode_since = now(),
        regular_city = coalesce(r.regular_city, CASE
            WHEN r.rest_ref IN ('STRK', 'CRDO') THEN 'Orpington' WHEN r.rest_ref = 'INDI' THEN 'dummy' ELSE r.city END),
        regular_hours_json = coalesce(r.regular_hours_json, CASE r.rest_ref
            WHEN 'STRK' THEN v_strk_hours WHEN 'CRDO' THEN v_crdo_hours
            WHEN 'INDI' THEN '{}'::jsonb ELSE r.service_hours_json END)
    WHERE r.mode_since IS NULL;
    PERFORM set_config('ordelo.restaurant_mode_projection', coalesce(v_guard, ''), true);
    RAISE NOTICE 'Initialized mode for % restaurants.', jsonb_array_length(v_before);

    INSERT INTO public.restaurant_admin_membership (rest_ref, phone, ord, added_by)
    SELECT m.rest_ref, m.phone, m.ord, 'restaurant_mode_p1'
    FROM jsonb_to_recordset(v_members) AS m (rest_ref text, phone text, ord int)
    WHERE NOT EXISTS ( -- also respect an earlier soft removal
        SELECT 1 FROM public.restaurant_admin_membership old
        WHERE old.rest_ref = m.rest_ref AND old.phone = m.phone)
    ORDER BY m.rest_ref, m.ord
    ON CONFLICT (rest_ref, phone) WHERE removed_at IS NULL DO NOTHING;
    GET DIAGNOSTICS v_count = ROW_COUNT;
    RAISE NOTICE 'Created % regular memberships.', v_count;

    WITH candidates AS (
        SELECT a.phone, coalesce(i.name, nullif(btrim(a.t_first_name), '')) AS name,
            CASE WHEN i.name IS NOT NULL THEN 'claimed invite' ELSE 'Telegram first name' END AS source
        FROM public.restaurant_admin a
        LEFT JOIN LATERAL (
            SELECT btrim(telegram_first_name) AS name
            FROM public.t_invites
            WHERE bot_key = 'rest_admin' AND status = 'claimed'
                AND public.admin_phone_digits(phone_number) = a.phone
                AND nullif(btrim(telegram_first_name), '') IS NOT NULL
            ORDER BY claimed_at DESC NULLS LAST, created_at DESC, telegram_first_name, invite_code
            LIMIT 1
        ) i ON true
        WHERE nullif(btrim(a.name), '') IS NULL
    ), seeded AS (
        UPDATE public.restaurant_admin a SET name = c.name
        FROM candidates c
        WHERE a.phone = c.phone AND c.name IS NOT NULL AND nullif(btrim(a.name), '') IS NULL
        RETURNING a.phone, c.source
    )
    SELECT coalesce(jsonb_object_agg(phone, source), '{}'::jsonb) INTO v_name_sources FROM seeded;
    RAISE NOTICE 'Name review: phone | restaurants (position) | name | source';
    FOR v_row IN
        SELECT a.phone, string_agg(format('%s (%s)', m.rest_ref, m.ord), ', ' ORDER BY m.rest_ref) AS restaurants,
            a.name, coalesce(v_name_sources ->> a.phone,
                CASE WHEN nullif(btrim(a.name), '') IS NOT NULL THEN 'existing' END) AS source
        FROM public.restaurant_admin a
        LEFT JOIN public.restaurant_admin_membership m ON m.phone = a.phone AND m.removed_at IS NULL
        GROUP BY a.phone, a.name
        ORDER BY a.phone
    LOOP
        RAISE NOTICE '% | % | % | %', v_row.phone, coalesce(v_row.restaurants, '-'),
            coalesce(to_jsonb(v_row.name)::text, '-'), coalesce(v_row.source, '-');
    END LOOP;

    -- Membership/tester triggers may already have refreshed admins; run one full projection per filled row.
    PERFORM public.restaurant_mode_project(b.rest_ref, 'all')
    FROM jsonb_to_recordset(v_before) AS b (rest_ref text)
    ORDER BY b.rest_ref;

    RAISE NOTICE 'Before/after diff: restaurant | admins | service_hours_json | city ("=" means unchanged)';
    FOR v_row IN
        SELECT b.*, r.admins AS new_admins, r.service_hours_json AS new_hours, r.city AS new_city
        FROM jsonb_to_recordset(v_before) AS b (rest_ref text, admins text[], service_hours_json jsonb, city text)
        JOIN public.restaurant_master r USING (rest_ref)
        ORDER BY b.rest_ref
    LOOP
        RAISE NOTICE '% | % | % | %', v_row.rest_ref,
            CASE WHEN v_row.admins IS NOT DISTINCT FROM v_row.new_admins THEN '='
                 ELSE format('%s -> %s', coalesce(to_jsonb(v_row.admins)::text, 'null'), to_jsonb(v_row.new_admins)) END,
            CASE WHEN v_row.service_hours_json IS NOT DISTINCT FROM v_row.new_hours THEN '='
                 ELSE format('%s -> %s', v_row.service_hours_json, v_row.new_hours) END,
            CASE WHEN v_row.city IS NOT DISTINCT FROM v_row.new_city THEN '='
                 ELSE format('%s -> %s', v_row.city, v_row.new_city) END;
    END LOOP;
END;
$first_fill$;
