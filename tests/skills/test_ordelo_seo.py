"""Tests for the ordelo-seo skill scripts (.claude/skills/ordelo-seo/scripts): pure logic, fakes, no network or database."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / ".claude/skills/ordelo-seo/scripts"
sys.path.insert(0, str(SCRIPTS))
import seo  # noqa: E402
import seo_core as core  # noqa: E402
import seo_coverage as cov  # noqa: E402
import seo_report as rep  # noqa: E402

LONG = "A short, plain description of the dishes on offer, written for people who want to see what is cooked nearby today."
NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)


def menu(*rows):
    """A trimmed menu API response: rows are (title, category[, description[, availability]])."""
    cats = {}
    for i, (title, cat, *rest) in enumerate(rows):
        desc, avail = (rest + ["", "in stock"])[:2] if len(rest) < 2 else rest
        cats.setdefault(cat, {"none": []})["none"].append(
            {"id": i, "title": title, "category": cat, "description": desc, "availability": avail, "price": "9.99"})
    return {"categories": cats, "count": len(rows)}


def entry(title, terms, variant=None, review=None, inp="x"):
    e = {"title": title, "category": "Mains", "terms": terms, "variant": variant, "confidence": 0.9, "review": review}
    if inp:
        e["input"] = inp
    return e


def terms():
    return [{"term": "cuisine/indian", "name": "Indian", "synonyms": [], "parent": None},
            {"term": "cuisine/south-indian", "name": "South Indian", "synonyms": [], "parent": "cuisine/indian"},
            {"term": "food/dosa", "name": "Dosa", "synonyms": ["dosai"], "parent": None},
            {"term": "food/burger", "name": "Burger", "synonyms": [], "parent": None}]


def dishes(*titles, avail=True):
    return [{"key": core.item_key(t), "title": t, "category": "Mains", "description": "", "available": avail,
             "fp": core.fingerprint("CHAI", t, "Mains", "")} for t in titles]


def data_for(ref, entries, **over):
    d = {"terms": terms(), "items": {ref: {"rest_ref": ref, "items": entries}}, "restaurants": {}, "pages": {}, "coverage": {},
         "overrides": {"include": [], "exclude": []}, "links": {}}
    d.update(over)
    return d


def inp_for(title, ref="CHAI"):
    return core.fingerprint(ref, title, "Mains", "")


# ---------- menus ----------
def test_flatten_drops_hidden_and_test_items_and_merges_duplicate_titles():
    m = menu(("Set Dosa", "Mains"), ("  set   DOSA ", "Mains", "", "out of stock"), ("TEST3100", "Mains"), ("Secret", "Mains"),
             ("Masala Dosa", "Mains", "", "out of stock"))
    out = core.flatten_menu("CHAI", m, hidden=["secret"])
    assert [d["key"] for d in out] == ["masala dosa", "set dosa"]
    assert out[1]["available"] and not out[0]["available"]


def test_flatten_refuses_an_empty_or_malformed_menu():
    with pytest.raises(ValueError):
        core.flatten_menu("CHAI", {"categories": {}})
    with pytest.raises(ValueError):
        core.flatten_menu("CHAI", {"error": "x"})


def test_fingerprint_changes_with_each_input():
    base = core.fingerprint("CHAI", "A", "Mains", "d")
    assert base == core.fingerprint("CHAI", " A ", "Mains", "d ")
    assert len({base, core.fingerprint("CHAI", "A", "Mains", "e"), core.fingerprint("CHAI", "A", "Sides", "d"),
                core.fingerprint("BNAT", "A", "Mains", "d")}) == 4


# ---------- todo and accept ----------
def test_todo_lists_new_changed_unaccepted_and_gone():
    inv = {"CHAI": dishes("New Dish", "Same", "Edited", "Fresh")}
    d = data_for("CHAI", [entry("Same", [], inp=inp_for("Same")), entry("Edited", [], inp="old"), entry("Fresh", [], inp=None),
                          entry("Gone", [], inp="g")])
    t = core.todo(inv, d)["CHAI"]
    assert {p["title"]: p["why"] for p in t["pending"]} == {"New Dish": "new", "Edited": "changed", "Fresh": "unaccepted"}
    assert t["removed"] == ["Gone"]


def test_accept_only_stamps_entries_without_input():
    inv = {"CHAI": dishes("A", "B")}
    d = data_for("CHAI", [entry("A", [], inp=None), entry("B", [], inp="keep")])
    assert core.accept(inv, d) == {"CHAI": 1}
    assert d["items"]["CHAI"]["items"][0]["input"] == inp_for("A")
    assert d["items"]["CHAI"]["items"][1]["input"] == "keep"


# ---------- candidates ----------
def cands(inv, entries, **over):
    d = data_for("CHAI", entries, **over)
    return {c["doc_key"]: c for c in core.candidates(inv, d, {"CHAI": "orpington"})}


def test_three_distinct_variants_are_needed_and_sizes_count_once():
    inv = {"CHAI": dishes("Small Dosa", "Large Dosa", "Mega Dosa", "Plain Dosa", "Other")}
    e = [entry("Small Dosa", ["food/dosa"], "dosa"), entry("Large Dosa", ["food/dosa"], "dosa"), entry("Mega Dosa", ["food/dosa"], "dosa"),
         entry("Plain Dosa", ["food/dosa"], "plain"), entry("Other", ["food/burger"])]
    c = cands(inv, e)
    assert c["page/orpington/food/dosa"]["variants"] == 2 and not c["page/orpington/food/dosa"]["included"]
    assert "only 2 distinct dishes" in c["page/orpington/food/dosa"]["reason"]


def test_unlabelled_items_do_not_count():
    inv = {"CHAI": dishes("A", "B", "C")}
    e = [entry("A", ["food/dosa"]), entry("B", ["food/dosa"]), entry("C", [])]
    assert cands(inv, e)["page/orpington/food/dosa"]["variants"] == 2


def test_review_items_are_not_counted():
    inv = {"CHAI": dishes("A", "B", "C")}
    e = [entry("A", ["food/dosa"]), entry("B", ["food/dosa"], review="unsure"), entry("C", ["food/dosa"])]
    assert cands(inv, e)["page/orpington/food/dosa"]["variants"] == 2


def test_out_of_stock_dishes_count_but_all_out_of_stock_excludes():
    inv = {"CHAI": dishes("A", "B", "C")}
    inv["CHAI"][2]["available"] = False
    c = cands(inv, [entry(t, ["food/dosa"]) for t in "ABC"])["page/orpington/food/dosa"]
    assert c["included"] and c["variants"] == 3


def test_parent_terms_roll_up_and_overlapping_pages_merge():
    inv = {"CHAI": dishes("A", "B", "C", "D")}
    e = [entry(t, ["food/dosa", "cuisine/south-indian"]) for t in "ABCD"]
    c = cands(inv, e)
    assert c["page/orpington/food/dosa"]["included"]  # food beats cuisine on a tie
    for k in ("cuisine/south-indian", "cuisine/indian"):
        m = c[f"page/orpington/{k}"]
        assert not m["included"] and m["merged_into"] == "page/orpington/food/dosa" and "merged into" in m["reason"]


def test_partially_overlapping_pages_both_stay():
    inv = {"CHAI": dishes("A", "B", "C", "D", "E", "F", "G")}
    e = [entry(t, ["food/dosa"]) for t in "ABCD"] + [entry(t, ["food/burger"]) for t in "DEFG"]
    c = cands(inv, e)
    assert c["page/orpington/food/dosa"]["included"] and c["page/orpington/food/burger"]["included"]


def test_overrides_include_exclude_and_factual_floor():
    inv = {"CHAI": dishes("A", "B", "C", "D")}
    e = [entry("A", ["food/dosa"]), entry("B", ["food/dosa"]), entry("C", ["food/burger"]), entry("D", ["food/burger"])]
    ov = {"include": [{"doc_key": "page/orpington/food/dosa", "reason": "speciality"}],
          "exclude": [{"doc_key": "page/orpington/food/burger", "reason": "thin"}]}
    c = cands(inv, e, overrides=ov)
    assert c["page/orpington/food/dosa"]["included"] and "manual include: speciality" in c["page/orpington/food/dosa"]["reason"]
    assert not c["page/orpington/food/burger"]["included"] and "manual exclude: thin" in c["page/orpington/food/burger"]["reason"]
    for x in inv["CHAI"]:
        x["available"] = False
    assert not cands(inv, e, overrides=ov)["page/orpington/food/dosa"]["included"]


def test_area_pages_follow_the_coverage_decision():
    d = data_for("CHAI", [], coverage={"areas": [
        {"town": "orpington", "slug": "br6", "coverage": {"CHAI": {"status": "partial"}}, "decision": "page", "reason": "ok"},
        {"town": "orpington", "slug": "crofton", "coverage": {"CHAI": {"status": "none"}}, "decision": "town_only", "reason": "no"}]},
        overrides={"include": [{"doc_key": "page/orpington/area/crofton", "reason": "x"}], "exclude": []})
    c = {x["doc_key"]: x for x in core.candidates({"CHAI": []}, d, {"CHAI": "orpington"})}
    assert c["page/orpington/area/br6"]["included"] and c["page/orpington/area/br6"]["restaurants"] == ["CHAI"]
    assert not c["page/orpington/area/crofton"]["included"] and "cannot override" in c["page/orpington/area/crofton"]["reason"]


# ---------- check ----------
def page_copy(**over):
    return {"heading": "Dosa in Orpington", "intro": LONG, "meta_title": "Dosa in Orpington | Ordelo",
            "meta_description": "Compare dosas from Orpington restaurants, see menu prices and order for delivery or collection.", **over}


def profile(**over):
    return {"short": "South Indian street food and chai.", "full": LONG, "meta_title": "The Chai Place Orpington menu",
            "meta_description": "See The Chai Place menu in Orpington, with dosas, chaat and chai at direct prices.",
            "cuisines": ["cuisine/south-indian"], "specialities": ["A"], "sources": [{"url": "https://example.com/", "checked_at": "2026-12-22"}], **over}


def good():
    inv = {"CHAI": dishes("A", "B", "C")}
    d = data_for("CHAI", [entry(t, ["food/dosa"], inp=inp_for(t)) for t in "ABC"], restaurants={"CHAI": profile()},
                 pages={"page/orpington/food/dosa": page_copy()})
    return inv, d


def run_check(inv, d):
    return core.check(inv, d, core.candidates(inv, d, {"CHAI": "orpington"}), NOW)


def test_good_data_passes():
    inv, d = good()
    errors, warns = run_check(inv, d)
    assert errors == [] and any("coverage.json is missing" in w for w in warns)


@pytest.mark.parametrize("mutate,needle", [
    (lambda inv, d: d["items"]["CHAI"]["items"][0].update(terms=["food/nope"]), "unknown term food/nope"),
    (lambda inv, d: d["items"]["CHAI"]["items"].pop(), "is not classified"),
    (lambda inv, d: d["items"]["CHAI"]["items"].append(entry(" a ", [])), "duplicate title"),
    (lambda inv, d: d["items"]["CHAI"]["items"][0].pop("input"), "not accepted"),
    (lambda inv, d: d["pages"]["page/orpington/food/dosa"].update(intro="too short"), "intro must be 80 to 1200"),
    (lambda inv, d: d["pages"]["page/orpington/food/dosa"].update(intro=LONG + " The best dosa in town."), "'best'"),
    (lambda inv, d: d["pages"]["page/orpington/food/dosa"].update(intro=LONG + " All of it is vegan friendly."), "dietary"),
    (lambda inv, d: d["pages"]["page/orpington/food/dosa"].update(intro=LONG + " Mains cost £9.99 each."), "price in prose"),
    (lambda inv, d: d["restaurants"]["CHAI"].update(specialities=["Not Cooked Here"]), "speciality 'Not Cooked Here' is not on the menu"),
    (lambda inv, d: d["restaurants"]["CHAI"].update(sources=[]), "sources are required"),
    (lambda inv, d: d["restaurants"]["CHAI"].update(address={"street": "1 High St", "locality": "Orpington", "postcode": "BR6"}), "full postcode"),
    (lambda inv, d: d["pages"].pop("page/orpington/food/dosa"), "included but has no page copy"),
    (lambda inv, d: d["terms"].append({"term": "food/x", "name": "Xx", "parent": "food/later"}), "parent food/later is unknown"),
])
def test_check_errors(mutate, needle):
    inv, d = good()
    mutate(inv, d)
    errors, _ = run_check(inv, d)
    assert any(needle in e for e in errors), errors


def test_check_warns_about_copy_for_excluded_pages_and_stale_inputs():
    inv, d = good()
    d["pages"]["page/orpington/food/burger"] = page_copy(heading="Burgers in Orpington")
    d["items"]["CHAI"]["items"][0]["input"] = "old"
    errors, warns = run_check(inv, d)
    assert errors == []
    assert any("not an included candidate" in w for w in warns) and any("changed on the menu" in w for w in warns)


def test_check_flags_near_duplicate_intros():
    inv = {"CHAI": dishes("A", "B", "C", "D", "E", "F")}
    e = [entry(t, ["food/dosa"], inp=inp_for(t)) for t in "ABC"] + [entry(t, ["food/burger"], inp=inp_for(t)) for t in "DEF"]
    d = data_for("CHAI", e, restaurants={"CHAI": profile()},
                 pages={"page/orpington/food/dosa": page_copy(), "page/orpington/food/burger": page_copy(heading="Burgers in Orpington")})
    errors, _ = run_check(inv, d)
    assert any("near-duplicate intros" in x for x in errors)


# ---------- payload ----------
def test_payload_has_items_areas_docs_and_stale():
    inv, d = good()
    d["coverage"] = {"areas": [{"town": "orpington", "slug": "br6", "name": "BR6", "aliases": [], "coverage": {}, "decision": "town_only",
                                "reason": "r", "checked_at": "c", "expires_at": "e", "extra": 1}]}
    c = core.candidates(inv, d, {"CHAI": "orpington"})
    st = core.stale({"CHAI": ["A", "Gone"], "OTHER": ["Z"]}, inv)
    p = core.build_payload(inv, d, c, st)
    assert [i["title"] for i in p["items"]] == ["A", "B", "C"] and p["items"][0]["fingerprint"] == inp_for("A")
    assert {x["doc_key"] for x in p["docs"]} == {"page/orpington/food/dosa", "restaurant/CHAI"}
    assert "extra" not in p["areas"][0]
    assert st == [{"doc_key": "restaurant/CHAI", "reason": "no longer on the menu: Gone"}] and p["stale"] == st


# ---------- coverage ----------
def pts(n, outcode="BR6"):
    return [{"postcode": f"{outcode} {i % 4}AA", "outcode": outcode, "latitude": 51.3 + i / 1000, "longitude": 0.1, "admin_ward": "Chelsfield"}
            for i in range(n)]


def test_classify_statuses():
    assert cov.classify(["covered"] * 20)["status"] == "full"
    assert cov.classify(["covered"] * 10 + ["out_of_range"] * 10)["status"] == "partial"
    assert cov.classify(["out_of_range"] * 20)["status"] == "none"
    assert cov.classify(["covered"] * 16 + ["inconclusive"] * 4)["status"] == "partial"  # exactly 20% is not "more than 20%"
    assert cov.classify(["covered"] * 10 + ["inconclusive"] * 10)["status"] == "unknown"
    assert cov.classify([])["status"] == "unknown"


def test_decide_needs_two_restaurants():
    one = {"A": {"status": "full", "covered": 20, "sampled": 20}, "B": {"status": "none", "covered": 0, "sampled": 20}}
    two = {**one, "B": {"status": "partial", "covered": 3, "sampled": 20}}
    assert cov.decide(one, "Orpington", "BR6")[0] == "town_only"
    d, why = cov.decide(two, "Orpington", "BR6")
    assert d == "page" and "2 of 2" in why and "A 20/20" in why


class WebError(Exception):
    def __init__(self, error):
        self.body = {"error": error}


def fake_price(rule):
    async def price(row, loc):
        r = rule(row["rest_ref"], loc)
        if r == "out_of_range":
            raise WebError("out_of_range")
        if r == "outage":
            raise WebError("pricing_unavailable")
        return {"minimum_order_value": 10}
    return price


def test_audit_covered_not_covered_boundary_and_outage(monkeypatch):
    monkeypatch.setattr(cov, "TOWNS", {"t": {"name": "T", "outcodes": [], "controls": [], "areas": [("br6", "BR6", [], "BR6", None)]}})
    pool = pts(8)
    # lat 51.300..51.307: A everywhere, B nowhere, C only the first four (boundary), D pricing outage
    def rule(ref, loc):
        return {"A": "ok", "B": "out_of_range", "C": "ok" if loc["lat"] < 51.304 else "out_of_range", "D": "outage"}[ref]
    rows = {r: {"rest_ref": r} for r in "ABCD"}
    out = asyncio.run(cov.audit("t", rows, fake_price(rule), pool, {"BR1": pts(2, "BR1")}, now=NOW, pause=0, workers=2))
    a = out["areas"][0]
    assert {r: v["status"] for r, v in a["coverage"].items()} == {"A": "full", "B": "none", "C": "partial", "D": "unknown"}
    assert a["decision"] == "page" and a["expires_at"].startswith("2027-03-22")
    assert len(out["evidence"]["t/br6"]) == 8 and out["controls"][0]["results"]["B"] == "out_of_range"
    assert all(set(e) == {"district", "sector", "results"} for e in out["evidence"]["t/br6"])
    assert "AA" not in json.dumps(out)  # no full postcode is stored


def test_pick_spreads_over_sectors_and_is_deterministic():
    pool = pts(12)
    got = cov.pick(pool, 4)
    assert len({cov.sector(p["postcode"]) for p in got}) == 4
    assert got == cov.pick(sorted(pool, key=lambda p: p["postcode"], reverse=True), 4)


def test_ward_areas_select_by_ward():
    pool = pts(4) + [{**p, "admin_ward": "Other"} for p in pts(4, "BR5")]
    ward = ("chelsfield", "Chelsfield", [], None, "Chelsfield")
    assert {p["outcode"] for p in cov.area_samples(ward, pool, 20)} == {"BR6"} and len(cov.area_samples(ward, pool, 20)) == 4


# ---------- report ----------
RECORDED = {
    "ranges": {"current": ["2026-11-24", "2026-12-21"], "previous": ["2026-10-27", "2026-11-23"]},
    "responses": {
        "current": {
            "page": {"rows": [
                {"keys": ["https://ordelo.app/"], "clicks": 5, "impressions": 100, "ctr": 0.05, "position": 3.0},
                {"keys": ["https://ordelo.app/town/orpington/food/dosa"], "clicks": 0, "impressions": 80, "ctr": 0, "position": 11.0},
                {"keys": ["https://ordelo.app/town/orpington/cuisine/indian"], "clicks": 3, "impressions": 30, "ctr": 0.1, "position": 6.0},
                {"keys": ["https://ordelo.app/town/orpington/the-chai-place"], "clicks": 4, "impressions": 40, "ctr": 0.1, "position": 2.0}]},
            "query": {"rows": [
                {"keys": ["ordelo orpington"], "clicks": 2, "impressions": 10, "ctr": 0.2, "position": 1.0},
                {"keys": ["dosai orpington"], "clicks": 1, "impressions": 50, "ctr": 0.02, "position": 9.0},
                {"keys": ["the chai place menu"], "clicks": 3, "impressions": 20, "ctr": 0.15, "position": 2.0},
                {"keys": ["indian takeaway"], "clicks": 0, "impressions": 20, "ctr": 0, "position": 15.0},
                {"keys": ["pizza near me"], "clicks": 0, "impressions": 5, "ctr": 0, "position": 40.0}]}},
        "previous": {"page": {"rows": []}, "query": {"rows": []}}}}
LINKS = {"CHAI": {"name": "The Chai Place", "town": "orpington", "slug": "the-chai-place"}}


def test_ranges_are_two_adjacent_28_day_windows():
    from datetime import date
    r = rep.ranges(date(2026, 12, 24))
    assert r == {"current": ["2026-11-24", "2026-12-21"], "previous": ["2026-10-27", "2026-11-23"]}


def test_report_groups_by_intent_and_states_missing_data():
    out = rep.analyse(RECORDED, rep.vocab(terms(), LINKS))
    pg, q = out["groups"]["page"]["current"], out["groups"]["query"]["current"]
    assert {k: v["clicks"] for k, v in pg.items()} == {"brand": 5, "dish": 0, "cuisine": 3, "restaurant": 4}
    assert q["brand"]["clicks"] == 2 and q["dish"]["impressions"] == 50 and q["restaurant"]["clicks"] == 3
    assert q["cuisine"]["rows"] == 1 and "town" not in q
    assert q["other"]["rows"] == 1
    assert pg["dish"]["position"] == 11.0
    assert any("preceding 28 days" in m for m in out["missing"]) and any("withholds" in m for m in out["missing"])
    s = " ".join(out["suggestions"])
    assert "no clicks" in s and "average position 9.0" in s
    assert "Search Console:" in rep.render(out)


def test_report_without_credentials_exits_3(monkeypatch, capsys):
    monkeypatch.delenv("ORDELO_GSC_CREDENTIALS", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    assert seo.main(["report"]) == 3
    assert "ORDELO_GSC_CREDENTIALS" in capsys.readouterr().err


def test_report_renders_a_recorded_response(tmp_path, capsys):
    f = tmp_path / "r.json"
    f.write_text(json.dumps(RECORDED))
    assert seo.main(["report", "--from", str(f)]) == 0
    assert "Suggested actions" in capsys.readouterr().out


# ---------- cli and registry ----------
def test_registry_matches_the_seven_restaurants_and_links_cover_them():
    reg = seo.registry()
    assert set(reg) == {"ELAS", "SFCS", "BNAT", "CRMS", "CRDO", "STRK", "CHAI"}
    links = json.loads((SCRIPTS.parent / "data/links.json").read_text()) if (SCRIPTS.parent / "data/links.json").exists() else None
    if links is not None:
        assert set(links) == set(reg) and all(l["town"] == reg[r]["town"] for r, l in links.items())


def test_host_class_never_prints_credentials():
    assert seo.host_class("postgresql://postgres@localhost:5544/postgres")[0] == "local"
    assert seo.host_class("postgresql://u:secret@db.example.supabase.co:5432/postgres") == ("live", "db.example.supabase.co")
    assert seo.host_class("postgresql://u:p@/db?host=/tmp") [0] == "local"


def test_sync_refuses_when_check_has_errors(tmp_path, monkeypatch, capsys):
    saved = tmp_path / "menus"
    saved.mkdir()
    (saved / "chai.json").write_text(json.dumps(menu(("A", "Mains"))))
    (tmp_path / "data").mkdir()
    monkeypatch.setenv("ORDELO_SEO_DB_URI", "postgresql://postgres@localhost:1/none")  # never reached
    assert seo.main(["--data", str(tmp_path / "data"), "sync", "--from", str(saved)]) == 2
    assert "refusing to sync" in capsys.readouterr().out
