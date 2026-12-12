-- Read-only G4 snapshot. Save as a private file (it contains personal data):
-- umask 077; psql "$DB_URI" -v ON_ERROR_STOP=1 -X -qAt -f scripts/restaurant_mode/snapshot.sql > before.json
\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;

-- Collect one JSON array per table in a single document. The generated expressions are SELECTs;
-- optional relations must be resolved dynamically so this works before as well as after G4.
SELECT CASE WHEN to_regclass('public.restaurant_admin_membership') IS NULL THEN '''[]''::jsonb'
    ELSE '(SELECT coalesce(jsonb_agg(to_jsonb(m) ORDER BY m.id), ''[]''::jsonb) FROM public.restaurant_admin_membership m)'
    END AS membership_sql,
    CASE WHEN count(*) = 0 THEN '''{}''::jsonb' ELSE 'jsonb_build_object(' || string_agg(format(
        '%L, (SELECT coalesce(jsonb_agg(to_jsonb(m) ORDER BY m.id), ''[]''::jsonb) FROM public.%I m WHERE m.title = ''TEST3100'')',
        menu, menu), ', ' ORDER BY menu) || ')' END AS menus_sql
FROM (SELECT lower(rest_ref) || '_menu' AS menu FROM public.restaurant_master) names
WHERE to_regclass(format('public.%I', menu)) IS NOT NULL
\gset

SELECT jsonb_build_object(
    'restaurant_master', (SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY r.rest_ref), '[]'::jsonb)
                          FROM public.restaurant_master r),
    'restaurant_admin', (SELECT coalesce(jsonb_agg(to_jsonb(a) ORDER BY a.phone), '[]'::jsonb)
                         FROM public.restaurant_admin a),
    'restaurant_admin_membership', :membership_sql,
    'riders', (SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY r.rider_id), '[]'::jsonb)
               FROM public.rider_master r
               WHERE r.town = 'dummy' OR r.rider_id IN ('447446933210', '447448440754', '447919202938', '447929843965')),
    'test_menu_rows', :menus_sql,
    -- Invite codes are bearer secrets; omit them even though rehearsal needs invite names.
    't_invites_admins', (SELECT coalesce(jsonb_agg(to_jsonb(i) - 'invite_code'
                            ORDER BY i.rest_ref, i.created_at, i.invite_code), '[]'::jsonb)
                         FROM public.t_invites i WHERE i.bot_key = 'rest_admin'),
    'settings_audit_last50', (SELECT coalesce(jsonb_agg(to_jsonb(a) ORDER BY a.id DESC), '[]'::jsonb)
                              FROM (SELECT * FROM public.restaurant_settings_audit ORDER BY id DESC LIMIT 50) a)
);
COMMIT;
