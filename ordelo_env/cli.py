"""Read, plan and audit individual Ordelo environment changes.

Database objects (definitions under ordelo_datamodels/):
  . ordelo_env_switch_log (platform/ordelo_env_switch_log.sql): AuditClient.latest and append.
(end of database objects)
"""

import argparse
import asyncio
import getpass
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol, TextIO

from .adapters import Adapter, HttpClient, Observation, Result, health, hostname
from .adapters.ordelo_config_url import ConfigClient, ConfigUrlAdapter, service_db
from .adapters.restaurant import RestaurantAdapter, RestaurantClient
from .adapters.telegram_webhook import TelegramAdapter, TelegramClient
from .adapters.waba_webhook import WabaAdapter, WabaClient
from .model import RESTAURANT_STATES, SERVICE_STATES, UNKNOWN, Environments, load_environments, origin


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
                query = query.in_("result", ["ok", "reset_failed"])
            data = query.order("id", desc=True).limit(1).execute().data
            return data[0] if data else None

        return await asyncio.to_thread(read)

    async def append(self, row: dict[str, Any]) -> None:
        await asyncio.to_thread(lambda: self.db().table("ordelo_env_switch_log").insert(row).execute())


@dataclass(frozen=True)
class Runtime:
    adapters: dict[str, Adapter]
    audit: AuditStore
    http: HttpClient
    actor: str


def build_runtime(env: Environments, http: HttpClient, actor: str) -> Runtime:
    config = ConfigClient()
    mode = RestaurantClient()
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
    for name, restaurant in env.restaurants.items():
        adapters[name] = RestaurantAdapter(restaurant, mode, config, http)
    return Runtime(adapters, AuditClient(), http, actor)


def _kind(adapter: Adapter) -> str:
    return "restaurant" if isinstance(adapter, RestaurantAdapter) else "service"


async def _status(names: list[str], runtime: Runtime) -> list[dict]:
    rows = []
    checked: dict[tuple[str | None, str], str] = {}
    for name in names:
        adapter = runtime.adapters[name]
        kind = _kind(adapter)
        observed = await adapter.observe()
        url = observed.url
        if isinstance(adapter, RestaurantAdapter):
            try:
                url = await adapter.current_url()
            except Exception:
                url = None
        try:
            last = await runtime.audit.latest(kind, name)
            audit_status = "ok"
        except Exception:
            last, audit_status = None, UNKNOWN
        expected = last["to_value"] if last else UNKNOWN
        # A known but unrecognized URL is still evidence of drift. An
        # unreadable source is not.
        comparable = observed.actual != UNKNOWN or observed.raw is not None
        host = hostname(url)
        probe = url if observed.actual != UNKNOWN or kind == "restaurant" else None
        health_key = (origin(probe), adapter.health_path)
        if health_key not in checked:
            checked[health_key] = await health(runtime.http, probe, adapter.health_path)
        rows.append({
            "name": name, "kind": kind, "actual": observed.actual, "expected": expected,
            "since": last["at"] if last else None, "host": host, "health": checked[health_key],
            "drift": observed.actual != expected if comparable and expected != UNKNOWN else None,
            "mode_since": observed.since, "audit": audit_status,
        })
    return rows


@dataclass(frozen=True)
class Planned:
    row: dict[str, Any]
    current: Observation
    retry: bool = False


async def _plan(names: list[str], target: str, runtime: Runtime, *, force: bool) -> list[Planned]:
    plan = []
    for name in names:
        adapter = runtime.adapters[name]
        kind = _kind(adapter)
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
        plan.append(Planned(row, observed, retry))
    return plan


async def _apply(plan: list[Planned], runtime: Runtime, *, confirmed: bool) -> tuple[list[dict], dict]:
    rows = []
    summary = {"done": [], "failed": [], "skipped": []}
    for item in plan:
        row = dict(item.row)
        name = row["name"]
        if row["result"] == "ready" and not confirmed:
            row["result"] = "cancelled"
        elif row["result"] == "ready":
            try:
                result = await runtime.adapters[name].apply(
                    row["to"], current=item.current, actor=runtime.actor, retry_reset=item.retry,
                )
            except Exception as exc:
                result = Result("apply_error", {"reason": type(exc).__name__})
            row.update(result=result.result, detail=result.detail)
            try:
                await runtime.audit.append({
                    "actor": runtime.actor, "target_kind": row["kind"], "name": name,
                    "from_value": row["from"], "to_value": row["to"],
                    "result": result.result, "detail": result.detail,
                })
            except Exception:
                row.update(result="audit_failed", detail={**result.detail, "apply_result": result.result})
        category = {"ok": "done", "unchanged": "skipped", "cancelled": "skipped"}.get(row["result"], "failed")
        summary[category].append(name)
        rows.append(row)
    return rows, summary


def _render(rows: list[dict], output: TextIO, *, as_json: bool, summary: dict | None = None) -> None:
    if as_json:
        print(json.dumps(rows if summary is None else {"changes": rows, "summary": summary}), file=output)
        return

    def cell(value: Any) -> str:
        if value is None:
            return "-"
        return value if isinstance(value, str) else json.dumps(value)

    columns = list(dict.fromkeys(key for row in rows for key in row if key != "detail"))
    if columns:
        table = [columns, *[[cell(row.get(key)) for key in columns] for row in rows]]
        widths = [max(map(len, values)) for values in zip(*table)]
        for values in table:
            print("  ".join(value.ljust(width) for value, width in zip(values, widths)).rstrip(), file=output)
    for row in rows:
        if row.get("detail"):
            print(f"{row['name']}: {json.dumps(row['detail'])}", file=output)
    if summary is not None:
        for label, names in summary.items():
            print(f"{label} ({len(names)}): {', '.join(names) or '-'}", file=output)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="ordelo-env", description="Inspect or switch Ordelo routing and restaurant modes.")
    root.add_argument("--json", action="store_true", help="emit JSON instead of tables")
    commands = root.add_subparsers(dest="command", required=True)
    for name, help_text in (("status", "show current routing and modes"), ("plan", "preview changes"), ("apply", "perform changes")):
        sub = commands.add_parser(name, help=help_text, description=help_text)
        sub.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of tables")
        sub.add_argument("names", nargs="*" if name == "status" else "+", help="target names, aliases, or all (services only)")
        if name != "status":
            sub.add_argument("--to", required=True, choices=[*SERVICE_STATES, "live", "closed"])
        if name == "apply":
            sub.add_argument("--yes", action="store_true", help="skip multi-change confirmation")
            sub.add_argument("--force", action="store_true", help="allow a switch when the actual value is unknown")
    return root


async def run(
    args: argparse.Namespace, names: list[str], runtime: Runtime, *,
    output: TextIO, error: TextIO, confirm: Callable[[], str],
) -> int:
    if args.command == "status":
        _render(await _status(names, runtime), output, as_json=args.json)
        return 0
    plan = await _plan(names, args.to, runtime, force=getattr(args, "force", False))
    if args.command == "plan":
        _render([item.row for item in plan], output, as_json=args.json)
        return 0
    confirmed = True
    if not args.yes and sum(item.row["result"] == "ready" for item in plan) > 1:
        _render([item.row for item in plan], error, as_json=args.json)
        print("Apply these changes? [y/N] ", end="", file=error, flush=True)
        try:
            confirmed = confirm().strip().lower() in ("y", "yes")
        except (EOFError, KeyboardInterrupt):
            confirmed = False
    rows, summary = await _apply(plan, runtime, confirmed=confirmed)
    _render(rows, output, as_json=args.json, summary=summary)
    return int(not confirmed or bool(summary["failed"]))


def select_names(args: argparse.Namespace, env: Environments) -> list[str]:
    names = env.select(args.names, for_status=args.command == "status")
    if args.command != "status":
        for name in names:
            states = RESTAURANT_STATES if name in env.restaurants else SERVICE_STATES
            if args.to not in states:
                raise ValueError(f"{name}: {args.to} is not a valid state (choose {' | '.join(states)})")
    return names


def main(argv: list[str] | None = None) -> int:
    root = parser()
    args = root.parse_args(argv)
    try:
        env = load_environments()
        names = select_names(args, env)
    except (OSError, ValueError, KeyError) as exc:
        root.error(str(exc))

    async def invoke() -> int:
        from httpx import AsyncClient

        async with AsyncClient() as http:
            runtime = build_runtime(env, http, getpass.getuser())
            return await run(args, names, runtime, output=sys.stdout, error=sys.stderr, confirm=input)

    return asyncio.run(invoke())
