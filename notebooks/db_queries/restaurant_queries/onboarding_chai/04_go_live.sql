-- Operator action: inspect RPC result. Never unpause unless mode is actually live.
SELECT public.restaurant_set_mode('CHAI','live','[]'::jsonb,'chai-onboarding') AS result;
UPDATE public.ordelo_config SET config_value='false',updated_at=now()
WHERE config_key='CHAI_WEB_ORDERING_PAUSED'
  AND EXISTS (SELECT 1 FROM public.restaurant_master WHERE rest_ref='CHAI' AND mode='live')
RETURNING config_key,config_value;
SELECT r.rest_ref,r.mode,c.config_value AS ordering_paused
FROM public.restaurant_master r LEFT JOIN public.ordelo_config c ON c.config_key='CHAI_WEB_ORDERING_PAUSED'
WHERE r.rest_ref='CHAI';
