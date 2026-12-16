"""ADR 0023 projections, protected writes and atomic restaurant mode switching."""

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
        yield db


def seed(db, ref=REF, admins=(BOB, ADA), city='Salisbury'):
    db.execute('INSERT INTO public.restaurant_master (rest_ref, rest_name, admins, city, service_hours_json)'
               ' VALUES (%s, %s, %s, %s, %s)', (ref, ref, list(admins), city, Jsonb(REGULAR)))


def switch(db, mode, riders=(), ref=REF):
    return fetch_one(db, 'SELECT public.restaurant_set_mode(%s, %s, %s)', (ref, mode, Jsonb(list(riders))))['result']


def place(db, ref=REF):
    return db.execute('SELECT mode, admins, service_hours_json, city FROM public.restaurant_master WHERE rest_ref = %s',
                      (ref,)).fetchone()


def set_tester(db, phone, value=True):
    assert fetch_one(db, "SELECT public.admin_set_tester(%s, %s, 'test')", (phone, value))['result'] == 'ok'


def test_projection_in_all_three_modes_and_scope(conn):
    seed(conn, 'CHKS', [ADA])
    set_tester(conn, BOB)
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
    assert place(conn) == ('test', [ADA, BOB], {}, 'temporary')
    assert place(conn, 'CHKS') == ('test', [ADA, BOB], OPEN, 'dummy')
    set_place(conn, REF, city='Orpington')
    assert place(conn) == ('test', [ADA, BOB], {}, 'temporary')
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


def riders(db):
    db.execute('INSERT INTO public.rider_master (rider_id, rider_name, town, vehicle_type, is_in_shift)'
               " VALUES (%s, 'Same Name', 'Bath', 'scooter', false), (%s, 'Same Name', 'Bath', 'scooter', false)",
               (RIDER, OTHER))
    return [{'rider_id': RIDER}, {'rider_id': OTHER, 'vehicle_type': 'scooter'}]


def rider_state(db):
    return db.execute('SELECT town, vehicle_type, is_in_shift FROM public.rider_master WHERE rider_id IN (%s, %s) ORDER BY rider_id',
                      (RIDER, OTHER)).fetchall()


def test_riders_enter_and_leave_without_overwriting_shift_on_exit(conn):
    supplied = riders(conn)
    assert switch(conn, 'test', supplied) == 'ok'
    assert rider_state(conn) == [('dummy', 'car', True)] * 2
    conn.execute('UPDATE public.rider_master SET is_in_shift = false WHERE rider_id = %s', (OTHER,))
    assert switch(conn, 'closed', supplied) == 'ok'
    assert rider_state(conn) == [('Salisbury', 'bicycle', True), ('Salisbury', 'scooter', False)]


def test_shared_riders_return_only_after_the_last_restaurant_exits_test(conn):
    riders(conn)
    seed(conn, 'CHKS')
    profiles = [{'rider_id': RIDER, 'town': 'Bath', 'vehicle_type': 'scooter'},
                {'rider_id': OTHER, 'town': 'Bristol', 'vehicle_type': 'scooter'}]
    conn.execute("INSERT INTO public.ordelo_config (config_key, config_value) VALUES ('test_riders', %s::jsonb::text)",
                 (Jsonb(profiles),))
    assert switch(conn, 'test') == 'ok'
    assert rider_state(conn) == [('dummy', 'car', True)] * 2
    assert switch(conn, 'test', ref='CHKS') == 'ok'
    assert switch(conn, 'live') == 'ok'
    assert rider_state(conn) == [('dummy', 'car', True)] * 2
    assert switch(conn, 'live', ref='CHKS') == 'ok'
    assert rider_state(conn) == [('Bath', 'scooter', True), ('Bristol', 'scooter', True)]


@pytest.mark.parametrize('bad_city', [None, 'dummy'])
def test_riders_cannot_leave_test_without_a_real_saved_city(conn, bad_city):
    supplied = riders(conn)
    assert switch(conn, 'test', supplied) == 'ok'
    conn.execute('UPDATE public.restaurant_master SET regular_city = %s WHERE rest_ref = %s', (bad_city, REF))
    assert switch(conn, 'live', supplied) == 'no_regular_city'
    assert place(conn)[0] == 'test' and rider_state(conn) == [('dummy', 'car', True)] * 2


@pytest.mark.parametrize('payload', [None, {}, [None], [{}], [{'rider_id': 447700900975}], [{'rider_id': 'missing'}],
                                     [{'rider_id': RIDER}, {'rider_id': RIDER}], [{'rider_id': RIDER, 'vehicle_type': []}],
                                     [{'rider_id': RIDER, 'vehicle_type': ''}], [{'rider_id': OTHER}]])
def test_bad_rider_payload_is_a_refusal_without_writes(conn, payload):
    before = place(conn)
    assert fetch_one(conn, "SELECT public.restaurant_set_mode(%s, 'test', %s)", (REF, Jsonb(payload))) == {'result': 'bad_riders'}
    assert place(conn) == before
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
        assert not fetch_one(conn, "SELECT has_function_privilege(%s, 'public.restaurant_set_mode(text,text,jsonb,text)', 'EXECUTE')", (role,))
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
