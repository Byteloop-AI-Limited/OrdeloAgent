"""
Internally authenticated ORDELO_WA peer -> OrdeloAgent command envelope (S0.1).

Proposed contract from plans/archive/ordelo-whatsapp-aggregator/all-phases.md "Shared
proposed contracts". Unwired: no route accepts it yet.

The peer (restaurant-agents app ORDELO_WA) signs each command with a rotating
server-held key (HMAC-SHA256 over a canonical assertion that includes the
body hash). The verifier checks, in order and before any effect:

  version -> key id / caller binding / signature -> caller allowlist ->
  operation scope -> inbox scope -> audience -> freshness -> body hash ->
  nonce (single use) -> idempotency key

Only then does the handler run. A service credential authenticates the
calling service; it never authenticates the unsigned WhatsApp sender, and it
grants no order read or bind on its own (the handler checks backend-owned
proof or invitation state).

Replay rules: the same caller + idempotency key + fingerprint (operation,
inbox and body hash) returns the original REDACTED result (``result`` and ``version`` only, never PII) without
running the handler again; a changed body, operation or inbox under that key is a
conflict with zero additional effects. A reused nonce is rejected even for an identical
body: a legitimate retry carries a fresh assertion and nonce.

OPEN (S1 store): if the handler raises, the reservation stays pending and
every retry answers ``in_progress``. The durable store must add a lease or
expiry with a reviewed recovery rule before activation.

Classes/Functions:
  . PEER_OPERATIONS - proposed operation scopes
  . PeerCommand - the signed envelope
  . PeerCaller / PeerKey - allowlist and rotating keys
  . PeerCommandStore - persistence protocol (nonces + idempotency records)
  . PeerCommandVerifier.execute - verify then run exactly once
  . command_fingerprint - what an idempotency key commits to
  . body_sha256 / sign_command - helpers for the peer side and tests

Database objects: none yet (the store is injected; S1 adds its owner SQL).
"""

import hashlib
import hmac
import json
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Awaitable, Callable, Literal, Mapping, Protocol

ENVELOPE_VERSION = 1

PEER_OPERATIONS = frozenset(
    {
        "shopping_claim.issue",
        "shopping_claim.confirm",
        "profile.read",
        "profile.mutate",
        "invitation.consume",
    }
)

# Only these handler result fields survive into the stored replay result.
_REDACTED_FIELDS = ("result", "version")


@dataclass(frozen=True)
class PeerCommand:
    version: int
    key_id: str
    caller: str
    operation: str
    inbox: str
    audience: str
    issued_at: int
    expires_at: int
    nonce: str
    idempotency_key: str
    body_hash: str
    signature: str = ""

    def canonical_assertion(self) -> bytes:
        fields = asdict(self)
        fields.pop("signature")
        return json.dumps(fields, sort_keys=True, separators=(",", ":")).encode("utf-8")


@dataclass(frozen=True)
class PeerCaller:
    caller_id: str
    operations: frozenset[str]
    inboxes: frozenset[str]


@dataclass(frozen=True)
class PeerKey:
    caller_id: str
    secret: bytes = field(repr=False)


@dataclass(frozen=True)
class StoredResult:
    fingerprint: str
    response: dict[str, Any] | None  # None while the first execution is in progress


Outcome = Literal["executed", "replayed", "conflict", "in_progress", "rejected"]


@dataclass(frozen=True)
class PeerCommandOutcome:
    outcome: Outcome
    reason: str | None = None
    response: dict[str, Any] | None = None


class PeerCommandStore(Protocol):
    async def consume_nonce(self, caller: str, nonce: str, expires_at: int) -> bool:
        """Atomically record the nonce; False if already seen."""

    async def reserve(self, caller: str, idempotency_key: str, fingerprint: str) -> StoredResult | None:
        """Put-if-absent a pending record; return the existing record if one exists."""

    async def complete(self, caller: str, idempotency_key: str, response: dict[str, Any]) -> None:
        """Store the redacted response for a reserved record."""


def body_sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def sign_command(command: PeerCommand, secret: bytes) -> PeerCommand:
    signature = hmac.new(secret, command.canonical_assertion(), hashlib.sha256).hexdigest()
    return replace(command, signature=signature)


def command_fingerprint(command: PeerCommand) -> str:
    """What an idempotency key commits to: operation, inbox and body hash."""
    material = json.dumps([command.operation, command.inbox, command.body_hash], separators=(",", ":"))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _redact(response: Mapping[str, Any]) -> dict[str, Any]:
    return {k: response[k] for k in _REDACTED_FIELDS if k in response}


class PeerCommandVerifier:
    def __init__(
        self,
        *,
        audience: str,
        callers: Mapping[str, PeerCaller],
        keys: Mapping[str, PeerKey],
        store: PeerCommandStore,
        clock: Callable[[], float],
        max_lifetime_secs: int = 60,
        clock_skew_secs: int = 5,
    ) -> None:
        self._audience = audience
        self._callers = callers
        self._keys = keys
        self._store = store
        self._clock = clock
        self._max_lifetime = max_lifetime_secs
        self._skew = clock_skew_secs

    def _reject_reason(self, command: PeerCommand, body: bytes) -> str | None:
        if command.version != ENVELOPE_VERSION:
            return "unsupported_version"
        key = self._keys.get(command.key_id)
        if key is None or key.caller_id != command.caller:
            return "unknown_key"
        expected = sign_command(command, key.secret).signature
        if not hmac.compare_digest(expected, command.signature or ""):
            return "bad_signature"
        caller = self._callers.get(command.caller)
        if caller is None:
            return "unknown_caller"
        if command.operation not in PEER_OPERATIONS or command.operation not in caller.operations:
            return "operation_not_allowed"
        if command.inbox not in caller.inboxes:
            return "inbox_not_allowed"
        if command.audience != self._audience:
            return "wrong_audience"
        now = self._clock()
        if (
            command.issued_at > now + self._skew
            or command.expires_at <= now
            or command.expires_at <= command.issued_at
            or command.expires_at - command.issued_at > self._max_lifetime
        ):
            return "stale_or_invalid_lifetime"
        if not hmac.compare_digest(body_sha256(body), command.body_hash):
            return "body_hash_mismatch"
        if not command.nonce or not command.idempotency_key:
            return "missing_nonce_or_key"
        return None

    async def execute(
        self,
        command: PeerCommand,
        body: bytes,
        handler: Callable[[PeerCommand, bytes], Awaitable[Mapping[str, Any]]],
    ) -> PeerCommandOutcome:
        reason = self._reject_reason(command, body)
        if reason is not None:
            return PeerCommandOutcome("rejected", reason)
        if not await self._store.consume_nonce(command.caller, command.nonce, command.expires_at):
            return PeerCommandOutcome("rejected", "nonce_reused")

        fingerprint = command_fingerprint(command)
        existing = await self._store.reserve(command.caller, command.idempotency_key, fingerprint)
        if existing is not None:
            if not hmac.compare_digest(existing.fingerprint, fingerprint):
                return PeerCommandOutcome("conflict", "idempotency_key_reused_for_different_command")
            if existing.response is None:
                return PeerCommandOutcome("in_progress")
            return PeerCommandOutcome("replayed", response=dict(existing.response))

        response = await handler(command, body)
        await self._store.complete(command.caller, command.idempotency_key, _redact(response))
        return PeerCommandOutcome("executed", response=dict(response))
