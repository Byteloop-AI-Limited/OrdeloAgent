"""
Print page for a Telegram kitchen receipt (thin route; logic lives in channels/telegram/rest_admin/receipts).
    . GET /telegram/rest-admin/receipts/{order_type}/{order_number}/print?exp=&sig=, opened by the receipt's 🖨 Print button
    . The page opens the browser's print window, so it prints on whatever printer that till has installed
    . The signed link is the only credential. A bad or expired link and a vanished order get the same 404 page
    . Reads the order fresh from the database (t_receipt_snapshot through Receipts.printable); changes nothing
"""

from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from loguru import logger

from channels.telegram.rest_admin.order_cards import OrderRef
from channels.telegram.rest_admin.receipts.printing import paper
from config.tgram_setting import REST_ADMIN_BOT_KEY
from watomation.routers.web_hooks import PRIVATE

router = APIRouter(tags=["telegram"])
templates = Jinja2Templates(directory="watomation/routers/templates")

EXPIRED = "This print link has expired, or the order is no longer available."
TRY_AGAIN = "The receipt could not be loaded. Please reload this page in a minute."


@router.get(
    "/telegram/rest-admin/receipts/{order_type}/{order_number}/print",
    include_in_schema=False,
    response_class=HTMLResponse,
)
async def print_receipt(
    request: Request, order_type: Literal["delivery", "takeaway"], order_number: str, exp: int = 0, sig: str = ""
):
    def page(status_code: int = 200, **context):
        return templates.TemplateResponse(
            request, "receipt_print.html", context, status_code=status_code, headers=PRIVATE
        )

    tg = getattr(request.app.state, "telegram_bots", {}).get(REST_ADMIN_BOT_KEY)
    if tg is None or tg.receipts is None:
        return page(503, problem=TRY_AGAIN)
    try:
        receipt = await tg.receipts.printable(OrderRef(order_number, order_type), exp, sig)
    except Exception:
        logger.exception(f"telegram[{tg.key}]: print page for {order_number} failed")
        return page(503, problem=TRY_AGAIN)
    if receipt is None:
        return page(404, problem=EXPIRED)
    return page(paper=paper(receipt))
