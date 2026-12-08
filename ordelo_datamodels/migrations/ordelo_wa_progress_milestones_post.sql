-- MIGRATION (history; do not edit the statements below)
-- Applied to live: 7 Dec 2026 (see ordelo_wa_progress_milestones_pre.sql for the order).
-- Current definitions now live in: notifications/ordelo_wa_progress.sql
-- Purpose: where a binding's staged snapshot (or a pending send) was the old shape of the current state, restate it
--   in the new shape, so only real changes are sent.
UPDATE public.ordelo_wa_subscription s
SET staged_state = public.ordelo_wa_progress_state(s.order_number)
FROM ordelo_wa_shape_before b
WHERE b.id = s.id AND s.staged_state IS NOT DISTINCT FROM b.old_state;

UPDATE public.ordelo_wa_delivery d
SET progress = public.ordelo_wa_progress_state(s.order_number)
FROM ordelo_wa_shape_before b
JOIN public.ordelo_wa_subscription s ON s.id = b.id
WHERE d.subscription_id = b.id AND d.outcome = 'pending' AND d.progress IS NOT DISTINCT FROM b.old_state;
