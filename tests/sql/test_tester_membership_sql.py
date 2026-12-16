"""Per-restaurant tester membership RPCs on isolated Postgres."""

from pathlib import Path

import psycopg
import pytest

from .conftest import fetch_one

ADA, BOB, CAL = '447700908881', '447700908882', '447700908883'


@pytest.fixture
def conn(db):
    with db.transaction(force_rollback=True):
        db.execute("INSERT INTO public.restaurant_master (rest_ref, rest_name, admins, city) "
                   "VALUES ('TST1', 'One', %s, 'Bath'), ('TST2', 'Two', %s, 'Bath')", ([ADA], [ADA]))
        db.execute("CREATE TABLE public.tst1_menu (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, title text, availability text, price numeric)")
        db.execute("CREATE TABLE public.tst2_menu (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, title text, availability text, price numeric)")
        yield db


def add(db, ref, phone, name=None):
    return fetch_one(db, "SELECT public.admin_tester_add(%s, %s, %s, 'actor')", (ref, phone, name))


def remove(db, ref, phone):
    return fetch_one(db, "SELECT public.admin_tester_remove(%s, %s, 'actor')", (ref, phone))


def listing(db, ref):
    return fetch_one(db, 'SELECT public.admin_testers(%s)', (ref,))


def test_add_remove_readd_history_and_refusals(conn):
    assert add(conn, 'TST1', 'bad') == {'result': 'bad_phone'}
    assert add(conn, 'NONE', ADA) == {'result': 'not_found'}
    assert remove(conn, 'NONE', ADA) == {'result': 'not_found'}
    assert remove(conn, 'TST1', ADA) == {'result': 'not_tester'}
    assert listing(conn, 'NONE') == {'result': 'not_found', 'testers': [], 'history': []}
    assert add(conn, 'TST1', '+44 7700 908881', 'Ada') == {'result': 'ok'}
    assert add(conn, 'TST1', ADA, 'Ignored') == {'result': 'already_tester'}
    active, = listing(conn, 'TST1')['testers']
    assert active['phone'] == ADA and active['name'] == 'Ada' and active['channels'] == ['whatsapp']
    assert remove(conn, 'TST1', ADA) == {'result': 'ok'}
    assert add(conn, 'TST1', ADA) == {'result': 'ok'}
    out = listing(conn, 'TST1')
    assert len(out['testers']) == len(out['history']) == 1
    assert out['history'][0]['removed_by'] == 'actor'


def test_projection_and_last_tester_are_per_restaurant(conn):
    assert fetch_one(conn, "SELECT public.restaurant_set_mode('TST1', 'test')") == {'result': 'no_testers'}
    assert add(conn, 'TST1', ADA)['result'] == 'ok'
    assert add(conn, 'TST2', BOB)['result'] == 'ok'
    assert fetch_one(conn, "SELECT public.restaurant_set_mode('TST1', 'test')") == {'result': 'ok'}
    assert fetch_one(conn, "SELECT public.restaurant_set_mode('TST2', 'test')") == {'result': 'ok'}
    assert remove(conn, 'TST1', ADA) == {'result': 'last_tester'}
    assert add(conn, 'TST1', CAL)['result'] == 'ok'
    assert fetch_one(conn, "SELECT admins FROM public.restaurant_master WHERE rest_ref = 'TST2'") == [BOB]
    assert remove(conn, 'TST1', ADA)['result'] == 'ok'
    assert fetch_one(conn, "SELECT admins FROM public.restaurant_master WHERE rest_ref = 'TST1'") == [CAL]
    assert fetch_one(conn, "SELECT admins FROM public.restaurant_master WHERE rest_ref = 'TST2'") == [BOB]
    assert fetch_one(conn, "SELECT public.restaurant_set_mode('TST1', 'closed')") == {'result': 'ok'}
    assert remove(conn, 'TST1', CAL)['result'] == 'ok'
    assert listing(conn, 'TST2')['testers'][0]['phone'] == BOB


def test_roster_is_tester_key_is_scoped_to_the_restaurant(conn):
    assert add(conn, 'TST1', ADA)['result'] == 'ok'
    for ref, expected in [('TST1', True), ('TST2', False)]:
        members = fetch_one(conn, 'SELECT public.admin_memberships(%s)', (ref,))['members']
        roster = fetch_one(conn, 'SELECT public.admin_roster_status(%s)', (ref,))
        assert members[0]['is_tester'] is expected and roster[0]['is_tester'] is expected


def test_one_off_seed_reproject_and_drop_scripts(conn):
    directory = Path(__file__).resolve().parents[2] / 'scripts/restaurant_mode'
    def run(name):
        script = (directory / name).read_text()
        conn.execute(script.replace('BEGIN;', '', 1).replace('COMMIT;', '', 1))
    conn.execute("INSERT INTO public.restaurant_master (rest_ref, rest_name, admins) VALUES ('STRK', 'Strikers', %s) "
                 "ON CONFLICT (rest_ref) DO NOTHING", ([ADA],))
    run('2026-12-16_testers_seed.sql')
    run('2026-12-16_testers_seed.sql')
    assert fetch_one(conn, "SELECT count(*) FROM public.restaurant_tester_membership WHERE rest_ref = 'TST1' AND removed_at IS NULL") == 1
    run('2026-12-16_testers_reproject.sql')
    conn.execute('ALTER TABLE public.restaurant_admin ADD COLUMN is_tester boolean DEFAULT false')
    run('2026-12-16_drop_is_tester.sql')
    assert not fetch_one(conn, "SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'public.restaurant_admin'::regclass "
                               "AND attname = 'is_tester' AND NOT attisdropped)")


def test_drop_script_refuses_view_dependency(conn):
    conn.execute('ALTER TABLE public.restaurant_admin ADD COLUMN is_tester boolean DEFAULT false')
    conn.execute('CREATE VIEW public.test_old_tester_dependency AS SELECT is_tester FROM public.restaurant_admin')
    script = (Path(__file__).resolve().parents[2] / 'scripts/restaurant_mode/2026-12-16_drop_is_tester.sql').read_text()
    with pytest.raises(psycopg.errors.RaiseException, match='view or function still depends'), conn.transaction():
        conn.execute(script.replace('BEGIN;', '', 1).replace('COMMIT;', '', 1))
    assert fetch_one(conn, "SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'public.restaurant_admin'::regclass "
                           "AND attname = 'is_tester' AND NOT attisdropped)")


def test_service_role_only(conn):
    assert fetch_one(conn, "SELECT relrowsecurity FROM pg_class WHERE oid='public.restaurant_tester_membership'::regclass")
    for role in ('anon', 'authenticated'):
        assert not fetch_one(conn, "SELECT has_table_privilege(%s, 'public.restaurant_tester_membership', 'SELECT')", (role,))
        for sig in ('admin_tester_add(text,text,text,text)', 'admin_tester_remove(text,text,text)', 'admin_testers(text)'):
            assert not fetch_one(conn, 'SELECT has_function_privilege(%s, %s, %s)', (role, sig, 'EXECUTE'))
    conn.execute('SET LOCAL ROLE service_role')
    assert add(conn, 'TST1', ADA) == {'result': 'ok'}
    assert listing(conn, 'TST1')['result'] == 'ok'
    assert not fetch_one(conn, "SELECT has_table_privilege('service_role', 'public.restaurant_tester_membership', 'DELETE')")
