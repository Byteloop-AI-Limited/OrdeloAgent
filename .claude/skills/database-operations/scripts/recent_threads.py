"""List the most recently used agent threads, with the order and rider each belongs to.

Usage (repo root, venv active, PYTHONPATH=$PWD, envLoad done):
    python .claude/skills/database-operations/scripts/recent_threads.py                  # last 15 by last access
    python .claude/skills/database-operations/scripts/recent_threads.py -n 30 --active   # only open threads
    python .claude/skills/database-operations/scripts/recent_threads.py --rider 07123456789
    python .claude/skills/database-operations/scripts/recent_threads.py --order STRK-ABCD-12
    python .claude/skills/database-operations/scripts/recent_threads.py --json

Reads `thread` (thread_id, agent, recipient, is_active, retain_thread, dtts, last_access_dtts), then
`delivery_dispatch` (thread_id -> dispatch_id, order_number, status, channel) and `rider_master` (name).
Anon client first, service role on a permission error (same helper as the database-operations skill).
Read-only.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bootstrap import execute_with_fallback  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", "--limit", type=int, default=15)
    ap.add_argument("--active", action="store_true", help="only open (is_active) threads")
    ap.add_argument("--rider", help="only threads whose recipient (rider id / phone) matches")
    ap.add_argument("--order", help="only the thread(s) of this order number")
    ap.add_argument("--agent", help="only this agent prefix (rest_ref, 'ORDELO' on live)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--service", action="store_true", help="skip the anon attempt")
    a = ap.parse_args()
    svc = a.service

    def q(build):
        return execute_with_fallback(lambda c: build(c).execute(), service=svc).data

    thread_ids = None
    if a.order:
        disp = q(lambda c: c.table("delivery_dispatch").select("thread_id").eq("order_number", a.order))
        thread_ids = [d["thread_id"] for d in disp if d.get("thread_id")]
        if not thread_ids:
            print(f"No dispatch thread recorded for {a.order} (typo, no rider assigned yet, or RLS hid it: retry --service).")
            return 1

    def build(c):
        t = c.table("thread").select("thread_id,agent,recipient,is_active,retain_thread,dtts,last_access_dtts")
        if a.active:
            t = t.eq("is_active", True)
        if a.rider:
            t = t.eq("recipient", a.rider)
        if a.agent:
            t = t.eq("agent", a.agent)
        if thread_ids is not None:
            t = t.in_("thread_id", thread_ids)
        return t.order("last_access_dtts", desc=True).limit(a.limit)

    threads = q(build)
    if not threads:
        print("No threads found (RLS can silently return nothing: retry with --service).")
        return 1

    ids = [t["thread_id"] for t in threads]
    disp = {d["thread_id"]: d for d in q(lambda c: c.table("delivery_dispatch")
            .select("thread_id,dispatch_id,order_number,status,channel,rider_id").in_("thread_id", ids))}
    rider_ids = sorted({t["recipient"] for t in threads if t.get("recipient")} | {d["rider_id"] for d in disp.values() if d.get("rider_id")})
    names = {r["rider_id"]: r["rider_name"] for r in q(lambda c: c.table("rider_master")
             .select("rider_id,rider_name").in_("rider_id", rider_ids))} if rider_ids else {}

    rows = []
    for t in threads:
        d = disp.get(t["thread_id"], {})
        rows.append({
            "thread_id": t["thread_id"],
            "agent": t.get("agent"),
            "open": bool(t["is_active"]),
            "retained": bool(t.get("retain_thread")),
            "rider": names.get(d.get("rider_id") or t.get("recipient"), "?"),
            "recipient": t.get("recipient"),
            "order_number": d.get("order_number"),
            "dispatch_id": d.get("dispatch_id"),
            "dispatch_status": d.get("status"),
            "channel": d.get("channel"),
            "created": t.get("dtts"),
            "last_access": t.get("last_access_dtts"),
        })

    if a.json:
        print(json.dumps(rows, indent=2, default=str))
        return 0
    print(f"{'last access':19}  {'open':4}  {'agent':10}  {'rider':16}  {'order':14}  {'dispatch':16}  thread_id")
    for r in rows:
        la = str(r["last_access"] or "")[:19].replace("T", " ")
        disp_txt = f"{r['dispatch_id']} {r['dispatch_status']}" if r["dispatch_id"] else "-"
        print(f"{la:19}  {'yes' if r['open'] else 'no':4}  {str(r['agent'] or '-')[:10]:10}  {str(r['rider'])[:16]:16}  {str(r['order_number'] or '-'):14}  {disp_txt:16}  {r['thread_id']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
