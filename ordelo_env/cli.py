"""Command line for the switching module: parse, ask, print. Every rule lives in switchboard.py.

Database objects (definitions under ordelo_datamodels/):
  . ordelo_env_switch_log (platform/ordelo_env_switch_log.sql): through switchboard.AuditClient.
(end of database objects)
"""

import argparse
import asyncio
import getpass
import json
import sys
from collections.abc import Callable
from typing import Any, TextIO

from .model import SERVICE_STATES, TargetError, load_environments
from .switchboard import AuditClient, Outcome, Runtime, Switchboard, build_switchboard, declined

__all__ = ["AuditClient", "Runtime", "main", "parser", "run"]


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


def _render_changed(outcome: Outcome, output: TextIO, error: TextIO, *, as_json: bool) -> None:
    print("The plan changed since it was shown. Nothing was written. New plan:", file=error)
    if as_json:
        print(json.dumps({"result": "plan_changed", "changes": outcome.plan.rows}), file=output)
    else:
        _render(outcome.plan.rows, output, as_json=False)


async def run(
    args: argparse.Namespace, board: Switchboard, *,
    output: TextIO, error: TextIO, confirm: Callable[[], str], actor: str = "ordelo-env",
) -> int:
    if args.command == "status":
        _render(await board.status(args.names), output, as_json=args.json)
        return 0
    force = getattr(args, "force", False)
    plan = await board.plan(args.names, args.to, force=force)
    if args.command == "plan":
        _render(plan.rows, output, as_json=args.json)
        return 0
    confirmed = True
    if not args.yes and sum(row["result"] == "ready" for row in plan.rows) > 1:
        _render(plan.rows, error, as_json=args.json)
        print("Apply these changes? [y/N] ", end="", file=error, flush=True)
        try:
            confirmed = confirm().strip().lower() in ("y", "yes")
        except (EOFError, KeyboardInterrupt):
            confirmed = False
    # The id of the plan that was shown goes back in, so a change in between writes nothing.
    outcome = (
        await board.apply(args.names, args.to, plan_id=plan.id, actor=actor, force=force)
        if confirmed else declined(plan)
    )
    if outcome.result == "plan_changed":
        _render_changed(outcome, output, error, as_json=args.json)
        return 1
    _render(outcome.rows, output, as_json=args.json, summary=outcome.summary)
    return int(not confirmed or bool(outcome.summary["failed"]))


def main(argv: list[str] | None = None) -> int:
    root = parser()
    args = root.parse_args(argv)
    try:
        env = load_environments()
    except (OSError, ValueError, KeyError) as exc:
        root.error(str(exc))

    async def invoke() -> int:
        from httpx import AsyncClient

        async with AsyncClient() as http:
            board = build_switchboard(http, env)
            try:
                return await run(
                    args, board, output=sys.stdout, error=sys.stderr, confirm=input, actor=getpass.getuser(),
                )
            except TargetError as exc:
                root.error(str(exc))

    return asyncio.run(invoke())
