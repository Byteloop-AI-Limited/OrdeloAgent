-- Run after deploying the dummy-town offer checks and the updated restaurant_set_mode.
BEGIN;
SELECT pg_advisory_xact_lock(hashtextextended('ordelo.restaurant_mode_testers', 0));

DO $$
DECLARE
    profiles constant jsonb := '[
        {"rider_id": "447446933210", "town": "Orpington", "vehicle_type": "bicycle"},
        {"rider_id": "447448440754", "town": "Orpington", "vehicle_type": "bicycle"},
        {"rider_id": "447929843965", "town": "Orpington", "vehicle_type": "bicycle"}
    ]';
    locked_count integer;
BEGIN
    PERFORM rm.rider_id FROM public.rider_master rm
    JOIN jsonb_array_elements(profiles) AS rider ON rm.rider_id = rider ->> 'rider_id'
    ORDER BY rm.rider_id FOR UPDATE OF rm;
    GET DIAGNOSTICS locked_count = ROW_COUNT;
    IF locked_count <> jsonb_array_length(profiles) THEN
        RAISE EXCEPTION 'A shared test rider is missing';
    END IF;

    INSERT INTO public.ordelo_config (config_key, config_value)
    VALUES ('test_riders', profiles::text)
    ON CONFLICT (config_key) DO UPDATE SET config_value = EXCLUDED.config_value;

    IF EXISTS (SELECT 1 FROM public.restaurant_master WHERE mode = 'test') THEN
        UPDATE public.rider_master rm
        SET town = 'dummy', vehicle_type = 'car', is_in_shift = true
        FROM jsonb_array_elements(profiles) AS rider
        WHERE rm.rider_id = rider ->> 'rider_id';
    END IF;
END;
$$;
COMMIT;
