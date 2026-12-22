"""Read-only Search Console report: latest complete 28 days against the 28 before, by page and by query, grouped by intent.

Scope webmasters.readonly, searchAnalytics.query only. Credentials stay outside Git (service account JSON).
"""

from __future__ import annotations

import os
import re
from collections import defaultdict
from datetime import date, timedelta
from urllib.parse import quote, urlparse

SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
DEFAULT_PROPERTY = "sc-domain:ordelo.app"
LAG_DAYS = 3  # Search Console's latest days are incomplete
INTENTS = ["brand", "restaurant", "dish", "cuisine", "town", "other"]
MIN_IMPRESSIONS = 20


class NoCredentials(Exception):
    pass


def credentials_path() -> str:
    path = os.environ.get("ORDELO_GSC_CREDENTIALS") or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if not path or not os.path.isfile(path):
        raise NoCredentials("no Search Console credentials: set ORDELO_GSC_CREDENTIALS (or GOOGLE_APPLICATION_CREDENTIALS) to a "
                            "service account JSON outside Git, and add its email as a user of the property in Search Console")
    return path


def ranges(today: date | None = None, days: int = 28) -> dict:
    end = (today or date.today()) - timedelta(days=LAG_DAYS)
    start = end - timedelta(days=days - 1)
    p_end = start - timedelta(days=1)
    return {"current": [start.isoformat(), end.isoformat()], "previous": [(p_end - timedelta(days=days - 1)).isoformat(), p_end.isoformat()]}


def fetch(rng: dict) -> dict:
    """Four searchAnalytics.query calls (page and query, both ranges). Returns the raw responses."""
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account

    creds = service_account.Credentials.from_service_account_file(credentials_path(), scopes=[SCOPE])
    prop = os.environ.get("ORDELO_GSC_PROPERTY", DEFAULT_PROPERTY)
    url = f"https://www.googleapis.com/webmasters/v3/sites/{quote(prop, safe='')}/searchAnalytics/query"
    session, out = AuthorizedSession(creds), {}
    for label, (a, b) in rng.items():
        out[label] = {}
        for dim in ("page", "query"):
            r = session.post(url, json={"startDate": a, "endDate": b, "dimensions": [dim], "rowLimit": 1000}, timeout=30)
            r.raise_for_status()
            out[label][dim] = r.json()
    return {"ranges": rng, "responses": out}


def intent_of_page(url: str) -> str:
    parts = [p for p in urlparse(url).path.split("/") if p]
    if len(parts) >= 4 and parts[0] == "town" and parts[2] in ("cuisine", "food"):
        return "cuisine" if parts[2] == "cuisine" else "dish"
    if len(parts) == 3 and parts[0] == "town":
        return "restaurant"
    if len(parts) == 2 and parts[0] == "town" or (len(parts) >= 4 and parts[2] == "area"):
        return "town"
    return "brand" if not parts else "other"


def vocab(terms: list, links: dict) -> dict:
    words = {"restaurant": set(), "dish": set(), "cuisine": set(), "town": set()}
    for ref, l in links.items():
        words["restaurant"] |= {l["name"].lower(), l["slug"].replace("-", " ")}
        words["town"].add(l["town"])
    for t in terms:
        kind = "cuisine" if t["term"].startswith("cuisine/") else "dish"
        words[kind] |= {t["name"].lower(), *[s.lower() for s in t.get("synonyms", [])]}
    words["town"] |= {"br5", "br6", "chelsfield", "crofton", "st mary cray"}
    return words


def intent_of_query(q: str, words: dict) -> str:
    q = q.lower()
    if "ordelo" in q:
        return "brand"
    for kind in ("restaurant", "dish", "cuisine", "town"):
        if any(re.search(rf"\b{re.escape(w)}\b", q) for w in words[kind]):
            return kind
    return "other"


def _rows(resp: dict | None) -> list:
    return (resp or {}).get("rows") or []


def group(rows: list, intent) -> dict:
    """Totals per intent: clicks, impressions, ctr and impression-weighted position."""
    g = defaultdict(lambda: {"clicks": 0, "impressions": 0, "pos": 0.0, "n": 0})
    for r in rows:
        x = g[intent(r["keys"][0])]
        x["clicks"] += r["clicks"]
        x["impressions"] += r["impressions"]
        x["pos"] += r["position"] * r["impressions"]
        x["n"] += 1
    return {k: {"clicks": v["clicks"], "impressions": v["impressions"], "rows": v["n"],
                "ctr": v["clicks"] / v["impressions"] if v["impressions"] else 0.0,
                "position": v["pos"] / v["impressions"] if v["impressions"] else None} for k, v in g.items()}


def suggestions(rows: list, what: str) -> list[str]:
    out = []
    for r in sorted(rows, key=lambda r: -r["impressions"]):
        if r["impressions"] < MIN_IMPRESSIONS:
            continue
        key = r["keys"][0]
        if r["clicks"] == 0:
            out.append(f"{what} {key}: {r['impressions']} impressions, no clicks: review its title and description")
        elif 8 <= r["position"] <= 20:
            out.append(f"{what} {key}: average position {r['position']:.1f}: strengthen the page and its links")
    return out[:10]


def analyse(raw: dict, words: dict) -> dict:
    cur, prev = raw["responses"]["current"], raw["responses"].get("previous", {})
    out = {"ranges": raw["ranges"], "missing": [], "groups": {}, "suggestions": []}
    for dim, intent in (("page", intent_of_page), ("query", lambda q: intent_of_query(q, words))):
        c, p = _rows(cur.get(dim)), _rows(prev.get(dim))
        if not c:
            out["missing"].append(f"no {dim} rows for the latest 28 days")
        if not p:
            out["missing"].append(f"no {dim} rows for the preceding 28 days")
        out["groups"][dim] = {"current": group(c, intent), "previous": group(p, intent)}
        out["suggestions"] += suggestions(c, dim)
    pc = sum(r["clicks"] for r in _rows(cur.get("page")))
    qc = sum(r["clicks"] for r in _rows(cur.get("query")))
    if pc and qc < pc:
        out["missing"].append(f"query rows account for {qc} of {pc} clicks: Google withholds rare queries")
    return out


def render(rep: dict) -> str:
    a, b = rep["ranges"]["current"], rep["ranges"]["previous"]
    lines = [f"Search Console: {a[0]} to {a[1]} against {b[0]} to {b[1]}"]
    for dim, g in rep["groups"].items():
        lines += ["", f"By {dim}: intent | clicks (prev) | impressions (prev) | CTR | avg position"]
        for k in INTENTS:
            c, p = g["current"].get(k), g["previous"].get(k)
            if not c and not p:
                continue
            c = c or {"clicks": 0, "impressions": 0, "ctr": 0, "position": None}
            pc, pi = (p or {}).get("clicks", 0), (p or {}).get("impressions", 0)
            pos = f"{c['position']:.1f}" if c["position"] else "-"
            lines.append(f"  {k:<10} {c['clicks']:>5} ({pc})  {c['impressions']:>7} ({pi})  {c['ctr']:.1%}  {pos}")
    lines += ["", "Missing data:"] + [f"  - {m}" for m in rep["missing"] or ["none"]]
    lines += ["", "Suggested actions:"] + [f"  - {s}" for s in rep["suggestions"] or ["none"]]
    return "\n".join(lines)
