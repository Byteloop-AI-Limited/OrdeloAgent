-- Pause only; destructive rollback requires separate explicit approval and dependency review.
UPDATE public.ordelo_config SET config_value='true',updated_at=now()
WHERE config_key='CHAI_WEB_ORDERING_PAUSED' RETURNING config_key,config_value;
SELECT config_key,config_value FROM public.ordelo_config WHERE config_key='CHAI_WEB_ORDERING_PAUSED';
-- Do not delete menu, restaurant, memberships, config or orders without approval.
