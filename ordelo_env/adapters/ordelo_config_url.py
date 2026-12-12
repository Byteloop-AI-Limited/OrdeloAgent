"""Read or conditionally update the existing URL row for one service.

Database objects (definitions under ordelo_datamodels/):
  . ordelo_config (core/ordelo_config.sql): ConfigClient.read_url and replace_url.
(end of database objects)
"""

import asyncio
from collections.abc import Callable
from typing import Any, Protocol

from ..model import Service
from . import Observation, UrlAdapter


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


class ConfigUrlAdapter(UrlAdapter):
    def __init__(self, service: Service, client: ConfigStore):
        super().__init__(service.values, service.health_path)
        self.key = service.settings["config_key"]
        self.client = client

    async def read_url(self) -> str | None:
        return await self.client.read_url(self.key)

    async def set_url(self, url: str, *, current: Observation) -> bool:
        if current.raw is None:
            # --force may overwrite an unrecognized value, not a missing/unreadable row.
            return False
        return await self.client.replace_url(self.key, current.raw, url)
