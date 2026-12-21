#!/usr/bin/env python3
"""ELAS local-run helper (skill section 9): is it safe to move the live number, and which chat threads are open?

  elas_run.py open-work [--hours 24]     ELAS/CHKS orders in progress (order numbers and statuses only)
  elas_run.py threads                    open ELAS threads (id prefix and last access, no phone numbers)
  elas_run.py close-threads --expect N   deactivate the open ELAS threads, only if exactly N are open

Reads run in a READ ONLY transaction. close-threads is the only write: it sets thread.is_active = false, deletes
nothing, and needs the owner's approval of the count for this run. Needs the repo root on PYTHONPATH and the
AWS_SETTINGS_* variables (docs/local-testing-runbook.md).

Exit code: 0 done / nothing in progress; 1 open-work found orders, or close-threads refused.
"""
import argparse
import sys
from contextlib import contextmanager

AGENT = "ELAS"  # CHKS chats live on the ELAS app and carry the same agent
DELIVERY_FINAL = ("completed", "timedout", "declined", "failed", "cancelled", "cancelled_by_restaurant")
TAKEAWAY_FINAL = ("pickup_confirmed", "declined", "cancelled", "cancelled_by_restaurant", "timedout")
UNPAID_CHECKOUT_MINUTES = 60

# Orders older than the window are abandoned rows (the oldest are from February 2026): counted, never blocking.
OPEN_WORK = """
SELECT order_number, kind, status, dtts > now() - make_interval(hours => %(hours)s) AS recent, dtts::text AS created
FROM (
    SELECT order_number, 'delivery' AS kind, status, dtts FROM delivery_summary
    WHERE status <> ALL(%(delivery_final)s)
    UNION ALL
    SELECT order_number, 'takeaway', status, dtts FROM takeaway_summary
    WHERE status <> ALL(%(takeaway_final)s)
    UNION ALL
    SELECT order_number, 'unpaid checkout', payment_status, order_dtts FROM food_order
    WHERE payment_status = 'requires_payment'
      AND order_dtts > now() - make_interval(mins => %(unpaid_minutes)s)
) work
WHERE order_number ~ '^(ELAS|CHKS)-'
ORDER BY dtts DESC
"""
OPEN_THREADS = "SELECT thread_id, last_access_dtts::text AS last_access FROM thread WHERE agent = %s AND is_active ORDER BY last_access_dtts DESC"
CLOSE_THREADS = "UPDATE thread SET is_active = false WHERE agent = %s AND is_active RETURNING thread_id"


@contextmanager
def transaction(read_only: bool):
    """One transaction with its own limits. SET LOCAL only: a session SET would leak through the pooler."""
    import psycopg
    from psycopg.rows import dict_row

    from config.pg_setting import pg_settings

    with psycopg.connect(
        pg_settings.db_uri, prepare_threshold=None, connect_timeout=15, row_factory=dict_row
    ) as conn:
        if read_only:
            conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '15s'")
        yield conn


def open_work(conn, hours: int) -> int:
    rows = conn.execute(
        OPEN_WORK,
        {
            "hours": hours,
            "delivery_final": list(DELIVERY_FINAL),
            "takeaway_final": list(TAKEAWAY_FINAL),
            "unpaid_minutes": UNPAID_CHECKOUT_MINUTES,
        },
    ).fetchall()
    recent = [r for r in rows if r["recent"]]
    for r in recent:
        print(f"{r['order_number']}  {r['kind']}  {r['status']}  {r['created'][:16]}")
    print(f"in progress: {len(recent)}; older than {hours} h (abandoned): {len(rows) - len(recent)}")
    return 1 if recent else 0


def mask(thread_id: str) -> str:
    """Thread ids can hold the customer's phone number: mask every long digit run."""
    import re

    return re.sub(r"\d{6,}", lambda m: "*" * 6 + m.group()[-2:], thread_id)


def threads(conn) -> int:
    rows = conn.execute(OPEN_THREADS, (AGENT,)).fetchall()
    for r in rows:
        print(f"{mask(r['thread_id'])}  last access {(r['last_access'] or 'unknown')[:16]}")
    print(f"open {AGENT} threads: {len(rows)}")
    return 0


def close_threads(conn, expect: int) -> int:
    closed = conn.execute(CLOSE_THREADS, (AGENT,)).fetchall()
    if len(closed) != expect:
        conn.rollback()
        print(f"refused: {len(closed)} threads are open, {expect} expected. Nothing changed.")
        return 1
    print(f"closed {len(closed)} {AGENT} threads")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    work = sub.add_parser("open-work")
    work.add_argument("--hours", type=int, default=24)
    sub.add_parser("threads")
    close = sub.add_parser("close-threads")
    close.add_argument("--expect", type=int, required=True)
    args = parser.parse_args(argv)

    with transaction(read_only=args.command != "close-threads") as conn:
        if args.command == "open-work":
            return open_work(conn, args.hours)
        if args.command == "threads":
            return threads(conn)
        return close_threads(conn, args.expect)


if __name__ == "__main__":
    sys.exit(main())
