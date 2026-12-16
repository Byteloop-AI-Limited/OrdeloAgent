-- One-time normalisation after restaurant_mode.sql is applied. Snapshot all five menus first.
-- Save the returned BNAT, CHAI and CRMS ids for the rollback below; do not infer ids later.
BEGIN;
DO $$
DECLARE
    v_table regclass;
    v_name text;
    v_item jsonb := public.restaurant_mode_test_item();
    v_exists boolean;
    v_generated_id boolean;
    v_columns text;
BEGIN
    FOREACH v_name IN ARRAY ARRAY['bnat_menu', 'chai_menu', 'crdo_menu', 'crms_menu', 'strk_menu'] LOOP
        v_table := to_regclass(format('public.%I', v_name));
        IF v_table IS NULL THEN
            RAISE EXCEPTION 'Missing menu table %', v_name;
        END IF;
        EXECUTE format('LOCK TABLE %s IN SHARE ROW EXCLUSIVE MODE', v_table);
        SELECT string_agg(format('%I', a.attname), ', ' ORDER BY a.attnum) INTO v_columns
        FROM pg_attribute a
        WHERE a.attrelid = v_table AND a.attnum > 0 AND NOT a.attisdropped AND v_item ? a.attname;
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM %s WHERE title = $1)', v_table)
            INTO v_exists USING 'TEST3100';
        IF v_exists THEN
            EXECUTE format('UPDATE %1$s SET (%2$s) = (SELECT %2$s FROM jsonb_populate_record(NULL::%1$s, $1)) WHERE title = $2',
                           v_table, v_columns) USING v_item, 'TEST3100';
        ELSE
            SELECT attidentity <> '' OR atthasdef INTO v_generated_id FROM pg_attribute
            WHERE attrelid = v_table AND attname = 'id' AND NOT attisdropped;
            IF v_generated_id THEN
                EXECUTE format('INSERT INTO %1$s (%2$s) SELECT %2$s FROM jsonb_populate_record(NULL::%1$s, $1)',
                               v_table, v_columns) USING v_item;
            ELSE
                EXECUTE format('INSERT INTO %1$s (id, %2$s) SELECT (SELECT coalesce(max(id), 0) + 1 FROM %1$s), %2$s FROM jsonb_populate_record(NULL::%1$s, $1)',
                               v_table, v_columns) USING v_item;
            END IF;
        END IF;
    END LOOP;
END;
$$;
SELECT 'BNAT' AS rest_ref, id, title, sku, description, availability, price, discounted_price, currency, category, sub_category, image_link, addons FROM public.bnat_menu WHERE title = 'TEST3100'
UNION ALL SELECT 'CHAI', id, title, sku, description, availability, price, discounted_price, currency, category, sub_category, image_link, addons FROM public.chai_menu WHERE title = 'TEST3100'
UNION ALL SELECT 'CRDO', id, title, sku, description, availability, price, discounted_price, currency, category, sub_category, image_link, addons FROM public.crdo_menu WHERE title = 'TEST3100'
UNION ALL SELECT 'CRMS', id, title, sku, description, availability, price, discounted_price, currency, category, sub_category, image_link, addons FROM public.crms_menu WHERE title = 'TEST3100'
UNION ALL SELECT 'STRK', id, title, sku, description, availability, price, discounted_price, currency, category, sub_category, image_link, addons FROM public.strk_menu WHERE title = 'TEST3100';
COMMIT;

-- Rollback requires owner approval for deletes and the pre-change snapshots. Replace each
-- <recorded_*_id> with the id returned above; restore all other changed fields from the snapshots.
-- BEGIN;
-- UPDATE public.crdo_menu SET price = 40.00, category = 'Any Timers' WHERE id = 147 AND title = 'TEST3100';
-- UPDATE public.strk_menu SET price = 10.00, sku = 'test_3101', category = 'Star Burgers' WHERE id = 67 AND title = 'TEST3100';
-- DELETE FROM public.bnat_menu WHERE id = <recorded_bnat_id> AND title = 'TEST3100';
-- DELETE FROM public.chai_menu WHERE id = <recorded_chai_id> AND title = 'TEST3100';
-- DELETE FROM public.crms_menu WHERE id = <recorded_crms_id> AND title = 'TEST3100';
-- COMMIT;
