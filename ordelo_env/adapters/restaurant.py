"""Restaurant mode and post-commit cache invalidation.

Database objects (definitions under ordelo_datamodels/):
  . restaurant_master (core/restaurant_master.sql): RestaurantClient.read_mode.
  . restaurant_set_mode (restaurant_admin/restaurant_mode.sql): RestaurantClient.set_mode via ordelo.restaurant_mode.
(end of database objects)
"""

import asyncio
from collections.abc import Callable
from typing import Any, Protocol

from ..model import RESTAURANT_STATES, UNKNOWN, Restaurant, Rider, origin
from . import TIMEOUT, Adapter, Change, HttpClient, Observation, Result
from .ordelo_config_url import ConfigReader, service_db


class ModeClient(Protocol):
    async def read_mode(self, ref: str) -> tuple[str, str | None]: ...
    async def set_mode(self, ref: str, mode: str, riders: list[Rider], actor: str) -> Result: ...


class RestaurantClient:
    def __init__(self, db: Callable[[], Any] = service_db):
        self.db = db

    async def read_mode(self, ref: str) -> tuple[str, str | None]:
        def read() -> tuple[str, str | None]:
            rows = (
                self.db().table("restaurant_master").select("mode,mode_since")
                .eq("rest_ref", ref).limit(2).execute().data
            )
            return (rows[0]["mode"], rows[0]["mode_since"]) if len(rows) == 1 else (UNKNOWN, None)

        return await asyncio.to_thread(read)

    async def set_mode(self, ref: str, mode: str, riders: list[Rider], actor: str) -> Result:
        from ordelo.restaurant_mode import set_mode

        outcome = await set_mode(ref, mode, riders, by=actor)
        return Result(outcome.result, outcome.details)


class RestaurantAdapter(Adapter):
    health_path = "/docs"

    def __init__(
        self, restaurant: Restaurant, mode: ModeClient, config: ConfigReader, http: HttpClient,
    ):
        self.restaurant = restaurant
        self.mode = mode
        self.config = config
        self.http = http

    async def observe(self) -> Observation:
        try:
            mode, since = await self.mode.read_mode(self.restaurant.rest_ref)
        except Exception:
            mode, since = UNKNOWN, None
        return Observation(mode if mode in RESTAURANT_STATES else UNKNOWN, since=since)

    async def current_url(self) -> str | None:
        return await self.config.read_url("ORDELO_APP_URL")

    async def plan(
        self, target: str, *, current: Observation | None = None, retry_reset: bool = False
    ) -> list[Change]:
        current = current if current is not None else await self.observe()
        if current.actual == target:
            return [Change("retry_cache_resets")] if retry_reset else []
        return [Change("set_mode_and_reset_caches")]

    async def apply(
        self, target: str, *, current: Observation | None = None, actor: str = "ordelo-env", retry_reset: bool = False
    ) -> Result:
        if current is None:
            current = await self.observe()
            if current.actual == UNKNOWN:
                return Result("unknown_actual_use_force")
        if current.actual == target and not retry_reset:
            return Result("unchanged")
        ref = self.restaurant.rest_ref
        if retry_reset:
            detail: dict[str, Any] = {"retry": True}
        else:
            # Unknown + --force may be leaving test; SQL ignores the list on
            # non-test transitions and owns the actual rider business rules.
            riders = list(self.restaurant.riders) if target == "test" or current.actual in ("test", UNKNOWN) else []
            outcome = await self.mode.set_mode(ref, target, riders, actor)
            detail = {**outcome.detail, "mode_result": outcome.result}
            if outcome.result == "same_mode":
                return Result("unchanged", detail)
            if outcome.result != "ok":
                return Result(outcome.result, detail)
        resets = [
            await self._reset("ORDELO_APP_URL", "/internal/cache/reset", {"rest_ref": ref}),
            await self._reset(f"{ref}_APP_URL", "/internal/cache/reset", {"scope": "restaurant_master"}, optional=True),
            await self._reset("RESTAURANT_MENU_APP_URL", "/api/reset-config-cache", {}),
        ]
        detail["resets"] = resets
        return Result("reset_failed" if any(row["result"] == "failed" for row in resets) else "ok", detail)

    async def _reset(
        self, key: str, path: str, params: dict[str, str], *, optional: bool = False
    ) -> dict[str, Any]:
        detail: dict[str, Any] = {"key": key, "path": path, "params": params}
        try:
            url = await self.config.read_url(key)
            if url is None and optional:
                return {**detail, "result": "skipped", "reason": "not_configured"}
            base = origin(url)
            if not base:
                return {**detail, "result": "failed", "reason": "missing_or_invalid_url"}
            response = await self.http.post(base + path, params=params, timeout=TIMEOUT, follow_redirects=False)
            return {
                **detail, "host": base, "http_status": response.status_code,
                "result": "ok" if 200 <= response.status_code < 300 else "failed",
            }
        except Exception as exc:
            return {**detail, "result": "failed", "reason": type(exc).__name__}
