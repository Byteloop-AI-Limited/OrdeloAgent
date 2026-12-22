"""Offline delivery-coverage audit for discovery areas (plan section 4 "Area rules" and 7C).

Samples real postcodes (api.postcodes.io) per area, asks the pricing service whether each restaurant delivers to the
sample's coordinates, and records status and evidence. Only reads. Pricing is called directly, never eligibility(): a
closed kitchen must not look out of range. Only postcode district and sector are stored, never a full postcode.
"""

from __future__ import annotations

import asyncio
import json
import urllib.request
from datetime import datetime, timedelta, timezone

API = "https://api.postcodes.io"
SAMPLES = 20
EXPIRY_DAYS = 90
UNKNOWN_SHARE = 0.2
GRID = [(dy, dx) for dy in range(-2, 3) for dx in range(-2, 3)]  # 5 x 5 search points, ~2 km apart
# area: (slug, display name, aliases, outcode, ward or None). A ward area samples the ward's postcodes within the outcodes.
TOWNS = {
    "orpington": {"name": "Orpington", "outcodes": ["BR5", "BR6"], "controls": ["BR1", "SP1"], "areas": [
        ("br5", "BR5", [], "BR5", None),
        ("br6", "BR6", [], "BR6", None),
        ("chelsfield", "Chelsfield", [], None, "Chelsfield"),
        ("crofton", "Crofton", [], None, "Farnborough & Crofton"),
        ("st-mary-cray", "St Mary Cray", ["Saint Mary Cray"], None, "St Mary Cray"),
    ]},
}


def sector(postcode: str) -> str:
    compact = postcode.replace(" ", "")
    return compact[:-2]


def get(path: str):
    req = urllib.request.Request(API + path, headers={"User-Agent": "ordelo-seo-coverage"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)["result"]


def around(lat: float, lon: float, sleep=0.2) -> list[dict]:
    import time
    time.sleep(sleep)
    return get(f"/postcodes?lon={lon}&lat={lat}&radius=2000&limit=100") or []


def pool_for(outcodes: list[str], fetch=around, centre=None) -> list[dict]:
    """Distinct postcodes of the outcodes' surroundings: a fixed 5 x 5 grid of 2 km searches around each outcode centre."""
    centre = centre or (lambda oc: get(f"/outcodes/{oc}"))
    seen: dict[str, dict] = {}
    for oc in outcodes:
        c = centre(oc)
        for dy, dx in GRID:
            for p in fetch(c["latitude"] + dy * 0.018, c["longitude"] + dx * 0.03) or []:
                seen.setdefault(p["postcode"], p)
    return [seen[k] for k in sorted(seen)]


def pick(pool: list[dict], n: int) -> list[dict]:
    """Fixed method: sorted postcodes, one per sector in turn, so the sample spreads over sectors."""
    by_sector: dict[str, list] = {}
    for p in pool:
        by_sector.setdefault(sector(p["postcode"]), []).append(p)
    out, lists = [], [by_sector[k] for k in sorted(by_sector)]
    for i in range(max(map(len, lists), default=0)):
        for lst in lists:
            if i < len(lst) and len(out) < n:
                out.append(lst[i])
    return out


def area_samples(slug_cfg, pool: list[dict], n: int) -> list[dict]:
    _, _, _, outcode, ward = slug_cfg
    members = [p for p in pool if (p["outcode"] == outcode if outcode else p.get("admin_ward") == ward)]
    return pick(members, n)


def classify(results: list[str]) -> dict:
    """results: 'covered' | 'out_of_range' | 'inconclusive' per sample."""
    n, cov, inc = len(results), results.count("covered"), results.count("inconclusive")
    if n == 0 or inc / n > UNKNOWN_SHARE:
        status = "unknown"
    elif cov == 0:
        status = "none"
    elif cov == n:
        status = "full"
    else:
        status = "partial"
    return {"status": status, "covered": cov, "sampled": n, "inconclusive": inc}


def decide(cov: dict, town_name: str, area_name: str) -> tuple[str, str]:
    ok = sorted(r for r, v in cov.items() if v["status"] in ("full", "partial"))
    detail = ", ".join(f"{r} {cov[r]['covered']}/{cov[r]['sampled']}" for r in sorted(cov))
    decision = "page" if len(ok) >= 2 else "town_only"
    return decision, (f"{len(ok)} of {len(cov)} {town_name} restaurants deliver to at least part of the {area_name} sample ({detail}); "
                      + ("enough for its own page." if decision == "page" else "shown on the town page only."))


async def quote(price, row: dict, point: dict, tries: int = 2) -> str:
    """One restaurant, one sample. WebError out_of_range is a real answer; anything else is inconclusive."""
    for attempt in range(tries):
        try:
            await price(row, {"lat": point["latitude"], "lng": point["longitude"]})
            return "covered"
        except Exception as exc:  # noqa: BLE001 - WebError carries .body
            if getattr(exc, "body", {}).get("error") == "out_of_range":
                return "out_of_range"
            if attempt + 1 < tries:
                await asyncio.sleep(1)
    return "inconclusive"


async def audit(town: str, rows: dict, price, pool: list[dict], controls: dict, limit: int | None = None,
                only: list[str] | None = None, now: datetime | None = None, pause: float = 0.2, workers: int = 3) -> dict:
    """rows: rest_ref -> restaurant_master row. price(row, {"lat","lng"}) is availability.pricing."""
    now = now or datetime.now(timezone.utc)
    cfg = TOWNS[town]
    gate = asyncio.Semaphore(workers)

    async def one(ref, point):
        async with gate:
            r = await quote(price, rows[ref], point)
            await asyncio.sleep(pause)
            return ref, r

    async def run(points):
        evidence = []
        for pt in points:
            res = dict(await asyncio.gather(*(one(ref, pt) for ref in sorted(rows))))
            evidence.append({"district": pt["outcode"], "sector": sector(pt["postcode"]), "results": res})
        return evidence

    areas, evidence = [], {}
    for a in cfg["areas"]:
        if only and a[0] not in only:
            continue
        points = area_samples(a, pool, limit or SAMPLES)
        ev = await run(points)
        evidence[f"{town}/{a[0]}"] = ev
        cov = {ref: classify([e["results"][ref] for e in ev]) for ref in sorted(rows)}
        decision, reason = decide(cov, cfg["name"], a[1])
        areas.append({"town": town, "slug": a[0], "name": a[1], "aliases": a[2], "coverage": cov, "decision": decision, "reason": reason,
                      "checked_at": now.isoformat(), "expires_at": (now + timedelta(days=EXPIRY_DAYS)).isoformat()})
    controls_ev = await run([p for pts in controls.values() for p in pts])
    return {"checked_at": now.isoformat(), "method": f"fixed: up to {SAMPLES} postcodes per area, spread over sectors; pricing() per restaurant",
            "areas": areas, "evidence": evidence, "controls": controls_ev}


def control_points(town: str, limit: int | None, fetch=around, centre=None) -> dict:
    centre = centre or (lambda oc: get(f"/outcodes/{oc}"))
    out = {}
    for oc in TOWNS[town]["controls"]:
        c = centre(oc)
        out[oc] = pick(sorted(fetch(c["latitude"], c["longitude"]), key=lambda p: p["postcode"]), limit or 2)[:limit or 2]
    return out
