-- =============================================================================================
-- ordelo_datamodels/ordering/ordelo_wa_hold_interaction.sql
-- Count distinct public senders who message the Ordelo WhatsApp number during a hold campaign.
-- =============================================================================================
-- LIVE CHECK    Applied 10 Dec 2026. Verified RLS, service-only RPC and zero persistent fixture rows.
-- OBJECTS       table  ordelo_wa_hold_interaction
--                 One sender per hold campaign. The first usable profile name is optional.
--               fn     ordelo_wa_hold_interaction_record(p_campaign_key text, p_sender_phone text, p_wa_name text) -> jsonb
--                 Save a public sender or fill their missing display name.
-- REQUIRES      core/ordelo_config.sql (key overwatch_list).
-- HOW TO RUN    Apply the whole file in one transaction before deploying the WhatsApp peer. Re-runnable.
-- SIDE EFFECTS  None on apply. The RPC inserts a row or fills a missing display name when called.
-- HOW IT FITS   The peer calls the RPC for verified public WhatsApp messages during an active hold campaign.
-- LIFECYCLE     First eligible message saves the sender. Later messages can fill a missing name.
--               The campaign remains queryable after release. The peer stops recording when hold is off.
-- CALLED BY     ordelo_wa_hold_interaction_record:
--                 r-agents apps/ordelo_agg/src/ordelo_wa_agent/hold_interactions.py (HoldInteractions).
-- PYTHON MODEL  None.
-- SECURITY      RLS with no direct client access; SECURITY DEFINER with fixed search_path, service-role RPC only.
-- TESTS         tests/sql/test_ordelo_wa_hold_interaction_sql.py.
-- GOTCHAS       Count numbers, not messages, people or menu visits. wa_name is a self-reported display name.
-- SEE ALSO      restaurant-agents plans/ordelo-wa-prelaunch-interactions.md and apps/ordelo_agg/DEPLOYMENT.md.
-- =============================================================================================

CREATE TABLE IF NOT EXISTS public.ordelo_wa_hold_interaction (
    campaign_key text NOT NULL CHECK (campaign_key ~ '^[a-z0-9][a-z0-9-]{2,63}$'),
    sender_phone text NOT NULL CHECK (sender_phone ~ '^[1-9][0-9]{6,14}$'),
    wa_name text CHECK (char_length(wa_name) BETWEEN 1 AND 40),
    first_seen_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (campaign_key, sender_phone)
);

ALTER TABLE public.ordelo_wa_hold_interaction ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.ordelo_wa_hold_interaction FROM PUBLIC, anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION public.ordelo_wa_hold_interaction_record (
    p_campaign_key text, p_sender_phone text, p_wa_name text
)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = ''
    AS $$
DECLARE
    v_allowlist text;
    v_wa_name text := NULLIF(btrim(p_wa_name), '');
BEGIN
    IF p_campaign_key IS NULL OR p_campaign_key !~ '^[a-z0-9][a-z0-9-]{2,63}$'
        OR p_sender_phone IS NULL OR p_sender_phone !~ '^[1-9][0-9]{6,14}$' THEN
        RETURN jsonb_build_object('result', 'invalid_input');
    END IF;

    SELECT config_value INTO v_allowlist FROM public.ordelo_config WHERE config_key = 'overwatch_list';
    IF v_allowlist IS NULL THEN
        RETURN jsonb_build_object('result', 'allowlist_unavailable');
    END IF;
    IF EXISTS (
        SELECT 1 FROM regexp_split_to_table(v_allowlist, ',') AS entry(phone)
        WHERE ltrim(regexp_replace(entry.phone, '^\s+|\s+$', '', 'g'), '+') = p_sender_phone
    ) THEN
        RETURN jsonb_build_object('result', 'overwatch');
    END IF;

    IF char_length(v_wa_name) > 40 THEN
        v_wa_name := NULL;
    END IF;

    INSERT INTO public.ordelo_wa_hold_interaction (campaign_key, sender_phone, wa_name)
    VALUES (p_campaign_key, p_sender_phone, v_wa_name)
    ON CONFLICT (campaign_key, sender_phone) DO NOTHING;
    IF FOUND THEN
        RETURN jsonb_build_object('result', 'recorded');
    END IF;

    IF v_wa_name IS NOT NULL THEN
        UPDATE public.ordelo_wa_hold_interaction
        SET wa_name = v_wa_name
        WHERE campaign_key = p_campaign_key AND sender_phone = p_sender_phone AND wa_name IS NULL;
        IF FOUND THEN
            RETURN jsonb_build_object('result', 'name_filled');
        END IF;
    END IF;
    RETURN jsonb_build_object('result', 'already_recorded');
END;
$$;

REVOKE ALL ON FUNCTION public.ordelo_wa_hold_interaction_record (text, text, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.ordelo_wa_hold_interaction_record (text, text, text) TO service_role;

COMMENT ON TABLE public.ordelo_wa_hold_interaction IS 'One public WhatsApp sender per hold campaign, with first-seen time and first usable profile name.';
COMMENT ON FUNCTION public.ordelo_wa_hold_interaction_record (text, text, text) IS 'Record a public WhatsApp sender for a hold campaign or fill their missing display name.';

-- Report (database owner):
-- SELECT count(*) AS unique_whatsapp_numbers FROM public.ordelo_wa_hold_interaction
-- WHERE campaign_key = 'pre-launch-interactions';
