"""Print page of a kitchen receipt: the signed link behind the 🖨 Print button, and what goes on the paper.
    . The button is a plain URL button. It opens GET /telegram/rest-admin/receipts/{order_type}/{order_number}/print
      (watomation/routers/telegram_receipt_print.py) in the till's browser, which prints on the till's own printer.
    . The link is a bearer credential: HMAC over the order and expiry, keyed from the bot token (the scheme Telegram uses
      for Mini App initData), so it needs no extra secret and no database row. Rotating the token ends every old link.
    . The paper never carries the customer's address or phone, like the receipt the Raspberry Pi service prints.
    . Pure: no I/O.
  Classes/Functions:
    . PrintLinks
    . paper
"""

import hashlib
import hmac
import time
from datetime import datetime
from urllib.parse import quote

from config.tgram_setting import TgramBotSettings
from utils_common.tz_utils import UK_TZ, fmt_uk_time

from ..order_cards.model import OrderRef
from .model import Receipt, _money, _qty

LINK_TTL_SECS = 24 * 60 * 60


class PrintLinks:
    def __init__(self, base_url: str, bot_token: str):
        self._base_url = base_url
        self._key = hmac.new(b"ReceiptPrint", bot_token.encode(), hashlib.sha256).digest()

    @classmethod
    def for_bot(cls, settings: TgramBotSettings) -> "PrintLinks":
        return cls(settings.webhook_base_url, settings.bot_token.get_secret_value())

    def _signature(self, order: OrderRef, expires: int) -> str:
        message = f"{order.order_type}\n{order.order_number}\n{expires}"
        return hmac.new(self._key, message.encode(), hashlib.sha256).hexdigest()

    def url(self, order: OrderRef) -> str | None:
        """The print link, or None without a public https base URL: Telegram would reject the whole message."""
        if not self._base_url.startswith("https://"):
            return None
        expires = int(time.time()) + LINK_TTL_SECS
        return (
            f"{self._base_url}/telegram/rest-admin/receipts/{order.order_type}/{quote(order.order_number, safe='')}/print"
            f"?exp={expires}&sig={self._signature(order, expires)}"
        )

    def is_valid(self, order: OrderRef, expires: int, signature: str) -> bool:
        return expires > time.time() and hmac.compare_digest(signature.encode(), self._signature(order, expires).encode())


def paper(receipt: Receipt) -> dict:
    """The values templates/receipt_print.html shows. Every item and the full notes: paper has no length limit."""
    f = receipt.facts
    delivery = f.order_type == "delivery"
    return {
        "restaurant": f.rest_name,
        "order_number": f.order_number,
        "code": f.rest_code,
        "kind": "Delivery" if delivery else "Collection",
        "time_label": "Pickup" if delivery else "Collection",
        "time": fmt_uk_time(f.pickup_at) if f.pickup_at else "—",
        "items": [{"qty": _qty(i.qty), "name": i.name, "total": _money(i.line_total), "mods": i.mods} for i in f.items],
        "small_order_fee": _money(f.small_order_fee) if f.small_order_fee else None,
        "total": _money(f.total),
        "pay_at_restaurant": f.pay_at_restaurant,
        "notes": (f.notes or "").strip(),
        "printed_at": datetime.now(UK_TZ).strftime("%d %b %Y %H:%M"),
    }
