"""Pure logic of the ordelo-seo skill: menu inventory, todo, candidates, checks and the discovery_sync payload.

No network and no database here; seo.py does the I/O. Shapes: .claude/skills/ordelo-seo/SKILL.md and
ordelo_datamodels/ordering/search_discovery.sql (discovery_sync, discovery_doc_error).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

MIN_VARIANTS = 3
MERGE_JACCARD = 0.8
ACTOR = "skill:ordelo-seo"
TERM_RE = re.compile(r"^(cuisine|food)/[a-z0-9]+(-[a-z0-9]+)*$")
POSTCODE_RE = re.compile(r"^[A-Z]{1,2}[0-9][A-Z0-9]? [0-9][A-Z]{2}$")
FIELDS = {  # copy limits, the same as discovery_doc_error
    "restaurant": {"short": (20, 200), "full": (80, 1500), "meta_title": (10, 70), "meta_description": (50, 170)},
    "page": {"heading": (5, 90), "intro": (80, 1200), "meta_title": (10, 70), "meta_description": (50, 170)},
}
CLAIMS = [(re.compile(p, re.I), why) for p, why in [
    (r"\bbest\b", "'best'"), (r"\bno\.? ?1\b|#1|\bnumber one\b", "'number one'"), (r"\baward", "award"),
    (r"\bhalal\b", "halal"), (r"\bvegan\b|\bvegetarian\b|\bgluten\b|\bdairy\b|\bnut(s|-free)?\b|\ballerg", "dietary or allergy claim"),
    (r"\bcertified\b|\baccredited\b", "certification"), (r"\bguarantee", "guarantee"), (r"\bcheapest\b", "'cheapest'"),
    (r"£\s?\d", "price in prose"),
]]


# ---------- identity and menus ----------
def item_key(title: str) -> str:
    """menu_item_key(title): lower case, single spaces, trimmed."""
    return " ".join((title or "").lower().split())


def fingerprint(rest_ref: str, title: str, category: str, description: str) -> str:
    raw = "|".join([rest_ref, (title or "").strip(), (category or "").strip(), (description or "").strip()])
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def flatten_menu(rest_ref: str, payload: dict, hidden=()) -> list[dict]:
    """Distinct dishes of one menu API response, one per menu key. Hidden titles and TEST3100 are dropped.
    A dish sold in two rows (a meal and a standalone) is one dish, available when any row is in stock."""
    hidden = set(hidden) | {"test3100"}
    cats = payload.get("categories") if isinstance(payload, dict) else None
    if not isinstance(cats, dict):
        raise ValueError(f"{rest_ref}: menu response has no categories")
    out: dict[str, dict] = {}
    for cat, subs in cats.items():
        for rows in subs.values():
            for r in rows:
                key = item_key(r.get("title"))
                if not key or key in hidden:
                    continue
                avail = r.get("availability") == "in stock"  # the storefront's rule: anything else, blank included, shows as unavailable
                if key in out:
                    out[key]["available"] = out[key]["available"] or avail
                    continue
                category = r.get("category") or cat
                desc = r.get("description") or ""
                out[key] = {"key": key, "title": r["title"].strip(), "category": category, "description": desc,
                            "available": avail, "fp": fingerprint(rest_ref, r["title"], category, desc)}
    if not out:
        raise ValueError(f"{rest_ref}: menu has no public dishes (refusing to treat it as an empty menu)")
    return [out[k] for k in sorted(out)]


# ---------- data files ----------
def read_json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_data(d: Path) -> dict:
    items = {p.stem.upper(): json.loads(p.read_text(encoding="utf-8")) for p in sorted((d / "items").glob("*.json"))}
    return {"terms": read_json(d / "terms.json", []), "items": items, "restaurants": read_json(d / "restaurants.json", {}),
            "pages": read_json(d / "pages.json", {}), "coverage": read_json(d / "coverage.json", {}),
            "overrides": read_json(d / "overrides.json", {"include": [], "exclude": []}), "links": read_json(d / "links.json", {})}


def entries_by_key(data: dict, ref: str) -> dict:
    return {item_key(e["title"]): e for e in data["items"].get(ref, {}).get("items", [])}


# ---------- todo ----------
def todo(inv: dict, data: dict) -> dict:
    """Per restaurant: dishes to classify (new, changed since the accepted input, or never accepted) and classified dishes gone."""
    out = {}
    for ref, menu in inv.items():
        have = entries_by_key(data, ref)
        pending = []
        for it in menu:
            e = have.get(it["key"])
            why = "new" if e is None else "unaccepted" if "input" not in e else "changed" if e["input"] != it["fp"] else None
            if why:
                pending.append({**{k: it[k] for k in ("title", "category", "description")}, "why": why, "input": it["fp"]})
        on_menu = {it["key"] for it in menu}
        out[ref] = {"pending": pending, "removed": sorted(e["title"] for k, e in have.items() if k not in on_menu)}
    return out


def accept(inv: dict, data: dict) -> dict:
    """Stamp the current input hash on entries that have none (the agent drops `input` when it reclassifies). Returns counts."""
    counts = {}
    for ref, menu in inv.items():
        fps = {it["key"]: it["fp"] for it in menu}
        n = 0
        for e in data["items"].get(ref, {}).get("items", []):
            k = item_key(e["title"])
            if k in fps and "input" not in e:
                e["input"] = fps[k]
                n += 1
        counts[ref] = n
    return counts


# ---------- candidates ----------
def _kind_slug(term: str) -> tuple[str, str]:
    kind, slug = term.split("/", 1)
    return kind, slug


def _ancestors(term: str, parent: dict):
    seen = set()
    while term and term not in seen:
        seen.add(term)
        yield term
        term = parent.get(term)


def _depth(term: str, parent: dict) -> int:
    return len(list(_ancestors(term, parent))) - 1


def jaccard(a, b) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def candidates(inv: dict, data: dict, towns: dict) -> list[dict]:
    """Every possible page with its decision. towns maps rest_ref -> town slug."""
    parent = {t["term"]: t.get("parent") for t in data["terms"]}
    inc = {o["doc_key"]: o.get("reason", "") for o in data["overrides"].get("include", [])}
    exc = {o["doc_key"]: o.get("reason", "") for o in data["overrides"].get("exclude", [])}
    pool: dict[tuple, dict] = defaultdict(dict)  # (town, term) -> {(ref, variant): in stock}
    for ref, menu in inv.items():
        have = entries_by_key(data, ref)
        for it in menu:
            e = have.get(it["key"])
            if not e or e.get("review") or not e.get("terms"):
                continue
            slot = (ref, e.get("variant") or it["key"])
            for term in e["terms"]:
                for t in _ancestors(term, parent):
                    pool[(towns[ref], t)][slot] = pool[(towns[ref], t)].get(slot, False) or it["available"]
    out = []
    for (town, term), slots in pool.items():
        kind, slug = _kind_slug(term)
        c = {"doc_key": f"page/{town}/{kind}/{slug}", "town": town, "kind": kind, "term": term, "variants": len(slots),
             "restaurants": sorted({r for r, _ in slots}), "slots": frozenset(slots), "depth": _depth(term, parent),
             "included": False, "reason": "", "merged_into": None}
        n = len(slots)
        if c["doc_key"] in exc:
            c["reason"] = f"manual exclude: {exc[c['doc_key']]}"
        elif not any(slots.values()):
            c["reason"] = f"all {n} dishes are out of stock"
        elif c["doc_key"] in inc:
            c.update(included=True, reason=f"manual include: {inc[c['doc_key']]}", manual=True)
        elif n < MIN_VARIANTS:
            c["reason"] = f"only {n} distinct dish{'es' if n != 1 else ''} (needs {MIN_VARIANTS})"
        else:
            c.update(included=True, reason=f"{n} distinct dishes at {len(c['restaurants'])} restaurant(s)")
        out.append(c)
    _merge(out)
    out += area_candidates(data, inc, exc)
    return sorted(out, key=lambda c: c["doc_key"])


def _merge(cands: list[dict]) -> None:
    keep: list[dict] = []
    order = sorted((c for c in cands if c["included"] and not c.get("manual")),
                   key=lambda c: (-c["variants"], c["kind"] != "food", c["depth"], c["doc_key"]))
    kept_all = [c for c in cands if c.get("manual") and c["included"]]
    for c in order:
        twin = next((k for k in keep + kept_all if k["town"] == c["town"] and jaccard(c["slots"], k["slots"]) >= MERGE_JACCARD), None)
        if twin and twin in keep:
            c.update(included=False, merged_into=twin["doc_key"],
                     reason=f"merged into {twin['doc_key']} (same dishes, overlap {jaccard(c['slots'], twin['slots']):.2f})")
        elif not twin:
            keep.append(c)


def area_candidates(data: dict, inc: dict, exc: dict) -> list[dict]:
    out = []
    for a in data["coverage"].get("areas", []):
        key = f"page/{a['town']}/area/{a['slug']}"
        ok = [r for r, v in a["coverage"].items() if v["status"] in ("full", "partial")]
        c = {"doc_key": key, "town": a["town"], "kind": "area", "term": None, "variants": None, "restaurants": sorted(ok),
             "included": a["decision"] == "page", "reason": a["reason"], "merged_into": None}
        if key in exc:
            c.update(included=False, reason=f"manual exclude: {exc[key]}")
        elif key in inc and a["decision"] != "page":
            c["reason"] = "coverage decision is town_only; an include cannot override it. " + a["reason"]
        out.append(c)
    return out


# ---------- copy and checks ----------
def copy_error(doc_key: str, content) -> str | None:
    """Mirror of discovery_doc_error (shape, lengths, references that need no database)."""
    if not isinstance(content, dict):
        return "content must be an object"
    rest = doc_key.startswith("restaurant/")
    for name, (lo, hi) in FIELDS["restaurant" if rest else "page"].items():
        v = content.get(name)
        if not isinstance(v, str) or not lo <= len(v.strip()) <= hi:
            return f"{name} must be {lo} to {hi} characters"
    for name in ("cuisines", "specialities", "sources"):
        if name in content and not isinstance(content[name], list):
            return f"{name} must be a list"
    if any(not re.fullmatch(r"https://\S+", str((s or {}).get("url") or "")) for s in content.get("sources", [])):
        return "every source needs an https url"
    if rest:
        if any(not str(c).startswith("cuisine/") for c in content.get("cuisines", [])):
            return "cuisines has an unknown term"
        if not content.get("sources") and content.get("ai_fallback") is not True:
            return "sources are required unless ai_fallback is true"
        a = content.get("address")
        if a is not None and (not a.get("street") or not a.get("locality") or not POSTCODE_RE.match(a.get("postcode") or "")):
            return "address needs street, locality and a full postcode"
    return None


def claims(content: dict) -> list[str]:
    fields = FIELDS["restaurant" if "short" in content else "page"]
    return [f"{f}: {why}" for f in fields for rx, why in CLAIMS if rx.search(str(content.get(f) or ""))]


def _shingles(text: str, n: int = 4) -> set:
    w = re.findall(r"[a-z0-9']+", text.lower())
    return {tuple(w[i:i + n]) for i in range(max(len(w) - n + 1, 1))}


def check(inv: dict, data: dict, cands: list[dict], now: datetime | None = None) -> tuple[list[str], list[str]]:
    """(errors, warnings) for all data against the current menus."""
    errors, warns = [], []
    terms = {}
    for t in data["terms"]:
        if not TERM_RE.match(t.get("term", "")):
            errors.append(f"terms: bad term {t.get('term')!r}")
        elif t["term"] in terms:
            errors.append(f"terms: duplicate {t['term']}")
        elif not 2 <= len(t.get("name", "")) <= 60:
            errors.append(f"terms: {t['term']} name must be 2 to 60 characters")
        elif t.get("parent") and t["parent"] not in terms:
            errors.append(f"terms: {t['term']} parent {t['parent']} is unknown or comes later")
        terms.setdefault(t.get("term"), t)
    for ref, menu in inv.items():
        seen, have = set(), entries_by_key(data, ref)
        for e in data["items"].get(ref, {}).get("items", []):
            k = item_key(e["title"])
            if k in seen:
                errors.append(f"items/{ref}: duplicate title {e['title']!r}")
            seen.add(k)
            for t in e.get("terms", []):
                if t not in terms:
                    errors.append(f"items/{ref}: {e['title']!r} has unknown term {t}")
            if not 0 <= float(e.get("confidence", 1)) <= 1:
                errors.append(f"items/{ref}: {e['title']!r} confidence must be 0 to 1")
        on_menu = {it["key"] for it in menu}
        for it in menu:
            e = have.get(it["key"])
            if e is None:
                errors.append(f"items/{ref}: {it['title']!r} is not classified")
            elif "input" not in e:
                errors.append(f"items/{ref}: {it['title']!r} was edited but not accepted (run accept)")
            elif e["input"] != it["fp"]:
                warns.append(f"items/{ref}: {it['title']!r} changed on the menu since it was classified")
        for k, e in have.items():
            if k not in on_menu:
                warns.append(f"items/{ref}: {e['title']!r} is no longer on the menu")
        doc = data["restaurants"].get(ref)
        if doc is None:
            warns.append(f"restaurants: no profile for {ref}")
            continue
        errors += _doc_problems(f"restaurant/{ref}", doc, terms)
        for s in doc.get("specialities", []):
            if item_key(s) not in on_menu:
                errors.append(f"restaurant/{ref}: speciality {s!r} is not on the menu")
    for ref in data["restaurants"]:
        if ref not in inv:
            warns.append(f"restaurants: {ref} has a profile but is not in the inventory")
    included = {c["doc_key"] for c in cands if c["included"]}
    for key in sorted(included):
        if key not in data["pages"]:
            errors.append(f"{key}: included but has no page copy")
    for key, doc in data["pages"].items():
        if key not in included:
            warns.append(f"{key}: has copy but is not an included candidate")
        else:
            errors += _doc_problems(key, doc, terms)
    keys = sorted(k for k in data["pages"] if k in included)
    sh = {k: _shingles(str(data["pages"][k].get("intro", ""))) for k in keys}
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            if jaccard(sh[a], sh[b]) >= 0.5:
                errors.append(f"{a} and {b}: near-duplicate intros")
    if not data["coverage"]:
        warns.append("coverage.json is missing: no area pages (run coverage)")
    else:
        exp = [a for a in data["coverage"].get("areas", []) if a["expires_at"] < (now or datetime.now(timezone.utc)).isoformat()]
        warns += [f"coverage of {a['town']}/{a['slug']} expired {a['expires_at'][:10]}: recheck" for a in exp]
    return errors, warns


def _doc_problems(key: str, doc, terms: dict) -> list[str]:
    err = copy_error(key, doc)
    if err:
        return [f"{key}: {err}"]
    out = [f"{key}: {c}" for c in claims(doc)]
    out += [f"{key}: cuisine {c} is not a term" for c in doc.get("cuisines", []) if c not in terms]
    return out


# ---------- sync payload ----------
def stale(published: dict, inv: dict) -> list[dict]:
    """Published specialities (rest_ref -> titles) that are no longer on a menu we could read."""
    out = []
    for ref, titles in published.items():
        if ref not in inv:
            continue
        on_menu = {it["key"] for it in inv[ref]}
        gone = [t for t in titles if item_key(t) not in on_menu]
        if gone:
            out.append({"doc_key": f"restaurant/{ref}", "reason": "no longer on the menu: " + ", ".join(gone)})
    return out


def build_payload(inv: dict, data: dict, cands: list[dict], stale_docs: list[dict]) -> dict:
    items = [{"rest_ref": ref, "title": e["title"], "terms": e.get("terms", []), "variant": e.get("variant"),
              "fingerprint": e["input"], "confidence": e.get("confidence", 1), "review": e.get("review")}
             for ref, menu in inv.items() for k, e in entries_by_key(data, ref).items() if k in {i["key"] for i in menu}]
    cov = data["coverage"]
    area_keys = ("town", "slug", "name", "aliases", "coverage", "decision", "reason", "checked_at", "expires_at")
    docs = [{"doc_key": c["doc_key"], "content": data["pages"][c["doc_key"]]} for c in cands if c["included"] and c["doc_key"] in data["pages"]]
    docs += [{"doc_key": f"restaurant/{r}", "content": data["restaurants"][r]} for r in inv if r in data["restaurants"]]
    return {"terms": data["terms"], "items": items, "areas": [{k: a[k] for k in area_keys} for a in cov.get("areas", [])],
            "docs": docs, "stale": stale_docs}
