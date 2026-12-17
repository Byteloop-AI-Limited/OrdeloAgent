"""Simulated offer taps (so1); runner.py alone changes card text.

Mounted by channels/telegram/rider/router.py. Responses use storage.record_response
and t_survey_respond in ordelo_datamodels/telegram/t_surveys.sql.
"""
from aiogram import Router
from aiogram.types import Message
from loguru import logger

from channels.telegram.callbacks import SimOfferTap
from channels.telegram.inbox import process_once
from channels.telegram.replies import answer_quietly
from ordelo_surveys import storage


async def _handle(query, tap):
    try:
        out = await storage.record_response(tap.survey_id, query.from_user.id, 'offer', 'accept' if tap.a == 'a' else 'decline')
    except Exception:
        logger.exception('sim offer response failed')
        await answer_quietly(query, 'Sorry, something went wrong…', show_alert=True)
        return
    if out.result in ('recorded', 'already_answered', 'closed'):
        await answer_quietly(query)
        if isinstance(query.message, Message):
            try:
                await query.message.edit_reply_markup(reply_markup=None)
            except Exception:
                logger.warning('sim offer buttons could not be removed')
    elif out.result == 'not_recipient':
        await answer_quietly(query, "This offer isn't for you.", show_alert=True)
    else:
        await answer_quietly(query, 'Sorry, something went wrong…', show_alert=True)


async def on_sim_offer_tap(query, callback_data: SimOfferTap, tgram_settings, event_update):
    await process_once(tgram_settings.bot_key, event_update, query.from_user.id, lambda: _handle(query, callback_data))


def build_sim_offer_router():
    router = Router(name='rider_sim_offer')
    router.callback_query.register(on_sim_offer_tap, SimOfferTap.filter())
    return router
