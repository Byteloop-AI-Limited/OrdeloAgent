"""The RiderMessenger interface: everything the rider agent, its tools and the delivery hooks need to SAY to a rider.

Design (ADR 0011, Amendment 3 (D45)):
    . One messenger is bound to one rider on one channel; callers never pass a phone, chat id, client or keyboard.
      Build it with ordelo.rider_messaging.for_rider(rider_id) (R1) or for_dispatch(dispatch_id) (R3, channel fixed per
      dispatch, D44).
    . Text is written ONCE, in WhatsApp style (*bold*, _italic_), exactly as the callers write it today. The WhatsApp
      adapter passes it through unchanged (WhatsApp messages stay byte-identical); the Telegram adapter converts it to HTML.
    . Every send returns an opaque MsgRef (models.py) that may be handed back as reply_to / to mark() / to offer_closed().
    . Errors: adapters raise what their client raises (pywa / aiogram errors). Callers that must not fail on a send
      catch, as they do today.
    . Inbound (rider text, taps, contacts, locations) is NOT part of this interface: each channel's handler turns it into a
      domain call (respond_to_offer, the rider agent runner, WaLocation) and builds the messenger for the reply.
"""

from __future__ import annotations

from typing import Protocol, Sequence, runtime_checkable

from .job_card import JobCardView, ReasonLike
from .models import Channel, ContactCard, JobOffer, LinkButton, MsgRef, OfferClosedReason, Place


@runtime_checkable
class RiderMessenger(Protocol):
    channel: Channel

    async def say(
        self,
        text: str,
        *,
        reply_to: MsgRef | None = None,
        header: str | None = None,
        footer: str | None = None,
        link: LinkButton | None = None,
    ) -> MsgRef:
        """A text message, optionally threaded under reply_to, with an optional header/footer and one URL button."""
        ...

    async def send_place(self, place: Place, *, reply_to: MsgRef | None = None) -> MsgRef:
        """A map pin (pickup or drop-off)."""
        ...

    async def request_location(self, prompt: str) -> MsgRef:
        """Ask for the rider's CURRENT location with the channel's one-tap button; the reply arrives through the inbound
        location handler (WaLocation), not here."""
        ...

    async def send_contact(self, contact: ContactCard) -> MsgRef:
        """A phone contact card."""
        ...

    async def mark(self, ref: MsgRef, ok: bool) -> None:
        """React to one of the rider's messages: accepted (ok) or rejected (e.g. a confirmation code)."""
        ...

    async def job_card(self, view: JobCardView) -> MsgRef:
        """Send the job card (the delivery instructions) for this view; its buttons come from view.rows. A tap reaches the
        rider agent as the rider's own words (models.JOB_CARD_ACTIONS)."""
        ...

    async def update_job_card(self, ref: MsgRef | None, view: JobCardView, *, resend: bool = False) -> MsgRef | None:
        """Show this phase of the job card. Returns the ref of the message now showing it, or None when this channel
        cannot show it here (the caller decides the fallback)."""
        ...

    async def instructions_updated(self, view: JobCardView, *, reply_to: MsgRef | None = None) -> MsgRef:
        """Phase 4: ONE NEW message saying the customer updated the delivery instructions (job_card.instructions_update_view),
        threaded under the job card. Telegram carries view.rows (the 👍 Got it); WhatsApp sends the text only."""
        ...

    async def ask_cancel_reason(
        self, dispatch_id: int, order_number: str | None, reasons: Sequence[ReasonLike]
    ) -> MsgRef | None:
        """Send ONE NEW message asking why the rider cancelled, with one button per reason (at the bottom of the chat, not
        on the old job card)."""
        ...

    async def confirm_cancel(self, dispatch_id: int, token: str, text: str) -> MsgRef:
        """Send the cancellation confirmation buttons."""
        ...

    async def offer_job(self, offer: JobOffer) -> MsgRef:
        """A job offer with Accept / Decline. Store the returned ref (delivery_dispatch.channel_msg_ref, R4)."""
        ...

    async def offer_closed(self, ref: MsgRef | None, order_number: str, reason: OfferClosedReason, header: str | None = None) -> None:
        """The offer is no longer open for this rider (reason: taken, expired, cancelled, assigned, accepted, declined, gone).
        WhatsApp: today's text for 'taken' only, nothing otherwise. Telegram: edit the offer in place and remove its
        buttons, sending nothing new (D49)."""
        ...

    async def delete(self, ref: MsgRef | None) -> None:
        """Remove an older offer copy when supported by the channel."""
        ...
