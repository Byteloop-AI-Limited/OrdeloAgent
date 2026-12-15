-- Pause first; inspect any conflicts before proceeding. No CHAI_APP_URL for web-only.
INSERT INTO public.ordelo_config (config_key, config_value, description) VALUES
('CHAI_WEB_ORDERING_PAUSED','true','Block CHAI web orders during onboarding'),
('CHAI_DEFAULT_DELIVERY_PICKUP_TIME','30','CHAI delivery pickup default in minutes'),
('CHAI_DEFAULT_COLLECTION_PICKUP_TIME','30','CHAI collection pickup default in minutes'),
('CHAI_DELIVERY_TIMEOUT_TIME','5','CHAI dispatch timeout in minutes'),
('CHAI_RESTAURANT_CONFIRMATION_TIMEOUT_TIME','2','CHAI restaurant confirmation timeout in minutes'),
('CHAI_RESTAURANT_CONFIRMATION_TIMEOUT_ACTION','decline','CHAI action on confirmation timeout'),
('CHAI_TGRAM_ORDER_ALERT_OFFSETS_SECS','0,10,25,40,60,80,95,105,115','CHAI Telegram alert offsets in seconds'),
('CHAI_WEB_MAX_DISCOUNT_PERCENT','5','CHAI maximum web discount percent')
ON CONFLICT (config_key) DO NOTHING RETURNING config_key,config_value;
SELECT config_key,config_value FROM public.ordelo_config WHERE config_key LIKE 'CHAI\_%' ESCAPE '\' ORDER BY config_key;
