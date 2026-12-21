"""
Operator CLI for privileged database-backed operations.
    . Currently provides `failed-delivery` to preview or record a Failed Delivery (ADR-0038).
    . Calls delivery_record_failed(p_order_number, p_dispatch_id, p_reason, p_operator) over the direct
      Postgres connection from config/pg_setting.py (service_role has no EXECUTE on it by design).
    . Never issues session-level SET commands. Never exposes customer data, phone numbers, or codes.
    . Without --apply, prints a read-only preview of the order and dispatch status.
    . With --apply, commits delivery_record_failed, prints the JSON result, and runs
      reconcile_failed_deliveries() once for 'recorded' or 'already_failed'.
    . Exit code 0 only for recorded / already_failed (or successful read-only preview).
  Functions:
    . _connect, _preview, _record, _reconcile, run_failed_delivery, build_parser, main

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . delivery_record_failed (function, ordelo_datamodels/dispatch/delivery_failure.sql): calls (direct SQL)
  . delivery_dispatch (table, ordelo_datamodels/dispatch/delivery_dispatch.sql): reads (preview)
  . delivery_summary (table, ordelo_datamodels/delivery/delivery_summary.sql): reads (preview)
(end of database objects)
"""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Any, Callable

DEFAULT_REASON = "refused_by_customer"
OK_RESULTS = frozenset({"recorded", "already_failed"})


def _connect():
    import psycopg

    from config.pg_setting import pg_settings

    return psycopg.connect(pg_settings.db_uri, connect_timeout=10)


def _preview(conn: Any, order_number: str, dispatch_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT d.order_number, d.dispatch_id, d.status, s.status
        FROM public.delivery_dispatch d
        LEFT JOIN public.delivery_summary s ON s.order_number = d.order_number
        WHERE d.order_number = %s AND d.dispatch_id = %s
        """,
        (order_number, dispatch_id),
    ).fetchone()
    if row is None:
        return None
    return {
        "order_number": row[0],
        "dispatch_id": row[1],
        "dispatch_status": row[2],
        "summary_status": row[3],
    }


def _record(conn: Any, order_number: str, dispatch_id: int, reason: str, operator: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT public.delivery_record_failed(%s, %s, %s, %s)",
        (order_number, dispatch_id, reason, operator),
    ).fetchone()
    conn.commit()
    value = row[0] if row else None
    if isinstance(value, str):
        value = json.loads(value)
    return value if isinstance(value, dict) else {"result": "invalid"}


async def _reconcile() -> dict[str, int]:
    from utils_common.notify.failed_delivery import reconcile_failed_deliveries

    return await reconcile_failed_deliveries()


def run_failed_delivery(
    *,
    order_number: str,
    dispatch_id: int,
    operator: str,
    apply: bool = False,
    connect: Callable[[], Any] | None = None,
    reconcile: Callable[[], Any] | None = None,
) -> int:
    """Preview (default) or record a Failed Delivery; return process exit code."""
    connector = connect or _connect
    with connector() as conn:
        if not apply:
            info = _preview(conn, order_number, dispatch_id)
            if info is None:
                print(json.dumps({"result": "not_found", "order_number": order_number, "dispatch_id": dispatch_id}))
                return 1
            print(json.dumps({"mode": "preview", **info}))
            return 0

        outcome = _record(conn, order_number, dispatch_id, DEFAULT_REASON, operator)

    print(json.dumps(outcome))
    result = outcome.get("result")
    if result not in OK_RESULTS:
        return 1

    reconcile_fn = reconcile or _reconcile
    sweep = asyncio.run(reconcile_fn())
    print(json.dumps({"reconcile": sweep}))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m ordelo_ops", description="Ordelo operator commands")
    sub = parser.add_subparsers(dest="command", required=True)
    fd = sub.add_parser("failed-delivery", help="Preview or record a post-pickup Failed Delivery")
    fd.add_argument("order_number", help="Order number (e.g. ELAS-ABCD-1)")
    fd.add_argument("--dispatch-id", type=int, required=True, help="Current dispatch_id")
    fd.add_argument("--operator", required=True, help="Operator identity recorded in delivery_failure")
    fd.add_argument("--apply", action="store_true", help="Commit the failure record and run reconciliation once")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "failed-delivery":
        return run_failed_delivery(
            order_number=args.order_number,
            dispatch_id=args.dispatch_id,
            operator=args.operator,
            apply=args.apply,
        )
    return 2
