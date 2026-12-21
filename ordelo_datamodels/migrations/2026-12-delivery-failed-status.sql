-- MIGRATION (history; do not edit the statements below)
-- Applied to live: not yet (needs the owner's approval; run it as one transaction).
-- Current definitions now live in: dispatch/delivery_dispatch.sql, delivery/delivery_detail.sql and delivery/delivery_summary.sql.
-- Purpose: let the three installed status CHECKs accept 'failed' (Failed Delivery). Only widened: every existing row stays valid
-- and the running code never writes the new value.
-- Apply before dispatch/delivery_failure.sql.

ALTER TABLE public.delivery_dispatch DROP CONSTRAINT IF EXISTS delivery_dispatch_status_check;

ALTER TABLE public.delivery_dispatch ADD CONSTRAINT delivery_dispatch_status_check CHECK (((status)::text = ANY ((ARRAY['unassigned'::character varying, 'timedout'::character varying, 'declined'::character varying, 'accepted'::character varying, 'missed'::character varying, 'assigned'::character varying, 'pickedup'::character varying, 'completed'::character varying, 'failed'::character varying])::text[])));

ALTER TABLE public.delivery_detail DROP CONSTRAINT IF EXISTS delivery_detail_status_check1;

ALTER TABLE public.delivery_detail ADD CONSTRAINT delivery_detail_status_check1 CHECK (((status)::text = ANY ((ARRAY['unassigned'::character varying, 'assigned'::character varying, 'vehicle_type_timedout'::character varying, 'completed'::character varying, 'failed'::character varying])::text[])));

ALTER TABLE public.delivery_summary DROP CONSTRAINT IF EXISTS delivery_summary_status_check;

ALTER TABLE public.delivery_summary ADD CONSTRAINT delivery_summary_status_check CHECK (((status)::text = ANY ((ARRAY['restaurant_unconfirmed'::character varying, 'unassigned'::character varying, 'timedout'::character varying, 'assigned'::character varying, 'completed'::character varying, 'declined'::character varying, 'failed'::character varying])::text[])));
