"""Ordelo WhatsApp rider-location ticket wrappers and peer wakeups.
  . SQL file: ordelo_datamodels/rider_location/ordelo_wa_rider_location.sql
  . prompt_claim() -> ordelo_wa_rider_location_prompt_claim(p_ticket)
  . unclaimed() -> ordelo_wa_rider_location_unclaimed()
  . process_prompt_ticket() claims once, then calls WaLocation.prompt_rider().
  . wake_rider_location() POSTs one ticket to the peer; wake_rider_locations() re-wakes all unclaimed tickets.
  Classes/Functions:
    . PromptClaim, prompt_claim, process_prompt_ticket, unclaimed
    . wake_rider_location, wake_rider_locations
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from uuid import UUID

import httpx

from config import client_ordelo_service, logger
from utils_common.ordelo_wa.app_url import get_ordelo_wa_app_url_async


@dataclass(frozen=True)
class PromptClaim:
    """One ordelo_wa_rider_location_prompt_claim result."""

    result: str
    request_id: UUID | None = None
    order_number: str | None = None
    dispatch_id: int | None = None
    rider_id: str | None = None


async def _rpc(name: str, args: dict) -> object:
    response = await asyncio.to_thread(lambda: client_ordelo_service.rpc(name, args).execute())
    return response.data


async def prompt_claim(ticket: UUID) -> PromptClaim:
    """Claim a queued chat prompt once through ordelo_wa_rider_location_prompt_claim."""
    data = await _rpc("ordelo_wa_rider_location_prompt_claim", {"p_ticket": str(ticket)})
    if not isinstance(data, dict) or "result" not in data:
        raise RuntimeError(f"unexpected ordelo_wa_rider_location_prompt_claim response: {data!r}")
    if data["result"] != "claimed":
        return PromptClaim(str(data["result"]))
    return PromptClaim(
        result="claimed",
        request_id=UUID(str(data["request_id"])),
        order_number=str(data["order_number"]),
        dispatch_id=int(data["dispatch_id"]),
        rider_id=str(data["rider_id"]),
    )


async def process_prompt_ticket(ticket: UUID) -> str:
    """Claim then prompt a rider; failures are contained for the background hook."""
    try:
        claim = await prompt_claim(ticket)
        if claim.result == "claimed":
            assert claim.request_id and claim.order_number and claim.dispatch_id is not None and claim.rider_id
            from ordelo.wa_location import WaLocation

            await WaLocation().prompt_rider(
                claim.request_id,
                order_number=claim.order_number,
                dispatch_id=claim.dispatch_id,
                rider_id=claim.rider_id,
                requested_by="ordelo_wa",
            )
        logger.info("ordelo wa rider location prompt ticket={} result={}", ticket, claim.result)
        return claim.result
    except Exception as exc:
        logger.exception(
            "ordelo wa rider location prompt ticket={} failed error_type={}",
            ticket,
            type(exc).__name__,
        )
        return "failed"


async def unclaimed() -> list[UUID]:
    """Return ticket ids supplied by ordelo_wa_rider_location_unclaimed."""
    data = await _rpc("ordelo_wa_rider_location_unclaimed", {})
    if not isinstance(data, list):
        raise RuntimeError(f"unexpected ordelo_wa_rider_location_unclaimed response: {data!r}")
    return [UUID(str(row["request_id"])) for row in data if isinstance(row, dict) and row.get("request_id")]


async def wake_rider_location(ticket: UUID) -> None:
    """POST an fulfilled ticket to the peer's one-time rider-location wake route."""
    base = await get_ordelo_wa_app_url_async(client=client_ordelo_service)
    async with httpx.AsyncClient(timeout=httpx.Timeout(5.0)) as client:
        response = await client.post(
            f"{base}/rider-location-wake",
            headers={"X-Ordelo-Location": str(ticket)},
            json={},
        )
        response.raise_for_status()


async def wake_rider_locations() -> int:
    """Re-wake every recently fulfilled, unclaimed chat ticket; continue after individual failures."""
    tickets = await unclaimed()
    woken = 0
    for ticket in tickets:
        try:
            await wake_rider_location(ticket)
            woken += 1
        except Exception as exc:
            logger.warning(
                "ordelo wa rider location wake ticket={} failed error_type={}",
                ticket,
                type(exc).__name__,
            )
    return woken
