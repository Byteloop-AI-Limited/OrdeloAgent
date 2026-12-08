-- MIGRATION (history; do not edit the statements below)
-- Applied to live: 7 Dec 2026, in one transaction: this file, notifications/ordelo_wa_progress.sql,
--   agent_threads/ordelo_wa_idle.sql, then ordelo_wa_progress_milestones_post.sql.
-- Current definitions now live in: notifications/ordelo_wa_progress.sql (ordelo_wa_progress_state)
-- Purpose: the milestone change alters the snapshot shape (looking_for_rider, rider, reason, payment). Without this,
--   every active chat whose staged snapshot only changed shape would be re-sent its current milestone at the next sweep.
--   Record each active binding's snapshot under the OLD function, before the file replaces it.
CREATE TEMP TABLE ordelo_wa_shape_before ON COMMIT DROP AS
SELECT s.id, public.ordelo_wa_progress_state(s.order_number) AS old_state
FROM public.ordelo_wa_subscription s
WHERE s.stopped_at IS NULL AND s.expires_at > now();
