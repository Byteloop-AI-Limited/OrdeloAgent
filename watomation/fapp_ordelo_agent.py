"""
FastAPI application for Ordelo WhatsApp automation service.
    . Configures FastAPI routers and WhatsApp handlers for agent workflows
    . Manages PostgreSQL checkpoints and Supabase-backed thread access
    . Exposes diagnostic endpoints for debugging agent state and flows
    . Serves as entry point when running OrdeloAgent with WhatsApp integration
    . Includes the pg_cron-woken sweep hooks (watomation/routers/sweep_hooks.py, ADR 0019): rider invite alerts, the
      customer outbox, the web lifecycle and the daily price audit. The lifespan starts no background loop.
    . Serves Telegram webhooks (restaurant-admin bot; rider bot when configured) and builds/closes the Telegram bot registry
  Functions/Classes:
    . app - FastAPI application instance
    . custom_404_handler - Handles 404 errors with template response
    . get_details - Returns WhatsApp business profile and callback info
    . get_threads - Lists conversation threads for a recipient
    . get_restaurant_details - Returns restaurant config and webhook URLs
    . echo_request - Echoes inbound payloads for validation
    . debug_state_path - Gets LangGraph debug stack for a recipient
    . debug_state_by_thread_path - Gets debug stack for a specific thread
    . wa - WhatsApp client configured with message, callback, and flow handlers

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . app_url (table, ordelo_datamodels/platform/app_url.sql): named in code (passed to a query helper)
  . restaurant_master (table, ordelo_datamodels/core/restaurant_master.sql): named in code (passed to a query helper)
  . thread (table, restaurant-agents): reads, named in code (passed to a query helper)
(end of database objects)
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, Request, HTTPException, Depends
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
import uvicorn
from pywa_async import WhatsApp, filters
from pywa_async import handlers
from pywa.types.flows import FlowRequestActionType

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from config import waba_business_settings, pg_settings, client_ordelo
from channels.telegram.bots import close_registry, default_registry
from watomation.routers import pause_hooks, rider_offer_alerts, sweep_hooks, telegram_order_alerts, telegram_webhook, web_hooks
from watomation.routers import telegram_receipt_print
from utils_common.web_ordering.common import WebError
from utils_common.ordelo_wa.keys import ORDELO_WA_APP_KEY, is_peer_namespace
from ordelo.agents.rider_agent import builder
from ordelo.agent_app_handlers import (
    debug_state,
    debug_state_by_thread,
)
from utils_common.waba_utils.wa_senders import enquire_shift_availability_non_template
from watomation.routers import (
    rest_admin_auth_session,
    sys_admin_auth_session,
    sys_admin_env,
    env_hooks,
    customer_hooks,
    customer_support_hooks,
    delivery_hooks,
    location_hooks,
    takeaway_hooks,
    twilio_webhook,
    order_hooks,
    payment_hooks,
    thread_hooks,
    wa_location_hooks,
)

from watomation.on_message_wa_handler import (
    reset_thread,
    test_delivery,
    process_wa_msg,
    test_flow,
    clear_dispatch,
    send_live_map_location,
    send_closed_message,
    OUT_OF_HOURS_FILTER,
    WHEN_RESET,
    TEST_DELIVERY,
    CLEAR_DISPATCH,
    LIVE_LOCATION,
    TEST_FLOW,
    LOGIN_FILTER,
    handle_login_wa_msg,
    SYSADMIN_FILTER,
    handle_sysadmin_wa_msg,
)
from watomation.on_callback_wa_handler import (
    dispatch_response,
    handle_sim_order_response,
    rider_request_location,
    rider_cancel_confirm,
    handle_shift_availability,
    handle_admin_availability,
    admin_collection_ready,
    admin_takeaway_ready,
    admin_takeaway_collected,
    admin_adjust_pickup_time,
    restaurant_order_accept_decline_handler,
    handle_pickup_time_selection,
    IS_DISPATCH_RESPONSE,
    IS_SIM_ORDER_RESPONSE,
    IS_LOCATION_REQUEST,
    IS_CANCEL_CONFIRM,
    IS_CANCEL_REASON,
    rider_cancel_reason,
    IS_SHIFT_AVAILABILITY,
    IS_ADMIN_AVAILABILITY,
    IS_RESTAURANT_ORDER_ACCEPT_DECLINE,
    IS_PICKUP_TIME,
    IS_ADMIN_COLLECTION_READY,
    IS_ADMIN_ADJUST_PICKUP_TIME,
    IS_ADMIN_TAKEAWAY_READY,
    IS_ADMIN_TAKEAWAY_COLLECTED,
)
from watomation.on_wa_location_handler import handle_wa_location_message
from watomation.on_flow_request_wa_handler import (
    on_customer_address_flow,
    on_customer_address_flow_data_exchange,
    on_customer_address_flow_completion,
)
from watomation.on_flow_request_postcode_search import (
    on_pc_search_init,
    on_ip_pc,
)


# %%
# Configure logging settings
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s"
)

# %% define fastapi
POOL_MIN_SIZE = 10
POOL_MAX_SIZE = 25

# %% Define Lifespan Events

# Define and set the app, call import soon after
@asynccontextmanager
async def lifespan(app):
    app.state.telegram_bots = default_registry()
    try:
        yield
    finally:
        await close_registry(app.state.telegram_bots)


app = FastAPI(title="OrdeloAgent", lifespan=lifespan)

templates = Jinja2Templates(directory="watomation/routers/templates")


@app.exception_handler(404)
async def custom_404_handler(request: Request, exc: StarletteHTTPException):
    return templates.TemplateResponse(
        "404.html",
        {"request": request},
        status_code=404,
    )


# %% Add routers
app.include_router(rest_admin_auth_session.router)
app.include_router(sys_admin_auth_session.router)
app.include_router(sys_admin_env.router)
app.include_router(customer_hooks.router, prefix="/customer-hooks")
app.include_router(customer_support_hooks.router, prefix="/customer-support")
app.include_router(delivery_hooks.router, prefix="/delivery-hooks")
app.include_router(location_hooks.router, prefix="/location-hooks")
app.include_router(takeaway_hooks.router, prefix="/takeaway-hooks")
app.include_router(thread_hooks.router, prefix="/thread-hooks")
app.include_router(twilio_webhook.router, prefix="/twilio-webhook")
app.include_router(order_hooks.router, prefix="/order-hooks")
app.include_router(payment_hooks.router, prefix="/payment-hooks")
app.include_router(wa_location_hooks.router)
app.include_router(web_hooks.router, prefix="/web")
app.include_router(telegram_webhook.router)
app.include_router(telegram_order_alerts.router)
app.include_router(telegram_receipt_print.router)  # GET print page behind the kitchen receipt's Print button
app.include_router(rider_offer_alerts.router)
app.include_router(pause_hooks.router)  # POST /pause-hooks/sweep (job_pause_sweep, R5-R6)
app.include_router(sweep_hooks.router)  # pg_cron-woken sweeps (ADR 0019)
app.include_router(env_hooks.router)  # pg_cron-woken environment watch (ADR 0027)

@app.exception_handler(WebError)
async def web_error_handler(request, exc):
    from fastapi.responses import JSONResponse
    return JSONResponse(exc.body, status_code=exc.status, headers=web_hooks.PRIVATE)

# %% DEFINE WA
if not waba_business_settings.app_secret:
    raise RuntimeError("WhatsApp app secret is required for authenticated dashboard login")

wa: WhatsApp = WhatsApp(
    token=waba_business_settings.token,
    server=app,
    verify_token=waba_business_settings.verify_token,
    phone_id=waba_business_settings.phone_id,
    validate_updates=True,
    app_secret=waba_business_settings.app_secret,
    continue_handling=False,
    business_private_key=waba_business_settings.private_key,
    business_private_key_password=waba_business_settings.private_key_password,
    # handlers_modules=[on_message_wa_handler, on_flow_request_wa_handler]
)

SHIFT_UPDATE = filters.contains("/shift", ignore_case=True)


# %% Add WA On Msg handlers
wa.add_handlers(
    # handlers.MessageHandler(callback=send_closed_message, filters=OUT_OF_HOURS_FILTER),
    handlers.MessageHandler(callback=handle_login_wa_msg, filters=LOGIN_FILTER),
    handlers.MessageHandler(callback=handle_sysadmin_wa_msg, filters=SYSADMIN_FILTER),
    handlers.MessageHandler(callback=reset_thread, filters=WHEN_RESET),
    handlers.MessageHandler(callback=test_delivery, filters=TEST_DELIVERY),
    handlers.MessageHandler(callback=clear_dispatch, filters=CLEAR_DISPATCH),
    handlers.MessageHandler(callback=test_flow, filters=TEST_FLOW),
    handlers.MessageHandler(callback=send_live_map_location, filters=LIVE_LOCATION),
    handlers.CallbackButtonHandler(
        callback=admin_adjust_pickup_time,
        filters=IS_ADMIN_ADJUST_PICKUP_TIME,
    ),
    handlers.CallbackButtonHandler(
        callback=admin_collection_ready,
        filters=IS_ADMIN_COLLECTION_READY,
    ),
    handlers.CallbackButtonHandler(
        callback=admin_takeaway_ready,
        filters=IS_ADMIN_TAKEAWAY_READY,
    ),
    handlers.CallbackButtonHandler(
        callback=admin_takeaway_collected,
        filters=IS_ADMIN_TAKEAWAY_COLLECTED,
    ),
    handlers.MessageHandler(
        callback=enquire_shift_availability_non_template, filters=SHIFT_UPDATE
    ),
    handlers.MessageHandler(callback=handle_wa_location_message, filters=filters.location),
    # handlers.MessageHandler(callback=process_byteloop_agent),
    handlers.MessageHandler(callback=process_wa_msg),
    handlers.CallbackButtonHandler(
        callback=handle_sim_order_response, filters=IS_SIM_ORDER_RESPONSE
    ),
    handlers.CallbackButtonHandler(
        callback=dispatch_response, filters=IS_DISPATCH_RESPONSE
    ),
    handlers.CallbackButtonHandler(
        callback=rider_request_location, filters=IS_LOCATION_REQUEST
    ),
    handlers.CallbackButtonHandler(callback=rider_cancel_confirm, filters=IS_CANCEL_CONFIRM),
    handlers.CallbackSelectionHandler(callback=rider_cancel_reason, filters=IS_CANCEL_REASON),
    handlers.CallbackButtonHandler(
        callback=handle_shift_availability, filters=IS_SHIFT_AVAILABILITY
    ),
    handlers.CallbackButtonHandler(
        callback=handle_admin_availability, filters=IS_ADMIN_AVAILABILITY
    ),
    handlers.CallbackButtonHandler(
        callback=restaurant_order_accept_decline_handler,
        filters=IS_RESTAURANT_ORDER_ACCEPT_DECLINE,
    ),
    handlers.CallbackButtonHandler(
        callback=handle_pickup_time_selection,
        filters=IS_PICKUP_TIME,
    ),
    handlers.FlowCompletionHandler(callback=on_customer_address_flow_completion),
)

# %% Add WA Flow Request handlers
wa.add_flow_request_handler(
    handlers.FlowRequestHandler(
        endpoint="/customer-address-capture",
        callback=on_customer_address_flow,
    )
).add_handler(
    callback=on_customer_address_flow_data_exchange,
    action=FlowRequestActionType.DATA_EXCHANGE,
    screen="START",
    filters=None,
)

wa.add_flow_request_handler(
    handlers.FlowRequestHandler(
        endpoint="/flows/postcode-search",
        callback=on_pc_search_init,
    )
).add_handler(
    callback=on_ip_pc,
    action=FlowRequestActionType.DATA_EXCHANGE,
    screen="START",
    filters=None,
)


# %% debug
@app.get("/details")
async def get_details():
    from config import _async_wa_client as wa
    from config.params import get_restaurant_base_url_async

    business_phone_number = await wa.get_business_phone_number()
    phone_id = waba_business_settings.phone_id
    verified_named = business_phone_number.verified_name
    phone_num = business_phone_number.display_phone_number
    webhook_configuration = business_phone_number.webhook_configuration[
        "whatsapp_business_account"
    ]
    callback_url = waba_business_settings.callback_url

    # Fetch base URLs dynamically
    elas_base_url = await get_restaurant_base_url_async("ELAS")
    ordelo_base_url = await get_restaurant_base_url_async("ORDELO")
    sfcs_base_url = await get_restaurant_base_url_async("SFCS")
    restaurant_menu_url = await get_restaurant_base_url_async("RESTAURANT_MENU")

    return {
        "verified_name": verified_named,
        "phone_id": str(phone_id),
        "display_phone_num": phone_num,
        "callback_url": callback_url,
        "webhook_configuration": webhook_configuration,
        "elas_base_url": elas_base_url,
        "ordelo_base_url": ordelo_base_url,
        "sfcs_base_url": sfcs_base_url,
        "restaurant_menu_url": restaurant_menu_url,
    }


@app.get("/restaurant-details/{rest_ref}")
async def get_restaurant_details(rest_ref: str):
    from config.params import (
        WEBHOOK_PATHS,
        get_restaurant_base_url_async,
        get_restaurant_webhook_url_async,
    )
    from ordelo_datamodels.restaurant_master_pymodel import RestaurantMaster

    rest_ref = rest_ref.upper()
    try:
        base_url = await get_restaurant_base_url_async(rest_ref)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    webhook_urls = {}
    for webhook_type in WEBHOOK_PATHS.keys():
        try:
            webhook_urls[webhook_type] = await get_restaurant_webhook_url_async(
                rest_ref, webhook_type
            )
        except ValueError:
            continue  # Skip if webhook type not configured for this restaurant

    if not webhook_urls:
        raise HTTPException(
            status_code=400,
            detail=f"No webhook config found for rest_ref={rest_ref}",
        )

    return {
        "rest_ref": rest_ref,
        "base_url": base_url,
        "webhook_urls": webhook_urls,
        "admins": RestaurantMaster.get_admins_for(rest_ref),
    }


# %% Reset operational lookup caches (diagnostic)
@app.post("/internal/cache/reset")
@app.post("/restaurant-base-url-cache/reset", include_in_schema=False)
async def reset_restaurant_base_url_cache_endpoint(
    rest_ref: Optional[str] = None,
    restaurant_apps: bool = True,
):
    """Reset Ordelo's process-local operational lookup caches.

    ``/internal/cache/reset`` is the shared operational endpoint used by the
    Restaurant Applications, which post here with no ``rest_ref`` and expect
    the same response shape their own reset routes use:
    ``{"scope": "all", "removed_entries": {...}}``.  The former
    ``/restaurant-base-url-cache/reset`` path remains available for existing
    callers.

    If ``rest_ref`` is provided, it limits the base-URL and RestaurantMaster
    eviction to that restaurant, and the response's ``scope`` reports the
    restaurant reference instead of ``"all"``.  The shared Overwatch and
    dashboard and Ordelo customer API URL entries are always cleared.  Without ``rest_ref``, every
    entry in each cache is cleared.  This affects only the current Ordelo
    process.

    The restaurant apps (ELAS, SFCS, BNAT) keep their own copy of the configuration, so this endpoint also posts their
    reset (every app, or only the one named by ``rest_ref``); ``restaurant_apps=false`` skips that. The outcome of each
    app is in ``restaurant_apps`` of the response; a failing app never fails this reset.
    """
    from config.params import (
        reset_app_url_cache,
        reset_overwatch_list_cache,
        reset_restaurant_base_url_cache,
    )
    from ordelo_datamodels.restaurant_master_pymodel import reset_restaurant_master_cache

    from utils_common.ordelo_wa.app_url import reset_ordelo_wa_app_url_cache

    removed_base_url = reset_restaurant_base_url_cache(rest_ref)
    removed_overwatch = reset_overwatch_list_cache()
    removed_rest_master = reset_restaurant_master_cache(rest_ref)
    removed_app_url = reset_app_url_cache()
    removed_ordelo_wa_url = reset_ordelo_wa_app_url_cache()
    from utils_common.restaurant_app_cache import reset_restaurant_app_caches

    # After this process's own caches are cleared, so the app hosts are read fresh from ordelo_config.
    app_results = await reset_restaurant_app_caches(rest_ref) if restaurant_apps else []
    return {
        "scope": rest_ref.upper() if rest_ref else "all",
        "removed_entries": {
            "base_url": removed_base_url,
            "overwatch_list": removed_overwatch,
            "restaurant_master": removed_rest_master,
            "app_url": removed_app_url,
            "ordelo_wa_app_url": removed_ordelo_wa_url,
        },
        "restaurant_apps": app_results,
    }


# %% get threads for id
@app.get("/threads", dependencies=[Depends(sys_admin_auth_session.require_sys_admin)])
async def get_threads(recipient: Optional[str] = "447448440754"):
    threads = await asyncio.to_thread(
        lambda: client_ordelo.table("thread")
        .select("thread_id, agent, dtts, is_active")
        .eq("recipient", recipient)
        .order("dtts", desc=True)
        .execute()
    )
    # ORDELO_WA peer conversations belong to the peer app: never listed here (S0 fence).
    return [
        {k: v for k, v in row.items() if k != "agent"}
        for row in threads.data
        if row.get("agent") != ORDELO_WA_APP_KEY and not is_peer_namespace(row.get("thread_id"))
    ]


# %%
@app.post("/echo")
async def echo_request(request: Request):
    body = (
        await request.json()
        if request.headers.get("content-type", "").startswith("application/json")
        else await request.body()
    )
    # print(f"Incoming /echo request: {request.method} {request.url}")
    # print(f"Headers: {dict(request.headers)}")
    print(f"Body: {body}")
    return {"received": body}


# %% Debug state


@app.get("/debug-state", dependencies=[Depends(sys_admin_auth_session.require_sys_admin)])
async def debug_state_path(recipient: Optional[str] = "447448440754"):
    pool = await pg_settings.get_pool()
    checkpointer = AsyncPostgresSaver(pool)
    graph = builder.compile(checkpointer=checkpointer)
    debug_stack = await debug_state(recipient, graph, pool)
    return debug_stack


@app.get("/debug-state-by-thread", dependencies=[Depends(sys_admin_auth_session.require_sys_admin)])
async def debug_state_by_thread_path(thread_id: str):
    # ORDELO_WA peer threads belong to the peer app; refuse before any read or graph call (S0 fence).
    if is_peer_namespace(thread_id):
        raise HTTPException(status_code=404, detail="Thread not found")
    pool = await pg_settings.get_pool()
    checkpointer = AsyncPostgresSaver(pool)
    graph = builder.compile(checkpointer=checkpointer)

    # Get thread using thread_id
    thread = (
        client_ordelo.table("thread")
        .select("thread_id, recipient")
        .eq("thread_id", thread_id)
        .execute()
        .data[0]
    )
    debug_stack = await debug_state_by_thread(
        thread["recipient"], thread_id, graph, pool
    )
    return debug_stack


# %%
if __name__ == "__main__":
    uvicorn.run(
        "watomation.fapp_ordelo_agent:app", host="0.0.0.0", port=3100, reload=True
    )
