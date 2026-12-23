"""Environment switching for the System dashboard: three routes over the switching module.
    . Thin: validate, call `Switchboard` (ordelo_env/switchboard.py), map the result. Every rule lives there.
    . All routes need the sys-admin session (require_sys_admin); the audit actor is `sys-admin:<phone>`.
    . The web portal may switch only the `ordelo_stack` members and one restaurant: the limit is enforced here with
      `resolve(..., portal_only=True)` for plan AND apply. There is no `force`; unknown body fields are rejected.
    . The board and its `httpx.AsyncClient` are built per request by `get_board_opener` (a FastAPI dependency, so
      tests pass fakes). Nothing is shared between requests and importing this module reads no settings.
    . Apply runs in its own task, shielded from request cancellation, with its client open until it ends. Once
      writes begin they finish even if the browser or the proxy gives up; the page then re-reads the status.
    . Errors are a top-level `{"error": code}` (the shape the FE proxy uses), including the shared 401/503 of
      require_sys_admin. Only stable codes are returned: never exception text, which could hold a secret.
  Functions/Classes:
    . get_board_opener
    . PlanRequest
    . ApplyRequest
    . get_env
    . plan_env
    . apply_env
  Key Endpoints:
    . GET  /sys-admin/env        - status of services and restaurants
    . POST /sys-admin/env/plan   - what a switch would change; writes nothing
    . POST /sys-admin/env/apply  - the switch, if the plan is still the one the person saw (else 409)

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . ordelo_env_switch_log (table, ordelo_datamodels/platform/ordelo_env_switch_log.sql): read and appended through the switching module
  . restaurant_mode_options (function, ordelo_datamodels/restaurant_admin/restaurant_mode.sql): read through the switching module
  . restaurant_set_mode (function, ordelo_datamodels/restaurant_admin/restaurant_mode.sql): called through the switching module
(end of database objects)
"""

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field

from config import logger
from ordelo_env.switchboard import Switchboard, TargetError, build_switchboard
from watomation.routers.sys_admin_auth_session import require_sys_admin

BoardOpener = Callable[[], AbstractAsyncContextManager[Switchboard]]

# Same-code statuses; a TargetError code not listed here is still a caller error.
_TARGET_STATUS = {"bad_target": 400, "not_switchable": 403, "restaurants_unavailable": 503}

# Apply tasks are held here so the event loop cannot drop them while nobody awaits the result.
_apply_tasks: set[asyncio.Task] = set()


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status, headers={"Cache-Control": "no-store"})


class _EnvRoute(APIRoute):
    """Turn every error of these routes into `{"error": code}`, whichever dependency or handler raised it."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def guarded(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError:
                return _error(422, "validation_error")  # no input echoed back
            except TargetError as exc:
                return _error(_TARGET_STATUS.get(exc.code, 400), exc.code)
            except HTTPException as exc:
                return _error(exc.status_code, str(exc.detail))

        return guarded


router = APIRouter(prefix="/sys-admin/env", tags=["sys_admin"], route_class=_EnvRoute)


def get_board_opener() -> BoardOpener:
    """The factory of one board and its own http client. Override this in tests."""

    @asynccontextmanager
    async def open_board():
        async with httpx.AsyncClient() as http:
            yield build_switchboard(http)

    return open_board


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    names: list[str] = Field(min_length=1)
    to: str = Field(min_length=1)


class PlanRequest(_Body):
    pass


class ApplyRequest(_Body):
    plan_id: str = Field(min_length=1)


def _split(rows: list[dict]) -> tuple[list[dict], list[dict], str | None]:
    """Services, restaurants, and the text of the `restaurant_list` marker row (kept out of the rows)."""
    services = [row for row in rows if row.get("kind") == "service"]
    restaurants = [row for row in rows if row.get("kind") == "restaurant"]
    marker = next((row for row in rows if row.get("kind") == "restaurant_list"), None)
    return services, restaurants, (marker.get("error") if marker else None)


@router.get("", summary="Status of every service and restaurant")
async def get_env(_: str = Depends(require_sys_admin), opener: BoardOpener = Depends(get_board_opener)):
    async with opener() as board:
        rows = await board.status()
        services, restaurants, restaurants_error = _split(rows)
        options: dict[str, dict] = {}
        if restaurants_error is None:
            # Read once per board, so this is the list status just used.
            options = {option["rest_ref"]: option for option in await board.restaurant_options()}
        stack = list(board.env.stack)
        return JSONResponse(
            {
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "stack": stack,
                # A service is switchable from the portal only as a stack member (no restaurant list needed).
                "services": [{**row, "switchable": row["name"] in stack} for row in services],
                # Options go under their own key so they can never overwrite a status field.
                "restaurants": [{**row, "options": options.get(row["name"])} for row in restaurants],
                "restaurants_error": restaurants_error,
            },
            headers={"Cache-Control": "no-store"},
        )


@router.post("/plan", summary="Plan a switch; writes nothing")
async def plan_env(
    body: PlanRequest, _: str = Depends(require_sys_admin), opener: BoardOpener = Depends(get_board_opener),
):
    async with opener() as board:
        names = await board.resolve(body.names, to=body.to, portal_only=True)
        plan = await board.plan(names, body.to)
    return JSONResponse({"plan_id": plan.id, "rows": plan.rows}, headers={"Cache-Control": "no-store"})


def _apply_finished(task: asyncio.Task) -> None:
    _apply_tasks.discard(task)
    if task.cancelled():
        logger.error("[sys_admin_env] apply task was cancelled")
        return
    exc = task.exception()  # also marks it retrieved
    if exc is not None and not isinstance(exc, TargetError):
        # The class only: the text of an error can hold a secret. Logged even when nobody is waiting any more.
        logger.error(f"[sys_admin_env] apply failed: {type(exc).__name__}")


async def _run_apply(opener: BoardOpener, body: ApplyRequest, actor: str):
    async with opener() as board:
        names = await board.resolve(body.names, to=body.to, portal_only=True)
        return await board.apply(names, body.to, plan_id=body.plan_id, actor=actor)


@router.post("/apply", summary="Apply a switch the person confirmed")
async def apply_env(
    body: ApplyRequest, phone: str = Depends(require_sys_admin), opener: BoardOpener = Depends(get_board_opener),
):
    task = asyncio.create_task(_run_apply(opener, body, f"sys-admin:{phone}"))
    _apply_tasks.add(task)
    task.add_done_callback(_apply_finished)
    try:
        # shield: if this request is cancelled the task keeps going and finishes its writes.
        outcome = await asyncio.shield(task)
    except TargetError:
        raise
    except asyncio.CancelledError:
        raise
    except Exception:
        # Some writes may have happened; the page re-reads the status.
        return _error(500, "apply_failed")
    if outcome.result == "plan_changed":
        return JSONResponse(
            {"error": "plan_changed", "plan_id": outcome.plan.id, "rows": outcome.plan.rows},
            status_code=409, headers={"Cache-Control": "no-store"},
        )
    return JSONResponse({"rows": outcome.rows, "summary": outcome.summary}, headers={"Cache-Control": "no-store"})
