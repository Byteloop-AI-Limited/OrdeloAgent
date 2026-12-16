"""Wiring of /demo into the restaurant bot: menus, /help, the link hint and the router order."""

from __future__ import annotations

import pytest
from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Update

from channels.telegram.bots import build_rest_admin_dispatcher
from channels.telegram.rest_admin import router as rest_router
from channels.telegram.rest_admin.commands import (
    ADMIN_AND_OPS_COMMANDS,
    HELP_TEXT,
    OPS_ONLY_COMMANDS,
    REST_ADMIN_COMMANDS,
)
from channels.telegram.rest_admin.menu import commands_for, help_text
from config.tgram_setting import TgramBotSettings

from .conftest import contact_update, message_update

pytestmark = pytest.mark.usefixtures("inbox_db")

SETTINGS = TgramBotSettings.for_bot(
    "rest_admin",
    {"tgram_rest_admin_bot_token": "123456:TEST-token", "tgram_rest_admin_webhook_secret": "abc"},
)
ADA = "447700900101"
HINT = "Send /demo for a quick practice order."


async def feed(bot, payload: dict):
    dp = build_rest_admin_dispatcher(SETTINGS)
    await dp.feed_update(bot, Update.model_validate(payload, context={"bot": bot}))


def names(commands) -> list[str]:
    return [c.command for c in commands]


def test_demo_is_in_the_default_menu_after_manage():
    default = names(REST_ADMIN_COMMANDS)
    assert default[:3] == ["start", "manage", "demo"]
    assert "/demo - Practice order" in HELP_TEXT


def test_demo_is_in_the_admin_and_ops_menu_with_sysadmin_after_manage():
    ops_and_admin = names(ADMIN_AND_OPS_COMMANDS)
    assert "demo" in ops_and_admin and ops_and_admin[2] == "sysadmin" and "channels" not in ops_and_admin


def test_demo_is_not_in_the_ops_only_menu():
    assert "demo" not in names(OPS_ONLY_COMMANDS)


def test_help_text_lists_demo_for_default_but_not_ops_only():
    assert "/demo" in help_text(None)
    from types import SimpleNamespace

    ops_only = SimpleNamespace(result="ok", sys_admin=True, restaurants=[])
    assert commands_for(ops_only) is OPS_ONLY_COMMANDS
    assert "/demo" not in help_text(ops_only)
    both = SimpleNamespace(result="ok", sys_admin=True, restaurants=[object()])
    assert "/demo" in help_text(both)


async def test_help_command_lists_demo(recording_bot):
    bot, session = recording_bot
    await feed(bot, message_update("/help"))
    assert "/demo" in session.sent_texts[0]


async def test_link_hint_after_a_fresh_link(recording_bot, invite_db, admin_db, ops_alerts):
    admin_db.add_admin(ADA, "ELAS")
    bot, session = recording_bot
    await feed(bot, contact_update(ADA))
    assert HINT in session.sent_texts[0] and "2 minutes" not in session.sent_texts[0]


async def test_link_hint_after_a_relink(recording_bot, invite_db, admin_db, ops_alerts):
    admin_db.add_admin(ADA)
    bot, session = recording_bot
    await feed(bot, contact_update(ADA, user_id=111, contact_user_id=111, username="old"))
    await feed(bot, contact_update(ADA, user_id=222, contact_user_id=222, username="new", update_id=4))
    assert "re-linked" in ops_alerts[0]
    assert HINT in session.sent_texts[-1]


async def test_no_link_hint_when_already_linked(recording_bot, invite_db, admin_db, ops_alerts):
    admin_db.add_admin(ADA)
    bot, session = recording_bot
    await feed(bot, contact_update(ADA))
    assert HINT in session.sent_texts[-1]
    await feed(bot, contact_update(ADA, update_id=4))
    assert "already linked" in session.sent_texts[-1] and HINT not in session.sent_texts[-1]


async def test_no_link_hint_for_a_refused_number(recording_bot, invite_db, admin_db, ops_alerts):
    bot, session = recording_bot
    await feed(bot, contact_update(ADA))
    assert HINT not in session.sent_texts[-1]


async def test_the_demo_router_is_included_before_the_fallback(recording_bot, monkeypatch):
    seen: list[str] = []

    async def demo_handler(message):
        seen.append(message.text)

    def fake_demo_router() -> Router:
        r = Router(name="fake_demo")
        r.message.register(demo_handler, Command("demo"))
        return r

    monkeypatch.setattr(rest_router, "build_demo_router", fake_demo_router)
    bot, session = recording_bot
    await feed(bot, message_update("/demo"))
    assert seen == ["/demo"]
    assert not any("I don't understand" in t for t in session.sent_texts)
