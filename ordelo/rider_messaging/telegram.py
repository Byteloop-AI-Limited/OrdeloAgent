"""Telegram adapter for RiderMessenger, on the rider bot (@ByteloopRidersBot).

Mapping (D45, D49, D50):
    say             send_message, WhatsApp-style text -> HTML (formatting.wa_to_html); header in bold on its own line, footer
                    in italics; LinkButton -> one inline URL button; reply_to (same chat only) -> ReplyParameters
    send_place      send_venue (named pin) or send_location (blank name, like the drop-off pin)
    request_location  send_message with a one-time "📍 Share current location" reply keyboard, plus TAP_THE_BUTTON (the button
                    sits under the message box, where riders miss it); a normal send, so it notifies the rider
    send_contact    send_contact
    mark            set_message_reaction 👍 / 👎 (Telegram's reaction set has no ✅ / ❌)
    job_card        send_message with the view's inline buttons (rider_job_card_markup: rj1 / rc1 / rr1 callbacks)
    update_job_card edit the card in place (silent); not modified = success; gone -> fresh card when resend, else None
    offer_job       send_message with Accept / Decline inline buttons (RiderOffer 'ro1:<dispatch_id>:a|d')
    delete          delete_message (older repeated offer)
    offer_closed    edit the offer in place, buttons removed; NO new message (an edit does not buzz the phone)
Bot API rules from the restaurant bot apply (plans/telegram-rest-admin-scaffold-plan.md rule 3): the shared session has a
10 s timeout; callers decide whether a failed send matters.
"""

from __future__ import annotations

from html import escape

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, ReactionTypeEmoji, ReplyParameters
from loguru import logger

from channels.telegram.keyboards import location_request_kb, rider_cancel_confirm_kb, rider_cancel_reason_kb, rider_job_card_markup, rider_offer_kb

from channels.telegram.replies import is_not_modified

from .formatting import wa_to_html
from .job_card import JobCardView
from .models import cancel_reason_prompt
from .models import ContactCard, JobOffer, LinkButton, MsgRef, OfferClosedReason, Place, parse_tg_ref, tg_ref

REACTION_OK = "👍"
REACTION_FAIL = "👎"
# The request_location button lives in the reply-keyboard area under the message box, not on the message, so say where it is.
TAP_THE_BUTTON = (
    "👇 Tap <b>📍 Share current location</b> at the bottom of your screen.\n"
    "<i>Can't see it? Tap the ⌨️ keyboard icon next to the message box.</i>"
)

CLOSED_TEXT: dict[str, str] = {
    "taken": "❌ Taken by another rider · <b>{order}</b>",
    "expired": "⌛ Offer expired · <b>{order}</b>",
    "cancelled": "🚫 Order cancelled · <b>{order}</b>",
    "assigned": "✅ The job is yours · <b>{order}</b>",
    "accepted": "👍 Accepted · <b>{order}</b>\nWaiting for confirmation…",
    "declined": "Declined · <b>{order}</b>",
    "gone": "This job is no longer available · <b>{order}</b>",
}


def offer_html(offer: JobOffer, notice: str | None = None) -> str:
    body = f"<b>{escape(offer.header, quote=False)}</b>\n{wa_to_html(offer.text.strip())}"
    if notice:
        body = f"<i>{escape(notice, quote=False)}</i>\n{body}"
    return body


def closed_html(reason: OfferClosedReason, order_number: str, header: str | None = None) -> str:
    text = CLOSED_TEXT[reason].format(order=escape(order_number or "", quote=False))
    if not order_number:
        text = text.replace(" · <b></b>", "")
    if header:
        first, sep, rest = text.partition("\n")
        text = f"{first}\n{escape(header, quote=False)}" + (sep + rest if sep else "")
    return text


class TelegramRiderMessenger:
    channel = "telegram"

    def __init__(self, bot: Bot, tcid: int):
        self.bot = bot
        self.tcid = tcid

    def _reply(self, ref: MsgRef | None) -> ReplyParameters | None:
        parsed = parse_tg_ref(ref)
        if parsed is None or parsed[0] != self.tcid:
            return None
        return ReplyParameters(message_id=parsed[1], allow_sending_without_reply=True)

    async def say(self, text, *, reply_to=None, header=None, footer=None, link: LinkButton | None = None) -> MsgRef:
        body = wa_to_html(text)
        if header:
            body = f"<b>{escape(header, quote=False)}</b>\n{body}"
        if footer:
            body = f"{body}\n<i>{escape(footer, quote=False)}</i>"
        markup = (
            InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=link.title, url=link.url)]]) if link else None
        )
        sent = await self.bot.send_message(self.tcid, body, reply_parameters=self._reply(reply_to), reply_markup=markup)
        return tg_ref(self.tcid, sent.message_id)

    async def send_place(self, place: Place, *, reply_to=None) -> MsgRef:
        reply = self._reply(reply_to)
        if place.name and place.name.strip():
            sent = await self.bot.send_venue(
                self.tcid, place.latitude, place.longitude, title=place.name, address=place.address or " ",
                reply_parameters=reply,
            )
        else:
            sent = await self.bot.send_location(self.tcid, place.latitude, place.longitude, reply_parameters=reply)
        return tg_ref(self.tcid, sent.message_id)

    async def request_location(self, prompt: str) -> MsgRef:
        text = f"{wa_to_html(prompt)}\n\n{TAP_THE_BUTTON}"
        sent = await self.bot.send_message(self.tcid, text, reply_markup=location_request_kb())
        return tg_ref(self.tcid, sent.message_id)

    async def send_contact(self, contact: ContactCard) -> MsgRef:
        sent = await self.bot.send_contact(self.tcid, phone_number=f"+{contact.phone}", first_name=contact.name)
        return tg_ref(self.tcid, sent.message_id)

    async def mark(self, ref: MsgRef, ok: bool) -> None:
        parsed = parse_tg_ref(ref)
        if parsed is None or parsed[0] != self.tcid:
            return
        await self.bot.set_message_reaction(
            self.tcid, parsed[1], reaction=[ReactionTypeEmoji(emoji=REACTION_OK if ok else REACTION_FAIL)]
        )

    @staticmethod
    def _card_body(view: JobCardView) -> str:
        return f"<b>{escape(view.header, quote=False)}</b>\n{wa_to_html(view.text.strip())}"

    async def job_card(self, view: JobCardView) -> MsgRef:
        sent = await self.bot.send_message(self.tcid, self._card_body(view), reply_markup=rider_job_card_markup(view))
        return tg_ref(self.tcid, sent.message_id)

    async def update_job_card(self, ref: MsgRef | None, view: JobCardView, *, resend: bool = False) -> MsgRef | None:
        parsed = parse_tg_ref(ref)
        if parsed is None or parsed[0] != self.tcid:
            logger.warning(f"telegram[rider]: job card update without a Telegram card ref ({ref!r}); nothing to edit")
            return None
        try:
            await self.bot.edit_message_text(
                self._card_body(view), chat_id=self.tcid, message_id=parsed[1], reply_markup=rider_job_card_markup(view)
            )
            return ref
        except TelegramRetryAfter as e:  # no sleeping inside a tool call (10 s session)
            logger.warning(f"telegram[rider]: job card {ref} edit rate limited ({e.retry_after}s)")
            return None
        except (TelegramBadRequest, TelegramForbiddenError) as e:
            if is_not_modified(e):
                return ref
            logger.info(f"telegram[rider]: job card {ref} not edited: {e}")
            if resend:
                return await self.job_card(view)
            return None
        except TelegramAPIError as e:
            logger.warning(f"telegram[rider]: job card {ref} edit failed: {e}")
            return None

    async def instructions_updated(self, view: JobCardView, *, reply_to: MsgRef | None = None) -> MsgRef:
        sent = await self.bot.send_message(
            self.tcid, self._card_body(view), reply_parameters=self._reply(reply_to), reply_markup=rider_job_card_markup(view)
        )
        return tg_ref(self.tcid, sent.message_id)

    async def ask_cancel_reason(self, dispatch_id, order_number, reasons) -> MsgRef | None:
        sent = await self.bot.send_message(
            self.tcid, wa_to_html(cancel_reason_prompt(order_number)), reply_markup=rider_cancel_reason_kb(dispatch_id, reasons)
        )
        return tg_ref(self.tcid, sent.message_id)

    async def confirm_cancel(self, dispatch_id: int, token: str, text: str) -> MsgRef:
        sent = await self.bot.send_message(self.tcid, wa_to_html(text), reply_markup=rider_cancel_confirm_kb(dispatch_id, token))
        return tg_ref(self.tcid, sent.message_id)

    async def offer_job(self, offer: JobOffer) -> MsgRef:
        sent = await self.bot.send_message(self.tcid, offer_html(offer, offer.notice), reply_markup=rider_offer_kb(offer.dispatch_id))
        return tg_ref(self.tcid, sent.message_id)

    async def offer_closed(self, ref: MsgRef | None, order_number: str, reason: OfferClosedReason, header: str | None = None) -> None:
        parsed = parse_tg_ref(ref)
        if parsed is None or parsed[0] != self.tcid:
            logger.warning(f"telegram[rider]: offer_closed without a Telegram offer ref ({ref!r}); nothing to edit")
            return
        text = closed_html(reason, order_number, header)
        try:
            await self.bot.edit_message_text(text, chat_id=self.tcid, message_id=parsed[1], reply_markup=None)
        except TelegramBadRequest as e:  # already edited, or deleted by the rider: the buttons are gone either way
            logger.info(f"telegram[rider]: offer {ref} not edited: {e.message}")

    async def delete(self, ref: MsgRef | None) -> None:
        parsed = parse_tg_ref(ref)
        if parsed is None or parsed[0] != self.tcid:
            return
        try:
            await self.bot.delete_message(chat_id=self.tcid, message_id=parsed[1])
        except TelegramBadRequest as e:
            logger.info(f"telegram[rider]: {ref} not deleted: {e.message}")
