-- =============================================================================================
-- ordelo_datamodels/ordering/order_closed_at.sql
-- When an order ended: one closed_at per fulfilment summary, stamped by the database for every writer.
-- =============================================================================================
-- LIVE CHECK    matches the live database (2026-12-19): new file, applied to live on 2026-12-19 00:45 GMT
--               (migrations/2026-12-web-customer-contact.sql part A, stage 1 of plans/web-customer-contact/plan.md) and compared with the live catalogue.
-- OBJECTS       alter  delivery_summary ADD COLUMN closed_at
--               alter  takeaway_summary ADD COLUMN closed_at
--               fn     order_summary_stamp_closed_at() -> trigger
--                   BEFORE INSERT OR UPDATE OF status: closed_at = when the status entered a terminal value, NULL otherwise.
--               trg    trigger_delivery_summary_closed_at on delivery_summary -> order_summary_stamp_closed_at()
--               trg    trigger_takeaway_summary_closed_at on takeaway_summary -> order_summary_stamp_closed_at()
-- REQUIRES      delivery/delivery_summary.sql
--               takeaway/takeaway_summary.sql
-- HOW TO RUN    Supabase SQL editor, whole file. Safe to re-run: ADD COLUMN IF NOT EXISTS / CREATE OR REPLACE / DROP ... IF EXISTS.
--               Apply the REQUIRES files first. No BEGIN/COMMIT: each statement stands alone.
-- SIDE EFFECTS  Adds a nullable column to each summary (no rewrite, no backfill). From then on every status write passes
--               through the trigger, which only sets NEW.closed_at; it writes no other table and sends nothing.
-- HOW IT FITS   An order ends when its summary status becomes terminal: 'completed' (delivered or collected), 'timedout'
--               (delivery: no rider found) or 'declined' (restaurant declined, or nobody answered). Every order-level
--               cancellation reaches one of these: the payment-release queue (web_payment_release) is filled only after
--               'declined' or 'timedout' (delivery_hooks.py, takeaway_hooks.py), and the late-payment reject
--               (utils_common/web_ordering/lifecycle.py: reject_late) happens before any summary exists. Those statuses are
--               written from SQL (dispatch_complete_func, process_delivery, restaurant_order_decision, the takeaway
--               collected functions) and from Python REST updates, so the time is stamped here, in one place, rather than by
--               each writer. Readers take coalesce(delivery_summary.closed_at, takeaway_summary.closed_at).
-- LIFECYCLE     closed_at is NULL while the order is open. It is set to now() when the status enters a terminal value,
--               kept while the status stays the same (a re-write of 'timedout' does not move it, and an order that ended
--               before this file was applied stays NULL even if a writer repeats its status), re-stamped if the status
--               moves to a different terminal value, and cleared if the status ever leaves the terminal set. Orders that
--               ended before this file was applied keep NULL: a reader must treat "terminal status, NULL closed_at" as
--               "ended at an unknown time", never as open.
-- CALLED BY     order_summary_stamp_closed_at:
--                 trigger   trigger_delivery_summary_closed_at on delivery_summary
--                 trigger   trigger_takeaway_summary_closed_at on takeaway_summary
--               closed_at:
--                 none yet; the Contact customer reveal window reads it (plans/web-customer-contact/plan.md §3.1)
-- PYTHON MODEL  none
-- SECURITY      Column grants follow each table. order_summary_stamp_closed_at(): trigger function, not callable as an RPC
--               (EXECUTE revoked from PUBLIC/anon/authenticated).
-- TESTS         tests/sql/test_order_closed_at_sql.py
-- GOTCHAS       process_delivery() sets 'timedout' inside a cron transaction that can roll back (delivery/delivery_hook_claim.sql);
--               the stamp rolls back with it and is set again on the tick that commits, so closed_at is the committed time.
--               The trigger fires only when status is in the UPDATE's SET list (UPDATE OF status), which every status writer
--               does; writing closed_at directly is not prevented, so do not.
--               Why a separate file: agents.md rule 1 puts a table's workflow columns and triggers in its own file, but the
--               SQL tests use stand-in summary tables (tests/sql/minimal_schema.sql) and cannot load delivery_summary.sql or
--               takeaway_summary.sql (their triggers post webhooks). Keeping this rule in one file lets the tests apply the
--               real definition; both table files point here in SEE ALSO.
-- SEE ALSO      delivery/delivery_summary.sql
--               takeaway/takeaway_summary.sql
--               notifications/order_progress.sql (the customer-facing 'cancelled' state uses the same terminal statuses)
--               docs/adr/0026-restaurants-see-ordelo-customer-contact-only-by-an-audited-reveal.md
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- alter delivery_summary / takeaway_summary ADD COLUMN closed_at
--   When the order's summary status became terminal; NULL while open or when the time is unknown (history).
-- ---------------------------------------------------------------------------------------------
ALTER TABLE public.delivery_summary
    ADD COLUMN IF NOT EXISTS closed_at timestamp with time zone; -- set by trigger_delivery_summary_closed_at

ALTER TABLE public.takeaway_summary
    ADD COLUMN IF NOT EXISTS closed_at timestamp with time zone; -- set by trigger_takeaway_summary_closed_at

COMMENT ON COLUMN public.delivery_summary.closed_at IS 'When status became terminal (completed, timedout, declined, failed); NULL while open or unknown. Stamped by order_summary_stamp_closed_at().';

COMMENT ON COLUMN public.takeaway_summary.closed_at IS 'When status became terminal (completed, declined); NULL while open or unknown. Stamped by order_summary_stamp_closed_at().';

-- ---------------------------------------------------------------------------------------------
-- function order_summary_stamp_closed_at() -> trigger
--   BEFORE INSERT OR UPDATE OF status on either summary. Terminal statuses: completed, timedout, declined, failed.
--   Entering a terminal status (or moving between two) stamps now(); staying in the same one keeps the stamp, even NULL;
--   leaving the terminal set clears it. Data: sets NEW.closed_at only.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.order_summary_stamp_closed_at ()
    RETURNS TRIGGER
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
BEGIN
    IF NEW.status IN ('completed', 'timedout', 'declined', 'failed') THEN
        IF TG_OP = 'UPDATE' AND OLD.status IS NOT DISTINCT FROM NEW.status THEN
            NEW.closed_at := OLD.closed_at; -- a re-write never moves the stamp, and never invents one for history
        ELSE
            NEW.closed_at := now();
        END IF;
    ELSE
        NEW.closed_at := NULL;
    END IF;
    RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION public.order_summary_stamp_closed_at () FROM PUBLIC, anon, authenticated;

COMMENT ON FUNCTION public.order_summary_stamp_closed_at () IS 'Trigger: stamp summary closed_at when status enters completed/timedout/declined/failed; clear it when status leaves them.';

-- ---------------------------------------------------------------------------------------------
-- trigger trigger_delivery_summary_closed_at / trigger_takeaway_summary_closed_at
--   BEFORE INSERT OR UPDATE OF status FOR EACH ROW -> order_summary_stamp_closed_at().
-- ---------------------------------------------------------------------------------------------
DROP TRIGGER IF EXISTS trigger_delivery_summary_closed_at ON public.delivery_summary;

CREATE TRIGGER trigger_delivery_summary_closed_at
    BEFORE INSERT OR UPDATE OF status ON public.delivery_summary
    FOR EACH ROW
    EXECUTE FUNCTION public.order_summary_stamp_closed_at ();

DROP TRIGGER IF EXISTS trigger_takeaway_summary_closed_at ON public.takeaway_summary;

CREATE TRIGGER trigger_takeaway_summary_closed_at
    BEFORE INSERT OR UPDATE OF status ON public.takeaway_summary
    FOR EACH ROW
    EXECUTE FUNCTION public.order_summary_stamp_closed_at ();
