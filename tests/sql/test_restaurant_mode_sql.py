"""ADR 0023 projections, protected writes and atomic restaurant mode switching."""

import json
from pathlib import Path

import psycopg
import pytest
from psycopg.types.json import Jsonb

from .conftest import fetch_one, migration_sql, set_admins, set_place

REF = 'WPAX'
ADA, BOB, CAL = '447700900971', '447700900972', '447700900973'
RIDER, OTHER = '447700900975', '447700900976'
DAYS = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')
OPEN = {day: [['00:00', '24:00']] for day in DAYS}
CLOSED = {day: [] for day in DAYS}
REGULAR = {'mon': [['12:00', '22:00']], 'dates': {'2026-12-25': []}}


@pytest.fixture
def conn(db):
    with db.transaction(force_rollback=True):
        seed(db)
        riders(db)
        configure_pool(db, [{'rider_id': RIDER}, {'rider_id': OTHER}])
        yield db


def seed(db, ref=REF, admins=(BOB, ADA), city='Salisbury'):
    db.execute('INSERT INTO public.restaurant_master (rest_ref, rest_name, admins, city, service_hours_json)'
               ' VALUES (%s, %s, %s, %s, %s)', (ref, ref, list(admins), city, Jsonb(REGULAR)))


def switch(db, mode, supplied=None, ref=REF):
    if supplied is not None:
        configure_pool(db, supplied)
    if mode == 'test' and fetch_one(db, 'SELECT EXISTS (SELECT 1 FROM public.restaurant_master WHERE rest_ref = %s)', (ref,)):
        if not fetch_one(db, 'SELECT EXISTS (SELECT 1 FROM public.restaurant_tester_membership WHERE rest_ref = %s AND removed_at IS NULL)', (ref,)):
            set_tester(db, ADA, ref=ref)
    return fetch_one(db, 'SELECT public.restaurant_set_mode(%s, %s, %s)', (ref, mode, 'test'))['result']


def configure_pool(db, pool):
    db.execute("INSERT INTO public.ordelo_config (config_key, config_value) VALUES ('test_riders', %s) "
               "ON CONFLICT (config_key) DO UPDATE SET config_value = EXCLUDED.config_value", (json.dumps(pool),))


def place(db, ref=REF):
    return db.execute('SELECT mode, admins, service_hours_json, city FROM public.restaurant_master WHERE rest_ref = %s',
                      (ref,)).fetchone()


def set_tester(db, phone, ref=REF):
    assert fetch_one(db, "SELECT public.admin_tester_add(%s, %s, NULL, 'test')", (ref, phone))['result'] == 'ok'


def test_projection_in_all_three_modes_and_scope(conn):
    seed(conn, 'CHKS', [ADA])
    set_tester(conn, BOB)
    set_tester(conn, BOB, ref='CHKS')
    assert place(conn) == ('live', [BOB, ADA], REGULAR, 'Salisbury')
    assert switch(conn, 'test') == switch(conn, 'test', ref='CHKS') == 'ok'
    assert place(conn) == ('test', [BOB], OPEN, 'dummy')
    # Emulate the A3 writer's guarded edit of current place. The membership and tester triggers must not undo it.
    with conn.transaction():
        conn.execute("SELECT set_config('ordelo.restaurant_mode_projection', 'on', true)")
        conn.execute("UPDATE public.restaurant_master SET service_hours_json = '{}'::jsonb, city = 'temporary' WHERE rest_ref = %s", (REF,))
        conn.execute("SELECT set_config('ordelo.restaurant_mode_projection', '', true)")
    set_admins(conn, REF, [ADA, BOB])
    set_tester(conn, ADA)
    assert place(conn) == ('test', [BOB, ADA], {}, 'temporary')
    assert place(conn, 'CHKS') == ('test', [BOB], OPEN, 'dummy')
    set_place(conn, REF, city='Orpington')
    assert place(conn) == ('test', [BOB, ADA], {}, 'temporary')
    assert switch(conn, 'closed') == 'ok'
    assert place(conn) == ('closed', [ADA, BOB], CLOSED, 'Orpington')
    set_place(conn, REF, hours={'sun': []}, city='Bath')
    assert place(conn) == ('closed', [ADA, BOB], CLOSED, 'Bath')
    assert switch(conn, 'live') == 'ok'
    assert place(conn) == ('live', [ADA, BOB], {'sun': []}, 'Bath')
    set_place(conn, REF, hours=REGULAR, city='Salisbury')
    assert place(conn) == ('live', [ADA, BOB], REGULAR, 'Salisbury')


@pytest.mark.parametrize('change,rpc', [
    ("admins = '{}'", 'admin_membership_add'),
    ("service_hours_json = '{}'", 'sysadmin_restaurant_save'),
    ("city = 'other'", 'sysadmin_restaurant_save'),
    ("mode = 'closed'", 'restaurant_set_mode'),
    ("mode_since = now()", 'restaurant_set_mode'),
    ("admins = '{}', city = 'other', service_hours_json = '{}'", 'admin_membership_add'),
])
def test_direct_writes_are_blocked_even_later_in_the_projection_transaction(conn, change, rpc):
    for after_projection in (False, True):
        if after_projection:
            conn.execute("SELECT set_config('ordelo.restaurant_mode_projection', 'off', true)")
            set_admins(conn, REF, [ADA])
            assert fetch_one(conn, "SELECT current_setting('ordelo.restaurant_mode_projection', true)") == 'off'
        with pytest.raises(psycopg.errors.RaiseException, match=rpc), conn.transaction():
            conn.execute(f'UPDATE public.restaurant_master SET {change} WHERE rest_ref = %s', (REF,))


def test_insert_seeds_valid_phones_and_onboarding_add_then_link(conn):
    seed(conn, 'ONBD', ['+44 7700 900972', 'invalid', BOB])
    assert place(conn, 'ONBD') == ('live', [BOB], REGULAR, 'Salisbury')
    assert conn.execute("SELECT regular_hours_json, regular_city FROM public.restaurant_master WHERE rest_ref = 'ONBD'").fetchone() == (REGULAR, 'Salisbury')
    assert fetch_one(conn, "SELECT public.admin_membership_add('ONBD', %s, 'Cal', 'test')", (CAL,))['result'] == 'ok'
    assert fetch_one(conn, 'SELECT channels FROM public.restaurant_admin WHERE phone = %s', (CAL,)) == ['whatsapp']
    out = fetch_one(conn, "SELECT public.t_admin_link(99971, 99971, %s, 'cal', 'Cal')", (CAL,))
    assert out['result'] == 'linked' and out['channels'] == ['telegram']
    assert [row['rest_ref'] for row in out['restaurants']] == ['ONBD']



def test_a_regular_admin_links_while_the_restaurant_is_in_test_and_gains_authority_when_live(conn):
    # Owner decision 2026-12-16: Telegram onboarding never depends on the restaurant's mode.
    assert switch(conn, 'test') == 'ok'
    assert fetch_one(conn, "SELECT public.admin_membership_add(%s, %s, 'Cal', 'test')", (REF, CAL))['result'] == 'ok'
    assert fetch_one(conn, 'SELECT public.admin_pending_restaurants(%s)', (CAL,)) == [{'rest_ref': REF, 'rest_name': REF, 'role': 'admin'}]
    out = fetch_one(conn, "SELECT public.t_admin_link(99973, 99973, %s, 'cal', 'Cal')", (CAL,))
    assert out['result'] == 'linked' and out['channels'] == ['telegram']
    assert out['restaurants'] == [] and out['pending'] == [{'rest_ref': REF, 'rest_name': REF, 'role': 'admin'}]
    prof = fetch_one(conn, 'SELECT public.t_admin_profile(99973)')
    assert prof['result'] == 'pending' and prof['restaurants'] == [] and [r['rest_ref'] for r in prof['pending']] == [REF]
    # Linking grants nothing while the testers are in force.
    assert fetch_one(conn, 'SELECT public.admin_for_tuid(99973, %s)', (REF,)) is None
    assert fetch_one(conn, "SELECT count(*) FROM public.admin_recipients(%s, 'telegram') WHERE phone = %s", (REF, CAL)) == 0
    assert switch(conn, 'live') == 'ok'
    prof = fetch_one(conn, 'SELECT public.t_admin_profile(99973)')
    assert prof['result'] == 'ok' and [r['rest_ref'] for r in prof['restaurants']] == [REF] and prof['pending'] == []
    assert fetch_one(conn, 'SELECT public.admin_for_tuid(99973, %s)', (REF,)) == CAL


def test_a_tester_of_a_live_restaurant_links_as_pending(conn):
    set_tester(conn, CAL)
    out = fetch_one(conn, "SELECT public.t_admin_link(99974, 99974, %s, NULL, 'Cal')", (CAL,))
    assert out['result'] == 'linked' and out['restaurants'] == [] and out['pending'] == [{'rest_ref': REF, 'rest_name': REF, 'role': 'tester'}]


def test_removed_membership_no_longer_admits_a_link(conn):
    assert switch(conn, 'test') == 'ok'
    assert fetch_one(conn, "SELECT public.admin_membership_add(%s, %s, NULL, 'test')", (REF, CAL))['result'] == 'ok'
    assert fetch_one(conn, "SELECT public.admin_membership_remove(%s, %s, 'test')", (REF, CAL))['result'] == 'ok'
    assert fetch_one(conn, "SELECT public.t_admin_link(99975, 99975, %s, NULL, 'Cal')", (CAL,)) == {'result': 'not_on_roster'}
    assert fetch_one(conn, 'SELECT public.admin_pending_restaurants(%s)', (CAL,)) == []

def test_switch_result_contract_and_mode_since(conn):
    assert switch(conn, 'paused') == 'bad_mode'
    assert switch(conn, None) == 'bad_mode'
    assert switch(conn, 'live', ref='NONE') == 'not_found'
    assert switch(conn, 'live') == 'same_mode'
    assert fetch_one(conn, 'SELECT mode_since FROM public.restaurant_master WHERE rest_ref = %s', (REF,)) is None
    seed(conn, 'NONE', [])
    assert switch(conn, 'closed', ref='NONE') == 'ok'
    assert switch(conn, 'live', ref='NONE') == 'no_members'
    assert switch(conn, 'closed') == 'ok'
    since = fetch_one(conn, 'SELECT mode_since FROM public.restaurant_master WHERE rest_ref = %s', (REF,))
    assert since is not None
    assert switch(conn, 'closed') == 'same_mode'
    assert fetch_one(conn, 'SELECT mode_since FROM public.restaurant_master WHERE rest_ref = %s', (REF,)) == since


@pytest.mark.parametrize('ref,has_sku,manual_id', [('SFCS', True, False), ('CHKS', True, False),
                                                  ('STRK', True, True), ('ELAS', False, True)])
def test_menu_shapes_and_idempotent_exact_title_matching(conn, ref, has_sku, manual_id):
    # Other SQL modules may keep seed rows for these restaurants/menus; isolate within the rolled-back fixture.
    if fetch_one(conn, 'SELECT EXISTS (SELECT 1 FROM public.restaurant_master WHERE rest_ref = %s)', (ref,)):
        set_place(conn, ref, hours=REGULAR, city='Salisbury')
        set_admins(conn, ref, [ADA])
    else:
        seed(conn, ref)
    table = f'public.{ref.lower()}_menu'
    conn.execute(f'DELETE FROM {table}')
    if manual_id:
        conn.execute(f"INSERT INTO {table} (id, title) VALUES (55, 'TEST3101')")
    else:
        conn.execute(f"INSERT INTO {table} (title) VALUES ('TEST3101')")
    assert switch(conn, 'test', ref=ref) == 'ok'
    assert 'test3100' not in fetch_one(conn, 'SELECT public.menu_hidden_keys(%s)', (ref,))
    assert switch(conn, 'live', ref=ref) == 'ok'
    assert 'test3100' in fetch_one(conn, 'SELECT public.menu_hidden_keys(%s)', (ref,))
    if has_sku:
        conn.execute(f"UPDATE {table} SET sku = 'different' WHERE title = 'TEST3100'")
    assert switch(conn, 'test', ref=ref) == 'ok'
    assert 'test3100' not in fetch_one(conn, 'SELECT public.menu_hidden_keys(%s)', (ref,))
    rows = conn.execute(f'SELECT id, title, availability FROM {table} ORDER BY id').fetchall()
    assert rows == [(55 if manual_id else rows[0][0], 'TEST3101', None),
                    (56 if manual_id else rows[0][0] + 1, 'TEST3100', 'in stock')]


@pytest.mark.parametrize('ref,identity', [('TSI1', True), ('TSM1', False)])
def test_normalised_test_item_insert_and_update_for_full_menu_shapes(conn, ref, identity):
    table = f'public.{ref.lower()}_menu'
    id_spec = 'bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY' if identity else 'bigint PRIMARY KEY'
    conn.execute(f'CREATE TABLE {table} (id {id_spec}, title text, sku text, description text, availability text, '
                 'price numeric, discounted_price text, currency text, category text, sub_category text, '
                 'image_link text, addons jsonb, branch_name text)')
    seed(conn, ref)
    if identity:
        conn.execute(f"INSERT INTO {table} (title) VALUES ('TEST3101')")
    else:
        conn.execute(f"INSERT INTO {table} (id, title) VALUES (55, 'TEST3101')")
    assert switch(conn, 'test', ref=ref) == 'ok'
    row = conn.execute(f"SELECT id, title, sku, description, availability, price, discounted_price, currency, "
                       f"category, sub_category, image_link, addons FROM {table} WHERE title = 'TEST3100'").fetchone()
    assert row[1:] == ('TEST3100', 'test_3100', 'Test item', 'in stock', 50, None, 'GBP', 'Test', None, None, {})
    assert row[0] == (2 if identity else 56)
    assert switch(conn, 'live', ref=ref) == 'ok'
    assert 'test3100' in fetch_one(conn, 'SELECT public.menu_hidden_keys(%s)', (ref,))
    conn.execute(f"UPDATE {table} SET sku = 'old', description = 'old', availability = 'out of stock', price = 10, "
                 "discounted_price = '5', currency = 'EUR', category = 'Other', sub_category = 'x', "
                 "image_link = 'old', addons = '[1]'::jsonb, branch_name = 'kept' WHERE title = 'TEST3100'")
    assert switch(conn, 'test', ref=ref) == 'ok'
    assert conn.execute(f"SELECT id, title, sku, description, availability, price, discounted_price, currency, "
                        f"category, sub_category, image_link, addons FROM {table} WHERE title = 'TEST3100'").fetchone() == row
    assert fetch_one(conn, f"SELECT branch_name FROM {table} WHERE title = 'TEST3100'") == 'kept'


def test_one_off_normalise_script_updates_and_inserts_all_five_menus(conn):
    names = ('bnat', 'chai', 'crdo', 'crms', 'strk')
    for name in names:
        table = f'public.{name}_menu'
        if fetch_one(conn, 'SELECT to_regclass(%s)', (table,)) is not None:
            conn.execute(f'ALTER TABLE {table} RENAME TO {name}_menu_before_normalise_test')
        id_spec = 'bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY' if name == 'bnat' else 'bigint PRIMARY KEY'
        conn.execute(f'CREATE TABLE {table} (id {id_spec}, title text, sku text, description text, availability text, '
                     'price numeric, discounted_price text, currency text, category text, sub_category text, '
                     'image_link text, addons jsonb)')
    conn.execute("INSERT INTO public.bnat_menu (title) VALUES ('Other')")
    for name in ('chai', 'crms'):
        conn.execute(f"INSERT INTO public.{name}_menu (id, title) VALUES (55, 'Other')")
    conn.execute("INSERT INTO public.crdo_menu (id, title, sku, price, category) VALUES (147, 'TEST3100', 'test_3100', 40, 'Any Timers')")
    conn.execute("INSERT INTO public.strk_menu (id, title, sku, price, category) VALUES (67, 'TEST3100', 'test_3101', 10, 'Star Burgers')")
    script = (Path(__file__).resolve().parents[2] / 'scripts/restaurant_mode/2026-12-16_test3100_normalise.sql').read_text()
    script = script.replace('BEGIN;', '', 1).replace('COMMIT;', '', 1)
    for _ in range(2):
        conn.execute(script)
        for name, expected_id in zip(names, (2, 56, 147, 56, 67), strict=True):
            rows = conn.execute(f"SELECT id, title, sku, description, availability, price, discounted_price, currency, "
                                f"category, sub_category, image_link, addons FROM public.{name}_menu WHERE title = 'TEST3100'").fetchall()
            assert rows == [(expected_id, 'TEST3100', 'test_3100', 'Test item', 'in stock', 50, None, 'GBP', 'Test', None, None, {})]


def riders(db):
    db.execute('INSERT INTO public.rider_master (rider_id, rider_name, town, vehicle_type, is_in_shift)'
               " VALUES (%s, 'Same Name', 'Bath', 'scooter', false), (%s, 'Same Name', 'Bath', 'scooter', false) ON CONFLICT (rider_id) DO NOTHING",
               (RIDER, OTHER))
    return [{'rider_id': RIDER}, {'rider_id': OTHER, 'vehicle_type': 'scooter'}]


def rider_state(db):
    return db.execute('SELECT town, vehicle_type, is_in_shift FROM public.rider_master WHERE rider_id IN (%s, %s) ORDER BY rider_id',
                      (RIDER, OTHER)).fetchall()


def test_shared_pool_setup_configures_without_moving_riders(conn):
    ids = ['447446933210', '447448440754', '447929843965']
    for rid in ids:
        conn.execute("INSERT INTO public.rider_master (rider_id, rider_name, town, vehicle_type, is_in_shift) "
                     "VALUES (%s, 'Setup test', 'Bath', 'scooter', false)", (rid,))
    assert switch(conn, 'test') == 'ok'  # activation must not move riders even if a restaurant is in test
    script = (Path(__file__).resolve().parents[2] / 'scripts/restaurant_mode/shared_test_riders.sql').read_text()
    # Exercise the statements inside this test's rolled-back transaction.
    conn.execute(script.replace('BEGIN;', '', 1).replace('COMMIT;', '', 1))
    assert fetch_one(conn, "SELECT config_value::jsonb FROM public.ordelo_config WHERE config_key = 'test_riders'") == [
        {'rider_id': rid} for rid in ids
    ]
    assert conn.execute("SELECT town, vehicle_type, is_in_shift FROM public.rider_master WHERE rider_id = ANY(%s) "
                        "ORDER BY rider_id", (ids,)).fetchall() == [('Bath', 'scooter', False)] * 3


def test_riders_enter_and_leave_without_overwriting_shift_on_exit(conn):
    supplied = riders(conn)
    assert switch(conn, 'test', supplied) == 'ok'
    assert rider_state(conn) == [('dummy', 'car', True)] * 2
    conn.execute('UPDATE public.rider_master SET is_in_shift = false WHERE rider_id = %s', (OTHER,))
    assert switch(conn, 'closed', supplied) == 'ok'
    assert rider_state(conn) == [('Salisbury', 'bicycle', True), ('Salisbury', 'scooter', False)]


def test_shared_riders_move_on_every_transition_even_when_another_restaurant_is_in_test(conn):
    seed(conn, 'CHKS', city='Bath')
    assert switch(conn, 'test') == 'ok'
    assert switch(conn, 'test', ref='CHKS') == 'ok'
    assert rider_state(conn) == [('dummy', 'car', True)] * 2
    assert switch(conn, 'live') == 'ok'
    assert rider_state(conn) == [('Salisbury', 'bicycle', True)] * 2
    assert place(conn, 'CHKS')[0] == 'test'
    assert switch(conn, 'live', ref='CHKS') == 'ok'
    assert rider_state(conn) == [('Bath', 'bicycle', True)] * 2
    assert switch(conn, 'test') == 'ok'
    assert rider_state(conn) == [('dummy', 'car', True)] * 2


@pytest.mark.parametrize('bad_city', [None, 'dummy'])
def test_riders_cannot_leave_test_without_a_real_saved_city(conn, bad_city):
    supplied = riders(conn)
    assert switch(conn, 'test', supplied) == 'ok'
    conn.execute('UPDATE public.restaurant_master SET regular_city = %s WHERE rest_ref = %s', (bad_city, REF))
    before = place(conn)
    items = fetch_one(conn, 'SELECT count(*) FROM public.wpax_menu')
    assert switch(conn, 'live', supplied) == 'no_regular_city'
    assert place(conn) == before and rider_state(conn) == [('dummy', 'car', True)] * 2
    assert fetch_one(conn, 'SELECT count(*) FROM public.wpax_menu') == items


@pytest.mark.parametrize('payload', [None, {}, [], [None], [{}], [{'rider_id': 447700900975}], [{'rider_id': 'missing'}],
                                     [{'rider_id': RIDER}, {'rider_id': RIDER}], [{'rider_id': RIDER, 'vehicle_type': []}],
                                     [{'rider_id': RIDER, 'vehicle_type': ''}], [{'rider_id': RIDER, 'vehicle_type': 'x' * 16}],
                                     [{'rider_id': RIDER, 'town': 'Bath'}], [{'rider_id': '447700900999'}]])
def test_bad_rider_payload_is_a_refusal_without_writes(conn, payload):
    set_tester(conn, ADA)
    configure_pool(conn, payload)
    before, before_riders = place(conn), rider_state(conn)
    assert switch(conn, 'test') == 'bad_riders'
    assert place(conn) == before and rider_state(conn) == before_riders
    assert fetch_one(conn, 'SELECT count(*) FROM public.wpax_menu') == 0


def test_missing_and_invalid_json_pool_refuse_without_writes(conn):
    set_tester(conn, ADA)
    before, before_riders = place(conn), rider_state(conn)
    for value in (None, 'not json'):
        if value is None:
            conn.execute("DELETE FROM public.ordelo_config WHERE config_key = 'test_riders'")
        else:
            conn.execute("INSERT INTO public.ordelo_config (config_key, config_value) VALUES ('test_riders', %s)", (value,))
        assert switch(conn, 'test') == 'bad_riders'
        assert place(conn) == before and rider_state(conn) == before_riders
        assert fetch_one(conn, 'SELECT count(*) FROM public.wpax_menu') == 0


def test_no_testers_refusal_has_no_writes(conn):
    before, before_riders = place(conn), rider_state(conn)
    assert fetch_one(conn, "SELECT public.restaurant_set_mode(%s, 'test')", (REF,)) == {'result': 'no_testers'}
    assert place(conn) == before and rider_state(conn) == before_riders
    assert fetch_one(conn, 'SELECT count(*) FROM public.wpax_menu') == 0


def configure_reset_targets(db):
    db.execute("INSERT INTO public.ordelo_config (config_key, config_value) VALUES"
               " ('ORDELO_APP_URL', 'https://ordelo.example/'), ('WPAX_APP_URL', 'https://kitchen.example//')"
               ' ON CONFLICT (config_key) DO UPDATE SET config_value = EXCLUDED.config_value')


def reset_urls(db):
    return [row[0] for row in db.execute("SELECT url FROM net.http_calls WHERE url LIKE '%://ordelo.example/%'"
                                        " OR url LIKE '%://kitchen.example/%' ORDER BY id")]


def test_cache_resets_only_queue_after_real_changes_and_rollback_clears_them(conn):
    configure_reset_targets(conn)
    set_admins(conn, REF, [BOB, ADA])
    set_place(conn, REF, city='Salisbury')
    assert switch(conn, 'live') == 'same_mode'
    assert reset_urls(conn) == []
    expected = ['https://ordelo.example/internal/cache/reset?rest_ref=WPAX',
                'https://kitchen.example/internal/cache/reset?scope=restaurant_master']
    set_place(conn, REF, city='Bath')
    assert reset_urls(conn) == expected
    with conn.transaction(force_rollback=True):
        assert switch(conn, 'test') == 'ok'
        assert reset_urls(conn) == expected * 2
    assert place(conn)[0] == 'live' and reset_urls(conn) == expected
    conn.execute("DELETE FROM public.ordelo_config WHERE config_key = 'WPAX_APP_URL'")
    set_admins(conn, REF, [ADA])
    assert reset_urls(conn) == expected + expected[:1]


def test_queue_failure_does_not_block_projection(conn):
    configure_reset_targets(conn)
    conn.execute("ALTER TABLE net.http_calls ADD CONSTRAINT reject_test_reset CHECK (url NOT LIKE '%://kitchen.example/%')")
    set_place(conn, REF, city='Bath')
    assert place(conn)[3] == 'Bath'
    assert reset_urls(conn) == []


@pytest.mark.parametrize('failure', ['menu', 'riders'])
def test_failed_switch_rolls_back_restaurant_menu_riders_and_queue(conn, failure):
    configure_reset_targets(conn)
    supplied = riders(conn)
    if failure == 'menu':
        conn.execute("ALTER TABLE public.wpax_menu ADD CHECK (title <> 'TEST3100')")
    else:
        conn.execute("ALTER TABLE public.rider_master ADD CHECK (rider_id <> '447700900975' OR town <> 'dummy') NOT VALID")
    with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
        switch(conn, 'test', supplied)
    assert place(conn) == ('live', [BOB, ADA], REGULAR, 'Salisbury')
    assert fetch_one(conn, 'SELECT count(*) FROM public.wpax_menu') == 0
    assert reset_urls(conn) == []
    assert rider_state(conn) == [('Bath', 'scooter', False)] * 2


def test_missing_menu_rolls_back_projection(conn):
    configure_reset_targets(conn)
    conn.execute('DROP TABLE public.wpax_menu')
    with pytest.raises(psycopg.errors.RaiseException, match='Missing menu table'), conn.transaction():
        switch(conn, 'test')
    assert place(conn) == ('live', [BOB, ADA], REGULAR, 'Salisbury')
    assert reset_urls(conn) == []


def test_membership_delete_reprojects_the_roster(conn):
    conn.execute('DELETE FROM public.restaurant_admin_membership WHERE rest_ref = %s AND phone = %s', (REF, BOB))
    assert place(conn) == ('live', [ADA], REGULAR, 'Salisbury')


def test_reapply_and_service_role(conn):
    conn.execute(migration_sql('restaurant_mode.sql'))
    for role in ('anon', 'authenticated'):
        assert not fetch_one(conn, "SELECT has_function_privilege(%s, 'public.restaurant_set_mode(text,text,text)', 'EXECUTE')", (role,))
    assert fetch_one(conn, "SELECT to_regprocedure('public.restaurant_set_mode(text,text,jsonb,text)')") is None
    conn.execute('SET LOCAL ROLE service_role')
    assert switch(conn, 'closed') == 'ok'


def test_concurrent_switches_never_mix(db):
    """V10 (G3): two sessions switch one restaurant at once; one wins, the other sees same_mode, never a mixed row."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from .conftest import _connect

    seed(db, ref='WPCC')
    try:
        barrier = Barrier(2, timeout=5)

        def go(mode):
            with _connect() as other:
                other.execute("SET statement_timeout = '5s'")
                barrier.wait()
                return switch(other, mode, ref='WPCC')

        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(go, ('closed', 'closed'))) == ['ok', 'same_mode']
        mode, admins, hours, city = place(db, ref='WPCC')
        assert (mode, admins, hours, city) == ('closed', [BOB, ADA], CLOSED, 'Salisbury')

        barrier = Barrier(2, timeout=5)
        with ThreadPoolExecutor(2) as pool:
            results = sorted(pool.map(go, ('live', 'live')))
        assert results == ['ok', 'same_mode']
        assert place(db, ref='WPCC') == ('live', [BOB, ADA], REGULAR, 'Salisbury')
    finally:
        db.execute("DELETE FROM public.restaurant_master WHERE rest_ref = 'WPCC'")


# ---- restaurant_mode_options: the same refusals as restaurant_set_mode, before anyone tries ----------------------------
def options(db, ref=REF):
    return next(o for o in fetch_one(db, 'SELECT public.restaurant_mode_options()') if o['rest_ref'] == ref)


BLOCKS = {'test': 'test_blocked', 'live': 'live_blocked', 'closed': 'closed_blocked'}


def assert_first_reason_is_the_switch_result(db, target, reason, ref=REF):
    """The first listed reason is exactly what restaurant_set_mode answers, and the refused switch changes nothing."""
    listed = options(db, ref)[BLOCKS[target]]
    assert listed and listed[0] == reason, listed
    before = place(db, ref)
    # not switch(): that helper adds a tester when entering test, which would hide the refusal
    assert fetch_one(db, 'SELECT public.restaurant_set_mode(%s, %s, %s)', (ref, target, 'test'))['result'] == reason
    assert place(db, ref) == before


def test_options_shape_counts_and_own_mode(conn):
    got = options(conn)
    assert got == {'rest_ref': REF, 'rest_name': REF, 'mode': 'live', 'mode_since': got['mode_since'], 'regular_city': 'Salisbury',
                   'members': 2, 'testers': 0, 'has_menu': True,
                   'test_blocked': ['no_testers'], 'live_blocked': [], 'closed_blocked': []}
    set_tester(conn, ADA)
    assert options(conn)['testers'] == 1 and options(conn)['test_blocked'] == []
    assert switch(conn, 'test') == 'ok'
    assert options(conn)['mode'] == 'test' and options(conn)['test_blocked'] == []  # own mode: same_mode, not a block
    assert switch(conn, 'test') == 'same_mode'
    assert options(conn)['live_blocked'] == [] and options(conn)['closed_blocked'] == []


def test_options_no_testers_then_clear(conn):
    assert_first_reason_is_the_switch_result(conn, 'test', 'no_testers')
    set_tester(conn, ADA)
    assert options(conn)['test_blocked'] == [] and switch(conn, 'test') == 'ok'


def test_options_no_members(conn):
    seed(conn, 'NOMM', admins=[])
    assert switch(conn, 'closed', ref='NOMM') == 'ok'
    assert options(conn, 'NOMM')['members'] == 0
    assert_first_reason_is_the_switch_result(conn, 'live', 'no_members', ref='NOMM')
    assert fetch_one(conn, "SELECT public.admin_membership_add('NOMM', %s, NULL, 'test')", (ADA,))['result'] == 'ok'
    assert options(conn, 'NOMM')['live_blocked'] == [] and switch(conn, 'live', ref='NOMM') == 'ok'


@pytest.mark.parametrize('payload', [None, {}, [], [None], [{}], [{'rider_id': 447700900975}], [{'rider_id': 'missing'}],
                                     [{'rider_id': RIDER}, {'rider_id': RIDER}], [{'rider_id': RIDER, 'vehicle_type': []}],
                                     [{'rider_id': RIDER, 'vehicle_type': ''}], [{'rider_id': RIDER, 'vehicle_type': 'x' * 16}],
                                     [{'rider_id': RIDER, 'town': 'Bath'}], [{'rider_id': '447700999998'}]])
def test_options_bad_riders_for_every_pool_the_switch_refuses(conn, payload):
    set_tester(conn, ADA)
    configure_pool(conn, payload)
    assert options(conn)['test_blocked'] == ['bad_riders']
    assert_first_reason_is_the_switch_result(conn, 'test', 'bad_riders')


@pytest.mark.parametrize('value', [None, 'not json'])
def test_options_bad_riders_for_a_missing_or_unreadable_pool(conn, value):
    set_tester(conn, ADA)
    conn.execute("DELETE FROM public.ordelo_config WHERE config_key = 'test_riders'")
    if value is not None:
        conn.execute("INSERT INTO public.ordelo_config (config_key, config_value) VALUES ('test_riders', %s)", (value,))
    assert_first_reason_is_the_switch_result(conn, 'test', 'bad_riders')


@pytest.mark.parametrize('bad_city', [None, 'dummy'])
def test_options_no_regular_city_blocks_leaving_test(conn, bad_city):
    supplied = riders(conn)
    assert switch(conn, 'test', supplied) == 'ok'
    conn.execute('UPDATE public.restaurant_master SET regular_city = %s WHERE rest_ref = %s', (bad_city, REF))
    assert options(conn)['live_blocked'] == ['no_regular_city'] == options(conn)['closed_blocked']
    assert_first_reason_is_the_switch_result(conn, 'live', 'no_regular_city')
    assert_first_reason_is_the_switch_result(conn, 'closed', 'no_regular_city')
    conn.execute("UPDATE public.restaurant_master SET regular_city = 'Bath' WHERE rest_ref = %s", (REF,))
    assert options(conn)['live_blocked'] == [] and switch(conn, 'live') == 'ok'


def test_options_leaving_test_lists_reasons_in_the_order_the_switch_checks_them(conn):
    supplied = riders(conn)
    assert switch(conn, 'test', supplied) == 'ok'
    conn.execute("UPDATE public.restaurant_master SET regular_city = 'dummy' WHERE rest_ref = %s", (REF,))
    # a malformed pool is refused before the city is looked at; a rider missing from rider_master only after it
    configure_pool(conn, [{'rider_id': RIDER}, {'rider_id': RIDER}])
    assert options(conn)['live_blocked'] == ['bad_riders', 'no_regular_city']
    assert_first_reason_is_the_switch_result(conn, 'live', 'bad_riders')
    configure_pool(conn, [{'rider_id': '447700999998'}])
    assert options(conn)['live_blocked'] == ['no_regular_city', 'bad_riders']
    assert_first_reason_is_the_switch_result(conn, 'live', 'no_regular_city')
    configure_pool(conn, supplied)
    conn.execute("UPDATE public.restaurant_master SET regular_city = 'Bath' WHERE rest_ref = %s", (REF,))
    assert options(conn)['live_blocked'] == [] and switch(conn, 'live') == 'ok'


def test_options_no_menu_is_an_error_in_the_switch(conn):
    seed(conn, 'NOMN', admins=[ADA])
    set_tester(conn, ADA, ref='NOMN')
    got = options(conn, 'NOMN')
    assert got['has_menu'] is False and got['test_blocked'] == ['no_menu']
    before = place(conn, 'NOMN')
    with pytest.raises(psycopg.errors.RaiseException, match='Missing menu table'), conn.transaction():
        switch(conn, 'test', ref='NOMN')
    assert place(conn, 'NOMN') == before
    assert options(conn)['has_menu'] is True and options(conn)['test_blocked'] == ['no_testers']


def test_options_lists_every_reason_for_entering_test_and_changes_nothing(conn):
    seed(conn, 'NOMN', admins=[ADA])
    configure_pool(conn, [])
    before = place(conn, 'NOMN')
    assert options(conn, 'NOMN')['test_blocked'] == ['no_testers', 'bad_riders', 'no_menu']
    assert place(conn, 'NOMN') == before


def test_options_is_read_only_and_service_role_only(conn):
    assert fetch_one(conn, "SELECT prosecdef FROM pg_proc WHERE proname = 'restaurant_mode_options'") is False
    for fn in ('restaurant_mode_options()', 'restaurant_mode_pool_state()'):
        acl = fetch_one(conn, "SELECT array_agg(coalesce(nullif(grantee::regrole::text, '-'), 'public')) FROM"
                              " (SELECT (aclexplode(proacl)).grantee FROM pg_proc WHERE oid = %s::regprocedure) g", (f'public.{fn}',))
        assert acl == ['service_role'] or sorted(set(acl) - {'postgres'}) == ['service_role'], acl
    conn.execute('SET LOCAL ROLE service_role')
    assert isinstance(fetch_one(conn, 'SELECT public.restaurant_mode_options()'), list)
