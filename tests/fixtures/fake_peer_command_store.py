"""In-memory PeerCommandStore for ORDELO_WA peer command contract tests.

Mimics the proposed store contract in utils_common/ordelo_wa/peer_command.py:
atomic nonce consumption and put-if-absent idempotency reservation. An
asyncio lock stands in for the database row lock.
"""

from __future__ import annotations

import asyncio
from typing import Any

from utils_common.ordelo_wa.peer_command import StoredResult


class FakePeerCommandStore:
    def __init__(self) -> None:
        self.nonces: dict[tuple[str, str], int] = {}
        self.records: dict[tuple[str, str], StoredResult] = {}
        self._lock = asyncio.Lock()

    async def consume_nonce(self, caller: str, nonce: str, expires_at: int) -> bool:
        async with self._lock:
            if (caller, nonce) in self.nonces:
                return False
            self.nonces[(caller, nonce)] = expires_at
            return True

    async def reserve(self, caller: str, idempotency_key: str, fingerprint: str) -> StoredResult | None:
        async with self._lock:
            existing = self.records.get((caller, idempotency_key))
            if existing is not None:
                return existing
            self.records[(caller, idempotency_key)] = StoredResult(fingerprint, None)
            return None

    async def complete(self, caller: str, idempotency_key: str, response: dict[str, Any]) -> None:
        async with self._lock:
            pending = self.records[(caller, idempotency_key)]
            self.records[(caller, idempotency_key)] = StoredResult(pending.fingerprint, dict(response))
