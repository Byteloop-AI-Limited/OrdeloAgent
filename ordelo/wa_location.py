"""Durable on-demand rider location orchestration for rider-location requests and delivery.

The rider answers on the channel of their job: WhatsApp's "Share current location" (watomation/on_wa_location_handler.py)
or the rider bot's button (channels/telegram/rider/location.py). Both arrive here as a receipt with its source
('whatsapp_current' | 'telegram_current'); requesters always see the two-value wire vocabulary (wire_source).

This module calls wa_location_demand for the atomic requester, freshness and
cooldown decision; it persists observations, prompts the rider, and routes
fulfilled requests. HTTP and PyWa adapters remain deliberately thin.
  Functions/Classes:
    . WaLocation, WaLocation.request, WaLocation.prompt_rider
    . WaLocation.route_fulfilled_request, WaLocation.receive_current_location
    . WaLocation.record_prompt_sent, WaLocation.mark_prompt_failed
    . WaLocationNotFound, WaLocationForbidden, WaLocationConflict

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . delivery_detail (table, ordelo_datamodels/delivery/delivery_detail.sql): reads (SQL)
  . delivery_dispatch (table, ordelo_datamodels/dispatch/delivery_dispatch.sql): reads (SQL)
  . delivery_inflight (table, ordelo_datamodels/dispatch/delivery_inflight.sql): reads (SQL)
  . delivery_summary (table, ordelo_datamodels/delivery/delivery_summary.sql): reads (SQL)
  . restaurant_master (table, ordelo_datamodels/core/restaurant_master.sql): reads (SQL)
  . wa_location_observation (table, ordelo_datamodels/rider_location/wa_location.sql): reads (SQL), writes (SQL)
  . wa_location_request (table, ordelo_datamodels/rider_location/wa_location.sql): reads (SQL), writes (SQL)
(end of database objects)
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from psycopg.rows import dict_row

from config import logger, pg_settings
from ordelo_datamodels.wa_location_pymodels import (
    RestaurantConfirmationObservation,
    WaLocationCallbackPayload,
    WaLocationDemand,
    WaLocationRequestOutcome,
    WhatsAppLocationReceipt,
    wire_source,
)

class WaLocationError(Exception):
    """Base class for deterministic WaLocation failures."""


class WaLocationNotFound(WaLocationError):
    code = "active_dispatch_not_found"

    def __init__(self) -> None:
        super().__init__(self.code)


class WaLocationForbidden(WaLocationError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class WaLocationConflict(WaLocationError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class WaLocationCallbackDeliveryFailed(WaLocationError):
    code = "callback_delivery_failed"

    def __init__(self) -> None:
        super().__init__(self.code)


@dataclass(frozen=True, slots=True)
class _DeliveryContext:
    order_number: str
    customer_id: str
    dispatch_id: int
    rider_id: str
    dispatch_status: str
    admins: list[str]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class WaLocation:
    """Ordelo-owned durable implementation of the WaLocation public interface."""

    def __init__(self, *, wa_client: Any = None) -> None:
        # Optional since R3: prompts go through the dispatch's RiderMessenger; a client given here is used on the
        # WhatsApp side (callers and tests that hold their own pywa client).
        self._wa_client = wa_client

    async def request(
        self,
        demand: WaLocationDemand,
        *,
        schedule: Callable[..., None] | None = None,
    ) -> WaLocationRequestOutcome:
        """Validate demand, persist it, route fresh data, or prompt one rider.

        ``schedule`` (e.g. FastAPI's ``BackgroundTasks.add_task``) defers the
        rider prompt so the caller gets an immediate response. When omitted,
        the prompt is awaited inline (used by tests and direct callers).
        """

        self._validate_rest_ref(demand)
        await self._validate_public_callback_url(demand.callback_url)
        pool = await pg_settings.get_pool()
        async with pool.connection() as conn:
            async with conn.transaction():
                async with conn.cursor(row_factory=dict_row) as cur:
                    await cur.execute(
                        "SELECT wa_location_demand(%s, %s, %s, %s, %s) AS decision",
                        (
                            demand.location_requested_by,
                            demand.requester_id,
                            demand.order_number,
                            demand.idempotency_key,
                            demand.callback_url,
                        ),
                    )
                    row = await cur.fetchone()

        decision = (row or {}).get("decision")
        if not isinstance(decision, dict):
            raise RuntimeError(f"unexpected wa_location_demand response: {decision!r}")
        result = decision.get("result")
        if result == "not_found":
            raise WaLocationNotFound()
        if result == "forbidden":
            raise WaLocationForbidden(str(decision["code"]))
        if result == "conflict":
            raise WaLocationConflict(str(decision["code"]))
        request_id = UUID(str(decision["request_id"]))
        if result == "replay":
            return WaLocationRequestOutcome(
                request_id=request_id,
                status="location_available" if decision["status"] in {"fulfilled", "delivered"} else "waiting_for_rider",
            )
        if result == "pin":
            route_status = await self.route_fulfilled_request(request_id)
            if route_status == "expired":
                raise WaLocationConflict("delivery_not_inflight")
            if route_status != "delivered":
                raise WaLocationCallbackDeliveryFailed()
            return WaLocationRequestOutcome(
                request_id=request_id, status="location_available", source=wire_source(str(decision["source"]))
            )
        if result == "waiting":
            return WaLocationRequestOutcome(
                request_id=request_id, status="waiting_for_rider"
            )
        if result == "limit_reached":
            logger.error("wa_location_demand returned limit_reached for public requester={}", demand.location_requested_by)
            return WaLocationRequestOutcome(request_id=request_id, status="waiting_for_rider")
        if result != "prompt":
            raise RuntimeError(f"unexpected wa_location_demand result: {result!r}")
        context = _DeliveryContext(
            order_number=demand.order_number,
            customer_id="",
            dispatch_id=int(decision["dispatch_id"]),
            rider_id=str(decision["rider_id"]),
            dispatch_status="",
            admins=[],
        )
        if not await self._exact_inflight_assignment_exists(context):
            await self._expire(request_id, "delivery_not_inflight")
            raise WaLocationConflict("delivery_not_inflight")

        if schedule is not None:
            schedule(
                self.prompt_rider,
                request_id,
                order_number=context.order_number,
                dispatch_id=context.dispatch_id,
                rider_id=context.rider_id,
                requested_by=demand.location_requested_by,
            )
        else:
            await self.prompt_rider(
                request_id,
                order_number=context.order_number,
                dispatch_id=context.dispatch_id,
                rider_id=context.rider_id,
                requested_by=demand.location_requested_by,
            )

        return WaLocationRequestOutcome(request_id=request_id, status="waiting_for_rider")

    async def prompt_rider(
        self,
        request_id: UUID,
        *,
        order_number: str,
        dispatch_id: int,
        rider_id: str,
        requested_by: str,
    ) -> None:
        """Prompt one exact inflight rider after a one-time request claim."""
        context = _DeliveryContext(
            order_number=order_number,
            customer_id="",
            dispatch_id=dispatch_id,
            rider_id=rider_id,
            dispatch_status="",
            admins=[],
        )
        await self._prompt_rider_via_agent(request_id, context, requested_by)

    async def _prompt_rider_via_agent(
        self, request_id: UUID, context: _DeliveryContext, requested_by: str
    ) -> None:
        """Ask the rider agent to send the location prompt, keeping the thread coherent.

        Falls back to a direct WhatsApp send when the rider has no active
        agent thread, and self-contains all failures since this may run
        detached from any HTTP caller (as a background task).
        """
        agent_invoked = False
        try:
            from ordelo.agents.agent_runner import (
                clear_wa_location_request,
                resolve_rider_thread,
                run_rider_agent_w_custom_msg,
            )

            if not await resolve_rider_thread(context.rider_id, dispatch_id=context.dispatch_id, touch=False):
                from ordelo.rider_messaging import for_dispatch

                messenger = await for_dispatch(
                    context.dispatch_id, rider_id=context.rider_id, wa_client=self._wa_client
                )
                prompt_ref = await messenger.request_location(
                    "Please share your current location so we can update the "
                    "person waiting for your delivery."
                )
                await self.record_prompt_sent(request_id, prompt_ref)
                return

            agent_invoked = True

            requester = (
                "customer"
                if requested_by in {"customer", "ordelo_wa"}
                else "restaurant"
            )
            await run_rider_agent_w_custom_msg(
                recipient=context.rider_id,
                dispatch_id=context.dispatch_id,
                system_msg=(
                    f"Rider's location requested by the {requester}. "
                    "Call `request_rider_current_location`."
                ),
                state_update_dict={"wa_location_request_id": str(request_id)},
            )

            # If the tool itself already failed and recorded a reason (e.g. the
            # WhatsApp send raised), the request is already 'failed' and its
            # wa_location_request_id was cleared -- the forced retry below
            # cannot fire (agent_node's deterministic branch requires both
            # force_wa_location_prompt and wa_location_request_id), so skip it
            # rather than run a no-op turn and overwrite the real failure reason.
            if (
                await self._prompt_message_id(request_id) is None
                and await self._request_status(request_id) != "failed"
            ):
                await run_rider_agent_w_custom_msg(
                    recipient=context.rider_id,
                    dispatch_id=context.dispatch_id,
                    system_msg="Location prompt was not sent; send it now.",
                    state_update_dict={"force_wa_location_prompt": True},
                )

            if (
                await self._prompt_message_id(request_id) is None
                and await self._request_status(request_id) != "failed"
            ):
                logger.error(
                    "Rider agent did not send the location prompt for request_id={}",
                    request_id,
                )
                await self.mark_prompt_failed(request_id, "prompt_not_sent")
                await clear_wa_location_request(context.rider_id, dispatch_id=context.dispatch_id)
        except Exception as exc:
            logger.exception(
                "Failed to prompt rider via agent for request_id={} error={}",
                request_id,
                type(exc).__name__,
            )
            await self.mark_prompt_failed(request_id, type(exc).__name__)
            if agent_invoked:
                # Only clear graph state if the graph was actually run -- the
                # direct-send fallback path never touched a thread, and
                # get_or_create_thread() would spawn one just to clear state
                # nothing wrote to, undoing the very fallback this method has.
                try:
                    from ordelo.agents.agent_runner import clear_wa_location_request

                    await clear_wa_location_request(context.rider_id, dispatch_id=context.dispatch_id)
                except Exception:
                    logger.exception(
                        "Failed to clear wa_location_request state for rider={}",
                        context.rider_id,
                    )

    async def receive_whatsapp_location(self, receipt: WhatsAppLocationReceipt) -> int:
        """The WhatsApp entry point (kept name); same as receive_current_location."""
        return await self.receive_current_location(receipt)

    async def receive_current_location(self, receipt: WhatsAppLocationReceipt) -> int:
        """Persist one correlated current location (WhatsApp or Telegram, receipt.source) and route all pending demands.

        Correlation: the reply-to id must be the prompt this rider was sent (wa_request_message_id holds the prompt's MsgRef
        on both channels); without one (a Telegram button share is never a reply), exactly one pending request whose job is
        still the rider's inflight job is accepted (several pending rows on that one job count as one), otherwise the share is ignored (returns 0).
        """

        pool = await pg_settings.get_pool()
        request_ids: list[UUID] = []
        async with pool.connection() as conn:
            async with conn.transaction():
                async with conn.cursor(row_factory=dict_row) as cur:
                    await cur.execute(
                        """
                        SELECT request_id, order_number, dispatch_id, rider_id
                        FROM wa_location_request
                        WHERE wa_request_message_id = %s
                          AND rider_id = %s
                          AND status = 'pending'
                        """,
                        (receipt.reply_to_message_id, receipt.rider_id),
                    )
                    correlated = await cur.fetchone()
                    if not correlated:
                        await cur.execute(
                            """
                            SELECT request_id, order_number, dispatch_id, rider_id
                            FROM wa_location_request
                            WHERE rider_id = %s AND status = 'pending'
                            ORDER BY wa_location_req_time ASC
                            """,
                            (receipt.rider_id,),
                        )
                        candidates = await cur.fetchall()
                        candidates = [
                            candidate
                            for candidate in candidates
                            if await self._exact_inflight_assignment_exists_in_cursor(
                                cur,
                                _DeliveryContext(
                                    order_number=candidate["order_number"],
                                    customer_id="",
                                    dispatch_id=candidate["dispatch_id"],
                                    rider_id=candidate["rider_id"],
                                    dispatch_status="",
                                    admins=[],
                                ),
                            )
                        ]
                        # Several pending rows for one job (a prompt plus coalesced
                        # "already asked" demands) are one match: the UPDATE below
                        # fulfils them all. Only pending rows on different jobs are ambiguous.
                        jobs = {(c["order_number"], c["dispatch_id"]) for c in candidates}
                        if len(jobs) != 1:
                            logger.info(
                                "Ignoring ambiguous or unsolicited WaLocation response for rider={}",
                                receipt.rider_id,
                            )
                            return 0
                        correlated = candidates[0]

                    context = _DeliveryContext(
                        order_number=correlated["order_number"],
                        customer_id="",
                        dispatch_id=correlated["dispatch_id"],
                        rider_id=correlated["rider_id"],
                        dispatch_status="",
                        admins=[],
                    )
                    if not await self._exact_inflight_assignment_exists_in_cursor(cur, context):
                        await self._expire_pending_for_context(cur, context)
                        return 0

                    await cur.execute(
                        """
                        INSERT INTO wa_location_observation (
                            order_number, dispatch_id, rider_id, latitude, longitude,
                            source, observed_at, wa_inbound_message_id
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (wa_inbound_message_id) WHERE wa_inbound_message_id IS NOT NULL
                        DO NOTHING
                        RETURNING observation_id
                        """,
                        (
                            context.order_number,
                            context.dispatch_id,
                            context.rider_id,
                            receipt.latitude,
                            receipt.longitude,
                            receipt.source,
                            receipt.observed_at,
                            receipt.inbound_message_id,
                        ),
                    )
                    inserted = await cur.fetchone()
                    if not inserted:
                        return 0
                    observation_id = inserted["observation_id"]
                    await cur.execute(
                        """
                        UPDATE wa_location_request
                        SET status = 'fulfilled', observation_id = %s,
                            wa_location_res_time = now(), updated_at = now()
                        WHERE order_number = %s AND dispatch_id = %s AND rider_id = %s
                          AND status = 'pending'
                        RETURNING request_id
                        """,
                        (
                            observation_id,
                            context.order_number,
                            context.dispatch_id,
                            context.rider_id,
                        ),
                    )
                    request_ids = [row["request_id"] for row in await cur.fetchall()]

        for request_id in request_ids:
            await self.route_fulfilled_request(request_id)
        return len(request_ids)

    async def observe_restaurant_confirmation(
        self, observation: RestaurantConfirmationObservation
    ) -> int:
        """Persist an explicitly approximate restaurant observation and route it."""

        context = _DeliveryContext(
            order_number=observation.order_number,
            customer_id="",
            dispatch_id=observation.dispatch_id,
            rider_id=observation.rider_id,
            dispatch_status="",
            admins=[],
        )
        if not await self._exact_inflight_assignment_exists(context):
            logger.info(
                "Skipping restaurant confirmation WaLocation observation for inactive order={}",
                observation.order_number,
            )
            return 0

        pool = await pg_settings.get_pool()
        async with pool.connection() as conn:
            async with conn.transaction():
                async with conn.cursor(row_factory=dict_row) as cur:
                    await cur.execute(
                        """
                        INSERT INTO wa_location_observation (
                            order_number, dispatch_id, rider_id, latitude, longitude,
                            source, observed_at
                        ) VALUES (%s, %s, %s, %s, %s, 'restaurant_confirmation', %s)
                        RETURNING observation_id
                        """,
                        (
                            observation.order_number,
                            observation.dispatch_id,
                            observation.rider_id,
                            observation.latitude,
                            observation.longitude,
                            observation.observed_at,
                        ),
                    )
                    observation_id = (await cur.fetchone())["observation_id"]
                    await cur.execute(
                        """
                        UPDATE wa_location_request
                        SET status = 'fulfilled', observation_id = %s,
                            wa_location_res_time = now(), updated_at = now()
                        WHERE order_number = %s AND dispatch_id = %s AND rider_id = %s
                          AND status = 'pending'
                        RETURNING request_id
                        """,
                        (
                            observation_id,
                            observation.order_number,
                            observation.dispatch_id,
                            observation.rider_id,
                        ),
                    )
                    request_ids = [row["request_id"] for row in await cur.fetchall()]

        for request_id in request_ids:
            await self.route_fulfilled_request(request_id)
        return len(request_ids)

    async def route_fulfilled_request(self, request_id: UUID) -> str:
        """Send a fulfilled observation only while its exact job remains inflight."""

        pool = await pg_settings.get_pool()
        async with pool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    """
                    SELECT req.request_id, req.order_number, req.dispatch_id, req.rider_id,
                           req.requester_id, req.location_requested_by, req.callback_url,
                           summary.customer_id, obs.latitude, obs.longitude,
                           obs.source, obs.observed_at
                    FROM wa_location_request req
                    JOIN wa_location_observation obs ON obs.observation_id = req.observation_id
                    JOIN delivery_summary summary ON summary.order_number = req.order_number
                    WHERE req.request_id = %s AND req.status = 'fulfilled'
                    """,
                    (request_id,),
                )
                row = await cur.fetchone()
        if not row:
            return "missing"
        if row["location_requested_by"] == "ordelo_wa":
            try:
                from utils_common.ordelo_wa.rider_location import wake_rider_location

                await wake_rider_location(request_id)
            except Exception:
                logger.exception("Failed to wake Ordelo WhatsApp rider location ticket={}", request_id)
            return "woken"

        context = _DeliveryContext(
            order_number=row["order_number"],
            customer_id=row["customer_id"],
            dispatch_id=row["dispatch_id"],
            rider_id=row["rider_id"],
            dispatch_status="",
            admins=[],
        )
        if not await self._exact_inflight_assignment_exists(context):
            await self._expire(request_id, "delivery_not_inflight")
            return "expired"

        try:
            await self._validate_public_callback_url(row["callback_url"])
            payload = WaLocationCallbackPayload(
                request_id=row["request_id"],
                order_number=row["order_number"],
                customer_id=row["customer_id"],
                rider_id=row["rider_id"],
                location_requested_by=row["location_requested_by"],
                requester_id=row["requester_id"],
                location={
                    "latitude": row["latitude"],
                    "longitude": row["longitude"],
                    "source": wire_source(row["source"]),
                    "observed_at": row["observed_at"].isoformat(),
                },
            ).model_dump(mode="json")
            async with httpx.AsyncClient(
                follow_redirects=False,
                timeout=httpx.Timeout(10.0),
                trust_env=False,
            ) as client:
                response = await client.post(row["callback_url"], json=payload)
                response.raise_for_status()
        except Exception as exc:
            await self._save_route_error(request_id, type(exc).__name__)
            return "failed"
        await self._mark_delivered(request_id)
        return "delivered"

    async def record_prompt_sent(self, request_id: UUID | str, message_id: str) -> None:
        """Persist the WhatsApp message id of a sent location prompt.

        Load-bearing for inbound correlation: ``receive_whatsapp_location``
        matches on this id first, falling back to a fragile "exactly one
        pending candidate" heuristic when it is NULL. ``request_id`` may
        arrive as a ``str`` here -- it round-trips through LangGraph state
        (``wa_location_request_id``), which is not UUID-typed.
        """
        await self._save_prompt_message_id(UUID(str(request_id)), message_id)

    async def mark_prompt_failed(self, request_id: UUID | str, reason: str) -> None:
        """Mark a prompt attempt failed and clear its cooldown so retries aren't blocked."""
        await self._mark_prompt_failed(UUID(str(request_id)), reason)

    async def _prompt_message_id(self, request_id: UUID) -> str | None:
        pool = await pg_settings.get_pool()
        async with pool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    "SELECT wa_request_message_id FROM wa_location_request WHERE request_id = %s",
                    (request_id,),
                )
                row = await cur.fetchone()
        return row["wa_request_message_id"] if row else None

    async def _request_status(self, request_id: UUID) -> str | None:
        pool = await pg_settings.get_pool()
        async with pool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    "SELECT status FROM wa_location_request WHERE request_id = %s",
                    (request_id,),
                )
                row = await cur.fetchone()
        return row["status"] if row else None

    async def _validate_public_callback_url(self, callback_url: str) -> None:
        """Reject local/private callback targets before each outbound delivery."""

        parsed = urlsplit(callback_url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.fragment
        ):
            raise WaLocationForbidden("callback_url_not_public_https")

        try:
            port = parsed.port or 443
        except ValueError as exc:
            raise WaLocationForbidden("callback_url_not_public_https") from exc
        try:
            addresses = await asyncio.get_running_loop().getaddrinfo(
                parsed.hostname,
                port,
                type=socket.SOCK_STREAM,
            )
        except OSError as exc:
            raise WaLocationForbidden("callback_url_unresolvable") from exc
        if not addresses:
            raise WaLocationForbidden("callback_url_unresolvable")
        for address in addresses:
            host = address[4][0]
            if not ipaddress.ip_address(host).is_global:
                raise WaLocationForbidden("callback_url_not_public")

    def _validate_rest_ref(self, demand: WaLocationDemand) -> None:
        if demand.order_number.split("-", 1)[0].upper() != demand.rest_ref.upper():
            raise WaLocationForbidden("rest_ref_order_mismatch")

    async def _exact_inflight_assignment_exists_in_cursor(
        self, cur: Any, context: _DeliveryContext
    ) -> bool:
        await cur.execute(
            """
            SELECT 1
            FROM delivery_inflight
            WHERE order_number = %s AND dispatch_id = %s AND rider_id = %s
            FOR KEY SHARE
            """,
            (context.order_number, context.dispatch_id, context.rider_id),
        )
        return await cur.fetchone() is not None

    async def _exact_inflight_assignment_exists(self, context: _DeliveryContext) -> bool:
        pool = await pg_settings.get_pool()
        async with pool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                return await self._exact_inflight_assignment_exists_in_cursor(cur, context)

    async def _save_prompt_message_id(self, request_id: UUID, message_id: str) -> None:
        pool = await pg_settings.get_pool()
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "UPDATE wa_location_request SET wa_request_message_id = %s, updated_at = now() WHERE request_id = %s",
                    (message_id, request_id),
                )
            await conn.commit()

    async def _mark_prompt_failed(self, request_id: UUID, reason: str) -> None:
        pool = await pg_settings.get_pool()
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE wa_location_request
                    SET status = 'failed', wa_location_prompt_time = NULL,
                        route_error = %s, updated_at = now()
                    WHERE request_id = %s
                    """,
                    (reason, request_id),
                )
            await conn.commit()

    async def _expire(self, request_id: UUID, reason: str) -> None:
        pool = await pg_settings.get_pool()
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE wa_location_request
                    SET status = 'expired', route_error = %s, updated_at = now()
                    WHERE request_id = %s AND status IN ('pending', 'fulfilled')
                    """,
                    (reason, request_id),
                )
            await conn.commit()

    async def _expire_pending_for_context(self, cur: Any, context: _DeliveryContext) -> None:
        await cur.execute(
            """
            UPDATE wa_location_request
            SET status = 'expired', route_error = 'delivery_not_inflight', updated_at = now()
            WHERE order_number = %s AND dispatch_id = %s AND rider_id = %s
              AND status = 'pending'
            """,
            (context.order_number, context.dispatch_id, context.rider_id),
        )

    async def _save_route_error(self, request_id: UUID, reason: str) -> None:
        pool = await pg_settings.get_pool()
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE wa_location_request
                    SET route_attempt_count = route_attempt_count + 1,
                        last_route_attempt_time = now(), route_error = %s,
                        updated_at = now()
                    WHERE request_id = %s AND status = 'fulfilled'
                    """,
                    (reason, request_id),
                )
            await conn.commit()

    async def _mark_delivered(self, request_id: UUID) -> None:
        pool = await pg_settings.get_pool()
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE wa_location_request
                    SET status = 'delivered', routed_at = now(), route_error = NULL,
                        route_attempt_count = route_attempt_count + 1,
                        last_route_attempt_time = now(), updated_at = now()
                    WHERE request_id = %s AND status = 'fulfilled'
                    """,
                    (request_id,),
                )
            await conn.commit()
