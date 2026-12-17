"""Exercise the checkout orchestration with a stateful preference-RPC fake."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from datetime import timedelta

import pytest

from tests.utils_common.web_ordering.test_payment_routing_compatibility import request
from utils_common.web_ordering import web_checkout as checkout
from utils_common.web_ordering.common import WebError, utcnow


class FakeDB:
    def __init__(self):
        self.order = None
        self.quote = None
        self.prefs = None
        self.binding = False
        self.payments = 0
        self.fail_stop = False
        self.sql = ''
        self.params = ()

    def handover(self):
        return bool(self.binding and self.prefs and self.prefs['share_delivery_code'])

    @asynccontextmanager
    async def context(self, value=None, **kwargs):
        yield value

    def connection(self): return self.context(self)
    def transaction(self): return self.context()
    def cursor(self, **kwargs): return self.context(self)

    async def execute(self, sql, params=()):
        self.sql, self.params = sql, params
        if 'INSERT INTO web_order_request' in sql:
            key, thread, body_hash, number = params[:4]
            self.order = {'idempotency_key': key, 'thread_id': thread, 'body_hash': body_hash, 'order_number': number}
        if 'UPDATE web_order_request SET quote' in sql:
            self.quote = params[0].obj

    async def fetchone(self):
        s = self.sql
        if 'ordelo_wa_checkout_preferences(' in s:
            _, _, updates, share, revision, created = self.params
            wanted = {'whatsapp_updates': updates, 'share_delivery_code': share and updates}
            if created:
                self.prefs = wanted | {'revision': 1}
            elif any(self.prefs[k] != v for k, v in wanted.items()):
                if revision != self.prefs['revision']:
                    return {'result': {'result': 'stale_preferences', 'preferences': self.prefs.copy()}}
                if not updates and self.fail_stop:
                    raise RuntimeError('withdrawal failed')
                self.prefs = wanted | {'revision': self.prefs['revision'] + 1}
            self.binding = updates
            return {'result': {'result': 'saved', 'preferences': self.prefs.copy()}}
        if 'count(*) AS n' in s: return {'n': int(self.order is not None)}
        if 'get_next_daily_seq' in s: return {'seq': 1}
        if 'SELECT r.quote, f.payment_status' in s:
            return {'quote': self.quote, 'payment_status': 'requires_payment', 'preferences': self.prefs.copy()}
        if 'SELECT quote FROM web_order_request' in s: return {'quote': self.quote}
        if 'SELECT * FROM web_order_request' in s: return self.order
        if 'SELECT payment_status FROM food_order' in s: return {'payment_status': 'requires_payment'}
        return None


@pytest.fixture
def env(monkeypatch):
    db = FakeDB()
    co = {'thread_id': 'WEB-t', 'cust_id': 'W-KEY', 'rest_ref': 'ELAS', 'mode': 'delivery',
          'town_slug': 'salisbury', 'address': {'postcode': 'SP1 1AA', 'latitude': 51.0, 'longitude': -1.0}, 'utm': {'ordelo_wa_basket': 'basket'}}
    monkeypatch.setattr(checkout, 'session', AsyncMock(return_value=co))
    monkeypatch.setattr(checkout.availability, 'available', AsyncMock(return_value={}))
    monkeypatch.setattr(checkout.availability, 'pricing', AsyncMock(return_value={'minimum_order_value': 0}))
    monkeypatch.setattr(checkout, 'pg_settings', SimpleNamespace(get_pool=AsyncMock(return_value=db)))
    monkeypatch.setattr(checkout.order_access, 'issue', AsyncMock(return_value='token'))
    monkeypatch.setattr(checkout, 'web_return_urls', AsyncMock(return_value={}))
    monkeypatch.setattr(checkout, '_accept_by', AsyncMock(return_value=utcnow()+timedelta(minutes=20)))
    food = SimpleNamespace(order_number='ELAS-X-1', order_id='X-1', final_order_value=3,
                           service_charge=0, delivery_fee=0, small_order_fee=0,
                           action='delivery', uses_test_payment=True)
    monkeypatch.setattr(checkout, 'FoodOrder', SimpleNamespace(from_order_number=lambda _: food))
    async def payment(*args, **kwargs):
        db.payments += 1
        return 'https://example.invalid/payment'
    monkeypatch.setattr(checkout, 'generate_payment_intent_url', payment)
    return db


@pytest.mark.parametrize('share', [False, True])
async def test_create_and_opt_out_with_stale_replay(env, share):
    req = request().model_copy(update={'whatsapp_updates': True, 'share_delivery_code': share})
    first = await checkout.create(req, 'key')
    assert first['preferences']['share_delivery_code'] == share
    same = await checkout.create(req, 'key')
    assert same['preferences']['revision'] == 1
    changed = req.model_copy(update={'whatsapp_updates': False, 'preferences_revision': None})
    with pytest.raises(WebError) as stale:
        await checkout.create(changed, 'key')
    assert stale.value.status == 409
    changed.preferences_revision = 1
    second = await checkout.create(changed, 'key')
    assert not env.binding and not env.handover() and second['preferences']['revision'] == 2
    with pytest.raises(WebError) as stale:
        await checkout.create(req.model_copy(update={'preferences_revision': 1}), 'key')
    assert stale.value.status == 409
    assert env.payments == 1 and first['order_number'] == second['order_number']


async def test_opt_in_refresh_and_failed_withdrawal(env):
    req = request().model_copy(update={'whatsapp_updates': False})
    first = await checkout.create(req, 'key')
    req.whatsapp_updates = True
    req.preferences_revision = 1
    second = await checkout.create(req, 'key')
    assert env.binding and second['preferences']['revision'] == 2
    resumed = await checkout.pending_quote('WEB-t', 'W-KEY', env.order['order_number'])
    assert resumed['preferences'] == second['preferences']
    env.fail_stop = True
    req.whatsapp_updates = False
    req.preferences_revision = 2
    with pytest.raises(RuntimeError, match='withdrawal failed'):
        await checkout.create(req, 'key')
    assert env.binding and env.payments == 1 and first['order_number'] == second['order_number']
