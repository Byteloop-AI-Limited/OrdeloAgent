-- Service URL inspection. Payment testing is item-based.
-- Include TEST3100 in a test basket; normal new baskets always use live payment.
-- All statements below are read-only unless one commented example is enabled.
SELECT config_key, config_value, updated_at FROM public.ordelo_config
WHERE config_key IN ('ORDELO_APP_URL','RESTAURANT_MENU_APP_URL')
   OR config_key LIKE '%\_WEB\_MAX\_DISCOUNT\_PERCENT' ESCAPE '\'
ORDER BY config_key;

-- Stop new ELAS orders on all channels, subject to approval:
-- python -m ordelo_env plan --to closed ELAS
-- python -m ordelo_env apply --to closed ELAS
