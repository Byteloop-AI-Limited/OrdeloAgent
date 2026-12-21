"""Read-only customer order view: a thin adapter over the SQL order_progress() projection (ADR 0020, P4).
    . order_progress(n) owns every progress fact (display_status, payment, cancel_reason, pickup_time,
      confirmation, timeline); this module copies only those page keys (never milestone or timing).
    . Python keeps the access-level parts (ADR 0005, 0009, 0016, 0017): restaurant contact, support,
      page_path, and the recovered/full block (address, items, charges, notes, rider first name).
    . The handover code is full-only and needs the current assignment (summary 'assigned' and dispatch
      assigned/pickedup), the same rule as ordelo_wa_handover_claim.
    . Redact before returning; authorization belongs to the caller.
  Functions/Constants
    . DETAIL_LEVELS
    . get_view

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . order_progress (function, ordelo_datamodels/notifications/order_progress.sql): calls (SQL)
  . delivery_dispatch (table, ordelo_datamodels/dispatch/delivery_dispatch.sql): reads (SQL)
  . delivery_summary (table, ordelo_datamodels/delivery/delivery_summary.sql): named in code (passed to a query helper)
  . food_order (table, restaurant-agents): reads (SQL)
  . order_item (table, restaurant-agents): reads (SQL)
  . restaurant_master (table, ordelo_datamodels/core/restaurant_master.sql): reads (SQL)
  . rider_master (table, ordelo_datamodels/core/rider_master.sql): reads (SQL)
  . takeaway_summary (table, ordelo_datamodels/takeaway/takeaway_summary.sql): named in code (passed to a query helper)
  . web_order_request (table, ordelo_datamodels/ordering/web_order_request.sql): reads (SQL)
(end of database objects)
"""

from urllib.parse import quote
from utils_common.payment_ms.return_urls import wa_chat_url
from .common import RESTAURANTS, WebError, one, query

DETAIL_LEVELS = ("full", "recovered", "status_only")


async def get_view(order_number, detail_level="full"):
    """Assemble a read-only customer DTO for a registered web or WhatsApp order.

    Copy the page keys of order_progress() and add the detail-level, contact and access fields.
    Full and recovered grants add address/items/charges; only full carries the
    handover code at appropriate stages. Expose only the rider's first
    name. Raise not_found for absent orders or unknown registry refs.
    Authorization belongs to the caller; separate reads are not one DB snapshot.
    """
    if detail_level not in DETAIL_LEVELS:
        raise ValueError("Unknown order detail level")
    food = await one(
        "SELECT * FROM food_order WHERE order_number=%s AND origin_channel IN ('web','whatsapp')",
        (order_number,),
    )
    if not food:
        raise WebError("not_found", 404)
    rest_ref = order_number.split("-")[0]
    registry = RESTAURANTS.get(rest_ref)
    if not registry:
        raise WebError("not_found", 404)
    restaurant = await one(
        "SELECT * FROM restaurant_master WHERE rest_ref=%s", (rest_ref,)
    )
    summary = (
        await one(
            "SELECT * FROM "
            + (
                "delivery_summary"
                if food["action"] == "delivery"
                else "takeaway_summary"
            )
            + " WHERE order_number=%s",
            (order_number,),
        )
        or {}
    )
    dispatch = (
        await one(
            "SELECT * FROM delivery_dispatch WHERE order_number=%s AND status IN ('assigned','pickedup','completed','failed') ORDER BY dispatch_id DESC LIMIT 1",
            (order_number,),
        )
        or {}
    )
    row = await one("SELECT public.order_progress(%s) AS progress", (order_number,))
    projection = row and row.get("progress")
    if not projection:
        raise WebError("not_found", 404)
    status = projection["display_status"]
    address = ", ".join(
        str(restaurant[k])
        for k in ("house_number", "building_name", "street_name", "city", "postcode")
        if restaurant.get(k)
        and str(restaurant[k]).strip().lower()
        not in {"dummy", "test", "n/a", "unknown"}
    )
    view = {key: projection[key] for key in (
        "order_number", "origin_channel", "mode", "display_status", "last_event_id",
        "updated_at", "placed_at", "payment", "timeline", "cancel_reason", "pickup_time", "confirmation"
    ) if key in projection}
    view.update({
        "detail_level": detail_level,
        "restaurant": {
            "rest_ref": rest_ref, "name": restaurant["rest_name"], "phone": registry["phone"],
            "address": address,
            "map_url": "https://www.google.com/maps/search/?api=1&query=" + quote(address),
        },
        "support": {"call_restaurant": "tel:" + registry["phone"], "whatsapp_available": False},
        "page_path": f"/town/{registry['town']}/orders/{order_number}",
    })
    if food["origin_channel"] == "whatsapp":
        wa_url = wa_chat_url(rest_ref)
        view["support"]["whatsapp_available"] = bool(wa_url)
        if wa_url:
            view["support"]["whatsapp_url"] = wa_url
    if detail_level in ("full", "recovered"):
        request = (
            await one(
                "SELECT address FROM web_order_request WHERE order_number=%s",
                (order_number,),
            )
            if food["origin_channel"] == "web"
            else None
        ) or {}
        snapshot = request.get("address") or {}
        if food["action"] == "delivery":
            view["delivery"] = {
                "address": summary.get("customer_address")
                or snapshot.get("display", ""),
                "instructions": snapshot.get("instructions"),
            }
            # display_status alone is not proof of the current assignment (e.g. after a redispatch); the code needs
            # it explicitly (same rule as ordelo_wa_handover_claim).
            if (
                detail_level == "full"
                and status in ("rider_assigned", "on_its_way")
                and summary.get("status") == "assigned"
                and dispatch.get("status") in ("assigned", "pickedup")
                and summary.get("cust_confirmation_code") is not None
            ):
                view["delivery"]["customer_code"] = str(
                    summary["cust_confirmation_code"]
                )
            if dispatch.get("rider_id"):
                rider = await one(
                    "SELECT rider_name FROM rider_master WHERE rider_id=%s",
                    (dispatch["rider_id"],),
                )
                if rider and rider.get("rider_name"):
                    view["delivery"]["rider_first_name"] = rider["rider_name"].split()[
                        0
                    ]
        items = await query(
            "SELECT product_name,quantity,price,modifications FROM order_item WHERE order_id=%s",
            (food["order_id"],),
        )
        view["items"] = [
            {
                "name": i["product_name"],
                "quantity": i["quantity"],
                "price": i["price"],
                "modifications": i.get("modifications") or [],
            }
            for i in items
        ]
        view["charges"] = {
            "items_total": food["total_price"],
            "discount": 0,
            "service_charge": food.get("service_charge") or 0,
            "delivery_fee": food.get("delivery_fee") or 0,
            "small_order_fee": food.get("small_order_fee") or 0,
            "total": food.get("final_order_value")
            if food.get("final_order_value") is not None
            else food["total_price"],
        }
        view["notes"] = food.get("notes")
    return view
