"""Restaurant-admin bot command menu (published by notebooks/telegram/tgram_setup_bot.py) and shared pending-link texts."""

from html import escape

from aiogram.types import BotCommand

ADMIN_CHANNELS_ENABLED = False

_LINK_AND_MANAGE_COMMANDS = [
    BotCommand(command="start", description="Link this chat: share your phone number"),
    BotCommand(command="manage", description="Open your restaurant dashboard (orders, reports)"),
]
if ADMIN_CHANNELS_ENABLED:
    _LINK_AND_MANAGE_COMMANDS.insert(1, BotCommand(command="channels", description="Choose Telegram, WhatsApp or both for alerts"))

_OTHER_ADMIN_COMMANDS = [
    BotCommand(command="demo", description="Practice order"),
    BotCommand(command="off", description="Pause new order alerts here for a while"),
    BotCommand(command="on", description="Turn order alerts back on"),
    BotCommand(command="help", description="What this bot can do"),
    BotCommand(command="whoami", description="Show your Telegram ids and link status"),
]
REST_ADMIN_COMMANDS = [*_LINK_AND_MANAGE_COMMANDS, *_OTHER_ADMIN_COMMANDS]

HELP_TEXT = "<b>Ordelo restaurant bot</b>\n" + "\n".join(
    f"/{c.command} - {c.description}" for c in REST_ADMIN_COMMANDS
)

# ---- capability menus (channels/telegram/rest_admin/menu.py) --------------------------------------------------------
# The published default above never lists /sysadmin. An overwatch member's private chat gets a per-chat override
# (BotCommandScopeChat): admins who are also overwatch see the default plus /sysadmin; overwatch members who admin no
# restaurant see only what they can use. Menus are guidance, not authority: every handler re-checks (ADR 0013 Am. 2).
SYSADMIN_COMMAND = BotCommand(command="sysadmin", description="Open the Ordelo system dashboard (operations)")
ADMIN_AND_OPS_COMMANDS = [*_LINK_AND_MANAGE_COMMANDS, SYSADMIN_COMMAND, *_OTHER_ADMIN_COMMANDS]
OPS_ONLY_COMMANDS: list[BotCommand] = [
    REST_ADMIN_COMMANDS[0],
    SYSADMIN_COMMAND,
    *(c for c in REST_ADMIN_COMMANDS if c.command in ("help", "whoami")),
]


# ---- pending memberships (t_admin_link / t_admin_profile 'pending') --------------------------------------------------
# A member of a restaurant whose mode puts the other list in force links anyway. A regular admin of a restaurant in
# test (role admin) can open its dashboard now and gets order alerts when it goes live. A tester of a live restaurant
# (role tester) gets test orders only while it is in test; that is routine, so it is shown only when there is nothing
# else to say. Shared by router.py, manage.py and channels.py.
def _names(restaurants) -> str:
    return "\n".join(f"• {escape(r.rest_name)} ({escape(r.rest_ref)})" for r in restaurants)


def pending_text(pending) -> str:
    """Lines naming restaurants this admin manages that are in test mode, or "" when there are none."""
    admin = [r for r in pending if getattr(r, "role", "admin") != "tester"]
    if not admin:
        return ""
    return (f"In test mode for now:\n{_names(admin)}\n"
            "Order alerts start when the restaurant goes live. Send /manage to open its dashboard now.")


def pending_linked_text(pending, again: bool) -> str:
    head = "✅ You're already linked." if again else "✅ You're linked."
    text = pending_text(pending)
    if not text and pending:
        text = f"Tester for:\n{_names(pending)}\nTest order alerts come here while a restaurant is in test mode."
    return f"{head}\n{text}" if text else head
