"""
WhatsApp messaging utilities for order management and address confirmation flows
    . Implements WhatsApp communication for delivery and order management
    . Defines reusable models for button callbacks with immutable properties
    . Supports extra fields in callback data (extra="allow") for flexibility
    . Sends admin notifications for order and delivery status updates (pickup_time converted to UK local time for BST/GMT)
    . Provides interactive address confirmation flows with buttons
    . Implements postcode search/update flows via WhatsApp Flow API
    . Uses FlowButton for complex user interactions and form submissions
    . Sends catalog products and sections
    . Sends payment and reservation links using template params and URL buttons
    . Kitchen hold/start/drop wording is shared with Telegram via order_management.kitchen_instructions
  Functions/Classes:
    . CallbackButtonData - Pydantic model for WhatsApp button callback data
    . admin_auto_accept_notice - Tells admins an order was auto-accepted after the confirmation timeout
    . admin_auto_decline_notice - Tells admins an order was auto-declined because nobody answered in time
    . admin_no_rider_notice - Tells admins no rider was found for an order (called through restaurant_notifier.NoRiderFound)
    . admin_delivery_completed - Tells a restaurant's admins a delivery is completed
    . send_restaurant_feedback_notification - One customer-feedback message to one admin
    . admin_order_reciept - Sends order receipts to admins with delivery details, plus pickup-time adjust buttons (+10/+20 mins)
    . confirm_delivery_address_wa - Sends address confirmation requests to customers
    . send_postcode_search_flow - Initiates postcode search flow via WhatsApp
    . send_request_payment_link - Sends payment link template to customer
    . send_reservation_link - Sends reservation link template to customer
    . send_catalog - Sends catalog link to customer
    . send_order_reciept_wa - Sends customer receipt
    . send_delayed_text - Sends text with delay
    . send_product_sections - Sends product sections from catalog
    . enquire_admin_availability - Sends admin availability template with callback
    . notify_ops_rider_alert - Escalates a late pickup / slow delivery to overwatch
    . notify_rest_admins_rider_alert - Tells the restaurant's admins about a late pickup / slow delivery
    . rider_alert_text - The wording of that alert (pure; the Telegram notice reuses it)
"""

# %%
from config import (
    _async_wa_client,
    # waba_cat_settings,
    get_restaurant_base_url_async,
    logger,
)
from config.params import get_wa_logger
from ordelo_datamodels.restaurant_master_pymodel import RestaurantMaster
from pywa.types.templates import QuickReplyButton, TemplateLanguage, BodyText, URLButton
from pywa.types import (
    FlowButton,
    Button,
    ProductsSection,
    Message,
    FlowActionType,
)
from pydantic import BaseModel
import uuid

from pywa_async import WhatsApp
from typing import Optional, List
from datetime import datetime, timedelta, timezone
from utils_common.tz_utils import UK_TZ, fmt_uk_time, parse_db_iso
from utils_common.order_management import kitchen_instructions
import asyncio
from utils_common.order_management.delivery_pymodels import (
    DeliverySummary,
)
from utils_common.order_management.customer_disclosure import restaurant_customer_disclosure
from utils_common.order_management.food_order_pymodel import FoodOrder
from utils_common.order_management.food_order_reciept import (
    build_wa_order_reciept_for_rest,
)




# %% reusable button callback model

# class CallbackButtonData(BaseModel):
#     model_config = {"frozen": True, "extra": "allow"}
#     action: str
#     recipient: Optional[str] = None
#     ai_msg: Optional[str] = None
#     human_msg: Optional[str] = None


class CallbackButtonData(BaseModel):
    model_config = {"frozen": True, "extra": "allow"}
    action: str


SIM_ORDER_ACCEPT = "/simOrderAccept"
SIM_ORDER_DECLINE = "/simOrderDecline"


# %%


# order_time is not str, its int and in epoch format
async def send_restaurant_pickup_time(
    recipient: str,
    header: str,
    text: str,
    order_number: str,
    order_time_epoch: int,
    intervals_mins: List[int] = None,
    order_type: str = "delivery",
):
    # Use default intervals if none provided
    if intervals_mins is None:
        intervals_mins = [5, 15, 25]

    order_dt = datetime.fromtimestamp(order_time_epoch, tz=UK_TZ)

    # Calculate times and create buttons dynamically
    buttons = []
    for interval in intervals_mins:
        # Calculate the time for this interval
        pickup_time = order_dt + timedelta(minutes=interval)

        # Format for button title (e.g., "1:35 PM")
        time_display = fmt_uk_time(pickup_time)

        # Format for callback response (ISO string representation)
        time_str = pickup_time.isoformat()

        # Create callback data
        callback_data = CallbackButtonData(
            action="/PickupTime",
            pickup_time=time_str,
            order_number=order_number,
            order_type=order_type,
        )

        # Add button
        buttons.append(
            Button(
                title=time_display,
                callback_data=callback_data.model_dump_json(),
            )
        )

    await _async_wa_client.send_message(
        to=recipient,
        header=header,
        text=text,
        preview_url=False,
        buttons=buttons,
    )


# %%

# await restaurant_pickup_time(
#     recipient="447448440754",
#     header="Header",
#     text="Text",
#     order_number="REST-12345",
#     order_time="2023-01-01T12:00:00Z",
#     intervals_mins=[5, 10, 25],
# )


# %% Restaurant-admin notices (sent through utils_common/notify/restaurant_notifier.py, WhatsApp side)
async def admin_auto_accept_notice(
    admins: List[str],
    order_number: str,
    pickup_display: str,
    pickup_minutes: int,
    *,
    order_type: str = "delivery",
) -> None:
    """Tell each admin an order was auto-accepted after the confirmation timeout (delivery and takeaway).

    One admin at a time: a bad contact is logged and never costs the others their message."""
    text = (
        f"Order {order_number} auto-accepted due to confirmation timeout. "
        f"Pickup time set to {pickup_display} ({pickup_minutes} mins from order time)."
    )
    if (h := kitchen_instructions.hold(order_type)) is not None:
        text += f"\n*{h.headline}*\n{h.detail}"
    for admin in admins:
        try:
            await _async_wa_client.send_message(to=admin, text=text)
        except Exception as e:
            logger.error(f"Auto-accept notice for {order_number} failed for admin {admin}: {e}")


async def admin_auto_decline_notice(admins: List[str], order_number: str) -> None:
    """Tell each admin an order was auto-declined because nobody answered in time (restaurants whose
    {REF}_RESTAURANT_CONFIRMATION_TIMEOUT_ACTION is 'decline'). One admin at a time: a bad contact never costs the others."""
    text = f"Order {order_number} was declined automatically because nobody answered in time. The customer has been told."
    for admin in admins:
        try:
            await _async_wa_client.send_message(to=admin, text=text)
        except Exception as e:
            logger.error(f"Auto-decline notice for {order_number} failed for admin {admin}: {e}")


async def admin_no_rider_notice(
    admins: List[str], order_number: str, *, restaurant_msg_id: str | None = None,
) -> None:
    """Tell each admin no rider was found for an order. One admin at a time: a bad contact never costs the others."""
    d = kitchen_instructions.no_rider(order_number)
    text = f"*{d.headline}*\n{d.detail}"
    for admin in admins:
        try:
            await _async_wa_client.send_message(to=admin, text=text, reply_to_message_id=restaurant_msg_id)
        except Exception as e:
            logger.error(f"No-rider notice for {order_number} failed for admin {admin}: {e}")


async def admin_delivery_completed(order_number: str, rest_ref: str) -> None:
    """Tell the restaurant's admins a delivery is completed (rider entered the right customer code)."""
    admins = await asyncio.to_thread(RestaurantMaster.get_admins_for, rest_ref)
    for admin in admins:
        try:
            await _async_wa_client.send_message(to=admin, text=f"✅ Delivery completed for {order_number}.")
        except Exception as e:
            logger.error(f"Delivery-completed notice for {order_number} failed for admin {admin}: {e}")


async def send_restaurant_feedback_notification(
    *,
    admin: str,
    feedback_id: str,
    restaurant_name: str,
    cust_id: str,
    cust_name: str | None,
    order_reference: str | None,
    description: str,
    received_at: datetime,
) -> None:
    """Send one Ordelo-owned restaurant-admin feedback notification."""
    await _async_wa_client.send_message(
        to=admin,
        text=(
            f"Customer feedback {feedback_id}\n"
            f"Restaurant: {restaurant_name}\n"
            f"Customer: {cust_name or 'Not provided'} ({cust_id})\n"
            f"Order reference: {order_reference or 'Not provided'}\n"
            f"Description: {description}\n"
            f"Received (UTC): {received_at.strftime('%Y-%m-%d %H:%M UTC')}"
        ),
    )


# %% Admin notification


async def admin_order_reciept(
    delivery_summary: DeliverySummary,
    rider_master: dict,
):
    order_number = delivery_summary.order_number
    order_id = "-".join(order_number.split("-")[1:])

    disclosure = await restaurant_customer_disclosure(order_number)
    food_order = await asyncio.to_thread(FoodOrder.from_order_id, order_id)
    rest_header, rest_text = await asyncio.to_thread(
        build_wa_order_reciept_for_rest, food_order=food_order,
        notes_override=disclosure.notes,
    )

    # Construct delivery instructions
    ordelo_base_url = await get_restaurant_base_url_async(rest_ref="ORDELO")
    rest_ref = delivery_summary.rest_ref
    pickup_time = fmt_uk_time(delivery_summary.pickup_time)
    go = kitchen_instructions.start("delivery", delivery_summary.pickup_time)

    if disclosure.customer_owner == "restaurant":
        customer_line = f"  🏠 Customer - *{delivery_summary.customer_address}* - *{delivery_summary.customer_id}*\n"
    else:
        customer_line = (
            f"  🏠 Customer: {disclosure.customer_label}\n" if disclosure.customer_label else ""
        ) + "  🛵 Delivered by Ordelo rider\n"
    location_lines = (
        f"    Live Location (once order picked up):\n    {ordelo_base_url}/location-hooks/live-location-map/{delivery_summary.order_number}\n"
        if disclosure.location_url_allowed else ""
    )
    delivery_instructions = f"""
Delivery Details:
  ⏰ Pickup Time - *@{pickup_time}*
  💰 Rider - *{rider_master["rider_name"]} - {rider_master["rider_id"]}*
  🛣️ Confirmation Code - *{delivery_summary.rest_confirmation_code}*
{customer_line}{location_lines}    """
    # Send notifications to restaurant and customer; ToDo - need to add callback to notifications.
    # temp_admins = ["447448440754"]

    # Pre-compute adjusted pickup times (+10 / +20 mins from the current pickup_time).
    # These static values are carried in the button callback data; repeated taps are
    # both relative to the original pickup_time (not cumulative).
    _pickup_dt = delivery_summary.pickup_time
    if isinstance(_pickup_dt, str):
        _pickup_dt = parse_db_iso(_pickup_dt)
    _pickup_dt_10 = _pickup_dt + timedelta(minutes=10)
    _pickup_dt_20 = _pickup_dt + timedelta(minutes=20)
    adjust10_iso = _pickup_dt_10.isoformat()
    adjust20_iso = _pickup_dt_20.isoformat()
    adjust10_label = f"{fmt_uk_time(_pickup_dt_10)} (+10 mins)"
    adjust20_label = f"{fmt_uk_time(_pickup_dt_20)} (+20 mins)"

    # get restaurant admins
    _restaurant_master = await asyncio.to_thread(RestaurantMaster.from_rest_ref, rest_ref)
    rest_admins = _restaurant_master.get_admins()
    
    for admin in rest_admins:
        food_ready_y = CallbackButtonData(
            action="/AdminCollectionReady",
            rider_id=rider_master["rider_id"],
            restaurant_name=_restaurant_master.rest_name,
            order_number=order_number,
        )
        adjust_pickup_10 = CallbackButtonData(
            action="/AdminAdjustPickupTime10",
            order_number=order_number,
            pickup_time=adjust10_iso,
        )
        adjust_pickup_20 = CallbackButtonData(
            action="/AdminAdjustPickupTime20",
            order_number=order_number,
            pickup_time=adjust20_iso,
        )
        await _async_wa_client.send_message(
            to=admin,
            header=go.headline,
            text=f"*{go.detail}*\n{rest_header}\n" + rest_text + "\n" + delivery_instructions,
            reply_to_message_id=delivery_summary.restaurant_msg_id,
            buttons=[
                Button(
                    title="Ready - Notify Rider",
                    callback_data=food_ready_y.model_dump_json(),
                ),
                Button(
                    title=adjust10_label,
                    callback_data=adjust_pickup_10.model_dump_json(),
                ),
                Button(
                    title=adjust20_label,
                    callback_data=adjust_pickup_20.model_dump_json(),
                ),
            ],
        )
    return


# %%


# %%
async def takeaway_admin_order_receipt(
    order_number: str,
    pickup_time: str,
    rest_name: str,
    admins: list[str],
    restaurant_msg_id: str | None = None,
    rest_ref: str | None = None,
):
    order_parts = order_number.split("-")
    order_id = "-".join(order_parts[1:]) if len(order_parts) > 1 else order_number
    resolved_rest_ref = rest_ref or order_parts[0]

    disclosure = await restaurant_customer_disclosure(order_number)
    food_order = await asyncio.to_thread(FoodOrder.from_order_id, order_id)
    rest_header, rest_text = await asyncio.to_thread(
        build_wa_order_reciept_for_rest, food_order=food_order,
        notes_override=disclosure.notes,
    )

    pickup_time_display = fmt_uk_time(pickup_time)
    go = kitchen_instructions.start("takeaway", pickup_time)
    customer_line = (
        f"  🏠 Customer: {disclosure.customer_label}\n"
        if disclosure.customer_owner == "ordelo" and disclosure.customer_label else ""
    )
    takeaway_instructions = f"""
Takeaway Details:
  🍽️ Restaurant - *{rest_name}*
  ⏰ Pickup Time - *@{pickup_time_display}*
{customer_line}    """

    for admin in admins:
        notify_customer = CallbackButtonData(
            action="/AdminTakeawayReady",
            **({"recipient": food_order.recipient} if disclosure.customer_owner == "restaurant" else {}),
            order_number=order_number,
            rest_ref=resolved_rest_ref,
        )
        await _async_wa_client.send_message(
            to=admin,
            header=go.headline,
            text=f"*{go.detail}*\n{rest_header}\n" + rest_text + "\n" + takeaway_instructions,
            reply_to_message_id=restaurant_msg_id,
            buttons=[
                Button(
                    title="Notify Customer",
                    callback_data=notify_customer.model_dump_json(),
                )
            ],
        )


# %%
async def confirm_delivery_address_wa(
    recipient: str, address: dict, header: str = None
):
    house_number = address.get("house_number", "")
    street = address.get("street_name", "")
    building = address.get("building", "")
    city = address.get("city", "")
    postcode = address.get("postcode", "")

    address_str = f"""
    {house_number} {building}
{street}
{city}
{postcode}
    """.strip()

    if not header:
        header = "Confirm or Update Delivery Address"

    address_confirmation_y = CallbackButtonData(
        action="/ConfirmDeliveryAddress",
        recipient=recipient,
        ai_msg=header,
        human_msg="Yes, this is my address",
        response="Yes",
    )
    address_confirmation_n = CallbackButtonData(
        action="/ConfirmDeliveryAddress",
        recipient=recipient,
        ai_msg=header,
        human_msg="No, I want to update my delivery address",
        response="No",
    )

    await _async_wa_client.send_message(
        to=recipient,
        header=header,
        text=f"""
        {address_str}
        """,
        # footer='⚡ Powered by Ordelo',
        buttons=[
            Button(title="Yes", callback_data=address_confirmation_y.model_dump_json()),
            Button(
                title="Update", callback_data=address_confirmation_n.model_dump_json()
            ),
        ],
    )
    return


# %%
async def send_postcode_search_flow(
    recipient: str, customer_name: str = None, postcode_init: str = None
):
    await _async_wa_client.send_message(
        to=recipient,
        text="Please update your delivery address by filling the form below.",
        buttons=FlowButton(
            title="Update Address",
            flow_name="PostcodeSearchElai",
            flow_token=uuid.uuid4().hex,
            # mode=FlowStatus.DRAFT,
            flow_action_type=FlowActionType.NAVIGATE,
            flow_action_screen="START",  # The screen id to open when the user clicks the button
            flow_action_payload={
                "flow_name": "PostcodeSearchElai",
                "customer_id": recipient,
                "postcode_init": postcode_init,
            },
        ),
    )


async def send_request_payment_link(
    recipient: str,
    user_name: str,
    stripe_link: str,
    order_id: str,
    _async_wa_client: WhatsApp = _async_wa_client,
) -> Optional[dict]:
    await _async_wa_client.send_template(
        to=recipient,
        name="request_payment",
        language=TemplateLanguage.ENGLISH_UK,
        params=[
            BodyText.params(text=user_name),
            BodyText.params(text=order_id),
            URLButton.params(url_variable=stripe_link, index=0),
        ],
    )


async def send_reservation_link(
    recipient: str,
    user_name: str,
    reservation_id: str,
    _async_wa_client: WhatsApp = _async_wa_client,
) -> Optional[dict]:
    """
    Sends a WhatsApp template message with a reservation link.

    Args:
        _async_wa_client: An instance of the AsyncWhatsAppClient.
        recipient: The phone number of the recipient.
        user_name: The name of the user, to be included in the message.
        reservation_id: The reservation ID, used to generate the link.

    Returns:
        The result of the send_template call (likely a dictionary), or None on error.
    """
    try:
        reservation_link = await _async_wa_client.send_template(
            to=recipient,
            name="send_reservation_link",
            language=TemplateLanguage.ENGLISH_UK,
            params=[
                BodyText.params(text=f"{user_name}"),
                BodyText.params(text=f"{reservation_id}"),
                URLButton.params(url_variable=f"{reservation_id}", index=0),
            ],
        )
        return reservation_link
    except Exception as e:
        print(f"Error sending reservation link: {e}")
        return None


# %% Send catalog
async def send_catalog(
    recipient: str,
    _async_wa_client: WhatsApp = _async_wa_client,
) -> Optional[dict]:
    await _async_wa_client.send_message(
        to=recipient,
        text=waba_cat_settings.cat_link,  # noqa: F821 - legacy catalog integration is disabled
        preview_url=True,
    )
    return


# %% Send order reciept after payment
async def send_order_reciept_wa(
    recipient: str,
    receipt: List[str],
    _async_wa_client: WhatsApp = _async_wa_client,
) -> Optional[dict]:
    await _async_wa_client.send_template(
        to=recipient,
        name="payment_reciept_elai",
        language=TemplateLanguage.ENGLISH_UK,
        params=[
            BodyText.params(text=receipt[0]),
            BodyText.params(text=receipt[1]),
            BodyText.params(text=receipt[2]),
            BodyText.params(text=receipt[3]),
        ],
    )
    return


async def send_delayed_text(recipient: str, text: str, wait_time: int = 3):
    """
    Sends a text message to a recipient with a specified delay.

    Args:
        recipient: The phone number of the recipient.
        text: The message text to be sent.
        wait_time: The time in seconds to wait before sending the message (default is 3 seconds).

    """
    await asyncio.sleep(wait_time)
    await _async_wa_client.send_text(to=recipient, text=text)


# %% send product sections
async def send_product_sections(
    recipient: str,
    food_item_query: str,
    product_sections: List[ProductsSection],
    body: str = "matching or related items",
    _async_wa_client: WhatsApp = _async_wa_client,
) -> None:
    """
    Sends product sections via WhatsApp using the catalog.

    Args:
        recipient: The phone number of the recipient.
        food_item_query: The query used to generate product sections.
        product_sections: List of product sections to send.
        _async_wa_client: An instance of the AsyncWhatsApp client.
    """
    await _async_wa_client.send_products(
        to=recipient,
        catalog_id=waba_cat_settings.cat_id,  # noqa: F821 - legacy catalog integration is disabled
        title=f"{food_item_query}",
        body=body,
        product_sections=product_sections[:30],
    )


# %% Enquire shift availability (non-template version)
async def enquire_shift_availability_non_template(wa: WhatsApp, msg: Message):
    recipient = msg.sender
    shift_available_cb_data = CallbackButtonData(
        action="/shiftAvailability",
        recipient=recipient,
        human_msg="Yes",
    )
    shift_not_available_cb_data = CallbackButtonData(
        action="/shiftAvailability",
        recipient=recipient,
        human_msg="No",
    )
    msg_id = await _async_wa_client.send_message(
        to=recipient,
        header="🌟 Shift Availability 🌟",
        text="Are you available for deliveries today?",
        reply_to_message_id=None,
        buttons=[
            Button(
                title="Yes", callback_data=shift_available_cb_data.model_dump_json()
            ),
            Button(
                title="No",
                callback_data=shift_not_available_cb_data.model_dump_json(),
            ),
        ],
    )
    return msg_id


# %% Enquire shift availability (template version)
async def enquire_shift_availability(wa: WhatsApp, recipient: str, name: str):
    shift_available_cb_data = CallbackButtonData(
        action="/shiftAvailability",
        recipient=recipient,
        ai_msg="",
        human_msg="Yes",
    )
    shift_not_available_cb_data = CallbackButtonData(
        action="/shiftAvailability",
        recipient=recipient,
        ai_msg="",
        human_msg="No",
    )
    msg_id = await _async_wa_client.send_template(
        to=recipient,
        name="shift_availability",
        language=TemplateLanguage.ENGLISH_UK,
        params=[
            BodyText.params(text=name),
            QuickReplyButton.params(
                callback_data=shift_available_cb_data.model_dump_json(), index=0
            ),
            QuickReplyButton.params(
                callback_data=shift_not_available_cb_data.model_dump_json(), index=1
            ),
        ],
    )

    return msg_id


# %% Enquire admin availability (template version)
async def enquire_admin_availability(recipient: str):
    admin_availability_cb_data = CallbackButtonData(
        action="/adminAvailability",
        recipient=recipient,
    )
    msg_id = await _async_wa_client.send_template(
        to=recipient,
        name="alert_order_notification_resolve",
        language=TemplateLanguage.ENGLISH_UK,
        params=[
            BodyText.params(text="There"),
            QuickReplyButton.params(
                callback_data=admin_availability_cb_data.model_dump_json(), index=0
            ),
        ],
    )

    return msg_id


# %% This is the non-templated version
async def send_restaurant_order_confirmation(
    recipient: str,
    order_number: str,
    order_amount: str,
    order_items: str,
    order_time: int,
    order_type: str,
) -> Message:
    """Send the restaurant order confirmation as an interactive message."""
    accept_button = CallbackButtonData(
        action="/RestaurantOrder-Accept",
        order_number=order_number,
        order_time=order_time,
        order_type=order_type,
    )
    CallbackButtonData(
        action="/RestaurantOrder-Decline",
        order_number=order_number,
        order_time=order_time,
        order_type=order_type,
    )

    if order_type == "delivery":
        order_type_icon = " 🚚 "
    elif order_type == "takeaway":
        order_type_icon = " 🥡 "
    else:
        order_type_icon = " "

    return await _async_wa_client.send_message(
        to=recipient,
        header=(
            order_number
            + " "
            + order_amount
            + order_type_icon
            + order_type.capitalize()
        ),
        text=order_items,
        reply_to_message_id=None,
        buttons=[
            Button(title="Accept", callback_data=accept_button.model_dump_json()),
            # Button(title="Decline", callback_data=decline_button.model_dump_json()),
        ],
    )


# %%
# await enquire_admin_availability("447446933210")


# %% Ops escalation for late pickups / slow deliveries
async def notify_ops_rider_alert(
    *,
    phase: str,
    order_number: str,
    pickup_time: str,
    rider_id: str,
    rider_name: Optional[str] = None,
    rest_name: Optional[str] = None,
    rest_ref: Optional[str] = None,
) -> dict:
    """
    Escalates a late pickup or slow delivery to overwatch.

    Driven by job_rider_pickup_alerts() for alerts whose audience is 'ops'. Unlike the
    rider-facing alerts these never reach the rider, so this is a direct WhatsApp send
    rather than a run of the rider graph -- there is no agent thread to keep faithful.

    The wording is derived from the *actual* minutes past pickup, recomputed here, not
    from the configured offset that triggered the checkpoint: the background task can
    lag the sweep, and a checkpoint can fire later than its nominal moment.

    By the time this runs the SQL has already marked the checkpoint 'sent' on the 2xx,
    so anything that escapes here is an escalation lost permanently rather than retried
    on the next tick. get_overwatch_list() *raises* when the config row is missing;
    that is caught below so a missing overwatch_list degrades to a logged error rather
    than an unhandled exception reaching the router.

    Restaurant admins are a separate audience (see notify_rest_admins_rider_alert) with
    their own schedule and wording -- this function no longer messages them.

    Args:
        phase: 'awaiting_pickup' (not collected) or 'picked_up' (collected, undelivered)
        order_number: The order being escalated
        pickup_time: Scheduled pickup time, ISO string from a timestamptz column
        rider_id: Assigned rider, used as the label when rider_name is unavailable
        rider_name: Rider's display name, if the rider_master row resolved
        rest_name: Restaurant name for the message
        rest_ref: Restaurant reference, used as a label fallback

    Returns:
        dict: {"overwatch": "sent" | "failed"}
    """
    # pickup_time originates from a timestamptz column, so parse_db_iso yields an
    # aware datetime and this subtraction is safe.
    minutes_past = round(
        (datetime.now(timezone.utc) - parse_db_iso(pickup_time)).total_seconds() / 60
    )
    pickup_time_display = fmt_uk_time(pickup_time)

    rider_label = rider_name or rider_id
    rest_label = rest_name or rest_ref or "the restaurant"

    # Stay truthful if a negative offset is ever configured for an ops bucket.
    if minutes_past >= 0:
        when = f"{minutes_past} min past the {pickup_time_display} pickup time"
    else:
        when = f"{abs(minutes_past)} min before the {pickup_time_display} pickup time"

    if phase == "picked_up":
        text = (
            f"🚨 Order *{order_number}* at {rest_label}: {rider_label} collected but "
            f"has not delivered — {when}."
        )
    else:
        text = (
            f"🚨 Order *{order_number}* at {rest_label}: rider {rider_label} has still "
            f"not collected — {when}."
        )

    result = {"overwatch": "failed"}

    # WALogger fans out to every number in ordelo_config.overwatch_list and
    # prefixes the 🔴 level marker.
    try:
        wa_logger = await get_wa_logger()
        await wa_logger.critical(text)
        result["overwatch"] = "sent"
    except Exception as e:
        logger.error(f"Ops escalation for {order_number} did not reach overwatch: {e}")

    logger.info(f"Ops escalation sent for {order_number} (phase {phase}): {result}")
    return result


def rider_alert_text(phase: str, order_number: str, minutes_past: int, pickup_display: str, rider_label: str) -> str:
    """The restaurant-admin wording for a rider pickup alert (WhatsApp markup: *bold*).

    minutes_past < 0 means the pickup is still ahead (a heads-up). The Telegram notice builds on the same text."""
    if phase == "picked_up":
        return (
            f"🛵 Order *{order_number}*: rider {rider_label} collected but has not "
            f"delivered — {minutes_past} min past the {pickup_display} pickup time."
        )
    if minutes_past < 0:
        return (
            f"🛵 Order *{order_number}*: rider {rider_label} is due to collect at "
            f"{pickup_display} (in ~{abs(minutes_past)} min). Please have it ready."
        )
    return (
        f"⏰ Order *{order_number}*: rider {rider_label} has not yet collected — "
        f"{minutes_past} min past the {pickup_display} pickup time."
    )


async def notify_rest_admins_rider_alert(
    *,
    phase: str,
    order_number: str,
    pickup_time: str,
    rider_id: str,
    rider_name: Optional[str] = None,
    rest_ref: Optional[str] = None,
    rest_admins: Optional[List[str]] = None,
) -> dict:
    """
    Tells the restaurant's admins about a rider heading their way or running late.

    Driven by job_rider_pickup_alerts() for alerts whose audience is 'rest_admins'.
    Like the ops escalation, this never reaches the rider, so it is a direct WhatsApp
    send rather than a run of the rider graph.

    Unlike ops, this bucket is signed: a negative offset (default -10) is a heads-up
    before pickup so the kitchen has the order ready; a non-negative offset is a chase
    after pickup, mirroring notify_pickup_reminder's rider-facing wording. The wording
    is derived from the *actual* minutes to/past pickup, recomputed here, not from the
    configured offset -- the background task can lag the sweep.

    Recipients are isolated from each other so one bad contact cannot cost the others
    their message. By the time this runs the SQL has already marked the checkpoint
    'sent' on the 2xx, so a failed send here is lost permanently rather than retried.

    Args:
        phase: 'awaiting_pickup' (not yet collected) or 'picked_up' (collected,
            undelivered -- wired but inactive by default; see
            rider_alert_to_rest_admins_delivery_intervals)
        order_number: The order being escalated
        pickup_time: Scheduled pickup time, ISO string from a timestamptz column
        rider_id: Assigned rider, used as the label when rider_name is unavailable
        rider_name: Rider's display name, if the rider_master row resolved
        rest_ref: Restaurant reference, used when warning about missing admins
        rest_admins: Restaurant admin phone numbers; may be None or empty

    Returns:
        dict: {"admins_notified": int, "admins_failed": int}
    """
    # pickup_time originates from a timestamptz column, so parse_db_iso yields an
    # aware datetime and this subtraction is safe.
    minutes_past = round(
        (datetime.now(timezone.utc) - parse_db_iso(pickup_time)).total_seconds() / 60
    )
    pickup_time_display = fmt_uk_time(pickup_time)
    rider_label = rider_name or rider_id

    text = rider_alert_text(phase, order_number, minutes_past, pickup_time_display, rider_label)

    result = {"admins_notified": 0, "admins_failed": 0}

    # Dedupe the same way customer_hooks._notify_feedback_admins does.
    admins = list(dict.fromkeys(a for a in (rest_admins or []) if a))

    if not admins:
        logger.warning(
            f"Rest-admins pickup alert for {order_number}: no admins on record for "
            f"rest_ref={rest_ref}; nothing sent"
        )
        return result

    for admin in admins:
        try:
            await _async_wa_client.send_message(to=admin, text=text)
            result["admins_notified"] += 1
        except Exception as e:
            result["admins_failed"] += 1
            logger.error(
                f"Rest-admins pickup alert for {order_number} failed for admin {admin}: {e}"
            )

    logger.info(f"Rest-admins pickup alert sent for {order_number} (phase {phase}): {result}")
    return result
