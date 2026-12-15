"""Kitchen receipt design review. Run from the project root with --send 1 2 3 4 5 6."""

import argparse
import asyncio
import zlib
from pathlib import Path

from aiogram.methods import TelegramMethod
from aiogram.types import Message

# Same destination and restaurant bot as tgram_scratchpad.py, without running its cells.
CHAT_ID = 7279908526
ITEMS = "2 × Chicken wrap\n1 × Large fries\n1 × Lemonade"
BASIC = {
    1: (
        "<b>🛵 Sam picked up DEMO-0001</b>\n"
        "11:20 AM · On the way to the customer\n\n"
        "You accepted at 11:02 AM. Sam collected on time.\n"
        "<i>Ready wasn’t marked.</i>\n\n"
        f"<blockquote expandable>Kitchen receipt · Delivery\n{ITEMS}\n"
        "Scheduled pickup · 11:20 AM\nPickup code · 8124</blockquote>"
    ),
    2: (
        "<b>Kitchen receipt</b>  /  <code>DEMO-0001</code>\n"
        "Delivery · Pickup scheduled for 11:20 AM\n\n"
        "✓  11:02   You accepted\n"
        "┊  <i>Ready wasn’t marked</i>\n"
        "●  <b>11:20   Sam picked up</b>\n"
        "┊\n"
        "○  Delivery pending\n\n"
        f"<blockquote expandable>Order details · 4 items\n{ITEMS}\nPickup code · 8124</blockquote>"
    ),
    3: (
        "<b>DEMO-0001   /   DELIVERY</b>\n"
        "<pre>KITCHEN RECEIPT\n"
        "────────────────────────\n"
        "ACCEPTED    You    11:02\n"
        "DUE                11:20\n"
        "READY         Not marked\n"
        "────────────────────────\n"
        "2  Chicken wrap\n1  Large fries\n1  Lemonade\n"
        "CODE                8124</pre>\n"
        "<b>OUT FOR DELIVERY</b>\nSam collected at 11:20 AM"
    ),
}

# Inline HTML only. Telegram supplies the disclosure interaction and automatic height.
ROUTE = """
<style>
body{background:#102f2c;color:#f4fff9}
.top,.ends{display:flex;justify-content:space-between;color:#a7d4c6;font-size:12px}
.title{font-size:27px;font-weight:bold;margin:15px 0 4px}
.road{display:flex;align-items:center;margin:14px 0 3px;color:#a2f5b2}
.past{height:4px;background:#a2f5b2;flex:3}
.ahead{border-top:2px dashed #78a49b;flex:2}
.bike{font-size:26px;padding:0 5px}
summary{color:#a2f5b2}
</style>
<div class="top"><b>KITCHEN RECEIPT</b> DEMO-0001</div>
<div class="title">Out for delivery</div>
Sam picked up at <b>11:20 AM</b>
<div class="road">●<div class="past"></div><span class="bike">🛵</span>
<div class="ahead"></div>○</div>
<div class="ends"><span>Kitchen</span><span>Customer</span></div>
"""

TICKET = """
<style>
body{background:#fff3d9;color:#34271e;font-family:monospace}
.serial{letter-spacing:1px;font-size:12px;text-align:center}
.time{font-size:37px;font-weight:bold;text-align:center;margin-top:6px}
.stamp{text-align:center;color:#9c391a;font-weight:bold;letter-spacing:2px}
.stub{border-top:2px dashed #bd9873;margin:14px 0 8px;padding-top:8px}
.row{display:flex;justify-content:space-between;gap:8px;margin-top:4px}
summary{color:#923519}
</style>
<div class="serial">KITCHEN RECEIPT • DEMO-0001</div>
<div class="time">11:20 AM</div>
<div class="stamp">PICKED UP</div>
<div class="stub">
<div class="row">Rider <b>Sam</b></div>
<div class="row">Delivery <b>In transit</b></div>
<div class="row">Pickup <b>On time</b></div>
</div>
"""

TIMELINE = """
<style>
body{background:#201c33;color:#faf7ff}
.eyebrow{color:#c7b9f9;font-size:13px}
.heading{font-weight:bold;font-size:22px;margin:3px 0 17px}
.event{display:flex;gap:12px;align-items:baseline;font-size:14px}
.time{width:42px;flex-shrink:0;color:#c7b9f9}
.step{border-left:2px solid #72609c;padding:0 0 16px 14px}
.now{color:#88eedc;font-size:18px;font-weight:bold;border-color:#88eedc}
.last{color:#c6bfd8;padding:0 0 0 16px}
summary{color:#c7b9f9}
</style>
<div class="eyebrow">Kitchen receipt · Delivery</div>
<div class="heading">DEMO-0001</div>
<div class="event"><div class="time">11:02</div><div class="step">You accepted</div></div>
<div class="event"><div class="time">—</div><div class="step">Ready wasn’t marked</div></div>
<div class="event"><div class="time">11:20</div><div class="step now">Sam picked up</div></div>
<div class="event"><div class="time">Next</div><div class="last">Delivery to customer</div></div>
"""
WIDGETS = {4: ROUTE, 5: TICKET, 6: TIMELINE}


def widget_html(number: int) -> str:
    history = "" if number == 6 else "You accepted at 11:02 AM<br>Ready wasn’t marked<br>"
    items = ITEMS.replace("\n", "<br>")
    return f"""<!doctype html>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{{margin:16px;font:15px/1.4 system-ui,sans-serif}}
details{{margin-top:16px;font-size:14px;line-height:1.5}}
summary{{font-weight:bold;padding:5px 0}}
</style>
{WIDGETS[number]}
<details><summary>Order details · 4 items</summary>
{items}<br><br>{history}Scheduled pickup · 11:20 AM<br>Pickup code · 8124
</details>"""


class SendWidget(TelegramMethod[Message]):
    """Bot API sendWidget for the project's pinned aiogram 3.31."""

    __returning__ = Message
    __api_method__ = "sendWidget"
    chat_id: int
    html: str
    caption: str
    protect_content: bool = True
    disable_notification: bool = True


async def send(numbers: list[int]) -> None:
    from config import rest_admin_bot as bot

    async with bot:
        me = await bot.get_me()
        if me.username.lower() != "ordelorestaurantbot":
            raise RuntimeError("Unexpected restaurant bot")
        for number in numbers:
            if number in BASIC:
                text = f"{BASIC[number]}\n\n<i>Demo · Basic {number}</i>"
                message = await bot.send_message(CHAT_ID, text, parse_mode="HTML", disable_notification=True)
            else:
                message = await bot(SendWidget(
                    chat_id=CHAT_ID, html=widget_html(number), caption=f"Demo · HTML widget {number}",
                ))
            print(number, message.message_id, message.chat.id, message.content_type,
                  "widget" if getattr(message, "widget", None) else "text", flush=True)
            await asyncio.sleep(1.1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", type=Path, help="Write standalone widgets to this directory")
    parser.add_argument("--send", nargs="+", type=int, choices=range(1, 7))
    args = parser.parse_args()
    for option in WIDGETS:
        data = widget_html(option).encode()
        compressed = zlib.compress(data, 9)
        print(option, len(data), len(compressed))
        if len(data) > 32768 or len(compressed) > 4096:
            parser.error(f"Widget {option} exceeds Telegram limits")
        if args.preview:
            args.preview.mkdir(parents=True, exist_ok=True)
            (args.preview / f"widget-{option}.html").write_bytes(data)
    if args.send:
        asyncio.run(send(list(dict.fromkeys(args.send))))
