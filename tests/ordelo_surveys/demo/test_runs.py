"""ordelo_surveys/demo/runs.py against FakeRunDb: every RPC result value of the contract, the check orders, the loud failures."""

from __future__ import annotations

import pytest

from ordelo_surveys.demo import runs
from tests.ordelo_surveys.demo.helpers import DEFN, SHA

TUID = 111


@pytest.fixture
def db(run_db):
    run_db.add_rider("R1", TUID, "Sam")
    run_db.add_rider("R2", 222, "Kim")
    run_db.add_rider("R3", 333, "No Chat", linked=False)
    return run_db


async def start(tuid=TUID, **over):
    return await runs.start_run(over.get("slug", DEFN["slug"]), over.get("definition", DEFN), SHA, tuid, "test")


# ---- t_survey_run_start --------------------------------------------------------------------------------------------
async def test_start_started_and_run_numbers_increase(db):
    a = await start()
    assert (a.result, a.run_no, a.rider_id, a.rider_name, a.tcid, a.abandoned_run_id) == ("started", 1, "R1", "Sam", TUID, None)
    b = await start()
    assert (b.run_no, b.abandoned_run_id) == (2, a.run_id)  # a restart abandons the active run
    assert db.runs[a.run_id]["state"] == "abandoned" and db.runs[a.run_id]["abandon_reason"] == "restarted"
    assert db.runs[b.run_id]["definition_sha"] == SHA and db.runs[b.run_id]["step"] == "intro"


async def test_start_not_linked_for_unknown_tuid_and_missing_chat(db):
    assert (await start(999)).result == "not_linked"
    assert (await start(333)).result == "not_linked"


async def test_start_invalid_definition(db):
    out = await start(definition={**DEFN, "kind": "survey"})
    assert out.result == "invalid_definition" and out.error
    assert (await start(slug="Bad Slug")).result == "invalid_definition"
    assert (await start(definition={**DEFN, "steps": []})).result == "invalid_definition"


async def test_start_wrong_kind_for_a_survey_slug(db):
    db.set_kind(DEFN["slug"], "survey")
    assert (await start()).result == "wrong_kind"


async def test_start_never_locks_the_definition(db):
    await start()
    changed = {**DEFN, "run_ttl_minutes": 5}
    assert (await start(definition=changed)).result == "started"
    assert db.surveys[DEFN["slug"]]["definition"] == changed


# ---- t_survey_run_active -------------------------------------------------------------------------------------------
async def test_active_none_active_expired(db):
    assert (await runs.active_run(DEFN["slug"], TUID)).result == "none"
    s = await start()
    a = await runs.active_run(DEFN["slug"], TUID)
    assert (a.result, a.run_id, a.step, a.rider_id, a.rider_name, a.tcid, a.definition_sha) == ("active", s.run_id, "intro", "R1", "Sam", TUID, SHA)
    db.tick(31)
    assert (await runs.active_run(DEFN["slug"], TUID)).result == "expired"
    assert db.runs[s.run_id]["abandon_reason"] == "expired"
    assert (await runs.active_run(DEFN["slug"], TUID)).result == "none"


async def test_active_none_for_a_wrong_kind_or_unknown_slug(db):
    db.set_kind("a-survey", "survey")
    assert (await runs.active_run("a-survey", TUID)).result == "none"
    assert (await runs.active_run("nothing-here", TUID)).result == "none"


# ---- t_survey_run_advance ------------------------------------------------------------------------------------------
async def test_advance_ok_merges_message_ids_and_touches_the_expiry(db):
    s = await start()
    db.tick(20)
    out = await runs.advance(s.run_id, TUID, "intro", "offer", {"intro": 5})
    assert (out.result, out.step) == ("ok", "offer")
    await runs.advance(s.run_id, TUID, "offer", "offer", {"offer": 6})  # from == to: only records ids
    run = db.runs[s.run_id]
    assert run["message_ids"] == {"intro": 5, "offer": 6} and run["step"] == "offer"
    db.tick(20)  # 40 min after the start, but only 20 after the last touch
    assert (await runs.advance(s.run_id, TUID, "offer", "card")).result == "ok"


async def test_advance_every_refusal_in_the_contract_order(db):
    s = await start()
    assert (await runs.advance(999, TUID, "intro", "offer")).result == "unknown_run"
    assert (await runs.advance(s.run_id, 222, "intro", "offer")).result == "not_owner"
    assert (await runs.advance(s.run_id, TUID, "offer", "card")).result == "stale"
    db.tick(31)
    assert (await runs.advance(s.run_id, TUID, "intro", "offer")).result == "expired"
    assert (await runs.advance(s.run_id, TUID, "intro", "offer")).result == "not_active"  # now abandoned


# ---- t_survey_run_answer -------------------------------------------------------------------------------------------
async def to_question(db):
    s = await start()
    await runs.advance(s.run_id, TUID, "intro", "question")
    return s


async def test_answer_recorded_then_already_answered_with_the_stored_label(db):
    s = await to_question(db)
    out = await runs.answer(s.run_id, TUID, "q1", "n")
    assert (out.result, out.opt, out.label, out.run_no, out.rider_id, out.rider_name) == ("recorded", "n", "❓ No, I don't", 1, "R1", "Sam")
    assert db.runs[s.run_id]["state"] == "completed" and db.runs[s.run_id]["step"] == "done"
    again = await runs.answer(s.run_id, TUID, "q1", "y")
    assert (again.result, again.opt, again.label) == ("already_answered", "n", "❓ No, I don't")


async def test_answer_refusals(db):
    s = await start()
    assert (await runs.answer(s.run_id, TUID, "q1", "y")).result == "stale"  # step is not 'question'
    await runs.advance(s.run_id, TUID, "intro", "question")
    assert (await runs.answer(999, TUID, "q1", "y")).result == "unknown_run"
    assert (await runs.answer(s.run_id, 222, "q1", "y")).result == "not_owner"
    assert (await runs.answer(s.run_id, TUID, "zz", "y")).result == "unknown_question"
    assert (await runs.answer(s.run_id, TUID, "q1", "zz")).result == "unknown_option"
    db.tick(31)
    assert (await runs.answer(s.run_id, TUID, "q1", "y")).result == "expired"
    assert (await runs.answer(s.run_id, TUID, "q1", "y")).result == "not_active"


# ---- t_survey_run_abandon ------------------------------------------------------------------------------------------
async def test_abandon_results(db):
    s = await start()
    assert (await runs.abandon(999, TUID, "x")).result == "unknown_run"
    assert (await runs.abandon(s.run_id, 222, "x")).result == "not_owner"
    assert (await runs.abandon(s.run_id, TUID, "live_job")).result == "abandoned"
    assert db.runs[s.run_id]["abandon_reason"] == "live_job"
    assert (await runs.abandon(s.run_id, TUID, "live_job")).result == "not_active"


# ---- t_survey_run_report -------------------------------------------------------------------------------------------
async def test_report_counts_latest_answer_and_invites(db):
    db.invited["inv-1"] = {"R1", "R2"}
    a = await to_question(db)
    await runs.answer(a.run_id, TUID, "q1", "n")
    b = await start()  # run 2 of R1
    await runs.advance(b.run_id, TUID, "intro", "question")
    await runs.answer(b.run_id, TUID, "q1", "y")
    rep = await runs.run_report(DEFN["slug"], "inv-1")
    assert rep.result == "ok" and rep.survey["kind"] == "guided_demo"
    assert rep.counts["runs"] == 2 and rep.counts["completed_runs"] == 2 and rep.counts["latest_yes"] == 1
    assert rep.counts["invited"] == 2 and rep.counts["invited_not_run"] == 1
    r1, r2 = rep.riders
    assert (r1["rider_id"], r1["runs"], r1["latest_answer"], r1["invited"]) == ("R1", 2, "y", True)
    assert (r2["rider_id"], r2["runs"], r2["latest_answer"], r2["invited"]) == ("R2", 0, None, True)
    assert (await runs.run_report(DEFN["slug"])).counts["invited"] == 0


async def test_report_unknown_survey_and_wrong_kind(db):
    assert (await runs.run_report("nothing-here")).result == "unknown_survey"
    db.set_kind("a-survey", "survey")
    assert (await runs.run_report("a-survey")).result == "wrong_kind"


# ---- the wrapper fails loudly --------------------------------------------------------------------------------------
@pytest.mark.parametrize("data", [None, {}, {"result": "surprise"}, "ok"])
def test_outcome_raises_on_a_missing_or_unknown_result(data):
    with pytest.raises(RuntimeError, match="t_survey_run_advance"):
        runs._outcome(data, "t_survey_run_advance", runs.ADVANCE_RESULTS)


def test_the_wrapper_knows_every_result_value_of_the_contract():
    assert runs.START_RESULTS == {"started", "not_linked", "invalid_definition", "wrong_kind"}
    assert runs.ACTIVE_RESULTS == {"active", "none", "expired"}
    assert runs.ADVANCE_RESULTS == {"ok", "bad_step", "unknown_run", "not_owner", "not_active", "expired", "stale"}
    assert runs.ANSWER_RESULTS == {"recorded", "already_answered", "unknown_run", "not_owner", "not_active", "expired", "stale",
                                   "unknown_question", "unknown_option"}
    assert runs.ABANDON_RESULTS == {"abandoned", "unknown_run", "not_owner", "not_active"}
    assert runs.REPORT_RESULTS == {"ok", "unknown_survey", "wrong_kind"}


# ---- the fake mirrors the SQL exactly --------------------------------------------------------------------------------
async def test_advance_bad_step_raises_and_changes_nothing(db):
    run = await start()
    with pytest.raises(RuntimeError, match="bad_step"):
        await runs.advance(run.run_id, TUID, "intro", "Intro")
    with pytest.raises(RuntimeError, match="bad_step"):
        await runs.advance(run.run_id, TUID, "intro", "done")  # only the answer RPC completes a run
    assert db.runs[run.run_id]["step"] == "intro"


async def test_advance_refusals_carry_the_step(db):
    run = await start()
    assert (await runs.advance(run.run_id, TUID, "offer", "card")).step == "intro"  # stale
    db.runs[run.run_id]["state"] = "abandoned"
    assert (await runs.advance(run.run_id, TUID, "intro", "offer")) == runs.AdvanceOutcome("not_active", "intro")
    run = await start()
    db.tick(31)
    assert (await runs.advance(run.run_id, TUID, "intro", "offer")) == runs.AdvanceOutcome("expired", "intro")


async def test_a_not_linked_start_creates_no_survey_row(db):
    assert (await start(999)).result == "not_linked"
    assert DEFN["slug"] not in db.surveys
    assert (await start()).result == "started" and DEFN["slug"] in db.surveys


@pytest.mark.parametrize("ttl", [0, -5, "30", 1.5, True, None])
async def test_start_rejects_a_bad_run_ttl_minutes(db, ttl):
    out = await start(definition={**DEFN, "run_ttl_minutes": ttl})
    assert out.result == "invalid_definition" and "run_ttl_minutes" in out.error


async def test_answer_refusals_carry_only_the_fields_the_sql_returns(db):
    run = await start()
    await runs.advance(run.run_id, TUID, "intro", "question")
    q = DEFN["question"]["id"]
    wrong_q = await db_rpc(db, "t_survey_run_answer", {"p_run_id": run.run_id, "p_tuid": TUID, "p_qid": "zz", "p_opt": "y"})
    assert wrong_q == {"result": "unknown_question", "qid": "zz"}
    wrong_o = await db_rpc(db, "t_survey_run_answer", {"p_run_id": run.run_id, "p_tuid": TUID, "p_qid": q, "p_opt": "zz"})
    assert wrong_o == {"result": "unknown_option", "qid": q, "opt": "zz"}


async def db_rpc(db, name, args):
    return db.rpc(name, args).execute().data
