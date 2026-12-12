"""Restaurant mode: thin service-role wrapper; the switch runs atomically in Postgres.

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . restaurant_set_mode (function, ordelo_datamodels/restaurant_admin/restaurant_mode.sql): calls (set_mode).
(end of database objects)
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, NotRequired, TypedDict

from config import client_ordelo_service


class ModeRider(TypedDict):
    rider_id: str
    vehicle_type: NotRequired[str]


@dataclass(frozen=True)
class ModeOutcome:
    result: str
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.result == "ok"


async def set_mode(
    rest_ref: str, mode: str, riders: Sequence[ModeRider] | None = None, by: str | None = None,
) -> ModeOutcome:
    """Call restaurant_set_mode(p_rest_ref, p_mode, p_riders, p_by)."""
    args = {"p_rest_ref": rest_ref, "p_mode": mode, "p_riders": list(riders or ()), "p_by": by}
    resp = await asyncio.to_thread(lambda: client_ordelo_service.rpc("restaurant_set_mode", args).execute())
    data = resp.data
    if not isinstance(data, dict) or not isinstance(data.get("result"), str):
        raise RuntimeError("unexpected restaurant_set_mode response")
    return ModeOutcome(data["result"], {key: value for key, value in data.items() if key != "result"})
