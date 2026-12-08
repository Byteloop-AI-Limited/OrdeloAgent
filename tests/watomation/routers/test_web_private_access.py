"""Order-page flags for the Ordelo chat check (ADR-0027): offered whenever a full checkout grant sees a live binding,
terminal or not; never to a chat-issued grant; a new invitation only before a terminal state."""
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from watomation.routers import web_hooks

KEY = 'k' * 48


@pytest.fixture
def make(monkeypatch):
    def build(status, linked, offered=True, chat_issued=False, level='full'):
        monkeypatch.setenv('ORDELO_WEB_KEY', KEY)
        monkeypatch.setattr(web_hooks.order_access, 'verify', AsyncMock(return_value={
            'order_number': 'STRK-ABCD-1', 'detail_level': level, 'chat_issued': chat_issued}))
        monkeypatch.setattr(web_hooks.customer_order_view, 'get_view',
                            AsyncMock(return_value={'display_status': status}))
        monkeypatch.setattr(web_hooks.progress, 'available', AsyncMock(return_value=True))
        monkeypatch.setattr(web_hooks.progress, 'linked', AsyncMock(return_value=linked))
        monkeypatch.setattr(web_hooks.progress, 'details_offered', AsyncMock(return_value=offered))
        app = FastAPI()
        app.include_router(web_hooks.router, prefix='/web')
        body = TestClient(app).get('/web/orders/STRK-ABCD-1',
                                   headers={'X-Ordelo-Web-Key': KEY, 'X-Order-Access': 'x' * 43}).json()
        return {k for k in body if k.startswith('whatsapp_')}
    return build


@pytest.mark.parametrize('status,linked,flags', [
    ('preparing', False, {'whatsapp_progress', 'whatsapp_details'}),
    ('preparing', True, {'whatsapp_linked', 'whatsapp_details'}),
    ('delivered', True, {'whatsapp_linked', 'whatsapp_details'}),   # terminal with a live binding: link after proof
    ('delivered', False, {'whatsapp_details'}),                     # no new invitation once terminal
])
def test_flags(make, status, linked, flags):
    assert make(status, linked) == flags


def test_chat_issued_grant_never_starts_a_check(make):
    assert make('preparing', True, chat_issued=True) == {'whatsapp_linked'}


def test_non_full_grant_gets_no_whatsapp_controls(make):
    assert make('preparing', True, level='recovered') == set()


@pytest.mark.parametrize('chat_issued', [True, False])
def test_exchange_reports_a_chat_issued_link(monkeypatch, chat_issued):
    monkeypatch.setenv('ORDELO_WEB_KEY', KEY)
    monkeypatch.setattr(web_hooks.order_access, 'verify', AsyncMock(return_value={
        'order_number': 'STRK-ABCD-1', 'detail_level': 'full', 'chat_issued': chat_issued}))
    app = FastAPI()
    app.include_router(web_hooks.router, prefix='/web')
    body = TestClient(app).post('/web/access/exchange', headers={'X-Ordelo-Web-Key': KEY, 'X-Order-Access': 'x' * 43}).json()
    assert body['chat_issued'] is chat_issued and body['order_number'] == 'STRK-ABCD-1'
