"""
Survey answer keyboard (one tap button per option).
    . survey_kb: one SurveyTap button per row for a survey question (options: [{"key", "label"}])
    . SurveyTap (prefix sv1) stays in channels/telegram/callbacks.py: tests/channels/telegram/test_inbox.py discovers every
      callback family there and demands an explicit inbox policy for each, so the survey family is registered centrally.
    . Used by: ordelo_surveys/send.py
  Classes/Functions:
    . survey_kb
"""

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from channels.telegram.callbacks import SurveyTap
from .definition import RIDER_DEMO_START


def survey_kb(
    survey_id: int, qid: str, options: list[dict], demo_button: dict | None = None
) -> InlineKeyboardMarkup:
    """One SurveyTap button per row for a survey question (options: [{"key", "label"}])."""
    b = InlineKeyboardBuilder()
    for o in options:
        b.button(text=o["label"], callback_data=SurveyTap(survey_id=survey_id, qid=qid, opt=o["key"]).pack())
    if demo_button:
        b.button(text=demo_button["label"], url=f"https://t.me/ByteloopRidersBot?start={RIDER_DEMO_START}")
    b.adjust(1)
    return b.as_markup()
