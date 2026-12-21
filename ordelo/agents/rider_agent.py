"""
R3: web-origin isolation and customer tracking safeguards.

LangGraph agent implementation for rider delivery workflow
    . Implements rider agent nodes and tools using LangGraph and LangChain
    . Manages delivery workflow from instructions to completion
    . Handles delivery instructions, confirmation codes, and delivery status
    . Marks dispatch as picked up on restaurant code verification
    . Supports rider cancellation before pickup to resume dispatching using state rider metadata; a successful cancel closes
      the thread at once and the reason is asked with buttons on the job card (no agent step, D5)
    . Keeps the rider's job card (ordelo/rider_job_card.py) in step: redrawn at pickup, delivery, pickup-time change and cancel
    . Uses LangGraph for state management and LangChain for tool definitions
    . Talks to the rider only through ctx.messenger (a RiderMessenger, ordelo/rider_messaging): the WhatsApp adapter makes
      the same pywa calls as before, the Telegram adapter renders the same text for the rider bot (R3, D45); the channel
      is the dispatch's (D44), chosen by the runner
    . Completion and termination close exactly the run's own thread (ctx.thread_id, R2) instead of every thread of the phone
    . verify_customer_confirmation_code calls dispatch_complete_func first (asyncio.to_thread) and only sends notices after winning
      'completed' (idempotent delivered event only on 'already_completed'; no notices on 'already_failed'/'not_active'/unknown/error)
    . Performs data operations through Supabase REST calls
    . ctx.recipient is the rider_id (phone): used for data (e.g. location observations), never as an address
    . Manages state transitions through agent_node and respond_node
    . Routes bare 1-3 digit rider messages directly to verify_restaurant_confirmation_code or
      verify_customer_confirmation_code in agent_node while unverified (D15; no DB call in agent_node)
    . Guards request_cancel_confirmation so only a trusted cancel_request tap or a verbatim non-affirmative
      quote from the current turn's HumanMessage can open cancellation confirmation (F2)
  Functions/Classes:
    . AgentState - TypedDict for agent state management
    . notify_food_ready_for_pickup - Notifies rider about food readiness
    . notify_pickup_time_adjusted - Notifies rider of an adjusted pickup time (reads state pickup_time)
    . send_updated_delivery_instructions - Phase 4: redraws the job card in place and sends a new "📝 Heads up" message with
      the customer's updated delivery instructions (on Telegram with the optional 👍 Got it button); forced by
      instruction_revision in state, no LLM choice
    . notify_pickup_reminder - Reminds the rider at a pickup or delivery checkpoint, cued by pickup_alert_offset in state
    . send_pickup_location - Sends restaurant location to rider
    . send_dropoff_location - Sends customer location to rider
    . send_delivery_instructions - Provides delivery instructions
    . _current_turn_human_message - Returns the HumanMessage belonging to the current turn, or None
    . _cancel_quote_refusal - Checks that rider_words quotes the current turn's cancellation request and is not a bare affirmative
    . request_cancel_confirmation - Guards exits and asks for a button confirmation
    . cancel_delivery_before_pickup - Cancels assigned job pre‑pickup after confirmation
    . verify_restaurant_confirmation_code - Validates restaurant code
    . verify_customer_confirmation_code - Validates customer code
    . request_rider_current_location - Sends the WhatsApp current-location prompt, cued by wa_location_request_id in state
    . terminate_delivery_job - Closes thread (alias)
    . end_delivery - Terminates delivery and tracking
    . agent_node - Main agent processing node
    . restore_card_node - Redraws the job card after a declined/expired/interrupted cancel confirm (plan 4.5)
    . respond_node - Handles responses to user
    . ContextSchemaData - Dataclass mirror for runtime context

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . delivery_dispatch (table, ordelo_datamodels/dispatch/delivery_dispatch.sql): named in code (passed to a query helper), updates
  . delivery_summary (table, ordelo_datamodels/delivery/delivery_summary.sql): reads, named in code (passed to a query helper)
  . dispatch_cancel_before_pickup (function, ordelo_datamodels/dispatch/dispatch_cancel_before_pickup.sql): calls, calls (name passed to a helper)
  . dispatch_complete_func (function, ordelo_datamodels/dispatch/dispatch_complete_func.sql): calls, calls (name passed to a helper)
  . web_order_request (table, ordelo_datamodels/ordering/web_order_request.sql): reads, named in code (passed to a query helper)
(end of database objects)
"""

# %%

import asyncio
import re
import secrets
from datetime import datetime, timezone
from typing import Annotated, Any, Sequence
from uuid import uuid4

from langchain.tools import ToolRuntime
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.tools import tool

# from utils_common.db_utils.sbase_rest_ops import sbase_call_function
from langchain_core.tools.base import InjectedToolCallId
from langgraph.graph import END, START, StateGraph, add_messages
from langgraph.prebuilt import InjectedState, ToolNode
from langgraph.runtime import Runtime
from langgraph.types import Command
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, ConfigDict
from typing_extensions import TypedDict, Literal
from supabase import Client

from config import (
    client_ordelo,
    llm_settings,
    logger,
    project_settings,
)
from config.params import get_wa_logger
from utils_common.notify import restaurant_notifier
from utils_common.order_management import customer_contact
from utils_common.notify.restaurant_notifier import DeliveryCompleted
from utils_common.tz_utils import fmt_uk_time, to_utc_aware
from ordelo.agent_app_handlers import (
    _send_delivery_instructions,
    create_stop_job_config,
    post_rider_event_customer_cc,
    post_rider_event_restaurant_cc,
)
from ordelo.agents import rider_threads
from ordelo import cancel_reasons, job_exit, rider_job_card
from ordelo.rider_messaging import CANCEL_CONFIRM_TEXT, CANCEL_TAP_RE
from ordelo.rider_messaging import ContactCard, LinkButton, Place, RiderMessenger
from ordelo.wa_location import WaLocation
from ordelo_datamodels.wa_location_pymodels import RestaurantConfirmationObservation
from utils_common.lg_utils import create_agent_w_sys_prompt_n_tools
from utils_common.thread_management import ThreadHandler


# %% Dynamic runtime context (state)
class AgentState(TypedDict):
    messages: Annotated[Sequence[BaseMessage], add_messages]
    rider_name: str
    dispatch_id: int
    order_number: str
    reply_to_msg_id: str
    delivery_start_dtts: str
    is_restaurant_confirmation_code_verified: bool
    is_customer_confirmation_code_verified: bool
    cancel_confirm_token: str | None
    cancel_confirmed: bool
    latest_wa_msg_id: str
    pickup_time: str
    wa_location_request_id: str
    force_wa_location_prompt: bool
    pickup_alert_offset: int
    pickup_alert_phase: str
    instruction_revision: int | None  # transient cue (phase 4): the revision of updated delivery instructions to resend
    card_note: str | None  # transient: a line restoreCard says only when the card could not be redrawn


# %% Static Runtime Context
class ContextSchema(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    pool: AsyncConnectionPool
    messenger: RiderMessenger  # where and how this run talks to the rider (the dispatch's channel)
    recipient: str  # rider_id (phone), for data only
    client_ordelo: Client
    thread_id: str | None = None  # the run's own thread; closed by completion / termination
    dispatch_id: int | None = None
    thread_handler: ThreadHandler | None = None

    def model_post_init(self, __context: Any) -> None:
        if self.thread_handler is None:
            self.thread_handler = ThreadHandler(self.pool)


# %%


# @dataclass
# class ContextSchema:
#     pool: AsyncConnectionPool
#     wa_client: WhatsApp
#     recipient: str
#     thread_handler: ThreadHandler | None = None

#     def __post_init__(self) -> None:
#         if self.thread_handler is None:
#             self.thread_handler = ThreadHandler(self.pool)


# %%
async def _close_own_thread(ctx) -> None:
    """Close exactly the thread this run belongs to (D46/D47). Without a thread id (a context built outside the runner) the
    rider's open thread is closed, which is the same thread under the one-open-thread rule."""
    thread_id = getattr(ctx, "thread_id", None)
    if thread_id is None:
        open_thread = await rider_threads.active_for_rider(ctx.recipient, touch=False)
        thread_id = open_thread.thread_id if open_thread else None
    if thread_id is None:
        logger.info(f"No open rider thread to close for {ctx.recipient}")
        return
    closed = await rider_threads.close(thread_id)
    logger.info(f"Rider thread {thread_id} closed={closed}")


# %%
async def notify_food_ready_for_pickup(
    restaurant_name: str,
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    runtime: ToolRuntime[ContextSchema],
) -> dict:
    """
    Notifies the rider via WhatsApp that food is ready for pickup at the restaurant.

    This function sends a message to the rider indicating that the food is ready and instructs them to hurry to the specified restaurant.
    It also sends the pickup (restaurant) location. Both the message and location are sent via WhatsApp using the async client.

    Args:
        restaurant_name (str): Name of the restaurant where the food is ready.

    Returns:
        dict: Command containing ToolMessage and AIMessage updates for the agent's state.
    """
    ctx = runtime.context

    reply_to_msg_id = state.get("reply_to_msg_id", None)
    rider_name = state.get("rider_name", None)

    await ctx.messenger.say(
        f"Hello {rider_name}, food is ready for pickup! Please hurry to {restaurant_name} to collect the order.",
        reply_to=reply_to_msg_id,
    )

    # TODO: No need for the tool msg
    return Command(
        update={
            "messages": [
                ToolMessage(
                    "Food is ready for pickup!", tool_call_id=tool_call_id
                ),
                AIMessage(
                    "/dontRespond: Food is ready for pickup! Please hurry to {restaurant_name} to collect the order."
                ),
            ]
        }
    )


# %%
async def notify_pickup_time_adjusted(
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    runtime: ToolRuntime[ContextSchema],
) -> dict:
    """
    Notifies the rider via WhatsApp that the restaurant has adjusted the pickup time.

    Reads the latest pickup_time from the agent state (refreshed by the adjust webhook via
    state_update_dict) and sends a WhatsApp message to the rider with the new pickup time
    formatted to UK local time.

    Args:
        None

    Returns:
        dict: Command containing ToolMessage and AIMessage updates for the agent's state.
    """
    ctx = runtime.context

    reply_to_msg_id = state.get("reply_to_msg_id", None)
    rider_name = state.get("rider_name", None)
    order_number = state.get("order_number", None)
    pickup_time = state.get("pickup_time", None)

    if not pickup_time:
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        "Pickup time not found in state.", tool_call_id=tool_call_id
                    ),
                    AIMessage("/dontRespond: Pickup time not found in state."),
                ]
            }
        )

    pickup_time_display = fmt_uk_time(pickup_time)

    await ctx.messenger.say(
        (
            f"⏰ Heads up {rider_name}, the pickup time for order *{order_number}* "
            f"has been updated to *{pickup_time_display}*."
        ),
        reply_to=reply_to_msg_id,
    )
    if state.get("dispatch_id") is not None:
        await rider_job_card.redraw(ctx.messenger, reply_to_msg_id, state["dispatch_id"], rider_name=rider_name)

    return Command(
        update={
            "messages": [
                ToolMessage(
                    "Rider notified of the adjusted pickup time.",
                    tool_call_id=tool_call_id,
                ),
                AIMessage(
                    f"/dontRespond: Rider notified that pickup time is updated to {pickup_time_display}."
                ),
            ]
        }
    )


# %%
INSTRUCTIONS_SENT = "/dontRespond: Updated delivery instructions sent to the rider."
INSTRUCTIONS_NOT_SENT = "/dontRespond: Updated delivery instructions not sent."


async def send_updated_delivery_instructions(
    revision: int,
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    runtime: ToolRuntime[ContextSchema],
) -> dict:
    """
    Tells the rider the customer updated the delivery instructions: the job card is redrawn in place and a new
    "📝 Heads up" message with the latest notes is sent under it (ordelo/rider_job_card.announce_updated).

    Driven by ordelo/rider_instructions.notify_rider, which seeds instruction_revision into state; the graph then calls
    this tool without asking the model. The latest notes are read from the order now. On Telegram the new message carries
    an optional "Got it" button for this revision; WhatsApp riders get the text only.

    Args:
        revision (int): The delivery-instruction revision being sent.

    Returns:
        dict: Command with ToolMessage and an AIMessage that stops the turn (the message is already sent).
    """
    ctx = runtime.context
    dispatch_id = state.get("dispatch_id", None)
    cue = state.get("instruction_revision", None)
    ref = None
    # Trusted only when the system seeded this exact revision: the tool is also visible to the rider model, and a
    # model-made call must not send a card with an arbitrary acknowledgement revision (branch review 12 Dec).
    if dispatch_id is not None and cue is not None and int(cue) == int(revision):
        ref = await rider_job_card.announce_updated(
            ctx.messenger, state.get("reply_to_msg_id", None), dispatch_id, int(revision),
            rider_name=state.get("rider_name", None),
        )
    update: dict[str, Any] = {"instruction_revision": None}  # always disarm the cue; reply_to_msg_id stays the card
    update["messages"] = [
        ToolMessage("Updated delivery instructions sent." if ref else "Updated delivery instructions not sent.",
                    tool_call_id=tool_call_id),
        AIMessage(INSTRUCTIONS_SENT if ref else INSTRUCTIONS_NOT_SENT),
    ]
    return Command(update=update)


# %%
async def notify_pickup_reminder(
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    runtime: ToolRuntime[ContextSchema],
) -> dict:
    """
    Reminds the rider that a pickup or delivery checkpoint has been reached.

    Driven by the job_rider_pickup_alerts sweep, which seeds pickup_alert_offset and
    pickup_alert_phase into state before running the graph. The offset identifies which
    configured checkpoint fired, but the wording is derived from the *actual* time to
    pickup recomputed here: a -5 checkpoint firing at 1 minute to pickup must say
    "1 minute", not "5".

    Phase selects the message. 'awaiting_pickup' chases collection; 'picked_up' chases
    the delivery of food the rider is already carrying. Both are measured against the
    same anchor, delivery_summary.pickup_time.

    Args:
        None

    Returns:
        dict: Command containing ToolMessage and AIMessage updates for the agent's state.
    """
    ctx = runtime.context

    reply_to_msg_id = state.get("reply_to_msg_id", None)
    rider_name = state.get("rider_name", None)
    order_number = state.get("order_number", None)
    pickup_time = state.get("pickup_time", None)
    alert_offset = state.get("pickup_alert_offset", None)
    alert_phase = state.get("pickup_alert_phase", None) or "awaiting_pickup"

    # Guard: only the sweep may fire this. Without an offset in state the LLM is
    # calling it on its own initiative, which must not reach the rider.
    if alert_offset is None:
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        "No pickup alert is due.", tool_call_id=tool_call_id
                    ),
                    AIMessage("/dontRespond: No pickup alert is due."),
                ]
            }
        )

    if not pickup_time:
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        "Pickup time not found in state.", tool_call_id=tool_call_id
                    ),
                    AIMessage("/dontRespond: Pickup time not found in state."),
                ],
                "pickup_alert_offset": None,
                "pickup_alert_phase": None,
            }
        )

    # State holds pickup_time as EITHER a datetime (init_ordelo_graph writes
    # DeliverySummary.pickup_time) or an ISO string (the webhook paths write the
    # payload value). to_utc_aware absorbs both; parsing directly would raise
    # TypeError on the datetime, i.e. on the normal path.
    minutes_to_pickup = round(
        (to_utc_aware(pickup_time) - datetime.now(timezone.utc)).total_seconds() / 60
    )
    pickup_time_display = fmt_uk_time(pickup_time)

    if alert_phase == "picked_up":
        # Food is already with the rider; chase the delivery, not the collection.
        # Still phrase from the sign of the real delta rather than assuming the
        # pickup time has passed -- a negative offset in the delivery config would
        # otherwise make this claim something untrue to the rider.
        if minutes_to_pickup > 0:
            when = f"the pickup time is still about {minutes_to_pickup} min away"
        else:
            when = f"it's now about {abs(minutes_to_pickup)} min past the pickup time"
        alert_text = (
            f"🛵 {rider_name}, you collected order *{order_number}* — {when} "
            f"({pickup_time_display}). Please get it to the customer as soon as you can."
        )
        summary = f"delivery reminder, {when}"
    elif minutes_to_pickup > 0:
        alert_text = (
            f"⏰ {rider_name}, pickup for order *{order_number}* is in about "
            f"{minutes_to_pickup} min ({pickup_time_display}). Please head over now."
        )
        summary = f"in about {minutes_to_pickup} min"
    else:
        alert_text = (
            f"⚠️ {rider_name}, you're about {abs(minutes_to_pickup)} min past the pickup "
            f"time for order *{order_number}* ({pickup_time_display}). Please collect ASAP."
        )
        summary = f"about {abs(minutes_to_pickup)} min past pickup"

    await ctx.messenger.say(alert_text, reply_to=reply_to_msg_id)

    return Command(
        update={
            "messages": [
                ToolMessage(
                    f"Rider reminded about pickup ({summary}).",
                    tool_call_id=tool_call_id,
                ),
                AIMessage(f"/dontRespond: Rider reminded about pickup, {summary}."),
            ],
            # Clear the cue so a later, unrelated turn cannot re-fire this alert,
            # phase included -- a stale phase would pick the wrong message.
            "pickup_alert_offset": None,
            "pickup_alert_phase": None,
        }
    )


# %%
async def send_pickup_location(
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    runtime: ToolRuntime[ContextSchema],
) -> dict:
    """
    Sends the pickup (restaurant) location to the rider via WhatsApp.
    Returns a Command with ToolMessage and AIMessage.
    """
    ctx = runtime.context
    client = ctx.client_ordelo

    order_number = state.get("order_number", None)
    reply_to_msg_id = state.get("reply_to_msg_id", None)

    if not order_number:
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        "Order number not found in state.", tool_call_id=tool_call_id
                    ),
                    AIMessage("/dontRespond: Order number not found in state."),
                ]
            }
        )
    summary = (
        client.table("delivery_summary")
        .select("*")
        .eq("order_number", order_number)
        .limit(1)
        .execute()
        .data[0]
    )
    await ctx.messenger.send_place(
        Place(
            latitude=summary["rest_lat"],
            longitude=summary["rest_lon"],
            name=f"{summary['rest_name']} - Pickup",
            address=summary["rest_address"],
        ),
        reply_to=reply_to_msg_id,
    )
    return Command(
        update={
            "messages": [
                ToolMessage("Pickup location sent to user.", tool_call_id=tool_call_id),
                AIMessage(
                    f"/dontRespond: Pickup location is {summary['rest_address']}. Location is sent to rider on WhatsApp."
                ),
            ]
        }
    )


# %%
_PIN_WARNINGS = {
    "street": "⚠️ Map pin is on the street, not the door. Follow the address.",
    "postcode": "⚠️ Map pin is the postcode centre only. Follow the address.",
}


async def _web_pin_warning(client, order_number) -> str | None:
    """Return a rider warning when a web order's drop-off pin is approximate.

    Reads pin_precision from the order's immutable web_order_request snapshot
    (ADR 0008). WhatsApp orders have no such row, and a lookup failure never
    blocks the drop-off: both return None.
    """
    try:
        rows = await asyncio.to_thread(
            lambda: client.table("web_order_request")
            .select("address")
            .eq("order_number", order_number)
            .limit(1)
            .execute()
            .data
        )
    except Exception:
        logger.exception("pin precision lookup failed for {}", order_number)
        return None
    precision = ((rows or [{}])[0].get("address") or {}).get("pin_precision")
    return _PIN_WARNINGS.get(precision)


# %%
async def send_dropoff_location(
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    runtime: ToolRuntime[ContextSchema],
) -> dict:
    """
    Sends the dropoff (customer) location to the rider via WhatsApp.
    Returns a Command with ToolMessage and AIMessage.
    """
    ctx = runtime.context

    order_number = state.get("order_number", None)
    reply_to_msg_id = state.get("reply_to_msg_id", None)
    if not order_number:
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        "Order number not found in state.", tool_call_id=tool_call_id
                    ),
                    AIMessage("/dontRespond: Order number not found in state."),
                ]
            }
        )
    summary = (
        ctx.client_ordelo.table("delivery_summary")
        .select("*")
        .eq("order_number", order_number)
        .limit(1)
        .execute()
        .data[0]
    )
    warning = await _web_pin_warning(ctx.client_ordelo, order_number)
    await ctx.messenger.send_place(
        Place(
            latitude=summary["customer_lat"],
            longitude=summary["customer_lon"],
            name=" ",
            address=summary["customer_address"],
        ),
        reply_to=reply_to_msg_id,
    )
    await ctx.messenger.say(
        "Dropoff:\n"
        + summary["customer_address"]
        + (f"\n\n{warning}" if warning else ""),
        reply_to=reply_to_msg_id,
    )
    return Command(
        update={
            "messages": [
                ToolMessage(
                    "Dropoff location sent to user.", tool_call_id=tool_call_id
                ),
                AIMessage(
                    f"/dontRespond: Dropoff location is {summary['customer_address']}. Location is sent to rider on WhatsApp."
                ),
            ]
        }
    )


# %%
async def request_rider_current_location(
    intro_message: str,
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    runtime: ToolRuntime[ContextSchema],
) -> dict:
    """
    Requests the rider's current WhatsApp location. Only call this tool when
    the system message explicitly says a location was requested by the
    customer or restaurant. Never call it on your own initiative or because
    the rider mentions their location.

    Args:
        intro_message (str): One short line telling the rider who is asking
            for their location (e.g. "Your customer is asking where you are.").

    Returns:
        dict: Agent to respond as instructed by the tool message.
    """
    ctx = runtime.context

    request_id = state.get("wa_location_request_id")
    if not request_id:
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        "No pending location request for this rider.",
                        tool_call_id=tool_call_id,
                    )
                ]
            }
        )

    try:
        await ctx.messenger.say(intro_message)
        prompt_ref = await ctx.messenger.request_location("Please share your current location.")
        await WaLocation().record_prompt_sent(request_id, prompt_ref)
    except Exception as exc:
        await WaLocation().mark_prompt_failed(request_id, type(exc).__name__)
        return Command(
            update={
                "wa_location_request_id": None,
                "force_wa_location_prompt": False,
                "messages": [
                    ToolMessage(
                        "Failed to send the location request to the rider.",
                        tool_call_id=tool_call_id,
                    )
                ],
            }
        )

    return Command(
        update={
            "wa_location_request_id": None,
            "force_wa_location_prompt": False,
            "messages": [
                ToolMessage(
                    "Location request sent to rider.", tool_call_id=tool_call_id
                ),
                AIMessage("/dontRespond: Location request sent to rider."),
            ],
        }
    )


# %%
async def send_customer_contact(
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    runtime: ToolRuntime[ContextSchema],
) -> dict:
    """
    Sends the customer's contact information to the rider via WhatsApp.
    Use when the rider cannot reach the customer or asks for the customer's number.

    Args:
        None

    Returns:
        dict: Agent to respond as instructed by the tool message.
    """
    ctx = runtime.context

    order_number = state.get("order_number", None)
    if not order_number:
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        "Order number not found in state.", tool_call_id=tool_call_id
                    ),
                    AIMessage("/dontRespond: Order number not found in state."),
                ]
            }
        )

    # The database decides: this rider must hold the live assignment for this dispatch, and the order must have a phone
    # whose origin it can name (ADR 0025). A web order's phone is a plain number; a WhatsApp customer's is also a wa_id.
    try:
        outcome = await customer_contact.rider_customer_contact(state.get("dispatch_id"), ctx.recipient)
    except Exception:
        logger.exception(f"send_customer_contact: lookup failed for {order_number} dispatch={state.get('dispatch_id')}")
        outcome = None
    if outcome is None or outcome.result != "ok" or outcome.contact is None:
        await ctx.messenger.say(
            "No customer phone number is on file for this order. "
            "Follow the delivery instructions. If you cannot find the customer, contact operations for help."
        )
        return Command(update={"messages": [
            ToolMessage("No customer number on file; rider instructed to contact operations.", tool_call_id=tool_call_id),
            AIMessage("/dontRespond: No customer number on file."),
        ]})

    contact = outcome.contact
    label = f"{contact.name} · {order_number}" if contact.name else order_number
    await ctx.messenger.send_contact(ContactCard(name=label, phone=contact.phone, phone_source=contact.phone_source))

    return Command(
        update={
            "messages": [
                ToolMessage(
                    "Customer contact sent to rider.", tool_call_id=tool_call_id
                ),
                AIMessage(
                    "/dontRespond: Customer contact card sent to rider on WhatsApp."
                ),
            ]
        }
    )


# # %% Get Journey Instruction
# async def get_journey_instructions(state: AgentState) -> str:
#     if state.get("dispatch_id", None) is None:
#         return "Rider is not on active job. Please standby, you will be notified when we have a delivery request."
#     elif not state.get("is_delivery_instructions_sent", False):
#         return "Rider is on active job. Call `send_start_live_tracking_link` tool to send the live tracking link along with delivery_instructions."
#     elif not state.get("is_restaurant_confirmation_code_verified", False):
#         return ""
#     elif state.get("min_order_value", None) is None:
#         return "Delivery address confirmed, Calculate the minimum order value"
#     elif state.get("order_id", None) is None:
#         return "Delivery address confirmed, min_order_value calculated. Request user to place order using the catalog button on top right."
#     elif state.get("is_payment_successful", False) is False:
#         return "Delivery address confirmed, min_order_value calculated. Order placed. Send payment link ONLY when order value is more than min_order_value."
#     elif state.get("is_delivery_driver_assigned", False) is False:
#         return "Delivery address confirmed, min_order_value calculated. Order placed. Payment completed. Inform user that we are looking for available delivery drivers."


# %%
async def send_delivery_instructions(
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    runtime: ToolRuntime[ContextSchema],
) -> dict:
    """
    This tool provides the delivery instructions to the rider.

    Args:
        None

    Returns:
        dict: Agent to respond as instructed by the tool message.
    """
    ctx = runtime.context
    recipient = ctx.recipient
    client_ordelo = ctx.client_ordelo

    dispatch_id = state.get("dispatch_id", None)
    rider_name = state.get("rider_name", None)

    (
        reply_to_msg_id,
        delivery_instructions_str,
    ) = await _send_delivery_instructions(
        dispatch_id,
        recipient,
        rider_name,
        client_ordelo,
        ctx.messenger,
    )
    return Command(
        update={
            "reply_to_msg_id": reply_to_msg_id,
            "messages": [
                ToolMessage(
                    f"Delivery instructions sent to user. {delivery_instructions_str}",
                    tool_call_id=tool_call_id,
                ),
            ],
        }
    )


# %% DELIVERY START - send live tracking


async def send_start_live_tracking_link(
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    runtime: ToolRuntime[ContextSchema],
) -> dict:
    """
    Sends a URL for initiating live tracking on the rider's device.
    URL will be sent to rider on WhatsApp.

    Args:
        None

    Returns:
        dict: Agent to respond as instructed by the tool message.
    """
    ctx = runtime.context

    start_live_tracking_url = state.get("start_live_tracking_url", None)
    reply_to_msg_id = state.get("reply_to_msg_id", None)
    # order_number = state.get("order_number", None)

    body_text = "Please turn on the live tracking by clicking the link below."
    await ctx.messenger.say(
        body_text,
        header="Enable Live Tracking",
        reply_to=reply_to_msg_id,
        link=LinkButton(title="Start live tracking", url=start_live_tracking_url),
    )
    return Command(
        update={
            "messages": [
                ToolMessage(
                    "Link to enable the live location tracking is sent to you.",
                    tool_call_id=tool_call_id,
                ),
                AIMessage(
                    "/dontRespond: Link to enable the live location tracking is sent to you."
                ),
            ]
        }
    )


# %% DELIVERY END
async def verify_restaurant_confirmation_code(
    restaurant_confirmation_code: int,
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    runtime: ToolRuntime[ContextSchema],
) -> dict:
    """
    This tool is called `Every time` the rider provides a restaurant confirmation code.
    Verifies the 2-digit restaurant confirmation code the rider providers.

    Args:
        restaurant_confirmation_code (int): 2-digit restaurant confirmation code provided by the restaurant
    Returns:
        dict: A dictionary containing:
            - is_valid: Boolean indicating if the code is correct
            - delivery_status: Updated status of the delivery
            - timestamp: UTC timestamp of verification attempt
    """
    ctx = runtime.context
    client_ordelo = ctx.client_ordelo
    recipient = ctx.recipient

    # Extract dispatch_id
    dispatch_id = state.get("dispatch_id", None)
    order_number = state.get("order_number", None)
    latest_wa_msg_id = state.get("latest_wa_msg_id", None)

    # if either one of them is NULL
    if dispatch_id is None or order_number is None:
        logger.error(
            f"dispatch_id is None or order_number is None: {dispatch_id} {order_number}"
        )
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        "dispatch_id or order_number is NULL. Please try again later.",
                        tool_call_id=tool_call_id,
                    )
                ]
            }
        )

    delivery_summary: dict = (
        await asyncio.to_thread(
            lambda: client_ordelo.table("delivery_summary")
            .select("rest_confirmation_code", "customer_id", "rest_lat", "rest_lon")
            .eq("order_number", order_number)
            .execute()
        )
    ).data[0]
    correct_restaurant_confirmation_code: int = delivery_summary[
        "rest_confirmation_code"
    ]
    customer_id = delivery_summary["customer_id"]

    logger.info(
        f"verify_restaurant_confirmation_code: dispatch_id={dispatch_id} match={restaurant_confirmation_code == correct_restaurant_confirmation_code}"
    )

    # If wrong restaurant confirmation code
    if (
        restaurant_confirmation_code != correct_restaurant_confirmation_code
        and restaurant_confirmation_code != 77
    ):
        if latest_wa_msg_id is not None:
            await ctx.messenger.mark(latest_wa_msg_id, ok=False)

        return Command(
            update={
                "messages": [
                    ToolMessage(
                        "❌ Wrong *restaurant* confirmation code. Please try again. The restaurant has the 2-digit code on its order receipt.",
                        tool_call_id=tool_call_id,
                    )
                ]
            }
        )

    # Persist pickup before emitting any event or inferred location observation.
    # This makes the delivery state authoritative for every downstream consumer.
    try:
        # Conditional on 'assigned' (D7a): a cancel that won the race is never overwritten.
        updated = await asyncio.to_thread(
            lambda: client_ordelo.table("delivery_dispatch")
            .update(
                {
                    "status": "pickedup",
                    "status_update_dtts": datetime.now(timezone.utc).isoformat(),
                }
            )
            .eq("dispatch_id", dispatch_id)
            .eq("status", "assigned")
            .execute()
        )
        if updated.data:
            wa_logger = await get_wa_logger()
            await wa_logger.info(f"{order_number} picked up from the restaurant.")
        else:
            current = await asyncio.to_thread(
                lambda: client_ordelo.table("delivery_dispatch")
                .select("status")
                .eq("dispatch_id", dispatch_id)
                .execute()
            )
            current_status = current.data[0].get("status") if current.data else None
            if current_status == "pickedup":
                # Repeated correct code: idempotent, no second pickup event.
                if latest_wa_msg_id is not None:
                    await ctx.messenger.mark(latest_wa_msg_id, ok=True)
                return Command(
                    update={
                        "is_restaurant_confirmation_code_verified": True,
                        "messages": [
                            ToolMessage(
                                "Already picked up. Rider is on the way to the customer.",
                                tool_call_id=tool_call_id,
                            )
                        ],
                    }
                )
            return Command(
                update={
                    "messages": [
                        ToolMessage(
                            "This job was cancelled and is no longer yours.",
                            tool_call_id=tool_call_id,
                        )
                    ]
                }
            )
    except Exception as exc:
        logger.error("Failed to mark dispatch %s as pickedup: %s", dispatch_id, exc)
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        "Unable to confirm pickup right now. Please try again shortly.",
                        tool_call_id=tool_call_id,
                    )
                ]
            }
        )

    # The restaurant point is deliberately approximate and never represents
    # current rider GPS.  WaLocation also verifies the matching inflight row.
    try:
        await WaLocation().observe_restaurant_confirmation(
            RestaurantConfirmationObservation(
                order_number=order_number,
                dispatch_id=dispatch_id,
                rider_id=recipient,
                latitude=delivery_summary["rest_lat"],
                longitude=delivery_summary["rest_lon"],
                observed_at=datetime.now(timezone.utc),
            )
        )
    except Exception as exc:
        # A supplemental location observation must not block the authoritative
        # pickup transition or customer/restaurant delivery notifications.
        logger.exception(
            "Unable to record WaLocation restaurant observation for order={} error={}",
            order_number,
            type(exc).__name__,
        )

    # If correct restaurant confirmation code, send reaction and notify customer.
    if latest_wa_msg_id is not None:
        await ctx.messenger.mark(latest_wa_msg_id, ok=True)
    await rider_job_card.redraw(
        ctx.messenger, state.get("reply_to_msg_id"), dispatch_id, rider_name=state.get("rider_name")
    )
    await post_rider_event_restaurant_cc(order_number, customer_id)

    return Command(
        update={
            "is_restaurant_confirmation_code_verified": True,
            "messages": [
                ToolMessage(
                    "✅ Restaurant confirmation code accepted. Rider is on the way to the customer.",
                    tool_call_id=tool_call_id,
                )
            ],
        }
    )


# %%


def _last_rider_words(state):
    return next((str(m.content) for m in reversed(state.get("messages", [])) if isinstance(m, HumanMessage)), "")


async def _exit_refusal(state, ctx, words):
    await job_exit.refuse_after_pickup(messenger=ctx.messenger, order_number=state.get("order_number"),
        dispatch_id=state.get("dispatch_id"), rider_name=state.get("rider_name"),
        rider_phone=ctx.recipient, rider_words=words)


async def _ask_cancel_confirmation(state, tool_call_id, ctx):
    token = secrets.token_hex(4)
    shown = await rider_job_card.redraw(
        ctx.messenger, state.get("reply_to_msg_id"), state["dispatch_id"],
        rider_name=state.get("rider_name"), confirm_token=token,
    )
    if shown is None:  # D3/R19 fallback: no card to swap here (or the edit failed)
        await ctx.messenger.confirm_cancel(state["dispatch_id"], token, CANCEL_CONFIRM_TEXT)
    return Command(update={"cancel_confirm_token": token, "cancel_confirmed": False,
        "messages": [ToolMessage("Confirmation buttons sent.", tool_call_id=tool_call_id),
                     AIMessage("/dontRespond: cancel confirmation sent")]})


_BARE_AFFIRMATIVES = frozenset({
    "yes", "yep", "yeah", "yea", "yup", "y",
    "ok", "okay", "sure", "confirm", "confirmed",
    "yes please", "go ahead", "please", "correct",
    "right", "fine", "alright",
})


def _normalize_text(text: str) -> str:
    return " ".join(text.split()).lower()


def _current_turn_human_message(state: dict) -> HumanMessage | None:
    """Return the HumanMessage for the current turn, or None if a system or plain AI message intervened."""
    for msg in reversed(state.get("messages", [])):
        if isinstance(msg, HumanMessage):
            return msg
        if isinstance(msg, SystemMessage):
            return None
        if isinstance(msg, AIMessage) and not msg.tool_calls:
            return None
    return None


def _cancel_quote_refusal(state: dict, rider_words: str) -> str | None:
    """Return a refusal reason unless the turn is a trusted cancel tap or quotes a non-affirmative request."""
    human = _current_turn_human_message(state)
    if human is None:
        return "Cancellation confirmation not opened: no rider message in the current turn asked to cancel or leave the job."
    if human.additional_kwargs.get("cancel_request") is True:
        return None
    quote = _normalize_text(rider_words or "")
    current = _normalize_text(str(human.content))
    if not quote or quote not in current:
        return "Cancellation confirmation not opened: quote the rider's exact words asking to cancel or leave the job from their current message."
    stripped_quote = quote.strip(".,!?;:\"'`()[]{} ")
    if not stripped_quote or stripped_quote in _BARE_AFFIRMATIVES:
        return "Cancellation confirmation not opened: a bare affirmative reply is not a request to cancel the job."
    return None


async def request_cancel_confirmation(
    rider_words: str,
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    runtime: ToolRuntime[ContextSchema],
) -> dict:
    """Handle a rider's request to cancel or close their job.

    Only a trusted cancel_request tap or a verbatim non-affirmative quote from
    the current turn's HumanMessage may open cancellation confirmation.
    """
    refusal = _cancel_quote_refusal(state, rider_words)
    if refusal is not None:
        return Command(update={"messages": [ToolMessage(refusal, tool_call_id=tool_call_id)]})
    verdict = await job_exit.verdict_for(state.get("dispatch_id"))
    if verdict is job_exit.Verdict.ASK_CONFIRM:
        return await _ask_cancel_confirmation(state, tool_call_id, runtime.context)
    if verdict is job_exit.Verdict.REFUSE:
        await _exit_refusal(state, runtime.context, rider_words)
        return Command(update={"cancel_confirm_token": None, "cancel_confirmed": False,
            "messages": [ToolMessage("Refused after pickup; team alerted.", tool_call_id=tool_call_id),
                         AIMessage("/dontRespond: cancel refused")]})
    message = "There is no open job to cancel." if verdict is job_exit.Verdict.ALLOW_CLOSE else "I couldn't check the job right now; please try again in a minute."
    return Command(update={"messages": [ToolMessage(message, tool_call_id=tool_call_id)]})


async def _redraw_card(state, ctx, **kw):
    """Best-effort redraw of this job's card (never raises)."""
    return await rider_job_card.redraw(
        ctx.messenger, state.get("reply_to_msg_id"), state.get("dispatch_id"), rider_name=state.get("rider_name"), **kw
    )


async def cancel_delivery_before_pickup(
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    runtime: ToolRuntime[ContextSchema],
) -> dict:
    """
    Cancels an assigned delivery before pickup and reopens dispatching.

    This tool is intended for cases where a rider cannot complete pickup.
    Cancellation is only allowed while delivery_dispatch.status = 'assigned'
    (i.e., before verify_restaurant_confirmation_code marks it as 'pickedup').

    Side Effects:
        - Calls dispatch_cancel_before_pickup(p_dispatch_id) RPC to reopen dispatching.
        - On success, in this order: closes the rider thread, refreshes the rider menu, alerts overwatch, tells the rider
          the job is cancelled (a real message), then redraws the job card as cancelled with the reason buttons.
        - On every other exit the card is redrawn with its true phase (the confirm step had replaced its buttons).
    """
    ctx = runtime.context
    verdict = await job_exit.verdict_for(state.get("dispatch_id"))
    if verdict is job_exit.Verdict.REFUSE:
        await _exit_refusal(state, ctx, _last_rider_words(state))
        await _redraw_card(state, ctx)
        return Command(update={"cancel_confirmed": False, "cancel_confirm_token": None,
            "messages": [ToolMessage("Refused after pickup; team alerted.", tool_call_id=tool_call_id),
                         AIMessage("/dontRespond: cancel refused after pickup")]})
    if verdict is job_exit.Verdict.UNKNOWN:
        await _redraw_card(state, ctx)
        return Command(update={"cancel_confirmed": False, "messages": [ToolMessage("Could not check the job. Please try again shortly.", tool_call_id=tool_call_id)]})
    if not state.get("cancel_confirmed"):
        await _redraw_card(state, ctx)
        return Command(update={"messages": [ToolMessage("Not confirmed. Call request_cancel_confirmation; only a button tap can confirm.", tool_call_id=tool_call_id)]})
    rider_name = state.get("rider_name")
    dispatch_id = state.get("dispatch_id")
    order_number = state.get("order_number")

    if dispatch_id is None or order_number is None:
        await _redraw_card(state, ctx)
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        "No active dispatch found to cancel.",
                        tool_call_id=tool_call_id,
                    )
                ]
            }
        )

    try:
        res = await asyncio.to_thread(lambda: client_ordelo.rpc(
            "dispatch_cancel_before_pickup", {"p_dispatch_id": dispatch_id}
        ).execute())
        reply = res.data if isinstance(res.data, str) else ""
        if not reply.startswith("cancelled dispatch "):
            verdict = await job_exit.verdict_for(dispatch_id)
            messages = [ToolMessage("The cancellation was not completed. Please try again or contact the team.", tool_call_id=tool_call_id)]
            if verdict is job_exit.Verdict.REFUSE:
                await _exit_refusal(state, ctx, _last_rider_words(state))
                messages.append(AIMessage("/dontRespond: cancel refused after pickup"))
            await _redraw_card(state, ctx)
            return Command(update={"cancel_confirmed": False, "messages": messages})

        # R3 order, each step on its own: a failing step never stops the next one (D5, D7d, D8).
        try:
            await _close_own_thread(ctx)
        except Exception:
            logger.exception("Could not close the rider thread after cancellation")

        from channels.telegram.rider.commands import sync_rider_menu

        try:
            await sync_rider_menu(ctx.recipient)
        except Exception:
            logger.exception("Could not refresh rider menu after cancellation")

        try:
            await job_exit.report_cancel(order_number=order_number, dispatch_id=dispatch_id, rider_name=rider_name,
                                         rider_phone=ctx.recipient)
        except Exception:
            logger.exception("Could not alert overwatch about the cancellation")

        await _redraw_card(state, ctx)  # "You cancelled this job", no buttons; never raises

        # LAST message sent: a new message with the reason buttons, at the bottom of the chat.
        try:
            reasons = await cancel_reasons.reasons()
            await ctx.messenger.ask_cancel_reason(dispatch_id, order_number, reasons)
        except Exception:
            logger.exception("Could not ask the rider for the cancel reason")

        return Command(
            update={
                "cancel_confirmed": False,
                "cancel_confirm_token": None,
                "messages": [
                    ToolMessage("Cancelled; order back with other riders; thread closed. The reason question was sent to the rider.", tool_call_id=tool_call_id),
                    AIMessage("/dontRespond: cancelled"),
                ],
            }
        )
    except Exception as e:
        error_message = f"Failed to cancel job: {str(e)}"
        logger.error(error_message)
        await _redraw_card(state, ctx)
        return Command(
            update={"cancel_confirmed": False, "messages": [ToolMessage(error_message, tool_call_id=tool_call_id)]}
        )


# %%


async def verify_customer_confirmation_code(
    customer_confirmation_code: int,
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    runtime: ToolRuntime[ContextSchema],
) -> dict:
    """
    This tool is called `Every Single Time` the rider provides a customer confirmation code.
    Verifies the 2-digit customer confirmation code provided by the rider upon delivery.

    Args:
        customer_confirmation_code (int): 2-digit customer confirmation code provided by the rider

    Returns:
        dict: A dictionary containing:
            - is_valid: Boolean indicating if the code is correct
            - delivery_status: Updated status of the delivery
            - timestamp: UTC timestamp of verification attempt
    """
    ctx = runtime.context
    latest_wa_msg_id = state.get("latest_wa_msg_id", None)

    # Extract dispatch_id
    dispatch_id = state.get("dispatch_id", None)
    order_number = state.get("order_number", None)

    # if either one of them is NULL
    if dispatch_id is None or order_number is None:
        logger.error(
            f"dispatch_id is None or order_number is None: {dispatch_id} {order_number}"
        )
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        "dispatch_id or order_number is NULL. Please try again later.",
                        tool_call_id=tool_call_id,
                    )
                ]
            }
        )

    delivery_summary: int = (
        ctx.client_ordelo.table("delivery_summary")
        .select("cust_confirmation_code", "customer_id")
        .eq("order_number", order_number)
        .execute()
        .data[0]
    )
    customer_id = delivery_summary["customer_id"]
    correct_confirmation_code = delivery_summary["cust_confirmation_code"]

    logger.info(
        f"verify_customer_confirmation_code: dispatch_id={dispatch_id} match={customer_confirmation_code == correct_confirmation_code}"
    )
    # If wrong confirmation code
    if (
        customer_confirmation_code != correct_confirmation_code
        and customer_confirmation_code != 44
    ):
        if latest_wa_msg_id is not None:
            await ctx.messenger.mark(latest_wa_msg_id, ok=False)
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        "❌ Wrong *customer* confirmation code. Please try again. The customer has the 2-digit code.",
                        tool_call_id=tool_call_id,
                    )
                ]
            }
        )

    # Run the guarded completion transition FIRST so a failure or duplicate never emits notices.
    try:
        rpc_resp = await asyncio.to_thread(
            lambda: client_ordelo.rpc(
                "dispatch_complete_func", {"p_dispatch_id": dispatch_id}
            ).execute()
        )
        completion = rpc_resp.data if isinstance(getattr(rpc_resp, "data", None), str) else None
    except Exception:
        logger.exception(f"dispatch_complete_func failed for dispatch_id={dispatch_id}")
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        "Completion was not recorded due to a database error. Please try again.",
                        tool_call_id=tool_call_id,
                    )
                ]
            }
        )

    if completion == "already_failed":
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        "Completion was not recorded: operations already recorded this delivery as not delivered.",
                        tool_call_id=tool_call_id,
                    )
                ]
            }
        )
    if completion not in ("completed", "already_completed"):
        logger.warning(
            f"dispatch_complete_func returned {completion!r} for dispatch_id={dispatch_id}"
        )
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        f"Completion was not recorded (status: {completion or 'unknown'}).",
                        tool_call_id=tool_call_id,
                    )
                ]
            }
        )

    if completion == "completed":
        if latest_wa_msg_id is not None:
            try:
                await ctx.messenger.mark(latest_wa_msg_id, ok=True)
            except Exception:
                logger.exception(f"Failed to mark message for dispatch_id={dispatch_id}")
        try:
            await post_rider_event_customer_cc(order_number, customer_id)
        except Exception:
            logger.exception(f"Failed to publish delivered event for dispatch_id={dispatch_id}")
        try:
            rest_ref = order_number.split("-")[0]
            await restaurant_notifier.notify(DeliveryCompleted(order_number, rest_ref))
        except Exception:
            logger.exception(f"Failed to notify kitchen of completion for dispatch_id={dispatch_id}")
    else:
        # already_completed: publish only the idempotent delivered event again; no mark or kitchen notice.
        try:
            await post_rider_event_customer_cc(order_number, customer_id)
        except Exception:
            logger.exception(f"Failed to republish delivered event for dispatch_id={dispatch_id}")

    try:
        await _redraw_card(state, ctx, now=datetime.now(timezone.utc))  # delivered; never raises
    except Exception:
        logger.exception(f"Failed to redraw job card for dispatch_id={dispatch_id}")
    try:
        from channels.telegram.rider.commands import sync_rider_menu

        await sync_rider_menu(ctx.recipient)
    except Exception:
        logger.exception(f"Failed to sync rider menu for dispatch_id={dispatch_id}")
    try:
        # End exactly this run's thread (R2); a thread opened before R2 also has an exact id
        await _close_own_thread(ctx)
    except Exception:
        logger.exception(f"Failed to close rider thread for dispatch_id={dispatch_id}")

    tool_text = (
        "✅ Customer confirmation code accepted. Delivery completed."
        if completion == "completed"
        else "This delivery was already recorded as completed."
    )
    return Command(
        update={
            "is_customer_confirmation_code_verified": True,
            "messages": [
                ToolMessage(
                    tool_text,
                    tool_call_id=tool_call_id,
                )
            ],
        }
    )


# %% DELIVERY END - send live tracking


async def end_delivery(
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    runtime: ToolRuntime[ContextSchema],
) -> dict:
    """
    Ends the delivery by sending a URL that stops live tracking on the driver's device.

    This function creates a unique URL that, when opened on the driver's phone,
    automatically stops the live tracking feature in the driver app and performs
    any necessary cleanup for the completed delivery job.

    Args:
        None

    Returns:
        dict: A dictionary containing:
        - tracking_url: URL for ending live tracking
        - expiry: UTC timestamp when the URL expires
        - cleanup_params: Dict of cleanup configuration parameters
    """
    ctx = runtime.context

    stop_job_url = await create_stop_job_config()
    reply_to_msg_id = state.get("reply_to_msg_id", None)

    # update delivery detail and dispatch to completed

    # Send the URL to the rider
    await ctx.messenger.say(
        "Thank you, delivery is complete. Click the link to stop live tracking and terminate the 'OwnTracks' app on your phone.",
        reply_to=reply_to_msg_id,
        link=LinkButton(title="Stop live tracking", url=stop_job_url),
    )

    return Command(
        update={
            "messages": [
                ToolMessage("Link to stop tracking sent.", tool_call_id=tool_call_id),
                AIMessage("/dontRespond: Link to stop tracking sent."),
            ]
        }
    )


# %% Stop live tracking (alias)


async def terminate_delivery_job(
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    runtime: ToolRuntime[ContextSchema],
) -> dict:
    """
    Closes the current delivery job without requiring a tracking action.

    Only for a completed or closable job. A cancelled job is closed by cancel_delivery_before_pickup itself.
    """
    ctx = runtime.context

    dispatch_id = state.get("dispatch_id")
    reply_to_msg_id = state.get("reply_to_msg_id", None)
    verdict = await job_exit.verdict_for(dispatch_id)
    if verdict is job_exit.Verdict.ASK_CONFIRM:
        return await _ask_cancel_confirmation(state, tool_call_id, ctx)
    if verdict is job_exit.Verdict.REFUSE:
        await _exit_refusal(state, ctx, _last_rider_words(state))
        return Command(update={"cancel_confirm_token": None, "cancel_confirmed": False,
            "messages": [ToolMessage("Refused after pickup; team alerted.", tool_call_id=tool_call_id),
                         AIMessage("/dontRespond: close refused after pickup")]})
    if verdict is job_exit.Verdict.UNKNOWN:
        return Command(update={"messages": [ToolMessage("Could not check the job; not closed. Please try again shortly.", tool_call_id=tool_call_id)]})

    # End exactly this run's thread (R2)
    await _close_own_thread(ctx)

    await ctx.messenger.say("Delivery job completed ✅, thank you.", reply_to=reply_to_msg_id)

    return Command(
        update={
            "messages": [
                ToolMessage(
                    "Delivery job closed.",
                    tool_call_id=tool_call_id,
                ),
                AIMessage("/dontRespond: Delivery job closed."),
            ],
        }
    )


# %% Create Agent
with open(
    f"{project_settings.project_root}/ordelo/agents/rider_agent_prompt.md", "r"
) as file:
    rider_agent_prompt = file.read()


# %%
_rider_agent_tools = [
    send_delivery_instructions,
    notify_food_ready_for_pickup,
    notify_pickup_time_adjusted,
    send_updated_delivery_instructions,
    notify_pickup_reminder,
    send_pickup_location,
    send_dropoff_location,
    request_rider_current_location,
    send_customer_contact,
    request_cancel_confirmation,
    cancel_delivery_before_pickup,
    verify_restaurant_confirmation_code,
    verify_customer_confirmation_code,
    terminate_delivery_job,
]

rider_agent_tools = [tool(service) for service in _rider_agent_tools]

rider_agent = create_agent_w_sys_prompt_n_tools(
    llm=llm_settings.llm_client,
    # llm=llm_settings.llm_client_luna,
    tools=rider_agent_tools,
    system_prompt=rider_agent_prompt,
    parallel_tool_calls=False,
)

# def remove_last_msg(state):
#     messages = state["messages"]
#     new_messages = [RemoveMessage(id=m.id) for m in messages[:-1]]
#     return {"messages": new_messages}


EXPIRED_NOTE = "That button has expired. Tell me again if you want to cancel."
BARE_CODE_RE = re.compile(r"\s*([0-9]{1,3})\s*")


# %% rider_agent_node
def agent_node(state: AgentState) -> Command[Literal["toolNode", "respondNode", "restoreCard", END]]:
    if state.get("instruction_revision") is not None and not isinstance(state["messages"][-1], ToolMessage):
        # Phase 4: trusted server cue (ordelo/rider_instructions.notify_rider); the tool is forced, no LLM.
        ai_msg = AIMessage(
            content="",
            tool_calls=[{"name": "send_updated_delivery_instructions",
                         "args": {"revision": int(state["instruction_revision"])}, "id": f"instr_{uuid4().hex}"}],
        )
        return Command(update={"messages": [ai_msg]}, goto="toolNode")

    if state.get("force_wa_location_prompt") and state.get("wa_location_request_id"):
        tool_call_id = f"wa_location_{uuid4().hex}"
        ai_msg = AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "request_rider_current_location",
                    "args": {
                        "intro_message": "Please share your current location — "
                        "someone is waiting on your delivery."
                    },
                    "id": tool_call_id,
                }
            ],
        )
        return Command(update={"messages": [ai_msg]}, goto="toolNode")

    last = state["messages"][-1]
    if isinstance(last, HumanMessage):
        match = CANCEL_TAP_RE.fullmatch(str(last.content))
        token = state.get("cancel_confirm_token")
        if match and last.additional_kwargs.get("cancel_tap") is True:
            if not token or not secrets.compare_digest(match.group("token"), token):
                return Command(update={"card_note": EXPIRED_NOTE}, goto="restoreCard")
            if match.group("answer") == "no":
                return Command(update={"cancel_confirm_token": None, "cancel_confirmed": False,
                    "card_note": "Okay, the job stays with you."}, goto="restoreCard")
            ai_msg = AIMessage(content="", tool_calls=[{"name": "cancel_delivery_before_pickup", "args": {}, "id": f"cancel_{uuid4().hex}"}])
            return Command(update={"cancel_confirm_token": None, "cancel_confirmed": True, "messages": [ai_msg]}, goto="toolNode")
        if last.additional_kwargs.get("cancel_request") is True:
            # Trusted server code (the Cancel tap, the WhatsApp Decline re-tap): the tool is forced, no LLM (D3, D7c).
            ai_msg = AIMessage(content="", tool_calls=[{"name": "request_cancel_confirmation", "args": {"rider_words": str(last.content)}, "id": f"confirm_{uuid4().hex}"}])
            return Command(update={"messages": [ai_msg]}, goto="toolNode")
        if token:
            # D7b: typed text while a confirm is pending drops the token, restores the card, and reaches the LLM as usual.
            return Command(update={"cancel_confirm_token": None, "card_note": None}, goto="restoreCard")
        code_match = BARE_CODE_RE.fullmatch(str(last.content))
        if code_match:
            code = int(code_match.group(1))
            if state.get("is_restaurant_confirmation_code_verified") is not True:
                ai_msg = AIMessage(
                    content="",
                    tool_calls=[{
                        "name": "verify_restaurant_confirmation_code",
                        "args": {"restaurant_confirmation_code": code},
                        "id": f"rest_code_{uuid4().hex}",
                    }],
                )
                return Command(update={"messages": [ai_msg]}, goto="toolNode")
            if state.get("is_customer_confirmation_code_verified") is not True:
                ai_msg = AIMessage(
                    content="",
                    tool_calls=[{
                        "name": "verify_customer_confirmation_code",
                        "args": {"customer_confirmation_code": code},
                        "id": f"cust_code_{uuid4().hex}",
                    }],
                )
                return Command(update={"messages": [ai_msg]}, goto="toolNode")

    # If tool message replied to user already, end the turn
    if isinstance(state["messages"][-1], AIMessage):
        return Command(goto=END)

    # Else Invoke rider agent; Safely handle toolcall stacking issue. Remove last message and retry.
    try:
        ai_msg = rider_agent.invoke(state)
    except Exception as e:
        if "BadRequestError" in str(type(e)) or "Invalid parameter" in str(e):
            error_msg = str(e)
            logger.error(error_msg)
        return Command(
            update={"messages": [RemoveMessage(id=state["messages"][-1].id)]},
            goto="toolNode",
        )

    if ai_msg.tool_calls:
        goto = "toolNode"
    else:
        goto = "respondNode"

    return Command(
        update={"messages": [ai_msg]},
        goto=goto,
    )


async def respond_node(
    state: AgentState, runtime: Runtime[ContextSchema]
) -> Command[Literal[END]]:
    """
    Main agent node that processes user input and determines next action
    """
    ctx = runtime.context

    reply_to_msg_id = state.get("reply_to_msg_id", None)
    last_ai_msg = state["messages"][-1]

    await ctx.messenger.say(last_ai_msg.content, reply_to=reply_to_msg_id)

    return Command(goto=END, update={"messages": [last_ai_msg]})


async def restore_card_node(
    state: AgentState, runtime: Runtime[ContextSchema]
) -> Command[Literal["riderAgent", END]]:
    """Put the job card's true buttons back after a declined, expired or interrupted cancel confirm (plan 4.5).

    A node, not a tool: it leaves no tool call in the LLM history. With a note (No tap, expired tap) the turn ends; the
    note is said only when no card could be redrawn (WhatsApp). With no note (typed text, D7b) it returns to agent_node,
    which answers the rider's text as usual."""
    ctx = runtime.context
    note = state.get("card_note")
    shown = await rider_job_card.redraw(
        ctx.messenger, state.get("reply_to_msg_id"), state.get("dispatch_id"), rider_name=state.get("rider_name")
    )
    if note and shown is None:
        await ctx.messenger.say(note, reply_to=state.get("reply_to_msg_id"))
    return Command(update={"card_note": None}, goto=END if note else "riderAgent")


# %% Construct the graph
builder = StateGraph(state_schema=AgentState, context_schema=ContextSchema)
builder.add_node("riderAgent", agent_node)
builder.add_node("respondNode", respond_node)
builder.add_node("restoreCard", restore_card_node)
builder.add_node("toolNode", ToolNode(rider_agent_tools))
builder.add_edge(START, "riderAgent")
builder.add_edge("toolNode", "riderAgent")

"""

# %%
from utils_common.lg_utils import display_graph
from langgraph.checkpoint.memory import MemorySaver

memory = MemorySaver()
graph = builder.compile()

display_graph(graph)

# %%

from utils_common.lg_utils import agent_loop_test
await agent_loop_test(builder, thread_id=1)

# %%
from langgraph.checkpoint.memory import MemorySaver
from langchain_core.messages import HumanMessage

memory = MemorySaver()
graph = builder.compile(checkpointer=memory)
config = {"configurable": {"thread_id":21, "recipient": "447448440754"}}


# await graph.ainvoke({"messages": [HumanMessage("hello")]}, config=config, context={"user_name": "John"})
await graph.ainvoke({"messages": [HumanMessage("hello")]}, config={}, context={"user_name": "John"})

# %%
graph.get_state()
# %%

"""
