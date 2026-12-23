"""Every rule for switching Ordelo routing and restaurant modes, behind three calls.

The CLI (ordelo_env/cli.py) and the web route are thin callers of this module. Nothing
here prints, and nothing reads the command line.

    board = build_switchboard(http)                 # http: one httpx.AsyncClient
    names = await board.resolve(["ordelo_stack"], to="test", portal_only=True)
    plan = await board.plan(names, "test")          # reads only; plan.id names exactly this plan
    outcome = await board.apply(names, "test", plan_id=plan.id, actor="sys-admin:44...")

  . `build_switchboard(http, env=None)` is the one public builder. The web route builds it
    per request with its own `httpx.AsyncClient`; nothing is shared between requests.
    The CLI builds it once per command. Building touches no settings, so `--help` stays offline.
  . `status(names=None)` reads a few targets at a time (10 s limit each) and compares with the audit.
  . `plan(names, to, force=False)` returns a `Plan` and writes nothing.
  . `apply(names, to, plan_id=, actor=, force=False)` plans again and compares ids first. A
    mismatch writes nothing and returns `Outcome("plan_changed")` with the new plan.
  . `resolve(names, to=, for_status=, portal_only=)` turns names, aliases and `all` into
    target names and checks them. `switchable(name)` is true for a member of the YAML `portal`
    alias or a restaurant. `portal_only=True` raises `NotSwitchable` for anything else, so the
    web route enforces its limit with one call. `force` is for the CLI only.
  . `restaurant_options()` is the `restaurant_mode_options` list, read once per Switchboard.

Typed errors, all `ValueError`s with a stable `code` (ordelo_env.model):
  `UnknownTarget` and `TooManyRestaurants` and `BadState` (code `bad_target`, web 400),
  `NotSwitchable` (`not_switchable`, 403), `RestaurantsUnavailable` (`restaurants_unavailable`,
  the list could not be read: services still work, only restaurant names fail).

Rules kept here: a healthy test host before switching to test, compare-and-set for config
URLs (in the adapter), at most one restaurant per switch, `force` for an unknown state, and:
  . The plan id is a sha256 over each row's name, kind, from, to, destination, changes, result,
    retry flag and `Observation.raw`. `raw` can hold a full URL: it is hashed, never returned.
  . The `ok` audit row is appended straight after each write. Cache resets then run once after
    ALL writes, deduplicated, against the URLs in force after them. A target whose resets fail
    gets a second `reset_failed` row, and a later retry of it needs no new write.
  . Drift compares with the latest committed audit row (`ok`, `reset_failed`), not the latest
    attempt, so a refused attempt is not drift.

Database objects (definitions under ordelo_datamodels/):
  . ordelo_env_switch_log (platform/ordelo_env_switch_log.sql): AuditClient.latest and append.
  . restaurant_mode_options (restaurant_admin/restaurant_mode.sql): through RestaurantClient.options.
(end of database objects)
"""

import asyncio
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, Protocol

from .adapters import Adapter, HttpClient, Observation, ResetTarget, Result, health, hostname
from .adapters.ordelo_config_url import ConfigClient, ConfigReader, ConfigUrlAdapter, reset_cache, service_db
from .adapters.restaurant import ModeClient, RestaurantAdapter, RestaurantClient, RestaurantLister
from .adapters.telegram_webhook import TelegramAdapter, TelegramClient
from .adapters.waba_webhook import WabaAdapter, WabaClient
from .model import (
    RESTAURANT_STATES, SERVICE_STATES, UNKNOWN, BadState, Environments, NotSwitchable, Restaurant,
    RestaurantsUnavailable, TargetError, TooManyRestaurants, UnknownTarget, load_environments, origin,
)

__all__ = [
    "AuditClient", "AuditStore", "BadState", "NotSwitchable", "Outcome", "Plan", "RestaurantsUnavailable",
    "Runtime", "Switchboard", "TargetError", "TooManyRestaurants", "UnknownTarget", "build_switchboard", "declined",
]

STATUS_TIMEOUT = 10.0
# Reads use the event loop's shared threads, which the live app also needs for its own database calls.
READS_AT_ONCE = 4
COMMITTED = ["ok", "reset_failed"]


class AuditStore(Protocol):
    async def latest(self, kind: str, name: str, *, committed_only: bool = False) -> dict | None: ...
    async def append(self, row: dict[str, Any]) -> None: ...


class AuditClient:
    def __init__(self, db: Callable[[], Any] = service_db):
        self.db = db

    async def latest(self, kind: str, name: str, *, committed_only: bool = False) -> dict | None:
        def read() -> dict | None:
            query = (
                self.db().table("ordelo_env_switch_log").select("at,to_value,result")
                .eq("target_kind", kind).eq("name", name)
            )
            if committed_only:
                # Filter before the limit, so a run of failed attempts cannot hide the last committed row.
                query = query.in_("result", COMMITTED)
            data = query.order("id", desc=True).limit(1).execute().data
            return data[0] if data else None

        return await asyncio.to_thread(read)

    async def append(self, row: dict[str, Any]) -> None:
        await asyncio.to_thread(lambda: self.db().table("ordelo_env_switch_log").insert(row).execute())


class RestaurantMode(ModeClient, RestaurantLister, Protocol):
    pass


@dataclass(frozen=True)
class Runtime:
    adapters: dict[str, Adapter]  # services only; restaurants are built from the database list
    audit: AuditStore
    http: HttpClient
    mode: RestaurantMode
    config: ConfigReader


@dataclass(frozen=True)
class Plan:
    id: str
    rows: list[dict]


@dataclass(frozen=True)
class Outcome:
    result: str  # applied | plan_changed | cancelled
    plan: Plan  # for plan_changed: the new plan, and nothing was written
    rows: list[dict]
    summary: dict


@dataclass(frozen=True)
class _Planned:
    row: dict[str, Any]
    current: Observation
    retry: bool = False


def _empty_summary() -> dict[str, list[str]]:
    return {"done": [], "failed": [], "skipped": []}


def _plan_id(items: list[_Planned]) -> str:
    parts = [
        [
            item.row["name"], item.row["kind"], item.row["from"], item.row["to"], item.row["destination"],
            item.row["changes"], item.row["result"], item.retry, item.current.raw,
        ]
        for item in sorted(items, key=lambda item: item.row["name"])
    ]
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def declined(plan: Plan) -> Outcome:
    """The result of a plan nobody confirmed: nothing was written."""
    rows = [{**row, "result": "cancelled"} if row["result"] == "ready" else dict(row) for row in plan.rows]
    return Outcome("cancelled", plan, rows, _summarize(rows))


def _summarize(rows: list[dict]) -> dict[str, list[str]]:
    summary = _empty_summary()
    for row in rows:
        category = {"ok": "done", "unchanged": "skipped", "cancelled": "skipped"}.get(row["result"], "failed")
        summary[category].append(row["name"])
    return summary


class Switchboard:
    def __init__(self, runtime: Runtime, env: Environments, *, status_timeout: float = STATUS_TIMEOUT):
        self.runtime = runtime
        self.env = env
        self.status_timeout = status_timeout
        self._options: list[dict[str, Any]] | None = None
        self._options_error: str | None = None
        self._restaurant_adapters: dict[str, Adapter] = {}
        self._reads = asyncio.Semaphore(READS_AT_ONCE)

    # --- restaurants (from the database) -------------------------------------------------

    async def restaurant_options(self) -> list[dict[str, Any]]:
        if self._options is None and self._options_error is None:
            try:
                self._options = await self.runtime.mode.options()
            except Exception as exc:
                # The class name only: the text of a database error can hold secrets.
                self._options_error = (
                    f"the restaurant list could not be read ({type(exc).__name__}); only service names work now"
                )
        if self._options is None:
            raise RestaurantsUnavailable(self._options_error)
        return self._options

    async def _refs(self) -> set[str]:
        return {row["rest_ref"] for row in await self.restaurant_options()}

    async def switchable(self, name: str) -> bool:
        """A member of the portal alias, or a restaurant."""
        if name in self.env.stack:
            return True
        return name in await self._refs()

    # --- names ---------------------------------------------------------------------------

    async def resolve(
        self, names: list[str] | None, *, to: str | None = None, for_status: bool = False, portal_only: bool = False,
    ) -> list[str]:
        names = names or []
        refs: set[str] = set()
        error: str | None = None
        if (for_status and not names) or not all(self.env.names_a_service(name) for name in names):
            try:
                refs = await self._refs()
            except RestaurantsUnavailable as exc:
                error = str(exc)
        selected = self.env.select(names, refs, for_status=for_status, restaurants_error=error)
        for name in selected:
            if to is not None:
                states = SERVICE_STATES if name in self.env.services else RESTAURANT_STATES
                if to not in states:
                    raise BadState(f"{name}: {to} is not a valid state (choose {' | '.join(states)})")
            if portal_only and name not in self.env.stack and name in self.env.services:
                raise NotSwitchable(f"{name} cannot be switched from the portal")
        return selected

    def _adapter(self, name: str) -> Adapter:
        if name in self.env.services:
            return self.runtime.adapters[name]
        if name not in self._restaurant_adapters:
            self._restaurant_adapters[name] = RestaurantAdapter(
                Restaurant(name), self.runtime.mode, self.runtime.config, self.runtime.http,
            )
        return self._restaurant_adapters[name]

    def _kind(self, name: str) -> str:
        return "service" if name in self.env.services else "restaurant"

    # --- status --------------------------------------------------------------------------

    async def status(self, names: list[str] | None = None) -> list[dict]:
        """Rows for the names, or for everything. Each target is read on its own with a time limit.

        With no names and an unreadable restaurant list the service rows come back plus one row
        `{"name": "restaurants", "kind": "restaurant_list", "error": ...}`; no restaurant row is invented.
        """
        resolved = await self.resolve(names, for_status=True)
        probes: dict[tuple[str | None, str], asyncio.Future] = {}

        async def one(name: str) -> dict:
            try:
                async with self._reads:  # the time limit starts when the read does
                    return await asyncio.wait_for(self._status_row(name, probes), self.status_timeout)
            except Exception as exc:
                return {
                    "name": name, "kind": self._kind(name), "actual": UNKNOWN, "expected": UNKNOWN, "since": None,
                    "host": None, "health": UNKNOWN, "drift": None, "mode_since": None, "audit": UNKNOWN,
                    "error": type(exc).__name__,
                }

        rows = list(await asyncio.gather(*(one(name) for name in resolved)))
        if not names and self._options_error:
            rows.append({"name": "restaurants", "kind": "restaurant_list", "actual": UNKNOWN, "error": self._options_error})
        return rows

    async def _status_row(self, name: str, probes: dict[tuple[str | None, str], asyncio.Future]) -> dict:
        adapter = self._adapter(name)
        kind = self._kind(name)
        observed = await adapter.observe()
        url = observed.url
        if isinstance(adapter, RestaurantAdapter):
            try:
                url = await adapter.current_url()
            except Exception:
                url = None
        try:
            # Drift is against the last committed switch, never the last attempt.
            last = await self.runtime.audit.latest(kind, name, committed_only=True)
            audit_status = "ok"
        except Exception:
            last, audit_status = None, UNKNOWN
        expected = last["to_value"] if last else UNKNOWN
        # A known but unrecognized URL is still evidence of drift. An unreadable source is not.
        comparable = observed.actual != UNKNOWN or observed.raw is not None
        probe = url if observed.actual != UNKNOWN or kind == "restaurant" else None
        key = (origin(probe), adapter.health_path)
        if key not in probes:
            probes[key] = asyncio.ensure_future(health(self.runtime.http, probe, adapter.health_path))
        return {
            "name": name, "kind": kind, "actual": observed.actual, "expected": expected,
            "since": last["at"] if last else None, "host": hostname(url),
            "health": await asyncio.shield(probes[key]),
            "drift": observed.actual != expected if comparable and expected != UNKNOWN else None,
            "mode_since": observed.since, "audit": audit_status, "error": observed.error,
        }

    # --- plan ----------------------------------------------------------------------------

    async def plan(self, names: list[str], to: str, *, force: bool = False) -> Plan:
        return self._as_plan(await self._plan(await self.resolve(names, to=to), to, force=force))

    @staticmethod
    def _as_plan(items: list[_Planned]) -> Plan:
        return Plan(_plan_id(items), [dict(item.row) for item in items])

    async def _plan(self, names: list[str], target: str, *, force: bool) -> list[_Planned]:
        """One item per name, in order. Read together: a stack switch has to answer within the web page's time limit."""
        runtime = self.runtime

        async def one(name: str) -> _Planned:
            adapter = self._adapter(name)
            kind = self._kind(name)
            observed = await adapter.observe()
            retry = audit_failed = False
            try:
                # Retry a failed reset only while the committed routing or mode still matches.
                resets_supported = isinstance(adapter, (RestaurantAdapter, ConfigUrlAdapter))
                last = await runtime.audit.latest(kind, name, committed_only=resets_supported)
                retry = bool(
                    resets_supported and observed.actual == target and last
                    and last["to_value"] == target and last["result"] == "reset_failed"
                )
            except Exception:
                audit_failed = True
            changes = await adapter.plan(target, current=observed, retry_reset=retry)
            row: dict[str, Any] = {
                "name": name, "kind": kind, "from": observed.actual, "to": target,
                "changes": [change.action for change in changes],
                "destination": changes[0].destination if changes else None,
                "result": "ready",
            }
            if audit_failed and (changes or kind == "restaurant"):
                row["result"] = "audit_unavailable"
            elif not changes:
                row["result"] = "unchanged"
            elif kind == "service" and not changes[0].destination:
                row["result"] = "target_unconfigured"
            elif observed.actual == UNKNOWN and not force:
                row["result"] = "unknown_actual_use_force"
            elif kind == "service" and target == "test":
                row["health"] = await health(runtime.http, changes[0].destination, adapter.health_path)
                if row["health"] != "up":
                    row["result"] = "test_host_unhealthy"
            return _Planned(row, observed, retry)

        async def limited(name: str) -> _Planned:
            async with self._reads:
                return await one(name)

        return list(await asyncio.gather(*(limited(name) for name in names)))

    # --- apply ---------------------------------------------------------------------------

    async def apply(
        self, names: list[str], to: str, *, plan_id: str, actor: str, force: bool = False,
    ) -> Outcome:
        items = await self._plan(await self.resolve(names, to=to), to, force=force)
        plan = self._as_plan(items)
        if plan.id != plan_id:
            return Outcome("plan_changed", plan, [], _empty_summary())
        rows = await self._write(items, actor)
        return Outcome("applied", plan, rows, _summarize(rows))

    async def _append(self, row: dict, actor: str, result: str, detail: dict) -> bool:
        try:
            await self.runtime.audit.append({
                "actor": actor, "target_kind": row["kind"], "name": row["name"],
                "from_value": row["from"], "to_value": row["to"], "result": result, "detail": detail,
            })
            return True
        except Exception:
            return False

    async def _write(self, items: list[_Planned], actor: str) -> list[dict]:
        rows: list[dict] = []
        pending: list[tuple[dict, bool, tuple[ResetTarget, ...]]] = []
        for item in items:
            row = dict(item.row)
            rows.append(row)
            if row["result"] != "ready":
                continue
            try:
                result = await self._adapter(row["name"]).apply(
                    row["to"], current=item.current, actor=actor, retry_reset=item.retry,
                )
            except Exception as exc:
                result = Result("apply_error", {"reason": type(exc).__name__})
            row.update(result=result.result, detail=result.detail)
            # A retry wrote nothing: its single row comes after its resets.
            if not (item.retry and result.result == "ok"):
                if not await self._append(row, actor, result.result, result.detail):
                    row.update(result="audit_failed", detail={**result.detail, "apply_result": result.result})
            if result.result == "ok" and result.resets:
                pending.append((row, item.retry, result.resets))
        if pending:
            await self._reset_all(pending, actor)
        return rows

    async def _reset_all(self, pending: list[tuple[dict, bool, tuple[ResetTarget, ...]]], actor: str) -> None:
        """Run each distinct reset once, after every write, so it sees the URLs now in force."""
        unique: dict[tuple, ResetTarget] = {}
        for _, _, targets in pending:
            for target in targets:
                known = unique.get(target.identity)
                unique[target.identity] = target if known is None else replace(
                    known, optional=known.optional and target.optional,
                )
        done = {
            identity: await reset_cache(
                self.runtime.config, self.runtime.http, target.key, target.path, dict(target.params),
                optional=target.optional,
            )
            for identity, target in unique.items()
        }
        for row, retry, targets in pending:
            resets = [done[target.identity] for target in targets]
            failed = any(reset["result"] == "failed" for reset in resets)
            row["detail"] = {**row["detail"], "resets": resets}
            final = "reset_failed" if failed else "ok"
            if retry:
                saved = await self._append(row, actor, final, row["detail"])
                row["result"] = final if saved else "audit_failed"
                if not saved:
                    row["detail"] = {**row["detail"], "apply_result": final}
            elif failed:
                saved = await self._append(row, actor, final, row["detail"])
                # A row whose first audit failed stays audit_failed, but must still say that its reset failed.
                if not saved:
                    row["result"] = "audit_failed"
                elif row["result"] != "audit_failed":
                    row["result"] = final
                if row["result"] == "audit_failed":
                    row["detail"] = {**row["detail"], "apply_result": final}


def build_switchboard(http: HttpClient, env: Environments | None = None) -> Switchboard:
    """The one public builder. `http` is the caller's own `httpx.AsyncClient`.

    Reads no settings and makes no call: clients load their credentials when first used.
    """
    env = env or load_environments()
    config = ConfigClient()
    adapters: dict[str, Adapter] = {}
    for name, service in env.services.items():
        match service.kind:
            case "ordelo_config_url":
                adapters[name] = ConfigUrlAdapter(service, config, http)
            case "waba_webhook":
                adapters[name] = WabaAdapter(service, WabaClient(service.settings))
            case "telegram_webhook":
                adapters[name] = TelegramAdapter(service, TelegramClient(service.settings["bot_key"], http))
            case _:
                raise ValueError(f"unsupported service kind: {service.kind}")
    return Switchboard(Runtime(adapters, AuditClient(), http, RestaurantClient(), config), env)
