-- MIGRATION (history; do not edit the statements below)
-- Applied to live: 7 Dec 2026 22:4x UTC (ADR-0029 cutover).
-- Current definitions now live in: notifications/ordelo_wa_progress.sql and agent_threads/job_terminate_stale_active_threads.sql.
-- Purpose: remove the superseded queue and idle routines after installing their replacements.
-- Run after both owner files in the same guarded transaction. No CASCADE: unexpected dependencies block the cutover.

DROP FUNCTION IF EXISTS public.ordelo_wa_stage_progress(text);
DROP FUNCTION IF EXISTS public.ordelo_wa_claim(uuid);
DROP FUNCTION IF EXISTS public.ordelo_wa_finish(uuid, boolean);
DROP TABLE IF EXISTS public.ordelo_wa_delivery;

DROP FUNCTION IF EXISTS public.ordelo_wa_idle_claim(text);
DROP FUNCTION IF EXISTS public.ordelo_wa_idle_threads(integer);
DROP FUNCTION IF EXISTS public.ordelo_wa_thread_held(text);
