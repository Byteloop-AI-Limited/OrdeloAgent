"""Resolve TEST3100 delivery audiences without changing payment snapshots.

Order markers are looked up by order number. Test offers can go to riders
whose configured town is dummy. Reads fail closed and are refreshed at send time.

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . rider_master (table, ordelo_datamodels/core/rider_master.sql): reads the configured rider town
  . order_has_test_item (function, ordelo_datamodels/ordering/order_has_test_item.sql): calls, calls (name passed to a helper)
(end of database objects)
"""

import asyncio

from config import client_ordelo, logger


async def order_has_test_item(order_number: str) -> bool:
    """Return the scoped database classification; unknown orders are errors."""
    response = await asyncio.to_thread(
        lambda: client_ordelo.rpc(
            "order_has_test_item", {"p_order_number": order_number}
        ).execute()
    )
    if not isinstance(response.data, bool):
        raise ValueError(f"Dispatch order classification unavailable: {order_number}")
    return response.data


async def read_dummy_riders() -> frozenset[str]:
    """Read the current rider IDs for the dummy town."""
    response = await asyncio.to_thread(
        lambda: client_ordelo.table("rider_master").select("rider_id")
        .filter("town", "ilike", "dummy").execute()
    )
    return frozenset(row["rider_id"] for row in response.data or [])


async def rider_dispatch_allowed(order_number: str, rider_id: str) -> bool:
    """Fresh send-time town check for test orders."""
    try:
        if not await order_has_test_item(order_number):
            return True
        allowed = rider_id in await read_dummy_riders()
        if not allowed:
            logger.info("dispatch suppressed order={} reason=test_order_rider_outside_dummy", order_number)
        return allowed
    except Exception:
        # Do not log an upstream exception body: it can contain customer data.
        logger.error("dispatch suppressed order={} reason=classification_unavailable", order_number)
        return False
