"""ordelo_surveys/storage.py: validate_definition (pure) and the RPC wrapper against FakeSurveyDb (conftest.py)."""

from __future__ import annotations

import copy

import pytest

from ordelo_surveys import storage as surveys

DEFN = {
    "messages": [
        {"id": "m1", "text": "<b>Hello</b>"},
        {"id": "q1", "text": "Sound?", "options": [{"key": "y", "label": "Yes"}, {"key": "n", "label": "No"}]},
    ],
    "reminder_text": "Reminder",
}


def defn(**changes):
    d = copy.deepcopy(DEFN)
    d.update(changes)
    return d


# ---- validate_definition ----------------------------------------------------------------------------------
def test_valid_definition_has_no_errors():
    assert surveys.validate_definition(DEFN) == []


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"messages": []},
        defn(messages=[{"id": "BAD", "text": "x"}]),
        defn(messages=[{"id": "toolongid1", "text": "x"}]),
        defn(messages=[{"id": "a", "text": "x"}, {"id": "a", "text": "y"}]),
        defn(messages=[{"id": "a", "text": " "}]),
        defn(messages=[{"id": "a", "text": "x", "options": []}]),
        defn(messages=[{"id": "a", "text": "x", "options": [{"key": "k", "label": "L"}] * 2}]),
        defn(messages=[{"id": "a", "text": "x", "options": [{"key": f"k{i}", "label": "L"} for i in range(7)]}]),
        defn(messages=[{"id": "a", "text": "x", "options": [{"key": "K!", "label": "L"}]}]),
        defn(messages=[{"id": "a", "text": "x", "options": [{"key": "k", "label": ""}]}]),
        defn(reminder_text=""),
        defn(reminder_text="  \t"),
        defn(reminder_text=5),
        defn(messages=[{"id": "q1\n", "text": "x"}]),
        defn(messages=[{"id": "a", "text": "\t\n"}]),
        defn(messages=[{"id": "a", "text": "x", "options": [{"key": "k\n", "label": "L"}]}]),
        defn(messages=[{"id": "a", "text": "x", "options": [{"key": "k", "label": "\t"}]}]),
    ],
)
def test_invalid_definitions_are_reported(bad):
    assert surveys.validate_definition(bad)


def test_reminder_text_absent_or_null_is_valid():
    assert surveys.validate_definition(defn(reminder_text=None)) == []
    d = defn()
    del d["reminder_text"]
    assert surveys.validate_definition(d) == []


def test_validate_definition_is_reexported_from_the_dependency_free_module():
    from ordelo_surveys import definition as survey_definition

    assert surveys.validate_definition is survey_definition.validate_definition


def test_six_options_are_allowed():
    d = defn(messages=[{"id": "a", "text": "x", "options": [{"key": f"k{i}", "label": "L"} for i in range(6)]}])
    assert surveys.validate_definition(d) == []


# ---- wrapper -----------------------------------------------------------------------------------------------
async def test_upsert_results(survey_db):
    out = await surveys.upsert_survey("golive-1", "rider", "rider", DEFN, None, "t")
    assert (out.result, out.survey_id) == ("created", 1)
    assert (await surveys.upsert_survey("golive-1", "rider", "rider", DEFN, None, "t")).result == "unchanged"
    assert (await surveys.upsert_survey("golive-1", "rider", "rider", DEFN, "2030-01-01T00:00:00+00:00", "t")).result == "updated"
    assert (await surveys.upsert_survey("x-1", "rest_admin", "restaurant_admin", DEFN, None, "t")).result == "unsupported_audience"
    bad = await surveys.upsert_survey("bad-1", "rider", "rider", {"messages": []}, None, "t")
    assert bad.result == "invalid_definition" and bad.error


async def test_definition_locked_after_sending(survey_db):
    survey_db.add_rider("R1", 11)
    sid = (await surveys.upsert_survey("golive-1", "rider", "rider", DEFN, None, "t")).survey_id
    await surveys.add_recipients(sid, ["R1"])
    await surveys.mark_sent(sid, "R1", {"m1": 1})
    out = await surveys.upsert_survey("golive-1", "rider", "rider", defn(reminder_text="other"), None, "t")
    assert out.result == "definition_locked"


async def test_add_recipients_buckets(survey_db):
    survey_db.add_rider("R1", 11)
    survey_db.add_rider("R2", linked=False)
    sid = (await surveys.upsert_survey("golive-1", "rider", "rider", DEFN, None, "t")).survey_id
    out = await surveys.add_recipients(sid, ["R1", "R1", "R2", "R9"])
    assert (out.result, out.added, out.existing, out.not_linked, out.unknown) == ("ok", ("R1",), (), ("R2",), ("R9",))
    assert (await surveys.add_recipients(sid, ["R1"])).existing == ("R1",)
    assert (await surveys.add_recipients(99, ["R1"])).result == "unknown_survey"
    await surveys.close_survey(sid)
    assert (await surveys.add_recipients(sid, ["R1"])).result == "closed"


async def test_add_recipients_sorted_and_duplicate_tuid(survey_db):
    survey_db.add_rider("R2", 11)
    survey_db.add_rider("R1", 11)  # same Telegram user as R2
    survey_db.add_rider("R3", 13)
    sid = (await surveys.upsert_survey("golive-1", "rider", "rider", DEFN, None, "t")).survey_id
    out = await surveys.add_recipients(sid, ["R3", "R2", "R1"])
    assert (out.added, out.duplicate_tuid, out.existing) == (("R1", "R3"), ("R2",), ())
    assert (await surveys.add_recipients(sid, ["R2", "R1"])).existing == ("R1",)


async def test_upsert_slug_is_checked_like_sql(survey_db):
    out = await surveys.upsert_survey("Bad Slug", "rider", "rider", DEFN, None, "t")
    assert out.result == "invalid_definition" and "slug" in out.error
    # audience is checked before the slug, as in SQL
    assert (await surveys.upsert_survey("Bad Slug", "rest_admin", "restaurant_admin", DEFN, None, "t")).result == "unsupported_audience"


async def test_pending_sent_failed_retry(survey_db):
    for i, r in enumerate(["R1", "R2"], 1):
        survey_db.add_rider(r, 10 + i)
    sid = (await surveys.upsert_survey("golive-1", "rider", "rider", DEFN, None, "t")).survey_id
    await surveys.add_recipients(sid, ["R2", "R1"])
    batch = await surveys.pending_recipients(sid)
    assert [r.recipient_ref for r in batch.recipients] == ["R1", "R2"]
    assert batch.recipients[0].tcid == 11 and batch.definition == DEFN
    assert await surveys.mark_sent(sid, "R1", {"m1": 5}) == "ok"
    assert await surveys.mark_sent(sid, "R1", {}) == "not_pending"
    assert await surveys.mark_sent(sid, "R7", {}) == "unknown_recipient"
    assert await surveys.mark_failed(sid, "R2", "x" * 900, {"m1": 6}) == "ok"
    assert len(survey_db.recipient_of(sid, "R2")["send_error"]) == 500
    assert await surveys.retry_failed(sid) == 1
    assert [r.recipient_ref for r in (await surveys.pending_recipients(sid)).recipients] == ["R2"]
    assert (await surveys.pending_recipients(99)).result == "unknown_survey"


async def test_record_response_results(survey_db):
    survey_db.add_rider("R1", 11)
    sid = (await surveys.upsert_survey("golive-1", "rider", "rider", DEFN, None, "t")).survey_id
    await surveys.add_recipients(sid, ["R1"])
    rec = await surveys.record_response(sid, 11, "q1", "y")
    assert (rec.result, rec.opt, rec.label) == ("recorded", "y", "Yes")
    again = await surveys.record_response(sid, 11, "q1", "n")
    assert (again.result, again.opt, again.label) == ("already_answered", "y", "Yes")  # stored answer, not the tapped one
    assert (await surveys.record_response(sid, 99, "q1", "y")).result == "not_recipient"
    assert (await surveys.record_response(77, 11, "q1", "y")).result == "unknown_survey"


async def test_record_response_unknowns_and_closed(survey_db):
    survey_db.add_rider("R1", 11)
    sid = (await surveys.upsert_survey("golive-1", "rider", "rider", DEFN, None, "t")).survey_id
    await surveys.add_recipients(sid, ["R1"])
    assert (await surveys.record_response(sid, 11, "zz", "y")).result == "unknown_question"
    assert (await surveys.record_response(sid, 11, "q1", "zz")).result == "unknown_option"
    await surveys.close_survey(sid)
    assert (await surveys.record_response(sid, 11, "q1", "y")).result == "closed"


async def test_remind_and_report(survey_db):
    survey_db.add_rider("R1", 11, name="Sam")
    survey_db.add_rider("R2", 12)
    sid = (await surveys.upsert_survey("golive-1", "rider", "rider", DEFN, None, "t")).survey_id
    await surveys.add_recipients(sid, ["R1", "R2"])
    await surveys.mark_sent(sid, "R1", {"q1": 5})
    await surveys.mark_sent(sid, "R2", {})
    await surveys.record_response(sid, 12, "q1", "n")
    batch = await surveys.remind_targets(sid)
    assert [(r.recipient_ref, r.unanswered) for r in batch.recipients] == [("R1", ("q1",))]
    assert await surveys.mark_reminded(sid, "R1", {"r1": 9}) == "ok"
    rep = await surveys.survey_report("golive-1")
    assert rep.counts["responded"] == 1 and rep.counts["no_response"] == 1
    assert rep.recipients[0]["name"] == "Sam" and rep.recipients[0]["reminder_count"] == 1
    assert rep.recipients[0]["tcid"] == 11
    assert rep.recipients[0]["message_ids"] == {"q1": 5, "r1": 9}
    assert (await surveys.read_answers("golive-1")) == rep
    assert (await surveys.read_answers("golive-1")).recipients[1]["answers"]["q1"]["opt"] == "n"
    assert (await surveys.survey_report("nope")).result == "unknown_survey"
    assert (await surveys.read_answers("nope")).result == "unknown_survey"
    assert await surveys.close_survey(sid) == "closed"
    assert await surveys.close_survey(sid) == "already_closed"
    assert await surveys.close_survey(55) == "unknown_survey"


async def test_missing_result_raises(monkeypatch):
    class Bad:
        def rpc(self, name, args=None):
            return type("Q", (), {"execute": lambda s: type("R", (), {"data": {"oops": 1}})()})()

    monkeypatch.setattr("ordelo_surveys.storage.client_ordelo_service", Bad())
    with pytest.raises(RuntimeError):
        await surveys.close_survey(1)
