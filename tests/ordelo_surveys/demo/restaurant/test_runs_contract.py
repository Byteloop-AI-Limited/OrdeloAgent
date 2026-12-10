"""The FakeRunDb contract for the restaurant bot (shared with the SQL, tests/sql/test_t_survey_runs_sql.py) seen through
ordelo_surveys/demo/runs.py: generic ref/name keys, bot_key from the definition, relaxed step names, report people count."""

from __future__ import annotations

import copy

import pytest

from ordelo_surveys.demo import runs

from ..helpers import DEFN as RIDER_DEFN
from ..helpers import SHA as RIDER_SHA
from .conftest import RDEFN, RSHA

PHONE, TUID = "447700900101", 111


@pytest.fixture
def db(run_db):
    run_db.add_admin(PHONE, TUID, "Ada")
    return run_db


async def start_admin(tuid=TUID, defn=RDEFN, slug=None):
    return await runs.start_run(slug or defn["slug"], defn, RSHA, tuid, "t")


async def test_a_restaurant_start_returns_the_generic_keys_and_no_rider_keys(db):
    out = await start_admin()
    assert out.result == "started" and (out.ref, out.name, out.tcid) == (PHONE, "Ada", TUID) and out.run_no == 1
    assert out.rider_id is None and out.rider_name is None  # rider_id / rider_name only for bot_key 'rider'
    assert db.surveys[RDEFN["slug"]]["bot_key"] == "rest_admin" and db.runs[out.run_id]["recipient_ref"] == PHONE
    active = await runs.active_run(RDEFN["slug"], TUID)
    assert (active.result, active.ref, active.name, active.rider_id) == ("active", PHONE, "Ada", None)


@pytest.mark.parametrize("kw", [dict(linked=False), dict(on_roster=False)])
async def test_an_unlinked_or_not_on_roster_admin_cannot_start(run_db, kw):
    run_db.add_admin(PHONE, TUID, "Ada", **kw)
    assert (await start_admin()).result == "not_linked" and run_db.surveys == {}
    assert (await start_admin(tuid=999)).result == "not_linked"  # no admin row at all


async def test_the_bot_key_comes_from_the_definition_and_cannot_change(db):
    bad = copy.deepcopy(RDEFN)
    bad["bot_key"] = "somebody"
    out = await start_admin(defn=bad)
    assert out.result == "invalid_definition" and "bot_key" in out.error
    assert (await start_admin()).result == "started"
    clash = copy.deepcopy(RIDER_DEFN)
    clash["slug"] = RDEFN["slug"]  # the same survey row, claimed by the rider bot
    assert (await runs.start_run(clash["slug"], clash, RIDER_SHA, TUID, "t")).result == "invalid_definition"


async def test_a_definition_without_bot_key_is_a_rider_demo_and_the_rider_keys_stay(db):
    db.add_rider("R1", 222, "Sam")
    d = copy.deepcopy(RIDER_DEFN)
    d.pop("bot_key")
    out = await runs.start_run(d["slug"], d, RIDER_SHA, 222, "t")
    assert out.result == "started" and (out.rider_id, out.rider_name, out.ref, out.name) == ("R1", "Sam", "R1", "Sam")
    assert not (await runs.start_run(d["slug"], d, RIDER_SHA, TUID, "t")).run_id  # an admin is no rider


async def test_a_person_who_is_rider_and_admin_has_independent_runs(db):
    db.add_rider("R1", TUID, "Ada the rider")
    admin = await start_admin()
    rider = await runs.start_run(RIDER_DEFN["slug"], RIDER_DEFN, RIDER_SHA, TUID, "t")
    assert admin.result == rider.result == "started" and admin.survey_id != rider.survey_id
    assert db.runs[admin.run_id]["state"] == "active" and db.runs[rider.run_id]["state"] == "active"
    assert (await runs.active_run(RDEFN["slug"], TUID)).run_id == admin.run_id
    assert (await runs.active_run(RIDER_DEFN["slug"], TUID)).run_id == rider.run_id


async def test_restaurant_steps_are_accepted_and_malformed_ones_are_not(db):
    out = await start_admin()
    step = "intro"
    for nxt in ("order", "pickup", "finding", "receipt", "pickedup", "question"):
        assert (await runs.advance(out.run_id, TUID, step, nxt)).result == "ok"
        step = nxt
    for bad in ("Bad-Step", "x" * 13, "done", ""):
        with pytest.raises(RuntimeError, match="bad_step"):
            await runs.advance(out.run_id, TUID, "question", bad)
    assert db.runs[out.run_id]["step"] == "question"


async def test_answer_and_report_carry_ref_name_and_people(db):
    out = await start_admin()
    for a, b in (("intro", "order"), ("order", "pickup"), ("pickup", "finding"), ("finding", "receipt"), ("receipt", "pickedup"),
                 ("pickedup", "question")):
        await runs.advance(out.run_id, TUID, a, b)
    ans = await runs.answer(out.run_id, TUID, "q1", "n")
    assert (ans.result, ans.ref, ans.name, ans.rider_id) == ("recorded", PHONE, "Ada", None)
    rep = await runs.run_report(RDEFN["slug"])
    assert rep.counts["people"] == 1 and rep.counts["riders"] == 1 and rep.counts["latest_no"] == 1
    [row] = rep.riders
    assert (row["ref"], row["name"], row["runs"], row["latest_answer"]) == (PHONE, "Ada", 1, "n") and "rider_id" not in row
