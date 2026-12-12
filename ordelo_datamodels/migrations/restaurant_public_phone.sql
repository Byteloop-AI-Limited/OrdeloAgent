-- MIGRATION (history; do not edit the statements below)
-- Applied to live: Applied 2026-12-12 (wa-support phase 2): public_phone filled for ELAS, SFCS, BNAT, CRMS, CRDO, STRK.
-- Current definitions now live in: core/restaurant_master.sql
-- Purpose: One-off backfill of restaurant_master.public_phone from the hard-coded registry
--   (utils_common/web_ordering/common.py RESTAURANTS). Read by ordelo_wa_status as restaurant_phone.
-- The feature files above are the current truth; this file only records the one-off change.
-- Safe to re-run: only fills NULL values, never overwrites a number set later.

UPDATE public.restaurant_master m
SET public_phone = v.phone
FROM (VALUES ('ELAS', '01722656888'), ('SFCS', '01722433714'), ('BNAT', '01689637476'),
             ('CRMS', '01689838792'), ('CRDO', '01689332664'), ('STRK', '01689637100')) AS v (rest_ref, phone)
WHERE m.rest_ref = v.rest_ref
    AND m.public_phone IS NULL;
