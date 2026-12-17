-- Owner-approved operator rollout: remove the 5% Ordelo storefront offer
-- allowance for every restaurant except CHAI (The Chai Place).
--
-- Timing: run at least 24 hours after the frontend deploy that removes
-- RestaurantConfig.ordeloOffers for these six refs. monitoring.py audits a
-- sliding previous-24-hour window and reads this key at audit time, so an
-- earlier change could flag orders that legitimately received the old offer.
--
-- Requirements: explicit owner approval and a service-role database session.
-- Do not run this file as an application migration or through a client role.
--
-- Read-only preflight: retain this output with the approval record. It lists
-- every configured web audit ceiling, including CHAI, which must remain at 5.
SELECT config_key, config_value, description, updated_at
FROM public.ordelo_config
WHERE config_key LIKE '%\_WEB_MAX_DISCOUNT_PERCENT' ESCAPE '\'
ORDER BY config_key;

BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '15s';

DO $$
DECLARE
    updated_rows integer;
BEGIN
    UPDATE public.ordelo_config
    SET config_value = '0',
        updated_at = now()
    WHERE config_key IN (
        'ELAS_WEB_MAX_DISCOUNT_PERCENT',
        'SFCS_WEB_MAX_DISCOUNT_PERCENT',
        'BNAT_WEB_MAX_DISCOUNT_PERCENT',
        'CRMS_WEB_MAX_DISCOUNT_PERCENT',
        'STRK_WEB_MAX_DISCOUNT_PERCENT',
        'CRDO_WEB_MAX_DISCOUNT_PERCENT'
    )
      AND config_value = '5';

    GET DIAGNOSTICS updated_rows = ROW_COUNT;

    IF updated_rows <> 6 THEN
        RAISE EXCEPTION
            'Expected to change exactly 6 non-CHAI web discount ceilings from 5 to 0; changed %',
            updated_rows;
    END IF;
END;
$$;

-- Verification: CHAI must remain at 5; every listed non-CHAI ref must be 0.
SELECT config_key, config_value
FROM public.ordelo_config
WHERE config_key IN (
    'CHAI_WEB_MAX_DISCOUNT_PERCENT',
    'ELAS_WEB_MAX_DISCOUNT_PERCENT',
    'SFCS_WEB_MAX_DISCOUNT_PERCENT',
    'BNAT_WEB_MAX_DISCOUNT_PERCENT',
    'CRMS_WEB_MAX_DISCOUNT_PERCENT',
    'STRK_WEB_MAX_DISCOUNT_PERCENT',
    'CRDO_WEB_MAX_DISCOUNT_PERCENT'
)
ORDER BY config_key;

COMMIT;

-- Rollback (owner-approved, service role): set the six non-CHAI keys back to
-- '5'. Do not change CHAI; its value is intentionally retained throughout.
-- UPDATE public.ordelo_config
-- SET config_value = '5', updated_at = now()
-- WHERE config_key IN (
--     'ELAS_WEB_MAX_DISCOUNT_PERCENT', 'SFCS_WEB_MAX_DISCOUNT_PERCENT',
--     'BNAT_WEB_MAX_DISCOUNT_PERCENT', 'CRMS_WEB_MAX_DISCOUNT_PERCENT',
--     'STRK_WEB_MAX_DISCOUNT_PERCENT', 'CRDO_WEB_MAX_DISCOUNT_PERCENT'
-- );
