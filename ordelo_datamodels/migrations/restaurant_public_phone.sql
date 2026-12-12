-- =============================================================================================
-- ordelo_datamodels/migrations/restaurant_public_phone.sql
-- One-off backfill of restaurant_master.public_phone from the hard-coded registry (wa-support phase 2, 12 Dec 2026).
-- =============================================================================================
-- LIVE CHECK    applied to live 2026-12-12 (wa-support phase 2)
-- OBJECTS       none (data only: restaurant_master.public_phone)
-- REQUIRES      core/restaurant_master.sql (public_phone column)
-- HOW TO RUN    Supabase SQL editor, whole file. Safe to re-run: only fills NULL values, never overwrites a number set later.
-- SIDE EFFECTS  updates restaurant_master.public_phone for the six restaurants below
-- HOW IT FITS   Source: utils_common/web_ordering/common.py RESTAURANTS (the phones used by the web ordering pages and
--                 restaurant-agents apps/elas identity.py). After this backfill the column is the source for the
--                 Ordelo WhatsApp chat (ordelo_wa_status restaurant_phone); see docs/to-do.md for moving the Python copies.
-- =============================================================================================
UPDATE public.restaurant_master m
SET public_phone = v.phone
FROM (VALUES ('ELAS', '01722656888'), ('SFCS', '01722433714'), ('BNAT', '01689637476'),
             ('CRMS', '01689838792'), ('CRDO', '01689332664'), ('STRK', '01689637100')) AS v (rest_ref, phone)
WHERE m.rest_ref = v.rest_ref
    AND m.public_phone IS NULL;
