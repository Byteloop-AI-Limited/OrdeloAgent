"""Environment watch: tell the sys-admins on Telegram when a service left on test has no test host answering.
    . Woken by pg_cron through POST /env-hooks/watch (watomation/routers/env_hooks.py). One check at a time per process.
    . Steps: names on test -> their real routing and test-host health -> claim -> one message per person -> record.
    . The messages go through the restaurant-admin bot (config.rest_admin_bot). Sending is an outgoing Bot API call made with
      the bot token (config/tgram_setting.py build_bot); it does not use the bot's webhook, so it works while that webhook
      points at the laptop (and it is the prod backend, the fixed control host, that sends).
    . Plain text on purpose (parse_mode=None, link previews off), like channels/telegram/support_alerts.py.
    . Alert and repeat carry the person's own sign-in link to the Environment page (dashboard_links.issue with the origin
      ORDELO_CONTROL_PORTAL_URL and to="environment": personal, single use, 30 minutes, minted just before that person's
      message). If a link cannot be made the message is still sent, without it. The recovered message carries no link.
    . Never logged: a token, a link, a chat id, a phone number. Failures are logged by class (and PostgREST code) only.

    Down rule (what is passed to env_watch_claim). Names = services of ordelo_env_on_test, plus ordelo_api when app_url_moved
    is true. Each name is read from the switchboard's status for just those names:
        down        actual == "test" (really routed away from prod now) AND health == "down"
        fine        actual == "prod" (the log says test but it is prod now: not down), or actual == "test" AND health == "up"
        unreadable  anything else: actual or health "unknown", a row with an error (including its time limit), no row, a name
                    that is not in config/environments.yaml (a renamed service in an old log row). An ordelo_api whose URL
                    was set by hand to a host outside the YAML is always unreadable: it has no health path to probe.
    Combined:
        the RPC or the status could not be read            -> NULL ("could not check")
        no names on test                                   -> []   (so a recovery after a switch back is noticed)
        at least one down                                  -> the sorted down names; unreadable ones are left out, so one
                                                              unreadable service never hides one that is certainly down
        none down, at least one unreadable                 -> NULL (never [] on a guess: that could declare "recovered")
        none down, none unreadable                         -> []
    A single failed or lucky probe is not debounced here: the SQL needs two failed checks to alert and two fine ones to clear.

    A check costs calls to Meta, Telegram and the database, and the route is open: this process starts at most one check in
    _MIN_INTERVAL seconds, whatever calls the route. Someone who could not be reached is tried once more in the same run,
    because the SQL counts a message that reached anyone as delivered.

    Record rule: after any action other than none, env_watch_record(ok, failed) is always called: after a send that raised,
    with no recipients (0, 0, logged as an error), and when the task is cancelled (shielded). A claim that itself raised
    has nothing to record: the lease in SQL (4 minutes) frees it.

    Not yet applied SQL: the RPCs fail with PostgREST code PGRST202; the check logs one line and ends (the route already
    answered 200).
    . Python function -> RPC (all through client_ordelo_service; Supabase REST is blocking, so asyncio.to_thread):
        _read_names      -> ordelo_env_on_test()
        claim            -> env_watch_claim(p_down)
        record           -> env_watch_record(p_ok, p_failed)
        find_down        -> status of the switchboard (ordelo_env/switchboard.py), which reads ordelo_env_switch_log
    . Called by: watomation/routers/env_hooks.py
  Classes/Functions:
    . Recipient, Claim, classify, find_down, claim, record, render, send_all, run_watch, watch

Database objects (ordelo_datamodels/platform/ordelo_env_watch.sql):
  . env_watch_claim (function): claim -> {action, names, recipients: [{name, tuid, tcid}]}
  . env_watch_record (function): record -> {result: recorded, applied, released}
Database objects (ordelo_datamodels/platform/ordelo_env_switch_log.sql):
  . ordelo_env_on_test (function): the names on test
(end of database objects)
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import time
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import LinkPreviewOptions
from loguru import logger

from ordelo.dashboard_links import Actor, issue
from ordelo_env.switchboard import Switchboard, build_switchboard

_SEND_TIMEOUT = 15
_LINK_TIMEOUT = 15
_RETRY_WAIT = 3  # seconds before the second try for people the first one did not reach
_MIN_INTERVAL = 120  # seconds between two checks in this process; the job calls every 300
_CHECK_TIMEOUT = 60  # all the status reads together; each read has its own 10 s limit
_ACTIONS = frozenset({"none", "alert", "repeat", "recovered"})
_CONTROL_PORTAL_KEY = "ORDELO_CONTROL_PORTAL_URL"

# The words a person knows: the same labels as restaurant-frontend components/portal/env/services.ts. Exactly the services the
# Environment page can switch (the `portal` alias of config/environments.yaml); any other service is command line only.
LABELS = {
    "ordelo_api": "Ordelo backend",
    "restaurant_frontend": "Restaurant site",
    "ordelo_wa_api": "Ordelo chat assistant",
    "ordelo_agg_waba": "Ordelo customer chat",
    "ordelo-backend": "Rider WhatsApp number",
    "telegram_rider": "Rider Telegram bot",
    "telegram_rest_admin": "Restaurant admin Telegram bot",
}

BoardOpener = Callable[[], AbstractAsyncContextManager[Switchboard]]
Rpc = Callable[[str, dict], Awaitable[Any]]
LinkMaker = Callable[["Recipient", str], Awaitable[str | None]]

_lock = asyncio.Lock()  # one check at a time in this process
_last_start: float | None = None  # time.monotonic() of the last check started here


@dataclass(frozen=True)
class Recipient:
    name: str | None
    tuid: int | None
    tcid: int


@dataclass(frozen=True)
class Claim:
    action: str  # none | alert | repeat | recovered
    names: tuple[str, ...] = ()
    recipients: tuple[Recipient, ...] = ()


def _why(exc: BaseException) -> str:
    """The class, and the PostgREST code when there is one. Never the text: it can hold a URL, a token or an id."""
    code = getattr(exc, "code", None)
    return f"{type(exc).__name__}" + (f" code={code}" if isinstance(code, str) and len(code) <= 12 else "")


async def _rpc(name: str, args: dict) -> Any:
    from config import client_ordelo_service

    resp = await asyncio.to_thread(lambda: client_ordelo_service.rpc(name, args).execute())
    return resp.data


@asynccontextmanager
async def _open_board():
    async with httpx.AsyncClient() as http:
        yield build_switchboard(http)


async def _control_portal_origin() -> str:
    from config.params import _get_app_url_async  # cached read of one ordelo_config value; raises when the key is missing

    return await _get_app_url_async(_CONTROL_PORTAL_KEY)


# --- what is down ------------------------------------------------------------------------------


async def _read_names(rpc: Rpc) -> list[str]:
    data = await rpc("ordelo_env_on_test", {})
    if not isinstance(data, dict) or not isinstance(data.get("services"), list):
        raise RuntimeError("unexpected ordelo_env_on_test outcome")
    names = [str(s["name"]) for s in data["services"] if isinstance(s, dict) and s.get("name")]
    if data.get("app_url_moved") is True:  # ORDELO_APP_URL was moved outside ordelo_env, so the log may not list it
        names.append("ordelo_api")
    return sorted(set(names))


def classify(names: list[str], rows: list[dict]) -> list[str] | None:
    """The `p_down` for env_watch_claim from the names on test and their status rows (rule in the module docstring)."""
    by_name = {row.get("name"): row for row in rows if isinstance(row, dict)}
    down: list[str] = []
    unreadable = False
    for name in names:
        row = by_name.get(name)
        if row is None or row.get("error"):
            unreadable = True
        elif row.get("actual") == "prod":
            continue
        elif row.get("actual") == "test" and row.get("health") == "down":
            down.append(name)
        elif row.get("actual") == "test" and row.get("health") == "up":
            continue
        else:
            unreadable = True
    if down:
        return sorted(down)
    return None if unreadable else []


async def find_down(open_board: BoardOpener = _open_board, rpc: Rpc = _rpc) -> list[str] | None:
    """The names on test whose test host does not answer; None when the check could not be made."""
    try:
        names = await _read_names(rpc)
    except Exception as exc:
        logger.error(f"env watch: could not read what is on test ({_why(exc)}); passing NULL")
        return None
    if not names:
        return []
    try:
        async with open_board() as board:
            # A name not in the YAML would make the whole status fail; it counts as unreadable (no row) instead.
            known = [name for name in names if name in board.env.services]
            rows = await asyncio.wait_for(board.status(known), _CHECK_TIMEOUT) if known else []
    except Exception as exc:
        logger.error(f"env watch: could not read the status ({_why(exc)}); passing NULL")
        return None
    return classify(names, rows)


# --- claim and record --------------------------------------------------------------------------


async def claim(down: list[str] | None, rpc: Rpc = _rpc) -> Claim:
    data = await rpc("env_watch_claim", {"p_down": down})
    if not isinstance(data, dict) or data.get("action") not in _ACTIONS:
        raise RuntimeError("unexpected env_watch_claim outcome")
    recipients = tuple(
        Recipient(r.get("name"), int(r["tuid"]) if r.get("tuid") is not None else None, int(r["tcid"]))
        for r in (data.get("recipients") or []) if isinstance(r, dict) and r.get("tcid") is not None
    )
    return Claim(data["action"], tuple(str(n) for n in data.get("names") or ()), recipients)


async def record(ok: int, failed: int, rpc: Rpc = _rpc) -> None:
    await rpc("env_watch_record", {"p_ok": ok, "p_failed": failed})


# --- the messages ------------------------------------------------------------------------------


def _words(names: tuple[str, ...]) -> str:
    return ", ".join(LABELS.get(name, name) for name in names)


def render(action: str, names: tuple[str, ...], link: str | None) -> str:
    """Plain text. alert and repeat name what is down and carry the link (or how to get in without it); recovered has none."""
    if action == "recovered":
        return (
            "✅ Ordelo is answering again.\n"
            f"These were not answering and are fine now: {_words(names)}.\n"
            "Nothing to do."
        )
    title = (
        "⏰ Reminder: part of Ordelo is still not answering"
        if action == "repeat"
        else "🚨 Part of Ordelo is not answering"
    )
    lines = [
        title,
        "",
        f"Sent to the test server, which is not answering: {_words(names)}.",
        "Orders can be missed until this is fixed.",
    ]
    on_page = [name for name in names if name in LABELS]
    cli_only = [name for name in names if name not in LABELS]
    if cli_only:
        lines += ["Not on the Environment page, switch it back with:" if not on_page else "These are not on the Environment page, switch them back with:",
                  f"python -m ordelo_env apply --to prod {' '.join(cli_only)}"]
    if not on_page:
        return "\n".join(lines)
    lines += [f"Switch {'the rest' if cli_only else 'it'} back to the normal servers on the Environment page.", ""]
    if link:
        lines += [link, "The link is only for you, works once and expires in 30 minutes."]
    elif {"telegram_rest_admin", "restaurant_frontend"} & set(names):
        # /sysadmin would not help: the admin bot is dead, or its link would open the dead test site.
        lines.append("I could not make a sign-in link. Use the command line: python -m ordelo_env")
    else:
        lines.append(
            "I could not make a sign-in link. Send /sysadmin to the restaurant bot, or use the command line: python -m ordelo_env"
        )
    return "\n".join(lines)


async def _make_link(r: Recipient, origin: str) -> str | None:
    if r.tuid is None:
        return None
    out = await issue("sys_admin", Actor(tuid=r.tuid), origin=origin, to="environment")
    return out.links[0].url if out.ok else None


async def send_all(
    bot: Any, got: Claim, counts: list[int], *, origin: str | None, make_link: LinkMaker = _make_link,
) -> None:
    """One message per recipient, and one more try for those it did not reach (not for a chat that refuses the bot).
    counts = [ok, failed] is filled as it goes, so a cancel still records the truth. One person's failed link or send never
    stops the others."""
    total = len(got.recipients)

    async def reach(i: int, r: Recipient) -> bool:
        """True when a second try could help."""
        try:
            link = None
            if got.action != "recovered" and origin:
                try:
                    link = await asyncio.wait_for(make_link(r, origin), _LINK_TIMEOUT)
                except Exception as exc:
                    logger.warning(f"env watch: no sign-in link for recipient {i} of {total} ({_why(exc)})")
            await asyncio.wait_for(
                bot.send_message(
                    chat_id=r.tcid, text=render(got.action, got.names, link), parse_mode=None,
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                ),
                timeout=_SEND_TIMEOUT,
            )
            counts[0] += 1
            return False
        except Exception as exc:  # not the chat id, not the text
            logger.error(f"env watch: send failed for recipient {i} of {total} ({_why(exc)})")
            return not isinstance(exc, (TelegramForbiddenError, TelegramBadRequest))

    again = [(i, r) for i, r in enumerate(got.recipients, 1) if await reach(i, r)]
    if again:
        await asyncio.sleep(_RETRY_WAIT)
        for i, r in again:
            await reach(i, r)
    counts[1] = total - counts[0]


# --- the run -----------------------------------------------------------------------------------


async def run_watch(
    *, open_board: BoardOpener = _open_board, rpc: Rpc = _rpc, bot: Any = None,
    origin_reader: Callable[[], Awaitable[str]] = _control_portal_origin, make_link: LinkMaker = _make_link,
) -> str:
    """One check. Returns the claimed action, or 'error' when it could not be done. Never raises, except for cancellation."""
    try:
        down = await find_down(open_board, rpc)
        got = await claim(down, rpc)
    except Exception as exc:
        # Also the case when the SQL is not applied yet (PGRST202): one clear line, nothing else happens.
        logger.error(f"env watch: stopped before sending ({_why(exc)}); is ordelo_env_watch.sql applied?")
        return "error"
    if got.action == "none":
        logger.info(f"env watch: nothing to send (down={'unknown' if down is None else len(down)})")
        return "none"
    counts = [0, 0]
    total = len(got.recipients)
    logger.info(f"env watch: {got.action} for {total} recipients, services: {','.join(got.names)}")
    try:
        if not got.recipients:
            logger.error(f"env watch: {got.action} has no recipient (no overwatch admin with a linked Telegram chat)")
        else:
            if bot is None:
                from config import rest_admin_bot as bot
            origin: str | None = None
            if got.action != "recovered":
                try:
                    origin = await origin_reader()
                except Exception as exc:
                    logger.warning(f"env watch: no control portal address, sending without links ({_why(exc)})")
            await send_all(bot, got, counts, origin=origin, make_link=make_link)
    finally:
        # Always, also after a raise or a cancel: otherwise the claim stays held until its lease runs out.
        try:
            await asyncio.shield(record(counts[0], total - counts[0] if total else 0, rpc))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(f"env watch: could not record the send ({_why(exc)})")
    logger.info(f"env watch: {got.action} sent ok={counts[0]} failed={total - counts[0]}")
    return got.action


async def watch() -> str:
    """The background job of the route: skipped when a check is running, or started too recently, in this process."""
    global _last_start
    if busy():
        return "busy"
    async with _lock:  # no await between the check and the acquire
        _last_start = time.monotonic()
        return await run_watch()


def busy() -> bool:
    return _lock.locked() or (_last_start is not None and time.monotonic() - _last_start < _MIN_INTERVAL)
