"""Keyboard builders shared by Ordelo Telegram bots.

Reply keyboards (request_contact / request_location) produce plain MESSAGES, not callback
queries, and work in private chats only.
"""

from typing import TYPE_CHECKING

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder
from loguru import logger

from .callbacks import AdminChannels, AdminPause, InviteDecision, RiderCancelConfirm, RiderCancelReason, RiderJobAction, RiderOffer, RiderPause, RiderSignup, RiderInviteSignup

if TYPE_CHECKING:
    from ordelo.rider_messaging.job_card import JobCardView


def contact_request_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📞 Share my phone number", request_contact=True)]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def invite_confirm_kb(code: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="✅ Yes, link this chat", callback_data=InviteDecision(code=code, action="y").pack())
    b.button(text="❌ No", callback_data=InviteDecision(code=code, action="n").pack())
    b.adjust(1, 1)
    return b.as_markup()


# Admin channel choices (D6): code -> (button label, channels array for admin_set_channels()).
CHANNEL_CHOICES: dict[str, tuple[str, list[str]]] = {
    "t": ("📲 Telegram only", ["telegram"]),
    "w": ("💬 WhatsApp only", ["whatsapp"]),
    "b": ("🔁 Both", ["telegram", "whatsapp"]),
}


def admin_channels_kb() -> InlineKeyboardMarkup:
    """One button per channel choice under /channels on the restaurant bot (AdminChannels 'ac1:<c>')."""
    b = InlineKeyboardBuilder()
    for code, (label, _channels) in CHANNEL_CHOICES.items():
        b.button(text=label, callback_data=AdminChannels(c=code).pack())
    b.adjust(1)
    return b.as_markup()


def location_request_kb() -> ReplyKeyboardMarkup:
    """One tap shares the rider's CURRENT location (a plain message with .location; private chats only)."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📍 Share current location", request_location=True)]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def rider_choice_kb(step: str, values: list[str], invite_claim: int | None = None) -> InlineKeyboardMarkup:
    """Sign-up buttons for towns (step 't') or vehicle types (step 'v'), two per row.

    A value that cannot travel in callback data (over 64 bytes packed, or containing ':') is left out;
    t_rider_choices() values are short in practice (town names, 'bike', 'car').
    """
    b = InlineKeyboardBuilder()
    for v in values:
        try:
            choice = RiderSignup(s=step, v=v) if invite_claim is None else RiderInviteSignup(c=invite_claim, s=step, v=v)
            packed = choice.pack()  # raises ValueError for ':' in v or more than 64 bytes
        except ValueError:
            continue
        b.button(text=v, callback_data=packed)
    b.adjust(2)
    return b.as_markup()


def rider_offer_kb(dispatch_id: int) -> InlineKeyboardMarkup:
    """Accept / Decline under a job offer (phase R4)."""
    b = InlineKeyboardBuilder()
    b.button(text="✅ Accept", callback_data=RiderOffer(d=dispatch_id, a="a").pack())
    b.button(text="❌ Decline", callback_data=RiderOffer(d=dispatch_id, a="d").pack())
    b.adjust(2)
    return b.as_markup()


def rider_job_card_markup(view: "JobCardView") -> InlineKeyboardMarkup | None:
    """The ONLY job-card keyboard builder: one keyboard row per view.rows row. pk/dr/cc/cx -> RiderJobAction, cy/cn ->
    RiderCancelConfirm (danger / success), rr -> RiderCancelReason. A button whose packed data exceeds 64 bytes is left out
    and logged. No rows -> None (the card shows no buttons)."""
    rows: list[list[InlineKeyboardButton]] = []
    for row in view.rows:
        buttons: list[InlineKeyboardButton] = []
        for btn in row:
            style = None
            try:
                if btn.action in ("pk", "dr", "cc", "cx"):
                    packed = RiderJobAction(d=view.dispatch_id, a=btn.action).pack()
                elif btn.action in ("cy", "cn"):
                    packed = RiderCancelConfirm(d=view.dispatch_id, t=btn.value, a="y" if btn.action == "cy" else "n").pack()
                    style = "danger" if btn.action == "cy" else "success"
                else:
                    packed = RiderCancelReason(d=view.dispatch_id, c=btn.value).pack()
            except ValueError:
                logger.warning(f"telegram[rider]: job card button {btn.action}:{btn.value!r} does not fit callback data; left out")
                continue
            buttons.append(
                InlineKeyboardButton(text=btn.title, callback_data=packed, **({"style": style} if style else {}))
            )
        if buttons:
            rows.append(buttons)
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def rider_cancel_reason_kb(dispatch_id: int, reasons) -> InlineKeyboardMarkup | None:
    """One RiderCancelReason button per row, one per reason (code + label). A button whose data exceeds 64 bytes is left
    out and logged. No buttons -> None."""
    rows: list[list[InlineKeyboardButton]] = []
    for r in reasons:
        try:
            packed = RiderCancelReason(d=dispatch_id, c=r.code).pack()
        except ValueError:
            logger.warning(f"telegram[rider]: cancel reason {r.code!r} does not fit callback data; left out")
            continue
        rows.append([InlineKeyboardButton(text=r.label, callback_data=packed)])
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def rider_cancel_confirm_kb(dispatch_id: int, token: str) -> InlineKeyboardMarkup:
    from ordelo.rider_messaging.models import CANCEL_YES_TITLE, CANCEL_NO_TITLE

    b = InlineKeyboardBuilder()
    b.button(text=CANCEL_YES_TITLE, callback_data=RiderCancelConfirm(d=dispatch_id, t=token, a="y").pack(), style="danger")
    b.button(text=CANCEL_NO_TITLE, callback_data=RiderCancelConfirm(d=dispatch_id, t=token, a="n").pack(), style="success")
    b.adjust(2)
    return b.as_markup()


def pause_duration_kb(keys: list[str], *, admin: bool = False) -> InlineKeyboardMarkup:
    """One button per allowed break length (pause_options()), e.g. [6 hours] [1 day] [3 days]: RiderPause 'rp1:<key>'
    on the rider bot (R5), AdminPause 'ap1:<key>' on the restaurant bot (R6). A key that cannot be packed is left out."""
    from ordelo.pauses import duration_label

    b = InlineKeyboardBuilder()
    for key in keys:
        try:
            packed = (AdminPause(k=key) if admin else RiderPause(k=key)).pack()
            label = duration_label(key)
        except ValueError:
            continue
        b.button(text=label, callback_data=packed)
    b.adjust(3)
    return b.as_markup()


def survey_kb(survey_id: int, qid: str, options: list[dict]) -> InlineKeyboardMarkup:
    """One SurveyTap button per row for a survey question (options: [{"key", "label"}])."""
    from .callbacks import SurveyTap

    b = InlineKeyboardBuilder()
    for o in options:
        b.button(text=o["label"], callback_data=SurveyTap(survey_id=survey_id, qid=qid, opt=o["key"]).pack())
    b.adjust(1)
    return b.as_markup()
