"""WhatsApp adapter for RiderMessenger: the SAME pywa calls, with the SAME text, that the rider agent and hooks make today.

The rule (D45): switching a caller from `wa_client.<method>(...)` to the messenger must not change one byte the rider sees
on WhatsApp. So this adapter only maps arguments: text is passed through untouched, the job-offer payloads and the
missed-offer text are copied verbatim from watomation/routers/delivery_hooks.py (wa_send_delivery_dispatch_request_to_rider,
notify_missed_dispatches_hook). tests/ordelo/test_rider_messaging.py pins those shapes.
"""

from __future__ import annotations

import json
from typing import Any

from pywa.types import Button, ButtonUrl, Contact, Section, SectionList, SectionRow

from .job_card import JobCardView
from .models import JOB_CARD_ACTIONS, cancel_reason_prompt, ContactCard, JobOffer, LinkButton, MsgRef, OfferClosedReason, Place

REACTION_OK = "✅"
REACTION_FAIL = "❌"
CANCEL_REASON_ACTION = "/riderCancelReason"


def missed_offer_text(order_number: str) -> str:
    """Verbatim (whitespace included) from delivery_hooks.notify_missed_dispatches_hook."""
    return f"""
            Sorry, the order was picked up by another rider. Order number: *{order_number}*
            """


def _ref(sent: Any) -> MsgRef:
    return MsgRef(str(getattr(sent, "id", "") or ""))


def _wa_id(ref: MsgRef | None) -> str | None:
    """A WhatsApp reply target; a Telegram ref (or none) means 'no reply target'."""
    return None if not ref or str(ref).startswith("tg:") else str(ref)


class WhatsAppRiderMessenger:
    channel = "whatsapp"

    def __init__(self, wa_client: Any, phone: str):
        self.wa = wa_client
        self.phone = phone

    async def say(self, text, *, reply_to=None, header=None, footer=None, link: LinkButton | None = None) -> MsgRef:
        kwargs: dict[str, Any] = {"to": self.phone, "text": text, "reply_to_message_id": _wa_id(reply_to)}
        if header is not None:
            kwargs["header"] = header
        if footer is not None:
            kwargs["footer"] = footer
        if link is not None:
            kwargs["buttons"] = ButtonUrl(title=link.title, url=link.url)
        return _ref(await self.wa.send_message(**kwargs))

    async def send_place(self, place: Place, *, reply_to=None) -> MsgRef:
        return _ref(
            await self.wa.send_location(
                to=self.phone,
                latitude=place.latitude,
                longitude=place.longitude,
                name=place.name,
                address=place.address,
                reply_to_message_id=_wa_id(reply_to),
            )
        )

    async def request_location(self, prompt: str) -> MsgRef:
        return _ref(await self.wa.request_location(to=self.phone, text=prompt))

    async def send_contact(self, contact: ContactCard) -> MsgRef:
        return _ref(
            await self.wa.send_contact(
                to=self.phone,
                contact=Contact(
                    name=Contact.Name(formatted_name=contact.name, first_name=contact.name),
                    # wa_id only when the number IS the customer's WhatsApp id; a web checkout phone is just a number.
                    phones=[Contact.Phone(
                        phone=f"+{contact.phone}",
                        wa_id=contact.phone if contact.phone_source == "whatsapp_number" else None,
                        type="MOBILE",
                    )],
                ),
            )
        )

    async def mark(self, ref: MsgRef, ok: bool) -> None:
        wa_id = _wa_id(ref)
        if wa_id is None:
            return
        await self.wa.send_reaction(to=self.phone, emoji=REACTION_OK if ok else REACTION_FAIL, message_id=wa_id)

    async def job_card(self, view: JobCardView) -> MsgRef:
        """Verbatim from agent_app_handlers._send_delivery_instructions (the '/riderLocationRequest' buttons). WhatsApp allows
        three reply buttons, so view.rows are ignored and there is no Cancel here (D6: the entry stays the Decline re-tap)."""
        dispatch_id = view.dispatch_id
        from utils_common.waba_utils.wa_senders import CallbackButtonData

        def data(code: str) -> str:
            return CallbackButtonData(
                action="/riderLocationRequest",
                recipient=self.phone,
                dispatch_id=dispatch_id,
                ai_msg="",
                human_msg=JOB_CARD_ACTIONS[code][1],
                response="",
            ).model_dump_json()

        return _ref(
            await self.wa.send_message(
                to=self.phone,
                header=view.header,
                text=view.text,
                reply_to_message_id=None,
                buttons=[Button(title=JOB_CARD_ACTIONS[c][0], callback_data=data(c)) for c in ("pk", "dr", "cc")],
            )
        )

    async def update_job_card(self, ref: MsgRef | None, view: JobCardView, *, resend: bool = False) -> MsgRef | None:
        """WhatsApp cannot edit the card: a no-op for every phase. Returns None (nothing edited)."""
        return None

    async def instructions_updated(self, view: JobCardView, *, reply_to: MsgRef | None = None) -> MsgRef:
        """The text only (no Got it on WhatsApp), as a reply to the card."""
        return await self.say(view.text, reply_to=reply_to, header=view.header)

    async def ask_cancel_reason(self, dispatch_id, order_number, reasons) -> MsgRef | None:
        """The reason list as a new message. The callback carries only action, dispatch_id and code; the tap handler takes
        the rider from the sender."""
        from utils_common.waba_utils.wa_senders import CallbackButtonData

        rows = [
            SectionRow(
                title=r.label[:24],
                callback_data=CallbackButtonData(action=CANCEL_REASON_ACTION, dispatch_id=dispatch_id, code=r.code).model_dump_json(),
            )
            for r in reasons
        ][:10]
        if not rows:
            return None
        await self.wa.send_message(
            to=self.phone,
            text=cancel_reason_prompt(order_number),
            buttons=SectionList(button_title="Choose a reason", sections=[Section(title="Reasons", rows=rows)]),
        )
        return None

    async def confirm_cancel(self, dispatch_id: int, token: str, text: str) -> MsgRef:
        from utils_common.waba_utils.wa_senders import CallbackButtonData
        from .models import CANCEL_YES_TITLE, CANCEL_NO_TITLE, cancel_tap_text

        def data(answer):
            return CallbackButtonData(action="/riderCancelConfirm", recipient=self.phone, dispatch_id=dispatch_id,
                                      human_msg=cancel_tap_text(token, answer), ai_msg="", response="").model_dump_json()
        return _ref(await self.wa.send_message(to=self.phone, text=text, buttons=[
            Button(title=CANCEL_YES_TITLE, callback_data=data("yes")),
            Button(title=CANCEL_NO_TITLE, callback_data=data("no")),
        ]))

    async def offer_job(self, offer: JobOffer) -> MsgRef:
        def payload(status: str) -> str:
            return json.dumps(
                {
                    "command": "/dispatchResponse",
                    "order_number": offer.order_number,
                    "dispatch_id": offer.dispatch_id,
                    "status": status,
                    "rider_id": self.phone,
                }
            )

        return _ref(
            await self.wa.send_message(
                to=self.phone,
                header=offer.header,
                text=offer.text,
                footer=offer.footer,
                buttons=[
                    Button(title="Accept", callback_data=payload("accepted")),
                    Button(title="Decline", callback_data=payload("declined")),
                ],
            )
        )

    async def offer_closed(self, ref: MsgRef | None, order_number: str, reason: OfferClosedReason, header: str | None = None) -> None:
        # WhatsApp cannot edit the offer; today only 'taken' sends anything (notify_missed_dispatches_hook).
        if reason == "taken":
            await self.wa.send_message(to=self.phone, text=missed_offer_text(order_number))

    async def delete(self, ref: MsgRef | None) -> None:
        """WhatsApp cannot delete a sent offer."""
        return None
