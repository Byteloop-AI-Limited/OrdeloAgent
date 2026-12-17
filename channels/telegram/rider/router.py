"""Rider bot router factory (@ByteloopRidersBot, bot_key 'rider'). R1: onboarding, /help, /whoami. R4: jobs (jobs.py:
offers, job-card buttons, /job, text to the rider agent). R5: availability.py (/shift, /off, /on) and location.py (a shared
location answering a location request). dashboard.py provides /my_jobs (private read-only frontend access).

Onboarding (ADR 0011, Amendment 3, D39-D42), verified contact and personal invites:

    /start ri_<code> -> immediately claim a personal link by Telegram actor; the database records the alert.
    Incomplete invite profiles use claim-scoped town and vehicle buttons and activate on the final choice.

    /start (generic or unavailable payload, e.g. t.me/ByteloopRidersBot?start=join)
      already linked, profile complete -> "Welcome back"            already linked, town/vehicle 'TBD' -> next choice
      not linked -> "Share my phone number" button (request_contact)
    contact message
      contact.user_id != from_user.id -> refused (a forwarded or typed contact proves nothing)            D39
      else t_rider_link(): linked | already_linked | relinked (ops alert) | registered (ops alert) | tuid_taken (ops alert)
                           | bad_phone                                                                   D42
      registered / still 'TBD' -> town buttons -> vehicle buttons (t_rider_choices(), t_rider_set_profile())
      -> "Thanks, Byteloop will activate your account" (status stays 'inactive' until an operator activates)    D41

No state is kept in the process (gunicorn workers, concurrent updates: telegram_webhook.py): after the contact step
every call is keyed by the tapping person's from_user.id, and the database decides. The phone never travels in
callback data. From R4 a rider's text goes to their single open dispatch thread when that job lives on Telegram (jobs.py,
D44, D46, D47); this router keeps only the final fallback for unknown commands.
"""

from __future__ import annotations

import asyncio
from html import escape as _html_escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message, ReplyKeyboardRemove, Update
from loguru import logger

from config.tgram_setting import TgramBotSettings
from ordelo import rider_shift
from ordelo_surveys.demo.rider.router import build_demo_router
from ordelo_surveys.router import build_survey_router
from ordelo_surveys.sim_offer.router import build_sim_offer_router

from .. import rider_invites, rider_links
from ..callbacks import RiderInviteSignup, RiderSignup
from ..inbox import process_once
from ..keyboards import contact_request_kb, rider_choice_kb
from ..ops_alerts import alert_ops, mask as _mask
from ..replies import answer_quietly
from .availability import build_availability_router
from .commands import HELP_TEXT, INFLIGHT_HELP_TEXT, set_inflight_menu
from .dashboard import build_dashboard_router
from .jobs import build_jobs_router
from .location import build_location_router


def escape(text: str | None) -> str:
    return _html_escape(text or "", quote=False)


TROUBLE = "Sorry, something went wrong on our side. Please try again in a minute."
PRIVATE_ONLY = "Please message me in a private chat."
ASK_PHONE = (
    "Hi! This is the Byteloop riders bot.\n"
    "To link your rider account, tap <b>Share my phone number</b> below."
)
NOT_YOUR_CONTACT = (
    "Please use the <b>Share my phone number</b> button to share your OWN number. "
    "Forwarded or typed contacts can't be used."
)
BAD_PHONE = "That number doesn't look like a mobile number we can use. Please contact Byteloop."
TUID_TAKEN = "This Telegram account is already linked to another rider. Please contact Byteloop."
ASK_TOWN = "Which town will you ride in?"
ASK_VEHICLE = "What will you ride?"
NO_CHOICES = "We can't finish sign-ups right now. Byteloop has been told and will contact you."
INVITE_NO_CHOICES = "We can't finish sign-ups right now. Please send /start again later."
OPTION_GONE = "That option isn't available any more. Please pick again."
NOT_LINKED = "Please send /start first to link your rider account."


def linked_text(link: rider_links.RiderLink | rider_links.RiderProfile, again: bool = False) -> str:
    name = escape(link.rider_name)
    head = f"✅ You're already linked, {name}." if again else f"✅ You're linked, {name}."
    if link.status == "active":
        return head + "\nYou'll get your rider messages here."
    return head + "\nYour account is waiting for activation by Byteloop. We'll message you here."


def done_text(link: rider_links.RiderLink, name: str | None) -> str:
    where = f"{escape(link.town)} ({escape(link.vehicle_type)})"
    if link.status == "active":
        return f"✅ All set, {escape(name)}: {where}."
    return f"✅ Thanks {escape(name)}! You're registered for {where}.\nByteloop will activate your account and message you here."


# ---- /start --------------------------------------------------------------------------------------------------------
async def cmd_start(message: Message, command: CommandObject, event_update: Update):
    if message.chat.type != "private":
        await message.answer(PRIVATE_ONLY)
        return
    user = message.from_user
    if user is None:
        return

    code = (command.args or "").strip()
    invited = rider_invites.is_invite_code(code)
    claimed = False
    try:
        if invited:
            out = await rider_invites.claim(
                code, event_update.update_id, user.id, message.chat.id, user.username, user.first_name
            )
            if out.result == "tuid_taken":
                await message.answer(TUID_TAKEN)
                return
            claimed = out.result in {"ok", "replay"}
        prof = await rider_links.profile(user.id)
    except Exception:
        # The RPC exception can include the bearer argument. Keep it out of logs.
        logger.warning("telegram[rider]: /start failed for update {}", event_update.update_id)
        await message.answer(TROUBLE)
        if invited:
            raise RuntimeError("Rider invite start needs retry") from None
        return
    if not prof.is_linked:
        await message.answer(ASK_PHONE, reply_markup=contact_request_kb())
        return
    if prof.needs_profile:
        if claimed:
            await message.answer(f"Welcome, {escape(prof.rider_name)}!", reply_markup=ReplyKeyboardRemove())
        await ask_next_choice(message, prof.town, prof.invite_claim)
        return
    await message.answer(linked_text(prof, again=not claimed),
                         reply_markup=ReplyKeyboardRemove() if claimed else None)


# ---- contact share -------------------------------------------------------------------------------------------------
async def on_contact(message: Message, tgram_settings: TgramBotSettings, event_update: Update):
    if message.chat.type != "private":
        await message.answer(PRIVATE_ONLY)
        return
    user, contact = message.from_user, message.contact
    if contact.user_id is None or contact.user_id != user.id:
        await message.answer(NOT_YOUR_CONTACT, reply_markup=contact_request_kb())
        return
    await process_once(
        tgram_settings.bot_key, event_update, user.id, lambda: _link_contact(message, tgram_settings)
    )


async def _link_contact(message: Message, tgram_settings: TgramBotSettings):
    user, contact = message.from_user, message.contact
    try:
        out = await rider_links.link(user.id, message.chat.id, contact.phone_number, user.username, user.first_name)
    except Exception:
        logger.exception(f"telegram[{tgram_settings.bot_key}]: link failed for user {user.id}")
        await message.answer(TROUBLE, reply_markup=ReplyKeyboardRemove())
        return

    who = f"@{user.username}" if user.username else (user.first_name or str(user.id))
    if out.result == "tuid_taken":
        await message.answer(TUID_TAKEN, reply_markup=ReplyKeyboardRemove())
        await alert_ops(f"Rider bot: Telegram {who} ({user.id}) shared {_mask(contact.phone_number)} but is already "
                        f"linked to rider {_mask(out.rider_id)}. Refused; please check.")
        return
    if out.result == "bad_phone":
        await message.answer(BAD_PHONE, reply_markup=ReplyKeyboardRemove())
        return
    if out.result == "registered":
        await alert_ops(f"Rider bot: new sign-up {out.rider_name} ({out.rider_id}, Telegram {who}). "
                        "Status inactive; activate when ready.")
        await message.answer(f"Welcome, {escape(out.rider_name)}!", reply_markup=ReplyKeyboardRemove())
        await ask_next_choice(message, out.town)
        return
    if out.result == "relinked":
        prev = f"@{out.previous_username}" if out.previous_username else str(out.previous_tuid)
        await alert_ops(f"Rider bot: rider {out.rider_id} re-linked from Telegram {prev} to {who}.")
    if out.needs_profile:
        await message.answer(f"Hi {escape(out.rider_name)}!", reply_markup=ReplyKeyboardRemove())
        await ask_next_choice(message, out.town, out.invite_claim)
        return
    await message.answer(linked_text(out, again=out.result == "already_linked"), reply_markup=ReplyKeyboardRemove())


async def ask_next_choice(
    message: Message, town: str | None, invite_claim: int | None = None
) -> None:
    """Show the next sign-up question (town first, then vehicle) as buttons from t_rider_choices()."""
    try:
        options = await rider_links.choices()
    except Exception as exc:
        logger.warning("telegram[rider]: t_rider_choices failed error_type={}", type(exc).__name__)
        await message.answer(TROUBLE)
        return
    step, values, question = (
        ("t", options.towns, ASK_TOWN) if (town or "TBD") == "TBD" else ("v", options.vehicle_types, ASK_VEHICLE)
    )
    kb = rider_choice_kb(step, values, invite_claim)
    if not kb.inline_keyboard:
        await message.answer(NO_CHOICES if invite_claim is None else INVITE_NO_CHOICES)
        if invite_claim is None:
            await alert_ops(f"Rider bot: no {'towns' if step == 't' else 'vehicle types'} to offer a sign-up "
                            "(t_rider_choices() is empty).")
        else:
            logger.warning("telegram[rider]: no profile choices for invite claim {}", invite_claim)
        return
    await message.answer(question, reply_markup=kb)


# ---- sign-up choices -----------------------------------------------------------------------------------------------
async def on_signup_choice(
    query: CallbackQuery, callback_data: RiderSignup | RiderInviteSignup, tgram_settings: TgramBotSettings, event_update: Update
):
    if not isinstance(query.message, Message) or query.message.chat.type != "private":
        await answer_quietly(query)
        return
    await process_once(
        tgram_settings.bot_key, event_update, query.from_user.id,
        lambda: _handle_signup_choice(query, callback_data, tgram_settings),
    )


async def _handle_signup_choice(query: CallbackQuery, callback_data: RiderSignup | RiderInviteSignup, tgram_settings: TgramBotSettings):
    answered = asyncio.create_task(answer_quietly(query))
    try:
        await _apply_choice(query, callback_data, tgram_settings)
    finally:
        await answered


async def _edit(query: CallbackQuery, text: str, reply_markup=None) -> None:
    if isinstance(query.message, Message):
        try:
            await query.message.edit_text(text, reply_markup=reply_markup)
            return
        except TelegramBadRequest:
            pass
    await query.bot.send_message(query.from_user.id, text, reply_markup=reply_markup)


async def _apply_choice(query: CallbackQuery, data: RiderSignup | RiderInviteSignup, tgram_settings: TgramBotSettings) -> None:
    user = query.from_user
    invite_claim = data.c if isinstance(data, RiderInviteSignup) else None
    try:
        out = await rider_links.set_profile(
            user.id, town=data.v if data.s == "t" else None, vehicle_type=data.v if data.s == "v" else None,
            invite_claim=invite_claim,
        )
    except Exception:
        logger.exception(f"telegram[{tgram_settings.bot_key}]: set_profile failed for user {user.id}")
        await _edit(query, TROUBLE)
        return
    if out.result == "not_linked":
        await _edit(query, NOT_LINKED)
        return
    if out.result == "stale":
        await _edit(query, "This choice is no longer current. Send /start to continue.")
        return
    if out.result == "locked":
        await _edit(query, f"Your town and vehicle are already set ({escape(out.town)}, {escape(out.vehicle_type)}). "
                           "Contact Byteloop to change them.")
        return
    if out.result in ("bad_town", "bad_vehicle"):
        await _edit(query, OPTION_GONE)
        prof = await rider_links.profile(user.id)
        if isinstance(query.message, Message):
            await ask_next_choice(query.message, prof.town, prof.invite_claim)
        return
    if out.needs_profile:
        if out.town == "TBD":
            # A valid vehicle choice can arrive first, for example from overlapping taps.
            await ask_next_choice(query.message, out.town, invite_claim)
            return
        options = await rider_links.choices()
        keyboard = rider_choice_kb("v", options.vehicle_types, invite_claim)
        if not keyboard.inline_keyboard and invite_claim is not None:
            logger.warning("telegram[rider]: no profile choices for invite claim {}", invite_claim)
            await _edit(query, INVITE_NO_CHOICES)
            return
        await _edit(query, f"Town: <b>{escape(out.town)}</b>\n{ASK_VEHICLE}", keyboard)
        return
    prof = await rider_links.profile(user.id)
    await _edit(query, done_text(rider_links.RiderLink(result="ok", town=out.town, vehicle_type=out.vehicle_type,
                                                        status=prof.status), prof.rider_name or user.first_name))


# ---- help, whoami, fallback ----------------------------------------------------------------------------------------
async def cmd_help(message: Message):
    inflight = False
    try:
        prof = await rider_links.profile(message.from_user.id)
        if prof.is_linked:
            inflight = await rider_shift.inflight_order(prof.rider_id) is not None
            if message.chat.type == "private":
                await set_inflight_menu(message.bot, message.chat.id, inflight)
    except Exception:
        logger.exception(f"telegram[rider]: /help menu sync failed for user {message.from_user.id}")
    await message.answer(INFLIGHT_HELP_TEXT if inflight else HELP_TEXT)


async def cmd_whoami(message: Message, tgram_settings: TgramBotSettings):
    u = message.from_user
    try:
        prof = await rider_links.profile(u.id)
        if prof.is_linked:
            link_line = (f"rider {escape(prof.rider_id)} ({escape(prof.rider_name)}), {escape(prof.status)}, "
                         f"{escape(prof.town)} / {escape(prof.vehicle_type)}, channel {escape(prof.channel)}")
        else:
            link_line = "not linked (send /start)"
    except Exception:
        logger.exception(f"telegram[{tgram_settings.bot_key}]: /whoami lookup failed for user {u.id}")
        link_line = "unavailable (try again)"
    lines = [
        f"from_user.id (the person): <code>{u.id}</code>",
        f"chat.id (where we reply):  <code>{message.chat.id}</code>",
        f"username (mutable):        @{escape(u.username or '-')}",
        f"Rider link: {link_line}",
    ]
    await message.answer("<pre>" + "\n".join(lines) + "</pre>")


async def fallback(message: Message):
    try:
        prof = await rider_links.profile(message.from_user.id)
    except Exception:
        prof = None
    if prof is not None and prof.is_linked:
        await message.answer("I don't know that command. Try /help.")
    else:
        await message.answer(NOT_LINKED)


def build_router() -> Router:
    """A NEW Router each call: aiogram routers can join only one parent Dispatcher."""
    router = Router(name="rider")
    router.message.register(cmd_help, Command("help"))
    router.message.register(cmd_whoami, Command("whoami"))
    router.message.register(on_contact, F.contact)
    router.callback_query.register(on_signup_choice, RiderSignup.filter())
    router.callback_query.register(on_signup_choice, RiderInviteSignup.filter())
    router.include_router(build_survey_router())  # survey answer taps (sv1)
    router.include_router(build_sim_offer_router())  # simulated offer taps (so1)
    demo = build_demo_router()
    demo.message.register(cmd_start, CommandStart())  # general onboarding follows the demo deep-link handler
    router.include_router(demo)  # practice delivery and onboarding before the jobs router
    router.include_router(build_dashboard_router())  # /my_jobs: private dashboard access, available during a job
    router.include_router(build_jobs_router())  # R4: offers, job-card buttons, /job, plain text -> the rider agent
    router.include_router(build_availability_router())  # R5: /shift, /off (+ break-length taps), /on
    router.include_router(build_location_router())  # R5: a shared location -> WaLocation
    # Last: unknown commands. A sub-router, because aiogram tries a router's own handlers BEFORE its included routers.
    last = Router(name="rider_fallback")
    last.message.register(fallback, F.text)
    router.include_router(last)
    return router
