"""Hidden menu items and the new-order guard on the isolated DB.

ordering/menu_item_visibility.sql (key rule, dashboard list/hide/show, audit) and ordering/order_intake_guard.sql through the
REAL create_food_order_with_items(): refuses with P0C01 / P0C02, writes nothing when it refuses,
and creates the order exactly as before otherwise.
"""

from __future__ import annotations

import json

import psycopg
import pytest

from .conftest import fetch_one, set_place

pytestmark = pytest.mark.usefixtures("sql_env")

ADA = "447700900961"
H = {c: c * 64 for c in "abcdef"}
UA = "9" * 64
WEEK = {d: [["00:00", "24:00"]] for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}


@pytest.fixture(autouse=True)
def setup(db):
    db.execute("CREATE TABLE IF NOT EXISTS public.gard_menu (id bigint, title text, category text, availability text, price numeric)")

    def wipe():
        db.execute("DELETE FROM public.order_item WHERE order_id LIKE 'GARD-%'")
        db.execute("DELETE FROM public.food_order WHERE order_id LIKE 'GARD-%'")
        db.execute("DELETE FROM public.menu_item_hidden WHERE rest_ref = 'GARD'")
        db.execute("DELETE FROM public.restaurant_settings_audit WHERE rest_ref = 'GARD'")
        db.execute("DELETE FROM public.auth_sessions WHERE principal_id = %s", (ADA,))
        db.execute("DELETE FROM public.restaurant_admin_membership WHERE rest_ref = 'GARD'")
        db.execute("DELETE FROM public.restaurant_master WHERE rest_ref = 'GARD'")
        db.execute("DELETE FROM public.gard_menu")
    wipe()
    db.execute("INSERT INTO public.restaurant_master (rest_ref, rest_name, admins, service_hours_json) VALUES ('GARD', 'Guard', %s, %s)",
               ([ADA], json.dumps(WEEK)))
    assert fetch_one(db, "SELECT public.admin_tester_add('GARD', %s, NULL, 'test')", (ADA,))['result'] == 'ok'
    db.execute("INSERT INTO public.gard_menu VALUES (1, 'Chicken  Biryani', 'Mains', 'available', 9), (2, 'Naan', 'Sides', 'out_of_stock', 2),"
               " (3, 'chicken biryani', 'Mains', 'available', 10), (4, 'Lassi', 'Drinks', 'available', 3)")
    yield
    wipe()


def session(db):
    db.execute("INSERT INTO public.auth_sessions (role, principal_id, scope_ref, wa_number, token_hash, expires_at)"
               " VALUES ('rest_admin', %s, 'GARD', %s, %s, now() + interval '30 minutes')", (ADA, ADA, H["a"]))
    return fetch_one(db, "SELECT public.admin_dashboard_activate('rest_admin', %s, %s, %s, NULL)", (H["a"], H["c"], UA))["session_id"]


def order(db, n, items):
    return fetch_one(db, "SELECT public.create_food_order_with_items(%s::jsonb, %s::jsonb)",
                     (json.dumps({"order_id": f"GARD-{n}", "order_number": f"GARD-X-{n}", "seq_id": n, "recipient": "447700900001",
                                  "action": "delivery", "total_price": 10}),
                      json.dumps([{"product_name": t, "sku": None, "quantity": 1, "price": 9} for t in items])))




@pytest.mark.parametrize("title, key", [("Chicken  Biryani", "chicken biryani"), ("  NAAN ", "naan"), ("", None), (None, None)])
def test_item_key_normalises_titles(db, title, key):
    assert fetch_one(db, "SELECT public.menu_item_key(%s)", (title,)) == key


def test_list_hide_show_and_audit(db):
    sid = session(db)
    out = fetch_one(db, "SELECT public.rest_admin_menu_list(%s, NULL)", (sid,))
    assert out["result"] == "ok" and [i["key"] for i in out["items"]] == ["lassi", "chicken biryani", "naan"]  # by category; duplicates merged
    assert fetch_one(db, "SELECT public.rest_admin_menu_set_hidden(%s, %s, true)", (sid, ["Naan", "Chicken Biryani"]))["changed"] == 2
    assert fetch_one(db, "SELECT public.rest_admin_menu_set_hidden(%s, %s, true)", (sid, ["naan"]))["changed"] == 0  # idempotent
    assert fetch_one(db, "SELECT public.menu_hidden_keys('gard')") == ["chicken biryani", "naan", "test3100"]
    listed = fetch_one(db, "SELECT public.rest_admin_menu_list(%s, 'naa')", (sid,))["items"]
    assert listed == [{"title": "Naan", "category": "Sides", "availability": "out_of_stock", "key": "naan", "hidden": True}]
    assert fetch_one(db, "SELECT public.rest_admin_menu_set_hidden(%s, %s, false)", (sid, ["naan"]))["changed"] == 1
    assert fetch_one(db, "SELECT availability FROM public.gard_menu WHERE title = 'Naan'") == "out_of_stock"  # stock untouched
    assert db.execute("SELECT setting, setting_key, new_value FROM public.restaurant_settings_audit WHERE rest_ref = 'GARD'"
                      " ORDER BY id").fetchall() == [("menu_hidden", "chicken biryani", True), ("menu_hidden", "naan", True),
                                                     ("menu_hidden", "naan", None)]


def test_hide_refuses_titles_not_on_the_menu_and_bad_input(db):
    sid = session(db)
    assert fetch_one(db, "SELECT public.rest_admin_menu_set_hidden(%s, %s, true)", (sid, ["Pizza"])) == {"result": "bad_items"}
    assert fetch_one(db, "SELECT public.rest_admin_menu_set_hidden(%s, %s, true)", (sid, [])) == {"result": "bad_items"}


def test_a_menu_refresh_keeps_the_hidden_state(db):
    sid = session(db)
    fetch_one(db, "SELECT public.rest_admin_menu_set_hidden(%s, %s, true)", (sid, ["Lassi"]))
    db.execute("DELETE FROM public.gard_menu")
    db.execute("INSERT INTO public.gard_menu VALUES (9, 'LASSI', 'Drinks', 'available', 3)")  # bulk-replaced menu
    assert fetch_one(db, "SELECT public.rest_admin_menu_list(%s, NULL)", (sid,))["items"][0]["hidden"] is True




# ---- the guard through the real create_food_order_with_items ----------------------------------------------------------
def test_orders_are_created_as_before_without_overrides_or_hidden_items(db):
    out = order(db, 1, ["Chicken Biryani", "Naan"])
    assert out["item_count"] == 2 and out["order"]["payment_mode"] == "live"


def test_create_persists_kitchen_note_separately(db):
    result = fetch_one(db, "SELECT public.create_food_order_with_items(%s::jsonb, %s::jsonb)", (
        json.dumps({"order_id": "GARD-99", "order_number": "GARD-X-99", "seq_id": 99,
                    "recipient": "W-123", "action": "delivery", "total_price": 10,
                    "notes": "No onions\nDelivery instructions: ring bell", "kitchen_note": "No onions"}),
        json.dumps([{"product_name": "Lassi", "quantity": 1, "price": 3}]),
    ))
    assert result["order"]["kitchen_note"] == "No onions"
    assert result["order"]["notes"] == "No onions\nDelivery instructions: ring bell"


def test_hidden_item_refuses_the_order_and_writes_nothing(db):
    sid = session(db)
    fetch_one(db, "SELECT public.rest_admin_menu_set_hidden(%s, %s, true)", (sid, ["Naan"]))
    with pytest.raises(psycopg.Error) as e:
        order(db, 2, ["Chicken Biryani", " naan "])
    assert e.value.sqlstate == "P0C02"
    assert json.loads(e.value.diag.message_detail) == {"result": "hidden_items", "hidden": [" naan "]}
    assert fetch_one(db, "SELECT count(*) FROM public.food_order WHERE order_id = 'GARD-2'") == 0
    assert order(db, 3, ["Chicken Biryani"])["item_count"] == 1  # other items still sell


def test_live_test_item_is_hidden_on_menu_but_accepted_with_test_payment(db):
    assert 'test3100' in fetch_one(db, "SELECT public.menu_hidden_keys('GARD')")
    result = order(db, 72, ['TEST3100'])
    assert result['item_count'] == 1 and result['order']['payment_mode'] == 'test'
    assert fetch_one(db, "SELECT public.order_has_test_item('GARD-X-72')") is True


def test_closed_date_refuses_the_order(db):
    today = fetch_one(db, "SELECT to_char(now() AT TIME ZONE 'Europe/London', 'YYYY-MM-DD')")
    set_place(db, 'GARD', hours={**WEEK, 'dates': {today: [['00:00', '00:01']]}})
    with pytest.raises(psycopg.Error) as e:
        order(db, 4, ["Lassi"])
    assert e.value.sqlstate == "P0C01"
    assert fetch_one(db, "SELECT count(*) FROM public.food_order WHERE order_id = 'GARD-4'") == 0


def test_guard_errors_and_unknown_restaurants_never_block(db):
    assert fetch_one(db, "SELECT public.order_intake_block('NOPE', now(), '[{\"product_name\":\"x\"}]'::jsonb)") == {"result": "ok"}
    assert fetch_one(db, "SELECT public.order_intake_block(NULL, now(), NULL)") == {"result": "ok"}
    set_place(db, 'GARD', hours={'dates': 'garbage'})
    assert order(db, 5, ["Lassi"])["item_count"] == 1
    with db.transaction(force_rollback=True):
        db.execute('ALTER TABLE public.menu_item_hidden RENAME TO unavailable_hidden_items')
        assert order(db, 6, ['Lassi'])['item_count'] == 1


@pytest.mark.parametrize('mode', ['live', 'test', 'closed'])
@pytest.mark.parametrize('titles,is_test', [(['Lassi'], False), (['TEST3100'], True),
                                            (['TEST3100', 'Lassi'], True), (['TEST3101'], False),
                                            (['test3100'], False), ([' TEST3100'], False)])
def test_full_order_mode_matrix(db, mode, titles, is_test):
    result = fetch_one(db, 'SELECT public.restaurant_set_mode(%s, %s)', ('GARD', mode))['result']
    assert result == ('same_mode' if mode == 'live' else 'ok')
    refusal = 'mode_closed' if mode == 'closed' else 'test_only' if mode == 'test' and not is_test else None
    if refusal:
        assert_mode_refusal(db, titles, refusal)
    else:
        data = order(db, 70, titles)
        assert data['order']['payment_mode'] == ('test' if is_test else 'live')
        assert fetch_one(db, "SELECT public.order_has_test_item('GARD-X-70')") is is_test


def assert_mode_refusal(db, titles, result):
    with pytest.raises(psycopg.Error) as exc, db.transaction():
        order(db, 70, titles)
    assert exc.value.sqlstate == 'P0C01'
    assert json.loads(exc.value.diag.message_detail) == {'result': result}
    assert fetch_one(db, "SELECT count(*) FROM public.food_order WHERE order_id = 'GARD-70'") == 0
    assert fetch_one(db, "SELECT count(*) FROM public.order_item WHERE order_id = 'GARD-70'") == 0


def test_closed_refuses_overwatch_too(db):
    with db.transaction(force_rollback=True):
        db.execute("INSERT INTO public.ordelo_config (config_key, config_value) VALUES ('overwatch_list', '447700900001')"
                   " ON CONFLICT (config_key) DO UPDATE SET config_value = EXCLUDED.config_value")
        assert fetch_one(db, "SELECT public.is_overwatch('447700900001')") is True
        fetch_one(db, "SELECT public.restaurant_set_mode('GARD', 'closed')")
        assert_mode_refusal(db, ['TEST3100'], 'mode_closed')


@pytest.mark.parametrize('guard_throws', [False, True])
def test_mode_lookup_error_through_order_creation_fails_closed(db, guard_throws):
    with db.transaction(force_rollback=True):
        # Make the lookup fail inside the production mode helper, not a mocked result.
        db.execute('ALTER TABLE public.restaurant_master RENAME COLUMN mode TO unavailable_mode')
        if guard_throws:
            db.execute('ALTER FUNCTION public.order_intake_block(text, timestamptz, jsonb) RENAME TO unavailable_guard')
        assert_mode_refusal(db, ['TEST3100'], 'mode_check_failed')


def test_guard_exception_falls_back_to_mode_only(db):
    with db.transaction(force_rollback=True):
        db.execute('ALTER FUNCTION public.order_intake_block(text, timestamptz, jsonb) RENAME TO unavailable_guard')
        assert order(db, 71, ['Lassi'])['order']['payment_mode'] == 'live'
        fetch_one(db, "SELECT public.restaurant_set_mode('GARD', 'test')")
        assert_mode_refusal(db, ['Lassi'], 'test_only')
