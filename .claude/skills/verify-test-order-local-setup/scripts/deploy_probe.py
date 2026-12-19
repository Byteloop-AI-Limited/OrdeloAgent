#!/usr/bin/env python3
"""Deployed-code probe: is a change's code running on the test (local) and prod hosts? Proved on 19 Dec 2026.

Each marker names something only the NEW code has. The probe reads it from the outside, on the test and prod host
of the ordelo_env service (config/environments.yaml), and prints present / missing per host. No login, no secrets,
read-only GETs.

  deploy_probe.py check MARKER [MARKER ...] [--env prod|test|both] [--json]

Markers:
  api:SERVICE:Model.field     FastAPI /openapi.json: components.schemas.Model has property `field`
                              e.g. api:ordelo_api:OrderInput.contact
  route:SERVICE:/path         FastAPI /openapi.json: the path exists, e.g. route:ordelo_api:/web/orders (only useful for a NEW route)
  web:SERVICE:/page:TEXT      Next.js: TEXT is in the page HTML or one of its /_next/static/chunks/*.js files
                              e.g. "web:restaurant_frontend:/checkout:Your contact details"

SERVICE is an ordelo_env service with test/prod URLs (ordelo_api, restaurant_frontend, ordelo_wa_api, ...), or a
literal https:// base URL (then only that host is probed).

Exit code: 0 every marker is present on every probed host; 1 something is missing (not deployed there yet);
2 a host could not be probed (down, no /openapi.json): treat as unknown, not as deployed.

Use before `python -m ordelo_env apply --to prod ...`: routing back to prod is safe only when the prod hosts run
code that matches what the other prod hosts send. Example (19 Dec 2026): the prod storefront already sent
`contact`, the prod backend's OrderInput (extra="forbid") lacked it, so switching would have failed every web order.
"""
import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]  # OrdeloAgent repo
UA = {"User-Agent": "deploy-probe/1"}
TIMEOUT = 20


def get(url: str) -> str:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return resp.read().decode("utf-8", "replace")


def hosts(service: str, env: str) -> dict[str, str]:
    if service.startswith("https://"):
        return {"url": service.rstrip("/")}
    import yaml

    row = yaml.safe_load((ROOT / "config/environments.yaml").read_text())["services"].get(service)
    if not row or "test" not in row or "prod" not in row:
        raise SystemExit(f"unknown service or no test/prod URLs: {service}")
    envs = ["test", "prod"] if env == "both" else [env]
    return {e: str(row[e]).rstrip("/") for e in envs}


_openapi: dict[str, dict] = {}


def openapi(base: str) -> dict:
    if base not in _openapi:
        _openapi[base] = json.loads(get(base + "/openapi.json"))
    return _openapi[base]


def probe(kind: str, base: str, arg: str) -> bool:
    if kind == "api":
        model, _, field = arg.partition(".")
        schema = openapi(base).get("components", {}).get("schemas", {}).get(model)
        return bool(schema) and field in schema.get("properties", {})
    if kind == "route":
        return arg in openapi(base).get("paths", {})
    if kind == "web":
        page, _, text = arg.partition(":")
        html = get(base + page)
        if text in html:
            return True
        for chunk in sorted(set(re.findall(r"/_next/static/chunks/[^\"'\s]+?\.js", html))):
            try:
                if text in get(base + chunk):
                    return True
            except urllib.error.URLError:
                continue
        return False
    raise SystemExit(f"unknown marker kind: {kind}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    ck = sub.add_parser("check")
    ck.add_argument("markers", nargs="+")
    ck.add_argument("--env", choices=["prod", "test", "both"], default="both")
    ck.add_argument("--json", action="store_true")
    a = ap.parse_args()

    rows, code = [], 0
    for marker in a.markers:
        kind, _, rest = marker.partition(":")
        if rest.startswith("https://"):
            m = re.match(r"(https://[^/:]+)(?::)?(.*)", rest)
            service, arg = m.group(1), m.group(2)
        else:
            service, _, arg = rest.partition(":")
        for env, base in hosts(service, a.env).items():
            try:
                state = "present" if probe(kind, base, arg) else "missing"
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
                state = f"unknown ({type(exc).__name__})"
            if state == "missing":
                code = max(code, 1)
            elif state.startswith("unknown"):
                code = 2
            rows.append({"marker": marker, "env": env, "host": base, "state": state})

    if a.json:
        print(json.dumps(rows, indent=1))
    else:
        w = max(len(r["marker"]) for r in rows)
        for r in rows:
            print(f"{r['marker']:<{w}}  {r['env']:<4}  {r['state']:<10}  {r['host']}")
        print({0: "OK: present everywhere probed", 1: "NOT DEPLOYED where missing", 2: "UNKNOWN: a host could not be probed"}[code])
    return code


if __name__ == "__main__":
    sys.exit(main())
