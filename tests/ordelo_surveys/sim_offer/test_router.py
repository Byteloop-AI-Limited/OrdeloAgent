from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from channels.telegram.callbacks import SimOfferTap
from ordelo_surveys.sim_offer import router


@pytest.mark.asyncio
@pytest.mark.parametrize('result,alert', [('recorded', False), ('already_answered', False), ('closed', False), ('not_recipient', True), ('unknown_survey', True)])
async def test_tap_outcomes(monkeypatch, result, alert):
    query = SimpleNamespace(from_user=SimpleNamespace(id=44), message=None)
    record = AsyncMock(return_value=SimpleNamespace(result=result))
    answer = AsyncMock()
    monkeypatch.setattr(router.storage, 'record_response', record)
    monkeypatch.setattr(router, 'answer_quietly', answer)
    await router._handle(query, SimOfferTap(survey_id=7, a='a'))
    record.assert_awaited_once_with(7, 44, 'offer', 'accept')
    assert answer.await_args.kwargs.get('show_alert', False) is alert


@pytest.mark.asyncio
async def test_process_once(monkeypatch):
    query = SimpleNamespace(from_user=SimpleNamespace(id=44), message=None)
    monkeypatch.setattr(router.storage, 'record_response', AsyncMock(return_value=SimpleNamespace(result='recorded')))
    monkeypatch.setattr(router, 'answer_quietly', AsyncMock())
    # Process the wrapped operation, as the inbox does.
    async def process(bot, update, actor, fn):
        assert (bot, actor) == ('rider', 44)
        await fn()
    monkeypatch.setattr(router, 'process_once', process)
    await router.on_sim_offer_tap(query, SimOfferTap(survey_id=1, a='d'), SimpleNamespace(bot_key='rider'), object())
    router.storage.record_response.assert_awaited_once_with(1, 44, 'offer', 'decline')


@pytest.mark.asyncio
@pytest.mark.usefixtures('inbox_db')
async def test_dispatcher_records_and_only_removes_buttons(recording_bot, survey_db):
    from aiogram.methods import EditMessageReplyMarkup, EditMessageText
    from aiogram.types import Update
    from channels.telegram.bots import build_rider_dispatcher
    from config.tgram_setting import TgramBotSettings
    from ordelo_surveys import storage
    from ordelo_surveys.sim_offer.definition import OFFER_MESSAGE
    from tests.channels.telegram.conftest import callback_update

    survey_db.add_rider('R1', 11)
    up = await storage.upsert_survey('sim-run', 'rider', 'rider', {'messages': [OFFER_MESSAGE]}, None, 'test')
    await storage.add_recipients(up.survey_id, ['R1'])
    bot, session = recording_bot
    settings = TgramBotSettings.for_bot('rider', {'tgram_rider_bot_token': '654321:TEST-rider', 'tgram_rider_webhook_secret': 'abc'})
    payload = callback_update(SimOfferTap(survey_id=up.survey_id, a='a').pack(), user_id=11, update_id=21)
    dp = build_rider_dispatcher(settings)
    await dp.feed_update(bot, Update.model_validate(payload, context={'bot': bot}))
    assert survey_db.recipient_of(up.survey_id, 'R1')['answers']['offer']['opt'] == 'accept'
    assert any(isinstance(c, EditMessageReplyMarkup) for c in session.calls)
    assert not any(isinstance(c, EditMessageText) for c in session.calls)
