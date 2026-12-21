"""Read or conditionally update the existing URL row for one service.

Database objects (definitions under ordelo_datamodels/):
  . ordelo_config (core/ordelo_config.sql): ConfigClient.read_url and replace_url.
(end of database objects)
"""

import asyncio
from collections.abc import Callable
from typing import Any, Protocol

from ..model import Service, origin
from . import TIMEOUT, Change, HttpClient, Observation, Result, UrlAdapter


def service_db() -> Any:
    from config import client_ordelo_service

    return client_ordelo_service


class ConfigReader(Protocol):
    async def read_url(self, key: str) -> str | None: ...


class ConfigStore(ConfigReader, Protocol):
    async def replace_url(self, key: str, old: str, new: str) -> bool: ...


class ConfigClient:
    def __init__(self, db: Callable[[], Any] = service_db):
        self.db = db

    async def read_url(self, key: str) -> str | None:
        def read() -> str | None:
            rows = self.db().table("ordelo_config").select("config_value").eq("config_key", key).limit(2).execute().data
            if not rows:
                return None
            if len(rows) != 1 or not isinstance(rows[0]["config_value"], str):
                raise ValueError("invalid ordelo_config URL row")
            return rows[0]["config_value"]

        return await asyncio.to_thread(read)

    async def replace_url(self, key: str, old: str, new: str) -> bool:
        def replace() -> bool:
            result = (
                self.db().table("ordelo_config").update({"config_value": new})
                .eq("config_key", key).eq("config_value", old).execute()
            )
            return len(result.data) == 1

        return await asyncio.to_thread(replace)


async def reset_cache(
    config: ConfigReader, http: HttpClient, key: str, path: str,
    params: dict[str, str], *, optional: bool = False,
) -> dict[str, Any]:
    detail: dict[str, Any] = {"key": key, "path": path, "params": params}
    try:
        url = await config.read_url(key)
        if url is None and optional:
            return {**detail, "result": "skipped", "reason": "not_configured"}
        base = origin(url)
        if not base:
            return {**detail, "result": "failed", "reason": "missing_or_invalid_url"}
        response = await http.post(base + path, params=params, timeout=TIMEOUT, follow_redirects=False)
        return {
            **detail, "host": base, "http_status": response.status_code,
            "result": "ok" if 200 <= response.status_code < 300 else "failed",
        }
    except Exception as exc:
        return {**detail, "result": "failed", "reason": type(exc).__name__}


_BACKEND_RESET = ("ORDELO_APP_URL", "/internal/cache/reset")
_FRONTEND_RESET = ("RESTAURANT_MENU_APP_URL", "/api/reset-config-cache")
# The restaurant apps (ELAS, SFCS, BNAT) cache RESTAURANT_MENU_APP_URL for an hour; without this reset they keep sending the old
# menu host after the stack switch (found 21 Dec 2026). Legacy apps have no such route and report a failed reset.
_MENU_PARAMS = {"scope": "operational_config", "app_ref": "RESTAURANT_MENU"}
_RESTAURANT_APP_MENU_RESETS = tuple(
    (key, "/internal/cache/reset", _MENU_PARAMS, True) for key in ("ELAS_APP_URL", "SFCS_APP_URL", "BNAT_APP_URL")
)
_RESET_TARGETS = {
    "ORDELO_APP_URL": (_FRONTEND_RESET,),
    "ORDELO_WA_APP_URL": (_BACKEND_RESET,),
    "RESTAURANT_MENU_APP_URL": (_BACKEND_RESET, _FRONTEND_RESET, *_RESTAURANT_APP_MENU_RESETS),
}


class ConfigUrlAdapter(UrlAdapter):
    def __init__(self, service: Service, client: ConfigStore, http: HttpClient):
        super().__init__(service.values, service.health_path)
        self.key = service.settings["config_key"]
        self.client = client
        self.http = http

    async def read_url(self) -> str | None:
        return await self.client.read_url(self.key)

    async def set_url(self, url: str, *, current: Observation) -> bool:
        if current.raw is None:
            # --force may overwrite an unrecognized value, not a missing/unreadable row.
            return False
        return await self.client.replace_url(self.key, current.raw, url)

    async def plan(
        self, target: str, *, current: Observation | None = None, retry_reset: bool = False,
    ) -> list[Change]:
        if retry_reset:
            return [Change("retry_cache_resets", self.values[target])]
        changes = await super().plan(target, current=current)
        if changes and self.key in _RESET_TARGETS:
            changes.append(Change("reset_caches"))
        return changes

    async def apply(
        self, target: str, *, current: Observation | None = None,
        actor: str = "ordelo-env", retry_reset: bool = False,
    ) -> Result:
        if retry_reset:
            if await self.read_actual() != target:
                return Result("write_rejected")
            detail: dict[str, Any] = {"retry": True}
        else:
            outcome = await super().apply(target, current=current, actor=actor)
            if outcome.result != "ok" or self.key not in _RESET_TARGETS:
                return outcome
            detail = {}
        resets = [
            await reset_cache(
                self.client, self.http, target[0], target[1], target[2] if len(target) > 2 else {},
                optional=len(target) > 3 and target[3],
            )
            for target in _RESET_TARGETS[self.key]
        ]
        detail["resets"] = resets
        return Result("reset_failed" if any(row["result"] == "failed" for row in resets) else "ok", detail)
