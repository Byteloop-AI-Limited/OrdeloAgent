"""Rider messaging: one interface for everything Ordelo says to a rider, on WhatsApp or Telegram (D45).

    from ordelo.rider_messaging import for_rider, Place
    messenger = await for_rider(rider_id)
    ref = await messenger.say("Heads up, the pickup time for order *X* has changed.", reply_to=previous_ref)

Files: port.py (the interface), models.py (MsgRef, Place, ContactCard, LinkButton, JobOffer), whatsapp.py / telegram.py
(adapters), formatting.py (WhatsApp-style text -> Telegram HTML), factory.py (which channel), fake.py (tests).
The rider agent, its tools and the rider hooks use it from phase R3 (docs/telegram-layer.md).
"""

from .factory import DispatchChannel, dispatch_channel, for_dispatch, for_rider, for_thread, messenger_for, use_messenger
from .models import JOB_CARD_ACTIONS, ContactCard, JobOffer, LinkButton, MsgRef, Place, is_tg_ref, parse_tg_ref, tg_ref
from .models import CANCEL_CONFIRM_TEXT, CANCEL_TAP_RE, CANCEL_YES_TITLE, CANCEL_NO_TITLE, cancel_tap_text
from .job_card import JobCardPhase, JobCardView, job_card_view
from .port import RiderMessenger
from .offers import job_offer

__all__ = [
    "RiderMessenger",
    "for_rider",
    "for_dispatch",
    "for_thread",
    "dispatch_channel",
    "DispatchChannel",
    "messenger_for",
    "use_messenger",
    "MsgRef",
    "Place",
    "ContactCard",
    "LinkButton",
    "JobOffer",
    "job_offer",
    "JOB_CARD_ACTIONS",
    "JobCardView",
    "JobCardPhase",
    "job_card_view",
    "CANCEL_CONFIRM_TEXT", "CANCEL_TAP_RE", "CANCEL_YES_TITLE", "CANCEL_NO_TITLE", "cancel_tap_text",
    "tg_ref",
    "parse_tg_ref",
    "is_tg_ref",
]
