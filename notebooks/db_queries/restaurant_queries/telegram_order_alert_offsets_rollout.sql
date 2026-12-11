-- Telegram admin-card offsets for CRDO, CRMS and STRK. Operator execution only.
-- Run statements separately in a quiet window, saving BEFORE for comparison.
-- First rollout: stop unless CRDO=0,15,30,35, STRK=0,15,30,45,60,75,85
-- and CRMS is absent or blank (inherits global). A repeat may already have the
-- target values. Stop if any target order is awaiting confirmation.
-- All eligible orders at these restaurants are affected, regardless of origin.
-- No timeout, global, BNAT or WhatsApp transport setting is changed. Re-seeding
-- can mix old and new schedules: keep the window quiet through the switch.

-- BEFORE: NULL means absent. Save descriptions as well as values.
SELECT k.config_key, c.config_value, c.description
FROM (VALUES ('CRDO_TGRAM_ORDER_ALERT_OFFSETS_SECS'),
             ('CRMS_TGRAM_ORDER_ALERT_OFFSETS_SECS'),
             ('STRK_TGRAM_ORDER_ALERT_OFFSETS_SECS'),
             ('TGRAM_ORDER_ALERT_OFFSETS_SECS'),
             ('BNAT_TGRAM_ORDER_ALERT_OFFSETS_SECS')) AS k(config_key)
LEFT JOIN public.ordelo_config AS c USING (config_key)
ORDER BY k.config_key;

-- Stop unless no rows are returned.
SELECT 'delivery' AS order_type, order_number, rest_ref, dtts
FROM public.delivery_summary
WHERE rest_ref IN ('CRDO', 'CRMS', 'STRK')
  AND restaurant_confirmation_status = 'restaurant_unconfirmed'
UNION ALL
SELECT 'takeaway', order_number, rest_ref, dtts
FROM public.takeaway_summary
WHERE rest_ref IN ('CRDO', 'CRMS', 'STRK')
  AND restaurant_confirmation_status = 'restaurant_unconfirmed'
ORDER BY dtts;

-- Verify CRDO/CRMS/STRK are false, 2, decline and BNAT is auto-accept.
SELECT r.rest_ref, r.auto_accept, p.timeout_minutes, p.timeout_action
FROM public.restaurant_master AS r
CROSS JOIN LATERAL public.restaurant_confirmation_policy(r.rest_ref::text) AS p
WHERE r.rest_ref IN ('BNAT', 'CRDO', 'CRMS', 'STRK')
ORDER BY r.rest_ref;

-- SWITCH: repeating the upsert leaves desired values and descriptions unchanged.
INSERT INTO public.ordelo_config AS c (config_key, config_value, description)
VALUES
    ('CRDO_TGRAM_ORDER_ALERT_OFFSETS_SECS', '0,10,25,40,60,80,95,105,115', 'CRDO Telegram admin order-card checkpoints in seconds after order creation'),
    ('CRMS_TGRAM_ORDER_ALERT_OFFSETS_SECS', '0,10,25,40,60,80,95,105,115', 'CRMS Telegram admin order-card checkpoints in seconds after order creation'),
    ('STRK_TGRAM_ORDER_ALERT_OFFSETS_SECS', '0,10,25,40,60,80,95,105,115', 'STRK Telegram admin order-card checkpoints in seconds after order creation')
ON CONFLICT (config_key) DO UPDATE
SET config_value = EXCLUDED.config_value, updated_at = CURRENT_TIMESTAMP
WHERE c.config_value IS DISTINCT FROM EXCLUDED.config_value
RETURNING config_key, config_value, description;

-- AFTER: compare global and BNAT with BEFORE too. Empty RETURNING on repeat is OK.
SELECT k.config_key, c.config_value, c.description
FROM (VALUES ('CRDO_TGRAM_ORDER_ALERT_OFFSETS_SECS'),
             ('CRMS_TGRAM_ORDER_ALERT_OFFSETS_SECS'),
             ('STRK_TGRAM_ORDER_ALERT_OFFSETS_SECS'),
             ('TGRAM_ORDER_ALERT_OFFSETS_SECS'),
             ('BNAT_TGRAM_ORDER_ALERT_OFFSETS_SECS')) AS k(config_key)
LEFT JOIN public.ordelo_config AS c USING (config_key)
ORDER BY k.config_key;

-- ROLLBACK: run separately in another quiet window after checking current values.
-- CRMS blank inherits global; this restores behavior, not prior row absence.
-- Existing descriptions are preserved. Re-run the BEFORE query to verify.
-- INSERT INTO public.ordelo_config AS c (config_key, config_value, description)
-- VALUES
--     ('CRDO_TGRAM_ORDER_ALERT_OFFSETS_SECS', '0,15,30,35', 'CRDO Telegram admin order-card checkpoints'),
--     ('CRMS_TGRAM_ORDER_ALERT_OFFSETS_SECS', '', 'CRMS Telegram admin order-card checkpoints (blank inherits global)'),
--     ('STRK_TGRAM_ORDER_ALERT_OFFSETS_SECS', '0,15,30,45,60,75,85', 'STRK Telegram admin order-card checkpoints')
-- ON CONFLICT (config_key) DO UPDATE
-- SET config_value = EXCLUDED.config_value, updated_at = CURRENT_TIMESTAMP
-- WHERE c.config_value IS DISTINCT FROM EXCLUDED.config_value
-- RETURNING config_key, config_value, description;
