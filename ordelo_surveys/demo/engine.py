"""
Guided demo engine: the Demo run lifecycle shared by every bot's /demo (rider and restaurant admin).
    . The engine owns the MECHANICS. A bot's adapter (see Adapter below) owns the story: its steps, bubbles, typed input, timers.
      The engine has NO step graph and NO timers: an adapter names a transition (Move: from_step, to_step) and the engine runs it.
    . /demo (private chats only): identity and live-work refusal through the adapter; otherwise t_survey_run_start (abandons any
      active run), the adapter's intro bubble, and the intro message id recorded. Reruns are unlimited; every run is kept.
    . dm1 taps (DemoTap, always answered): the active run must match the button (else "ended"); the adapter may refuse because
      of live work (the run is abandoned); the adapter's on_tap answers with a Popup (answer only) or a Move.
    . Step changes are compare-and-set in the database (t_survey_run_advance): the step moves BEFORE the next bubble is sent,
      so a double tap or a redelivery cannot send a bubble twice. stale -> quiet answer; expired / not_active / unknown_run /
      not_owner -> "This demo has ended. Send /demo to start again."
    . A Move's bubbles are sent by the adapter's act(); if that raises after the step moved, the run is abandoned (reason
      send_failed) and the person is told to send /demo (a rollback could race a tap). Message ids returned by act() are recorded.
    . Every DemoTap path answers its callback: an RPC that raises ends in the TROUBLE alert pop-up, never a spinner.
    . The recap question (step "question", built by the adapter): an option -> t_survey_run_answer; the question is edited to
      "✅ You chose: ...", the option's reply is sent; an option with alert_ops alerts ops (adapter wording, plain_name()) and
      one with replay_button offers 🔁 Replay.
    . Replay starts a run only when the person has no active run (and one Replay at a time per person), so a double tap makes one run.
    . Every handler runs through inbox.process_once (at most once per update).
    . The demo JSON is read once per process (load); its sha256 is stored with every run.
    . Storage wrapper: ordelo_surveys/demo/runs.py (ordelo_datamodels/telegram/t_surveys.sql). Pure shared pieces: demo/common.py.
    . Adapters: ordelo_surveys/demo/rider/router.py (rider bot), ordelo_surveys/demo/restaurant/router.py (restaurant-admin bot).
      Found by bot key through ordelo_surveys/demo/registry.py.
  Classes/Functions:
    . Adapter, Wording, Gate, Refusal, Popup, Move, TypedInput, Loaded, DemoEngine
    . build_router, load, plain_name
    . send, edit, send_failed, record, chat_id (helpers adapters use inside their own transitions)
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import weakref
from dataclasses import dataclass, field
from functools import cache
from html import escape
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, Message, ReplyParameters, Update
from loguru import logger

from channels.telegram.callbacks import DemoTap
from channels.telegram.inbox import process_once
from channels.telegram.ops_alerts import alert_ops, mask
from channels.telegram.replies import answer_quietly, is_not_modified
from config.tgram_setting import TgramBotSettings

from . import runs
from .common import ACTION_PREFIX, DIVIDER, Bubble

QUESTION_STEP = "question"  # DemoTap.s of the recap question's buttons (the engine's own taps)
# One Replay at a time per person and bot. Module level (not per engine): a dispatcher, and so an engine, can be built per update.
_replay_locks: "weakref.WeakValueDictionary[tuple[str, int], asyncio.Lock]" = weakref.WeakValueDictionary()
_UNSAFE_NAME = re.compile(r"[\x00-\x1f\x7f-\x9f*_~`]")


def plain_name(name: str | None) -> str:
    """A person's name for the ops alert (WhatsApp plain text): control characters and the marks * _ ~ ` are removed."""
    return " ".join(_UNSAFE_NAME.sub(" ", name or "").split())[:60] or "?"


# ---- what an adapter supplies --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Wording:
    """The pop-up and notice texts. Only not_linked has no default: it names the bot's own /start."""

    not_linked: str
    private_only: str = "Please message me in a private chat."
    trouble: str = "Sorry, something went wrong. Please try again in a minute."
    ended: str = "This demo has ended. Send /demo to start again."
    send_failed: str = "Something went wrong. Send /demo to start again."
    invalid: str = "This button is no longer valid"


@dataclass(frozen=True)
class Gate:
    """The answer of Adapter.gate: a refusal text (the person is told, no run starts) or the person's display name."""

    name: str | None = None
    refusal: str | None = None


@dataclass(frozen=True)
class Refusal:
    """Live work found at a tap: the run is abandoned with `reason` and the person sees `text` as an alert."""

    text: str
    reason: str


@dataclass(frozen=True)
class Popup:
    """Answer the tap and do nothing else: `text` as a toast (or an alert when alert=True); no text = a quiet answer."""

    text: str | None = None
    alert: bool = False


@dataclass(frozen=True)
class Move:
    """A transition the adapter names. The engine runs it: compare-and-set from_step -> to_step (with `ids` stored), answer the
    tap (with `toast`, if any), run act() (the adapter's own sends and edits; returns the message ids to record, e.g. {"offer": 12}), record the ids
    under to_step, then call after(ids). A tap on a run that is no longer at from_step is a quiet answer."""

    from_step: str
    to_step: str
    act: Callable[[], Awaitable[dict]]
    what: str  # what act() sends, for the log line when it fails ("offer", "job card")
    ids: dict = field(default_factory=dict)
    after: Callable[[dict], None] | None = None
    toast: str | None = None  # the text the tap is answered with once the step moved (None: a quiet answer)


@dataclass(frozen=True)
class TypedInput:
    """Optional typed-input hook: aiogram filters for a message (the last one may return {"demo_run": ActiveRun}) and the
    handler the engine runs through process_once with that run."""

    filters: tuple
    handle: Callable[[Message, runs.ActiveRun], Awaitable[None]]


class Adapter(Protocol):
    """What a bot supplies. Attributes first, then five methods."""

    log_name: str  # "rider": the prefix of the engine's log lines ("telegram[rider]: ...")
    router_name: str  # the aiogram Router name
    created_by: str  # stored with every run (t_survey.created_by)
    definition_path: Path  # the shipped JSON
    validate: Callable[[Any], list[str]]  # the definition rules (a plain function, so the load cache can key on it)
    wording: Wording
    typed: TypedInput | None  # None: this demo has no typed input

    async def gate(self, tuid: int) -> Gate:
        """Who may start: not linked, live work and similar refusals come back as Gate(refusal=...). May raise (-> TROUBLE)."""

    async def live_refusal(self, run: runs.ActiveRun, tap: DemoTap) -> Refusal | None:
        """Called at every non-question tap of the active run: live work that must end the demo, or None. May raise (-> TROUBLE)."""

    def intro(self, defn: dict, run_id: int, name: str | None) -> Bubble:
        """The first bubble, sent after /demo (or Replay)."""

    async def on_tap(self, defn: dict, run: runs.ActiveRun, tap: DemoTap, query: CallbackQuery) -> Move | Popup:
        """A tap on a button of this run (not the recap question): a Move or a Popup."""

    def option_reply(self, defn: dict, run_id: int, name: str | None, opt: str) -> Bubble | None:
        """The reply to a recorded answer (None for an unknown option)."""

    def ops_alert(self, name: str, masked_ref: str, run_no: int | None) -> str:
        """The WhatsApp plain-text line for an option with alert_ops. `name` is already plain_name()d, the ref already masked."""


# ---- the JSON, once per process ------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Loaded:
    defn: dict
    sha: str


@cache
def _load(path: str, validate: Callable[[Any], list[str]]) -> Loaded:
    raw = Path(path).read_bytes()
    defn = json.loads(raw)
    errors = validate(defn)
    if errors:
        raise RuntimeError("demo definition is invalid: " + "; ".join(errors))
    return Loaded(defn, hashlib.sha256(raw).hexdigest())


def load(path: Path | str, validate: Callable[[Any], list[str]]) -> Loaded:
    """The demo JSON, validated, read once per process (clear with _load.cache_clear())."""
    return _load(str(path), validate)


# ---- Bot API helpers (adapters use these inside their own transitions) --------------------------------------------------
async def send(bot, chat_id: int, text: str, markup=None, reply_to: int | None = None) -> int:
    reply = ReplyParameters(message_id=int(reply_to), allow_sending_without_reply=True) if reply_to else None
    sent = await bot.send_message(chat_id, text, reply_markup=markup, reply_parameters=reply)
    return sent.message_id


async def edit(bot, chat_id: int, message_id: int, text: str, markup=None, log: str = "demo") -> None:
    """Edit a demo message; an edit is cosmetic, so it never raises."""
    try:
        await bot.edit_message_text(text, chat_id=chat_id, message_id=int(message_id), reply_markup=markup)
    except TelegramAPIError as e:
        if not is_not_modified(e):
            logger.warning(f"telegram[{log}]: demo message edit failed ({type(e).__name__}): {e}")
    except Exception:  # noqa: BLE001
        logger.exception(f"telegram[{log}]: demo message edit failed")


async def close_button(query: CallbackQuery, action: str, log: str) -> None:
    """Remove the button and replace its instruction on a formatted card."""
    if not isinstance(query.message, Message):
        return
    try:
        body, separator, _ = query.message.html_text.rpartition(ACTION_PREFIX)
        if separator:
            await edit(query.bot, chat_id(query), query.message.message_id, f"{body}{separator}{action}", log=log)
        else:
            await query.message.edit_reply_markup(reply_markup=None)
    except Exception:  # noqa: BLE001 - cosmetic
        logger.warning(f"telegram[{log}]: could not remove a demo button")


def chat_id(query: CallbackQuery) -> int:
    return query.message.chat.id if isinstance(query.message, Message) else query.from_user.id


async def send_failed(bot, chat_id_: int, uid: int, run_id: int, text: str, log: str = "demo") -> None:
    """A bubble could not be sent after the step moved: abandon the run (a rollback could race a tap) and tell the person."""
    try:
        await runs.abandon(run_id, uid, "send_failed")
    except Exception:
        logger.exception(f"telegram[{log}]: demo run {run_id} could not be abandoned after a failed send")
    try:
        await bot.send_message(chat_id_, text)
    except Exception:  # noqa: BLE001
        logger.warning(f"telegram[{log}]: demo run {run_id}: the send-failed notice could not be sent")


async def record(run_id: int, tuid: int, step: str, ids: dict, log: str = "demo") -> None:
    """Remember message ids (and touch the expiry) without changing the step. Failing to record is logged, not fatal."""
    try:
        out = await runs.advance(run_id, tuid, step, step, ids)
        if out.result != "ok":
            logger.info(f"telegram[{log}]: demo run {run_id} message ids not recorded: {out.result}")
    except Exception:
        logger.exception(f"telegram[{log}]: demo run {run_id} message ids not recorded")


# ---- the engine ----------------------------------------------------------------------------------------------------
class DemoEngine:
    """One engine per adapter. Handlers are bound methods registered by build_router."""

    def __init__(self, adapter: Adapter):
        self.a = adapter
        self.log = adapter.log_name
        self.w = adapter.wording

    def loaded(self) -> Loaded:
        return load(self.a.definition_path, self.a.validate)

    async def _send_failed(self, bot, chat_id_: int, uid: int, run_id: int) -> None:
        await send_failed(bot, chat_id_, uid, run_id, self.w.send_failed, self.log)

    async def _record(self, run_id: int, tuid: int, step: str, ids: dict) -> None:
        await record(run_id, tuid, step, ids, self.log)

    # ---- /demo -----------------------------------------------------------------------------------------------------
    async def cmd_demo(self, message: Message, tgram_settings: TgramBotSettings, event_update: Update):
        if message.chat.type != "private":
            await message.answer(self.w.private_only)
            return
        user = message.from_user
        if user is None:
            return
        await process_once(tgram_settings.bot_key, event_update, user.id, lambda: self._begin(message.bot, message.chat.id, user.id))

    async def _begin(self, bot, chat_id_: int, tuid: int) -> None:
        """Start a fresh run for this person (shared by /demo and the Replay button)."""
        try:
            gate = await self.a.gate(tuid)
        except Exception:
            logger.exception(f"telegram[{self.log}]: /demo lookup failed for {tuid}")
            await bot.send_message(chat_id_, self.w.trouble)
            return
        if gate.refusal is not None:
            await bot.send_message(chat_id_, gate.refusal)
            return
        try:
            demo = self.loaded()
            out = await runs.start_run(demo.defn["slug"], demo.defn, demo.sha, tuid, self.a.created_by)
        except Exception:
            logger.exception(f"telegram[{self.log}]: /demo could not start a run for {tuid}")
            await bot.send_message(chat_id_, self.w.trouble)
            return
        if out.result == "not_linked":
            await bot.send_message(chat_id_, self.w.not_linked)
            return
        if out.result != "started" or out.run_id is None:  # invalid_definition | wrong_kind: our deploy is wrong, not the person
            logger.error(f"telegram[{self.log}]: demo run refused ({out.result}): {out.error}")
            await bot.send_message(chat_id_, self.w.trouble)
            return
        logger.info(f"telegram[{self.log}]: demo run {out.run_id} (#{out.run_no}) started by {mask(out.ref)}"
                    + (f", abandoned run {out.abandoned_run_id}" if out.abandoned_run_id else ""))
        bubble = self.a.intro(demo.defn, out.run_id, out.name or gate.name)
        mid = await send(bot, chat_id_, bubble.text, bubble.markup)
        await self._record(out.run_id, tuid, "intro", {"intro": mid})

    # ---- dm1 taps --------------------------------------------------------------------------------------------------
    async def on_demo_tap(self, query: CallbackQuery, callback_data: DemoTap, tgram_settings: TgramBotSettings, event_update: Update):
        await process_once(tgram_settings.bot_key, event_update, query.from_user.id, lambda: self._handle_tap(query, callback_data))

    async def _advance_failed(self, query: CallbackQuery, result: str) -> None:
        """A step change that did not go through: stale is a quiet answer (a double tap), the rest says the demo is over."""
        await answer_quietly(query, None if result == "stale" else self.w.ended)

    async def _handle_tap(self, query: CallbackQuery, tap: DemoTap):
        """Whatever goes wrong, the callback is answered (a spinner must never be left)."""
        try:
            await self._dispatch_tap(query, tap)
        except Exception:
            logger.exception(f"telegram[{self.log}]: demo tap {tap.s}:{tap.a} failed for {query.from_user.id}")
            await answer_quietly(query, self.w.trouble, show_alert=True)

    async def _dispatch_tap(self, query: CallbackQuery, tap: DemoTap):
        uid = query.from_user.id
        if tap.s == QUESTION_STEP:
            if tap.a == "replay":
                await self._on_replay(query)
            else:
                await self._on_question(query, tap)
            return
        try:
            demo = self.loaded()
            run = await runs.active_run(demo.defn["slug"], uid)
        except Exception:
            logger.exception(f"telegram[{self.log}]: demo tap lookup failed for {uid}")
            await answer_quietly(query, self.w.trouble, show_alert=True)
            return
        if run.result != "active" or run.run_id != tap.r:  # none | expired | a button of an older run
            await answer_quietly(query, self.w.ended)
            return
        try:
            refusal = await self.a.live_refusal(run, tap)
        except Exception:
            logger.exception(f"telegram[{self.log}]: demo live-work check failed for {uid}")
            await answer_quietly(query, self.w.trouble, show_alert=True)
            return
        if refusal is not None:  # real work always wins: no dummy bubble during it
            await runs.abandon(run.run_id, uid, refusal.reason)
            await answer_quietly(query, refusal.text, show_alert=True)
            return
        result = await self.a.on_tap(demo.defn, run, tap, query)
        if isinstance(result, Popup):
            await answer_quietly(query, result.text, show_alert=result.alert)
        else:
            await self._run_move(query, run, result)

    async def _run_move(self, query: CallbackQuery, run: runs.ActiveRun, move: Move):
        if run.step != move.from_step:
            await answer_quietly(query)
            return
        uid = query.from_user.id
        out = await runs.advance(run.run_id, uid, move.from_step, move.to_step, move.ids)  # compare-and-set BEFORE any send
        if out.result != "ok":
            await self._advance_failed(query, out.result)
            return
        answered = asyncio.create_task(answer_quietly(query, move.toast))
        try:
            try:
                ids = await move.act()
            except Exception:
                logger.exception(f"telegram[{self.log}]: demo run {run.run_id} {move.what} not sent")
                await self._send_failed(query.bot, chat_id(query), uid, run.run_id)
                return
            await self._record(run.run_id, uid, move.to_step, ids)
            if move.after is not None:
                move.after(ids)
        finally:
            await answered

    # ---- Replay and the recap question -----------------------------------------------------------------------------
    async def _on_replay(self, query: CallbackQuery):
        uid = query.from_user.id
        chat_id_ = chat_id(query)
        answered = asyncio.create_task(answer_quietly(query))
        try:
            await close_button(query, "Continue with the practice in this chat.", self.log)
            lock = _replay_locks.get((self.log, uid))
            if lock is None:
                lock = _replay_locks[(self.log, uid)] = asyncio.Lock()
            async with lock:  # a second quick tap waits, then sees the run the first one started
                try:
                    current = await runs.active_run(self.loaded().defn["slug"], uid)
                except Exception:
                    logger.exception(f"telegram[{self.log}]: demo replay lookup failed for {uid}")
                    await query.bot.send_message(chat_id_, self.w.trouble)
                    return
                if current.result == "active":  # already replayed (or /demo was sent meanwhile): no second run, no second intro
                    return
                await self._begin(query.bot, chat_id_, uid)
        finally:
            await answered

    async def _on_question(self, query: CallbackQuery, tap: DemoTap):
        uid = query.from_user.id
        try:
            defn = self.loaded().defn
            out = await runs.answer(tap.r, uid, defn["question"]["id"], tap.a)
        except Exception:
            logger.exception(f"telegram[{self.log}]: demo answer failed for run {tap.r}")
            await answer_quietly(query, self.w.trouble, show_alert=True)
            return
        logger.info(f"telegram[{self.log}]: demo run {tap.r} answer by {uid}: {out.result}")
        if out.result == "recorded":
            await self._after_recorded(query, defn, tap, out)
        elif out.result == "already_answered":
            await answer_quietly(query, f"Already recorded: {out.label}")
            await self._strip(query)
        elif out.result == "stale":
            await answer_quietly(query)
        elif out.result in ("unknown_question", "unknown_option"):
            await answer_quietly(query, self.w.invalid)
        else:  # unknown_run | not_owner | not_active | expired
            await answer_quietly(query, self.w.ended)

    async def _strip(self, query: CallbackQuery) -> None:
        if isinstance(query.message, Message):
            try:
                await query.message.edit_reply_markup(reply_markup=None)
            except Exception:  # noqa: BLE001 - cosmetic
                logger.warning(f"telegram[{self.log}]: could not remove the demo question buttons")

    async def _after_recorded(self, query: CallbackQuery, defn: dict, tap: DemoTap, out: runs.AnswerOutcome):
        answered = asyncio.create_task(answer_quietly(query))
        try:
            bot, chat_id_ = query.bot, chat_id(query)
            if isinstance(query.message, Message):
                try:
                    original = query.message.html_text
                except Exception:  # noqa: BLE001
                    original = None
                if original is not None:
                    chosen = f"✅ You chose: {escape(out.label or '', quote=False)}"
                    text, action_sep, _ = original.rpartition(ACTION_PREFIX)
                    body, divider, help_text = text.partition(f"\n{DIVIDER}\n")
                    recorded = (
                        f"{body}\n\n{chosen}{divider}{help_text}{ACTION_PREFIX}Read the reply below."
                        if action_sep and divider else f"{original}\n\n{chosen}"
                    )
                    await edit(bot, chat_id_, query.message.message_id,
                               recorded, None, self.log)
                else:
                    await self._strip(query)
            reply = self.a.option_reply(defn, tap.r, out.name, out.opt or tap.a)
            if reply is not None:
                await send(bot, chat_id_, reply.text, reply.markup)
            option = next((o for o in defn["question"]["options"] if o["key"] == out.opt), {})
            if option.get("alert_ops"):
                await alert_ops(self.a.ops_alert(plain_name(out.name), mask(out.ref), out.run_no))
        finally:
            await answered

    # ---- typed input (only when the adapter has a hook) --------------------------------------------------------------
    async def on_typed(self, message: Message, tgram_settings: TgramBotSettings, event_update: Update, demo_run: runs.ActiveRun):
        handle = self.a.typed.handle  # type: ignore[union-attr]  # registered only when typed is not None
        await process_once(tgram_settings.bot_key, event_update, message.from_user.id, lambda: handle(message, demo_run))


def build_router(adapter: Adapter, *, start_payload: str | None = None) -> Router:
    """A NEW Router each call. The caller mounts it BEFORE the bot's catch-all text router (see the bot's router.py)."""
    engine = DemoEngine(adapter)
    router = Router(name=adapter.router_name)
    router.message.register(engine.cmd_demo, Command("demo"))
    if start_payload is not None:
        router.message.register(engine.cmd_demo, CommandStart(deep_link=True, magic=F.args == start_payload))
    router.callback_query.register(engine.on_demo_tap, DemoTap.filter())
    if adapter.typed is not None:
        router.message.register(engine.on_typed, *adapter.typed.filters)
    return router
