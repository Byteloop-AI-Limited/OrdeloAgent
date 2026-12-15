"""
Thread webhook handler module for the Ordelo rider agent.
    . Processes thread lifecycle webhook events from database triggers
    . Runs system message injections for a thread
    . Sends goodbye messages to users via WhatsApp
    . Implements FastAPI router endpoints for thread management
    . Provides debug endpoints for state inspection by recipient or thread_id
  Functions/Classes:
    . RunSystemMessageRequest - Input model for system message execution
    . run_system_message - Executes rider graph with a system message
    . debug_state_values_path - Debug endpoint to view conversation state values
    . debug_state_path - Debug endpoint to view complete conversation state
    . debug_admin_state_path - Debug endpoint to view admin conversation state
    . debug_state_by_thread_path - Local saved-state lookup for both exact-ID debug routes
    . _read_peer_debug_state - Forwards local ORDELO_WA lookups to the owning app
    . _refuse_peer_thread - 404 for ORDELO_WA peer threads (S1 fence: the
      operations app never accesses peer checkpoints directly or drives peer threads)

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . thread (table, restaurant-agents): reads, named in code (passed to a query helper)
(end of database objects)
"""

# %%
import asyncio
import re
from typing import Optional

import httpx
from config import logger
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from pydantic import BaseModel

from config import client_ordelo, pg_settings
from ordelo.agents.agent_runner import (
    debug_state,
    debug_state_values,
    run_rider_agent_w_custom_msg,
)
from ordelo.agents.rider_agent import builder
from utils_common.lg_utils import shorten_state_messages
from utils_common.ordelo_wa.keys import is_peer_namespace, is_peer_thread_id

# %% Define Dependencies and routes

router = APIRouter(tags=["thread-hooks"])
LOCAL_DEBUG_HOST = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?", re.IGNORECASE)
PROXY_HEADERS = ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "cf-ray", "cf-connecting-ip")
PEER_DEBUG_URL = "http://127.0.0.1:3101/thread-hooks/debug-state-by-thread"
DEBUG_THREAD_RESPONSES = {
    403: {"description": "Open OrdeloAgent's Swagger directly on localhost:3100"},
    404: {"description": "Thread not found"},
    503: {"description": "Thread state unavailable"},
}


# %%
class RunSystemMessageRequest(BaseModel):
    thread_id: str
    recipient: Optional[str] = None
    update_message: str
    state_update_dict: Optional[dict] = None


def _refuse_peer_thread(thread_id: str) -> None:
    """ORDELO_WA peer threads belong to the peer app; refuse before any read or graph call."""
    if is_peer_namespace(thread_id):
        raise HTTPException(status_code=404, detail="Thread not found")


@router.post(
    "/run-system-message",
    summary="Run rider graph with a system message",
    description="""
    Runs the rider graph with a system message for a given thread_id.
    If recipient is not provided, it is fetched from the thread table.
    """,
)
async def run_system_message(request: RunSystemMessageRequest):
    _refuse_peer_thread(request.thread_id)
    recipient = request.recipient
    if not recipient:
        result = (
            client_ordelo.table("thread")
            .select("thread_id", "recipient")
            .eq("thread_id", request.thread_id)
            .eq("is_active", True)
            .execute()
        )
        logger.debug(f"Thread fetch result: {result}")
        if not result.data:
            raise HTTPException(
                status_code=404,
                detail=f"Thread not found or inactive: {request.thread_id}",
            )
        recipient = result.data[0]["recipient"]

    # Run exactly the named thread (R2): no longer reduced to "the rider's thread" by phone.
    ai_response = await run_rider_agent_w_custom_msg(
        recipient=recipient,
        system_msg=request.update_message,
        state_update_dict=request.state_update_dict,
        thread_id=request.thread_id,
    )
    if ai_response is None:
        raise HTTPException(status_code=404, detail=f"Thread not found or inactive: {request.thread_id}")
    return {
        "status": "success",
        "thread_id": request.thread_id,
        "recipient": recipient,
        "response": ai_response,
    }


@router.get("/debug-state-values")
async def debug_state_values_path(recipient: Optional[str] = "447448440754"):
    debug_stack = await debug_state_values(recipient)
    return debug_stack


@router.get("/debug-state")
async def debug_state_path(recipient: Optional[str] = "447448440754"):
    debug_stack = await debug_state(recipient)
    return debug_stack


@router.get("/debug-admin-state")
async def debug_admin_state_path(recipient: Optional[str] = "447448440754"):
    debug_stack = await debug_state(recipient)
    return debug_stack


async def _read_peer_debug_state(thread_id: str) -> JSONResponse:
    if not is_peer_thread_id(thread_id):
        return JSONResponse({"detail": "Thread not found"}, status_code=404)

    try:
        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
            upstream = await client.get(PEER_DEBUG_URL, params={"thread_id": thread_id})
        if upstream.status_code == 404:
            return JSONResponse({"detail": "Thread not found"}, status_code=404)
        upstream.raise_for_status()
        body = upstream.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Local Ordelo WhatsApp thread lookup unavailable error_type={}", type(exc).__name__)
        raise HTTPException(503, "Local Ordelo WhatsApp thread state unavailable") from None

    if (not isinstance(body, dict) or body.get("thread_id") != thread_id
            or not isinstance(body.get("is_active"), bool) or not isinstance(body.get("state"), dict)):
        raise HTTPException(503, "Local Ordelo WhatsApp returned an invalid thread state")
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


@router.get(
    "/debug-thread",
    summary="Debug Thread",
    operation_id="debug_thread_path_thread_hooks_debug_thread_get",
    responses=DEBUG_THREAD_RESPONSES,
)
@router.get("/debug-state-by-thread", responses=DEBUG_THREAD_RESPONSES)
async def debug_state_by_thread_path(thread_id: str, request: Request, response: Response):
    """Read an active or closed thread from OrdeloAgent's local Swagger on port 3100.

    OrdeloAgent looks up rider threads directly and forwards `ORDELO_WA` lookups to the local WhatsApp agent.
    """
    # The Cloudflare connector also connects over loopback. Require a loopback
    # Host and reject proxy headers before looking up any thread.
    if (request.client is None or request.client.host not in {"127.0.0.1", "::1"}
            or not LOCAL_DEBUG_HOST.fullmatch(request.headers.get("host", ""))
            or any(header in request.headers for header in PROXY_HEADERS)):
        raise HTTPException(403, "Open OrdeloAgent's local Swagger at http://localhost:3100/docs to inspect threads.")
    if is_peer_namespace(thread_id):
        return await _read_peer_debug_state(thread_id)

    try:
        result = await asyncio.to_thread(
            lambda: client_ordelo.table("thread")
            .select("recipient, agent")
            .eq("thread_id", thread_id)
            .limit(1)
            .execute()
        )
        if not result.data or is_peer_namespace(result.data[0].get("agent")):
            return JSONResponse({"detail": "Thread not found"}, status_code=404)

        pool = await pg_settings.get_pool()
        graph = builder.compile(checkpointer=AsyncPostgresSaver(pool))
        config = {"configurable": {"thread_id": thread_id, "recipient": result.data[0]["recipient"]}}
        snapshot = await graph.aget_state(config=config)
        state = dict(snapshot.values)
        state["messages"] = shorten_state_messages(state.get("messages", []))
    except Exception as exc:
        logger.warning("Thread state unavailable error_type={}", type(exc).__name__)
        raise HTTPException(503, "Thread state unavailable") from None

    response.headers["Cache-Control"] = "no-store"
    return state
