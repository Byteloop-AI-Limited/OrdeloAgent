"""Restaurant-facing customer disclosure.

Database objects (ordelo_datamodels/restaurant_admin/restaurant_customer_disclosure.sql):
  . restaurant_customer_disclosure(): calls restaurant_customer_disclosure RPC.
(end of database objects)
"""

import asyncio
from dataclasses import dataclass
from typing import Literal

from config import client_ordelo_service, logger


@dataclass(frozen=True)
class CustomerDisclosure:
    customer_owner: Literal["restaurant", "ordelo"] = "ordelo"
    customer_label: str | None = None
    outward_postcode: str | None = None
    address: str | None = None
    phone: str | None = None
    location_url_allowed: bool = False
    notes: str | None = None
    ordelo_rider_line: bool = False


async def restaurant_customer_disclosure(order_number: str) -> CustomerDisclosure:
    """Fetch the restaurant-safe projection; failure never exposes customer data."""
    try:
        response = await asyncio.to_thread(
            lambda: client_ordelo_service.rpc(
                "restaurant_customer_disclosure",
                {"p_order_number": order_number},
            ).execute()
        )
        data = response.data
        if not isinstance(data, dict):
            raise ValueError("disclosure RPC did not return an object")
        owner = data.get("customer_owner")
        if owner not in ("restaurant", "ordelo"):
            raise ValueError("disclosure RPC returned an invalid owner")

        def optional_text(key: str) -> str | None:
            value = data.get(key)
            if value is not None and not isinstance(value, str):
                raise ValueError(f"invalid disclosure field: {key}")
            return value

        location_allowed = data.get("location_url_allowed")
        rider_line = data.get("ordelo_rider_line")
        if not isinstance(location_allowed, bool) or not isinstance(rider_line, bool):
            raise ValueError("disclosure RPC returned invalid boolean fields")

        label = optional_text("customer_label")
        postcode = optional_text("outward_postcode")
        notes = optional_text("notes")

        if owner == "ordelo":
            # Do not trust inconsistent sensitive fields in an Ordelo projection.
            return CustomerDisclosure(
                customer_label=label,
                outward_postcode=postcode,
                notes=notes,
                ordelo_rider_line=rider_line,
            )

        return CustomerDisclosure(
            customer_owner="restaurant",
            customer_label=label,
            outward_postcode=postcode,
            address=optional_text("address"),
            phone=optional_text("phone"),
            location_url_allowed=location_allowed,
            notes=notes,
            ordelo_rider_line=rider_line,
        )
    except Exception:
        logger.exception("Customer disclosure lookup failed for order {}", order_number)
        return CustomerDisclosure()
