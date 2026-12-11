-- =============================================================================================
-- ordelo_datamodels/delivery/delivery_hook_claim.sql
-- Once-per-order claim so a re-fired delivery webhook does its side effects (payment, notices) only once.
-- =============================================================================================
-- LIVE CHECK    not yet on live (written 2026-12-11 after ELAS-GKSH-28); the owner applies this file before deploying the code.
-- OBJECTS       table  delivery_hook_claim
--                   One row per (order_number, hook) whose side effects have started; the primary key is the claim.
--               fn     claim_delivery_hook(p_order_number text, p_hook text) -> jsonb
--                   Atomically claim a hook for an order: {result: claimed | duplicate | bad_input}.
-- REQUIRES      none
-- HOW TO RUN    Supabase SQL editor, whole file. Safe to re-run: CREATE ... IF NOT EXISTS / CREATE OR REPLACE / DROP ... IF EXISTS.
--               Apply the REQUIRES files first. No BEGIN/COMMIT: each statement stands alone.
-- SIDE EFFECTS  claim_delivery_hook inserts one row per first claim; a repeat claim changes nothing.
-- HOW IT FITS   process_delivery() (cron 5 s) sets delivery_summary.status = 'timedout' and trigger_delivery_summary_timedout
--               calls /delivery-hooks/delivery-timedout with a synchronous http_post (5 s timeout) INSIDE the cron transaction.
--               If the app is slow to answer, http_post errors, the whole process_delivery statement rolls back and the next
--               tick sets 'timedout' again and re-fires the webhook, while the app still finishes every earlier request.
--               On 2026-12-11 that sent ELAS-GKSH-28's "No rider found" notices 12 times. The handler now answers at once
--               and its background task claims ('no_rider_found') first: only the first request cancels the payment and
--               sends the notices; repeats log and stop. The claim is committed on its own (REST call), outside the
--               cron transaction, so a rolled-back status change does not undo it.
-- LIFECYCLE     Rows are written once and never updated. delivery_summary.status 'timedout' is terminal, so a claimed
--               no_rider_found hook is never legitimately needed again for that order.
-- CALLED BY     claim_delivery_hook:
--                 python    ordelo/delivery_hook_claims.py: claim_delivery_hook()
--                 python    watomation/routers/delivery_hooks.py: handle_no_rider_found() (through the wrapper)
--               delivery_hook_claim:
--                 sql       claim_delivery_hook()
-- PYTHON MODEL  none (ordelo/delivery_hook_claims.py: HookClaim)
-- SECURITY      delivery_hook_claim: RLS ON; service role only (anon/authenticated revoked)
--               claim_delivery_hook(): service role only (PUBLIC/anon/authenticated revoked)
-- TESTS         tests/ordelo/test_delivery_hook_claims.py (wrapper, every result value)
--               tests/watomation/routers/test_delivery_hooks.py (duplicate and claim-error paths of delivery_timedout)
-- GOTCHAS       Do not claim on the delivery_summary row: while the trigger's http_post is in flight the cron transaction holds
--               that row lock, so a handler update would block until the trigger times out. Do not gate on status =
--               'timedout' either: that change is uncommitted (and may roll back) while the request is being handled.
--               Callers fail open: if the claim call itself errors they still send, since a duplicate notice is better
--               than a kitchen that is never told not to cook.
-- SEE ALSO      delivery/delivery_summary.sql (trigger_delivery_summary_timedout)
--               delivery/process_delivery.sql
--               docs/delivery_process.md
--               docs/to-do.md (synchronous http_post triggers inside cron transactions)
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- table delivery_hook_claim
--   One row per (order_number, hook) whose side effects have started; the primary key is the claim.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.delivery_hook_claim (
    order_number text NOT NULL,
    hook text NOT NULL, -- which webhook's side effects were claimed, e.g. 'no_rider_found'
    claimed_at timestamp with time zone NOT NULL DEFAULT now(),
    CONSTRAINT delivery_hook_claim_pkey PRIMARY KEY (order_number, hook)
);

ALTER TABLE public.delivery_hook_claim ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.delivery_hook_claim FROM PUBLIC, anon, authenticated;

GRANT ALL ON TABLE public.delivery_hook_claim TO service_role;

-- ---------------------------------------------------------------------------------------------
-- function claim_delivery_hook(p_order_number text, p_hook text) -> jsonb
--   Atomically claim a hook for an order: {result: claimed | duplicate | bad_input}.
--   claimed   = this caller inserted the row and must do the side effects.
--   duplicate = an earlier caller already claimed it; do nothing.
--   bad_input = order number or hook is empty.
--   Data: writes delivery_hook_claim.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.claim_delivery_hook (p_order_number text, p_hook text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_order text := nullif(btrim(p_order_number), '');
    v_hook text := nullif(btrim(p_hook), '');
    v_claimed boolean;
BEGIN
    IF v_order IS NULL OR v_hook IS NULL THEN
        RETURN jsonb_build_object('result', 'bad_input');
    END IF;
    INSERT INTO delivery_hook_claim (order_number, hook)
        VALUES (v_order, v_hook)
    ON CONFLICT (order_number, hook)
        DO NOTHING
    RETURNING
        TRUE INTO v_claimed;
    RETURN jsonb_build_object('result', CASE WHEN v_claimed THEN
            'claimed'
        ELSE
            'duplicate'
        END);
END;
$$;

REVOKE ALL ON FUNCTION public.claim_delivery_hook (text, text) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.claim_delivery_hook (text, text) TO service_role;

-- ---------------------------------------------------------------------------------------------
-- Database comments (COMMENT ON): the one-line descriptions above, stored in the catalogue so Supabase Studio
-- shows them.
-- ---------------------------------------------------------------------------------------------
COMMENT ON TABLE public.delivery_hook_claim IS 'One row per (order_number, hook) whose side effects have started; the primary key is the claim.';

COMMENT ON FUNCTION public.claim_delivery_hook (text, text) IS 'Atomically claim a hook for an order: {result: claimed | duplicate | bad_input}.';
