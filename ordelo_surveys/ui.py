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


def survey_kb(survey_id: int, qid: str, options: list[dict]) -> InlineKeyboardMarkup:
    """One SurveyTap button per row for a survey question (options: [{"key", "label"}])."""
    b = InlineKeyboardBuilder()
    for o in options:
        b.button(text=o["label"], callback_data=SurveyTap(survey_id=survey_id, qid=qid, opt=o["key"]).pack())
    b.adjust(1)
    return b.as_markup()
