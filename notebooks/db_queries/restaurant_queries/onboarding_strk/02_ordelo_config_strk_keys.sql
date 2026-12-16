-- Proposed STRK identity. Review before manual execution.
-- Insert the restaurant in test mode and leave towns empty until rehearsal or launch.

-- Incomplete timing/offer draft: replace with agreed values before enabling.
INSERT INTO public.ordelo_config (config_key,config_value,description) VALUES
('STRK_DEFAULT_DELIVERY_PICKUP_TIME','30','Strikers delivery pickup default'),
('STRK_DEFAULT_COLLECTION_PICKUP_TIME','30','Strikers collection pickup default'),
('STRK_DELIVERY_TIMEOUT_TIME','5','Strikers rider dispatch timeout'),
('STRK_RESTAURANT_CONFIRMATION_TIMEOUT_TIME','3','Strikers admin confirmation timeout'),
('STRK_WEB_MAX_DISCOUNT_PERCENT','0','Strikers maximum web discount')
RETURNING config_key,config_value;
-- For an existing key, inspect then update only the agreed fields.
-- Web-only: no STRK_APP_URL. Channel decision remains pending.
-- No retired global web allowlist, delivery-only pause or test-payment selector.
SELECT config_key,config_value FROM public.ordelo_config
WHERE left(config_key,5)='STRK_' ORDER BY config_key;


SELECT config_key,config_value FROM public.ordelo_config
WHERE left(config_key,5)='CRMS_' ORDER BY config_key;


