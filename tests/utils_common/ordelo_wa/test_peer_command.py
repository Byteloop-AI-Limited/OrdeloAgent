"""S0.1 contract: ORDELO_WA peer command envelope verification.

Every rejection happens before the handler runs (zero effects). Same caller,
idempotency key and body returns the original redacted result; a changed body
conflicts with zero additional effects.

Key Functions:
  - test_valid_command_executes_once
  - test_rejections_have_zero_effects
  - test_nonce_reuse_is_rejected_even_for_an_identical_body
  - test_same_key_and_body_returns_original_redacted_result
  - test_changed_body_under_same_key_conflicts_with_zero_effects
  - test_concurrent_duplicates_run_the_handler_once
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import pytest

from tests.fixtures.fake_peer_command_store import FakePeerCommandStore
from utils_common.ordelo_wa.peer_command import (
    ENVELOPE_VERSION,
    PeerCaller,
    PeerCommand,
    PeerCommandVerifier,
    PeerKey,
    body_sha256,
    sign_command,
)

NOW = 1_800_000_000
AUDIENCE = "ordelo-agent/peer-commands"
INBOX = "ordelo-wa-inbox-1"
SECRET = b"k1-secret"
OLD_SECRET = b"k0-secret"


class Clock:
    def __init__(self, now: float = NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class RecordingHandler:
    def __init__(self) -> None:
        self.calls: list[tuple[str, bytes]] = []

    async def __call__(self, command, body):
        self.calls.append((command.idempotency_key, body))
        return {"result": "ok", "version": 3, "address": "1 Private Road, SP1 1AA"}


def make_verifier(store=None, clock=None) -> PeerCommandVerifier:
    return PeerCommandVerifier(
        audience=AUDIENCE,
        callers={
            "ORDELO_WA": PeerCaller(
                "ORDELO_WA",
                operations=frozenset({"profile.read", "profile.mutate", "shopping_claim.issue"}),
                inboxes=frozenset({INBOX}),
            ),
            "SFCS": PeerCaller("SFCS", operations=frozenset({"profile.read"}), inboxes=frozenset({INBOX})),
        },
        keys={
            "k1": PeerKey("ORDELO_WA", SECRET),
            "k0": PeerKey("ORDELO_WA", OLD_SECRET),  # rotation: previous key still valid
            "s1": PeerKey("SFCS", b"sfcs-secret"),
        },
        store=store or FakePeerCommandStore(),
        clock=clock or Clock(),
    )


def body_of(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True).encode()


def command(body: bytes, *, secret: bytes = SECRET, **changes) -> PeerCommand:
    base = PeerCommand(
        version=ENVELOPE_VERSION,
        key_id="k1",
        caller="ORDELO_WA",
        operation="profile.mutate",
        inbox=INBOX,
        audience=AUDIENCE,
        issued_at=NOW - 1,
        expires_at=NOW + 29,
        nonce="nonce-1",
        idempotency_key="inbound-msg-1",
        body_hash=body_sha256(body),
    )
    return sign_command(replace(base, **changes), secret)


BODY = body_of({"action": "remember", "expected_version": 2})


async def test_valid_command_executes_once() -> None:
    handler = RecordingHandler()
    out = await make_verifier().execute(command(BODY), BODY, handler)
    assert out.outcome == "executed"
    assert out.response["result"] == "ok"
    assert len(handler.calls) == 1


async def test_rotated_previous_key_still_verifies() -> None:
    handler = RecordingHandler()
    out = await make_verifier().execute(command(BODY, secret=OLD_SECRET, key_id="k0"), BODY, handler)
    assert out.outcome == "executed"


@pytest.mark.parametrize(
    ("cmd_factory", "body", "reason"),
    [
        (lambda: command(BODY, version=2), BODY, "unsupported_version"),
        (lambda: command(BODY, key_id="nope"), BODY, "unknown_key"),
        # Caller claims to be ORDELO_WA but signs with SFCS's key.
        (lambda: command(BODY, key_id="s1", secret=b"sfcs-secret"), BODY, "unknown_key"),
        (lambda: replace(command(BODY), signature="00" * 32), BODY, "bad_signature"),
        # Field tampered after signing.
        (lambda: replace(command(BODY), operation="profile.read"), BODY, "bad_signature"),
        (lambda: command(BODY, caller="SFCS", key_id="s1", secret=b"sfcs-secret", operation="profile.mutate"), BODY, "operation_not_allowed"),
        (lambda: command(BODY, operation="order.read"), BODY, "operation_not_allowed"),
        (lambda: command(BODY, operation="invitation.consume"), BODY, "operation_not_allowed"),
        (lambda: command(BODY, inbox="sfcs-restaurant-inbox"), BODY, "inbox_not_allowed"),
        (lambda: command(BODY, audience="restaurant-agents/SFCS"), BODY, "wrong_audience"),
        (lambda: command(BODY, issued_at=NOW - 120, expires_at=NOW - 60), BODY, "stale_or_invalid_lifetime"),
        (lambda: command(BODY, issued_at=NOW + 60, expires_at=NOW + 70), BODY, "stale_or_invalid_lifetime"),
        (lambda: command(BODY, issued_at=NOW - 1, expires_at=NOW + 3600), BODY, "stale_or_invalid_lifetime"),
        # Forged browser-supplied body: hash no longer matches the signed one.
        (lambda: command(BODY), body_of({"action": "remember", "sender": "447999999999"}), "body_hash_mismatch"),
        (lambda: command(BODY, nonce=""), BODY, "missing_nonce_or_key"),
        (lambda: command(BODY, idempotency_key=""), BODY, "missing_nonce_or_key"),
    ],
)
async def test_rejections_have_zero_effects(cmd_factory, body, reason) -> None:
    store = FakePeerCommandStore()
    handler = RecordingHandler()
    out = await make_verifier(store).execute(cmd_factory(), body, handler)
    assert (out.outcome, out.reason) == ("rejected", reason)
    assert handler.calls == []
    assert store.nonces == {} and store.records == {}


async def test_nonce_reuse_is_rejected_even_for_an_identical_body() -> None:
    store = FakePeerCommandStore()
    handler = RecordingHandler()
    verifier = make_verifier(store)
    assert (await verifier.execute(command(BODY), BODY, handler)).outcome == "executed"
    out = await verifier.execute(command(BODY), BODY, handler)
    assert (out.outcome, out.reason) == ("rejected", "nonce_reused")
    assert len(handler.calls) == 1


async def test_same_key_and_body_returns_original_redacted_result() -> None:
    store = FakePeerCommandStore()
    handler = RecordingHandler()
    verifier = make_verifier(store)
    first = await verifier.execute(command(BODY), BODY, handler)
    retry = await verifier.execute(command(BODY, nonce="nonce-2"), BODY, handler)
    assert first.outcome == "executed"
    assert retry.outcome == "replayed"
    assert retry.response == {"result": "ok", "version": 3}  # no PII on replay
    assert "address" not in store.records[("ORDELO_WA", "inbound-msg-1")].response
    assert len(handler.calls) == 1


async def test_changed_body_under_same_key_conflicts_with_zero_effects() -> None:
    store = FakePeerCommandStore()
    handler = RecordingHandler()
    verifier = make_verifier(store)
    await verifier.execute(command(BODY), BODY, handler)
    changed = body_of({"action": "forget", "expected_version": 3})
    out = await verifier.execute(command(changed, nonce="nonce-2"), changed, handler)
    assert (out.outcome, out.reason) == ("conflict", "idempotency_key_reused_for_different_command")
    assert out.response is None
    assert len(handler.calls) == 1


async def test_idempotency_keys_are_scoped_per_caller() -> None:
    verifier = make_verifier()
    handler = RecordingHandler()
    await verifier.execute(command(BODY), BODY, handler)
    other = command(BODY, caller="SFCS", key_id="s1", secret=b"sfcs-secret", operation="profile.read")
    out = await verifier.execute(other, BODY, handler)
    assert out.outcome == "executed"
    assert len(handler.calls) == 2


async def test_concurrent_duplicates_run_the_handler_once() -> None:
    verifier = make_verifier()
    release = asyncio.Event()
    calls = []

    async def slow_handler(cmd, body):
        calls.append(cmd.nonce)
        await release.wait()
        return {"result": "ok", "version": 1}

    first = asyncio.create_task(verifier.execute(command(BODY), BODY, slow_handler))
    await asyncio.sleep(0)
    second = await verifier.execute(command(BODY, nonce="nonce-2"), BODY, slow_handler)
    release.set()
    assert second.outcome == "in_progress"
    assert (await first).outcome == "executed"
    assert calls == ["nonce-1"]


async def test_same_key_and_body_for_a_different_operation_is_not_a_replay() -> None:
    """One inbound message must not let profile.read's result stand in for profile.mutate."""
    handler = RecordingHandler()
    verifier = make_verifier()
    await verifier.execute(command(BODY, operation="profile.read"), BODY, handler)
    out = await verifier.execute(command(BODY, nonce="nonce-2", operation="profile.mutate"), BODY, handler)
    assert (out.outcome, out.reason) == ("conflict", "idempotency_key_reused_for_different_command")
    assert len(handler.calls) == 1


async def test_handler_failure_leaves_the_key_in_progress_until_s1_adds_a_lease() -> None:
    """Pinned OPEN item: the S1 durable store needs a lease/expiry rule."""
    verifier = make_verifier()

    async def boom(cmd, body):
        raise RuntimeError("database down")

    with pytest.raises(RuntimeError):
        await verifier.execute(command(BODY), BODY, boom)
    handler = RecordingHandler()
    out = await verifier.execute(command(BODY, nonce="nonce-2"), BODY, handler)
    assert out.outcome == "in_progress"
    assert handler.calls == []
