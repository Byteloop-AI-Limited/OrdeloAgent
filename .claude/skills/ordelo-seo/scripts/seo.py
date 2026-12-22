#!/usr/bin/env python3
"""ordelo-seo: inventory, classification todo, page candidates, checks, delivery coverage, sync and Search Console report.

Read-only unless a command says otherwise (accept and coverage write files under data/; sync --apply writes the database).
Run from the repo root with PYTHONPATH="$PWD" (see SKILL.md). Exit codes: 0 ok, 1 error, 2 check errors or refused, 3 no credentials.
Database objects: ordelo_datamodels/ordering/search_discovery.sql (sync -> discovery_sync; stale -> discovery_doc.published).
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import json
import os
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import seo_core as core  # noqa: E402
import seo_coverage as cov  # noqa: E402
import seo_report as rep  # noqa: E402

DATA = HERE.parent / "data"
MENU_API = "https://restaurant.byteloop.ai/api/menu"  # the storefront's MENU_API_URL
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


def registry() -> dict:
    """utils_common.web_ordering.common.RESTAURANTS, read from the source: importing it loads the AWS settings."""
    tree = ast.parse((HERE.parents[3] / "utils_common/web_ordering/common.py").read_text())
    node = next(n for n in tree.body if isinstance(n, ast.Assign) and n.targets[0].id == "RESTAURANTS")
    return ast.literal_eval(node.value)


# ---------- database ----------
def db_uri() -> str:
    uri = os.environ.get("ORDELO_SEO_DB_URI")
    if uri:
        return uri
    from config.pg_setting import pg_settings
    return pg_settings.db_uri


def host_class(uri: str) -> tuple[str, str]:
    from psycopg.conninfo import conninfo_to_dict
    host = str(conninfo_to_dict(uri).get("host") or "")
    return ("local" if not host or host in LOCAL_HOSTS or host.startswith("/") else "live"), host or "unix socket"


def connect(uri: str):
    import psycopg
    # autocommit and no prepared statements: the shared pooler shares backends with the live app, and we never SET a session value
    return psycopg.connect(uri, autocommit=True, prepare_threshold=None)


# ---------- inventory ----------
def fetch_menu(ref: str) -> dict:
    url = f"{os.environ.get('MENU_API_URL', MENU_API)}?restaurant_name={ref.lower()}"
    req = urllib.request.Request(url, headers={"User-Agent": "ordelo-seo"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def load_inventory(src: str | None, save: str | None = None) -> dict:
    """rest_ref -> distinct public dishes. Live: menu API plus menu_hidden_keys (an error stops everything). --from DIR: saved files."""
    refs = sorted(registry())
    menus, hidden = {}, {}
    if src:
        d = Path(src)
        hidden = json.loads((d / "hidden.json").read_text()) if (d / "hidden.json").exists() else {}
        if not hidden:
            print("note: no hidden.json in --from, hidden titles are not applied", file=sys.stderr)
        refs = [r for r in refs if (d / f"{r.lower()}.json").exists()]
        menus = {r: json.loads((d / f"{r.lower()}.json").read_text()) for r in refs}
    else:
        with connect(db_uri()) as conn:
            for r in refs:
                try:
                    hidden[r] = conn.execute("SELECT public.menu_hidden_keys(%s)", (r,)).fetchone()[0]
                except Exception as exc:
                    raise SystemExit(f"error: hidden-title lookup failed for {r} ({type(exc).__name__}); not guessing") from exc
        menus = {r: fetch_menu(r) for r in refs}
    if save:
        out = Path(save)
        out.mkdir(parents=True, exist_ok=True)
        for r, m in menus.items():
            (out / f"{r.lower()}.json").write_text(json.dumps(m, ensure_ascii=False))
        (out / "hidden.json").write_text(json.dumps(hidden))
    return {r: core.flatten_menu(r, m, hidden.get(r, [])) for r, m in menus.items()}


def towns() -> dict:
    return {r: v["town"] for r, v in registry().items()}


def prepare(args):
    data = core.load_data(Path(args.data))
    inv = load_inventory(getattr(args, "src", None))
    return data, inv, core.candidates(inv, data, towns())


# ---------- commands ----------
def cmd_inventory(args):
    inv = load_inventory(args.src, args.save)
    for r, m in inv.items():
        print(f"{r}: {len(m)} dishes, {sum(not i['available'] for i in m)} out of stock")
    if args.save:
        print(f"saved to {args.save}")


def cmd_todo(args):
    data, inv, _ = prepare(args)
    t = core.todo(inv, data)
    if args.json:
        print(json.dumps(t, indent=2, ensure_ascii=False))
    for r, v in t.items():
        print(f"{r}: {len(v['pending'])} to classify, {len(v['removed'])} classified but gone")
        for p in v["pending"]:
            print(f"  [{p['why']}] {p['title']} | {p['category']} | {p['description'][:80]}")
        for title in v["removed"]:
            print(f"  [gone] {title}")


def cmd_accept(args):
    data, inv, _ = prepare(args)
    for r, n in core.accept(inv, data).items():
        if n:
            core.write_json(Path(args.data) / "items" / f"{r}.json", data["items"][r])
        print(f"{r}: {n} accepted")


def cmd_candidates(args):
    _, _, cands = prepare(args)
    if args.json:
        print(json.dumps([{k: v for k, v in c.items() if k not in ("slots", "depth")} for c in cands], indent=2))
        return
    for c in cands:
        n = "" if c["variants"] is None else f"{c['variants']:>2} dishes "
        print(f"{'INCLUDE' if c['included'] else 'exclude'}  {c['doc_key']:<42} {n}{','.join(c['restaurants'])}  {c['reason']}")


def run_check(data, inv, cands) -> int:
    errors, warns = core.check(inv, data, cands)
    for w in warns:
        print("warning:", w)
    for e in errors:
        print("ERROR:", e)
    print(f"check: {len(errors)} errors, {len(warns)} warnings")
    return 2 if errors else 0


def cmd_check(args):
    return run_check(*prepare(args))


def published_specialities(conn) -> dict:
    rows = conn.execute("SELECT split_part(doc_key, '/', 2), published -> 'specialities' FROM discovery_doc "
                        "WHERE doc_key LIKE 'restaurant/%' AND published IS NOT NULL").fetchall()
    return {ref: sp for ref, sp in rows if sp}


def cmd_sync(args):
    data, inv, cands = prepare(args)
    if run_check(data, inv, cands):
        print("refusing to sync while check has errors")
        return 2
    from psycopg.types.json import Jsonb
    uri = db_uri()
    klass, host = host_class(uri)
    print(f"database: {klass} ({host})")
    if args.apply and klass == "live" and not args.confirm_live:
        print("refusing: --apply on the live database needs --confirm-live (the owner's go)")
        return 2
    with connect(uri) as conn:
        payload = core.build_payload(inv, data, cands, core.stale(published_specialities(conn), inv))
        res = conn.execute("SELECT public.discovery_sync(%s, %s, %s, %s)",
                           (Jsonb(payload), core.ACTOR, args.initial, not args.apply)).fetchone()[0]
    print(("APPLIED" if args.apply else "DRY RUN (nothing written)") + (f", initial batch {args.initial}" if args.initial else ""))
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("result") == "ok" else 2


def cmd_coverage(args):
    return asyncio.run(_coverage(args))


async def _coverage(args):
    from utils_common.web_ordering import availability
    town = args.town
    refs = sorted(r for r, v in registry().items() if v["town"] == town)
    rows = {r: await availability.restaurant(r) for r in refs}
    cfg = cov.TOWNS[town]
    pool = cov.pool_for(cfg["outcodes"])
    controls = cov.control_points(town, args.limit_samples)
    result = await cov.audit(town, rows, availability.pricing, pool, controls, args.limit_samples, args.area)
    out = Path(args.out or Path(args.data) / "coverage.json")
    if args.limit_samples:
        print(f"--limit-samples is a trial run: not writing {out}")
    else:
        core.write_json(out, result)
        print(f"wrote {out}")
    for a in result["areas"]:
        print(f"{a['town']}/{a['slug']}: {a['decision']}  {a['reason']}")
    print("controls:", json.dumps([{"district": e["district"], **e["results"]} for e in result["controls"]]))


def cmd_links(args):
    links = core.read_json(Path(args.data) / "links.json", {})
    for ref in sorted(registry()):
        l = links.get(ref)
        if not l:
            print(f"{ref}: no entry in data/links.json")
            continue
        print(f"{l['name']} ({ref}): https://ordelo.app/town/{l['town']}/{l['slug']}")
    print("\nFor each owner: confirm the correct branch in Google Business Profile, open Food ordering, enable orders if disabled,\n"
          "choose Add a link, paste the direct URL above, set it as preferred for collection and delivery if offered, save.\n"
          "Then check Search and Maps as a customer on mobile and record the destination and date.\n"
          "https://support.google.com/business/answer/10842217?hl=en-GB")


def cmd_report(args):
    data = core.load_data(Path(args.data))
    try:
        if args.src:
            raw = json.loads(Path(args.src).read_text())
        else:
            raw = rep.fetch(rep.ranges())
            if args.save:
                Path(args.save).write_text(json.dumps(raw))
    except rep.NoCredentials as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    print(rep.render(rep.analyse(raw, rep.vocab(data["terms"], data["links"]))))


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--data", default=str(DATA), help="data directory (default: the skill's data/)")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, src=True, **kw):
        s = sub.add_parser(name, **kw)
        s.set_defaults(fn=fn)
        if src:
            s.add_argument("--from", dest="src", metavar="DIR", help="saved menus (inventory --save) instead of the live menu API")
        return s

    s = add("inventory", cmd_inventory, help="read the public menus")
    s.add_argument("--save", metavar="DIR")
    add("todo", cmd_todo, help="dishes to classify").add_argument("--json", action="store_true")
    add("accept", cmd_accept, help="stamp the current input on edited entries")
    add("candidates", cmd_candidates, help="pages and why").add_argument("--json", action="store_true")
    add("check", cmd_check, help="validate all data")
    s = add("sync", cmd_sync, help="dry run by default")
    s.add_argument("--apply", action="store_true")
    s.add_argument("--initial", metavar="BATCH")
    s.add_argument("--confirm-live", action="store_true")
    s = add("coverage", cmd_coverage, src=False, help="delivery coverage audit")
    s.add_argument("--town", default="orpington", choices=sorted(cov.TOWNS))
    s.add_argument("--limit-samples", type=int)
    s.add_argument("--area", action="append")
    s.add_argument("--out")
    add("links", cmd_links, src=False, help="Google Business Profile ordering links")
    s = add("report", cmd_report, src=False, help="Search Console report")
    s.add_argument("--from", dest="src", metavar="FILE")
    s.add_argument("--save", metavar="FILE")
    return p


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.fn(args) or 0
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
