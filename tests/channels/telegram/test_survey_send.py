"""channels/telegram/survey_send.py: order of messages, keyboards, failure and retry-after handling (offline)."""

from __future__ import annotations

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.methods import SendMessage

from channels.telegram import surveys
from channels.telegram.callbacks import SurveyTap
from channels.telegram.survey_send import send_reminders, send_survey

from .test_surveys import DEFN


async def no_sleep(_):
    return None


async def setup(survey_db, riders=(("R1", 11), ("R2", 12))):
    for ref, tuid in riders:
        survey_db.add_rider(ref, tuid)
    sid = (await surveys.upsert_survey("golive-1", "rider", "rider", DEFN, None, "t")).survey_id
    await surveys.add_recipients(sid, [r for r, _ in riders])
    return sid, (await surveys.pending_recipients(sid)).recipients


def forbidden(method=None):
    return TelegramForbiddenError(method=SendMessage(chat_id=1, text="x"), message="Forbidden: bot was blocked by the user")


async def test_sends_every_message_in_order_with_question_keyboard(recording_bot, survey_db):
    bot, session = recording_bot
    sid, recips = await setup(survey_db, riders=(("R1", 11),))
    summary = await send_survey(bot, sid, DEFN, recips, sleep=no_sleep)
    assert (summary.sent, summary.failed) == (1, 0)
    assert session.sent_texts == ["<b>Hello</b>", "Sound?"]
    assert all(c.parse_mode == "HTML" and c.chat_id == 11 for c in session.sends)
    assert session.sends[0].reply_markup is None
    kb = session.sends[1].reply_markup.inline_keyboard
    assert [[b.text for b in row] for row in kb] == [["Yes"], ["No"]]  # one button per row
    datas = [b.callback_data for row in kb for b in row]
    assert datas == [SurveyTap(survey_id=sid, qid="q1", opt=k).pack() for k in ("y", "n")]
    assert all(len(d.encode()) <= 64 for d in datas)
    rec = survey_db.recipient_of(sid, "R1")
    assert rec["send_state"] == "sent" and set(rec["message_ids"]) == {"m1", "q1"}


async def test_blocked_user_is_marked_failed_and_others_still_get_it(recording_bot, survey_db):
    bot, session = recording_bot
    sid, recips = await setup(survey_db)
    session.fail = lambda m: forbidden() if isinstance(m, SendMessage) and m.chat_id == 11 else None
    summary = await send_survey(bot, sid, DEFN, recips, sleep=no_sleep)
    assert (summary.sent, summary.failed) == (1, 1)
    assert "blocked" in summary.errors["R1"]
    assert survey_db.recipient_of(sid, "R1")["send_state"] == "failed"
    assert survey_db.recipient_of(sid, "R2")["send_state"] == "sent"


async def test_partial_send_records_message_ids_then_fails(recording_bot, survey_db):
    bot, session = recording_bot
    sid, recips = await setup(survey_db, riders=(("R1", 11),))
    session.fail = lambda m: (TelegramBadRequest(method=m, message="Bad Request: chat not found")
                              if isinstance(m, SendMessage) and m.text == "Sound?" else None)
    summary = await send_survey(bot, sid, DEFN, recips, sleep=no_sleep)
    assert summary.failed == 1
    rec = survey_db.recipient_of(sid, "R1")
    assert rec["send_state"] == "failed" and list(rec["message_ids"]) == ["m1"] and "chat not found" in rec["send_error"]


async def test_retry_after_is_waited_once_then_succeeds(recording_bot, survey_db):
    bot, session = recording_bot
    sid, recips = await setup(survey_db, riders=(("R1", 11),))
    hits = {"n": 0}

    def fail(m):
        if isinstance(m, SendMessage) and hits["n"] == 0:
            hits["n"] += 1
            return TelegramRetryAfter(method=m, message="Too Many Requests", retry_after=7)

    session.fail = fail
    slept: list[float] = []

    async def sleep(s):
        slept.append(s)

    summary = await send_survey(bot, sid, DEFN, recips, sleep=sleep)
    assert (summary.sent, summary.failed) == (1, 0) and 7 in slept
    assert session.sent_texts == ["<b>Hello</b>", "<b>Hello</b>", "Sound?"]


async def test_second_retry_after_fails_the_recipient(recording_bot, survey_db):
    bot, session = recording_bot
    sid, recips = await setup(survey_db, riders=(("R1", 11),))
    session.fail = lambda m: TelegramRetryAfter(method=m, message="Too Many Requests", retry_after=1) if isinstance(m, SendMessage) else None
    summary = await send_survey(bot, sid, DEFN, recips, sleep=no_sleep)
    assert summary.failed == 1 and survey_db.recipient_of(sid, "R1")["send_state"] == "failed"


async def test_messages_to_the_same_chat_are_at_least_035s_apart(recording_bot, survey_db):
    bot, _ = recording_bot
    sid, recips = await setup(survey_db)
    slept: list[float] = []

    async def sleep(s):
        slept.append(s)

    await send_survey(bot, sid, DEFN, recips, sleep=sleep)
    # per recipient: first message 0.05, second (same chat) >= 0.35
    assert slept == [pytest.approx(0.05), 0.35, pytest.approx(0.05), 0.35]


class FlakyDb:
    """Wraps survey_db: the first n calls of one RPC raise (or answer a non-ok result)."""

    def __init__(self, inner, rpc, times=0, answer=None):
        self.inner, self.rpc_name, self.times, self.answer = inner, rpc, times, answer
        self.attempts = 0

    def rpc(self, name, args=None):
        if name == self.rpc_name:
            self.attempts += 1
            if self.answer is not None:
                return type("Q", (), {"execute": lambda s: type("R", (), {"data": self.answer})()})()
            if self.attempts <= self.times:
                raise RuntimeError("postgrest hiccup secret-token")
        return self.inner.rpc(name, args)


async def test_record_failure_is_retried_then_succeeds(recording_bot, survey_db, monkeypatch):
    bot, _ = recording_bot
    sid, recips = await setup(survey_db, riders=(("R1", 11),))
    flaky = FlakyDb(survey_db, "t_survey_mark_sent", times=2)
    monkeypatch.setattr("channels.telegram.surveys.client_ordelo_service", flaky)
    slept: list[float] = []

    async def sleep(s):
        slept.append(s)

    summary = await send_survey(bot, sid, DEFN, recips, sleep=sleep)
    assert (summary.sent, summary.unrecorded) == (1, {}) and flaky.attempts == 3
    assert survey_db.recipient_of(sid, "R1")["send_state"] == "sent"


async def test_record_failure_after_retries_is_unrecorded_and_the_run_continues(recording_bot, survey_db, monkeypatch, caplog):
    bot, session = recording_bot
    sid, recips = await setup(survey_db)
    flaky = FlakyDb(survey_db, "t_survey_mark_sent", times=99)
    monkeypatch.setattr("channels.telegram.surveys.client_ordelo_service", flaky)
    summary = await send_survey(bot, sid, DEFN, recips, sleep=no_sleep)
    assert flaky.attempts == 6  # 3 tries for each of the 2 recipients, none skipped
    assert summary.sent == 0 and set(summary.unrecorded) == {"R1", "R2"}
    assert set(summary.unrecorded["R1"]) == {"m1", "q1"}
    assert len(session.sends) == 4  # the second recipient was still messaged


async def test_non_ok_record_result_is_unrecorded(recording_bot, survey_db, monkeypatch):
    bot, _ = recording_bot
    sid, recips = await setup(survey_db, riders=(("R1", 11),))
    flaky = FlakyDb(survey_db, "t_survey_mark_sent", answer={"result": "not_pending"})
    monkeypatch.setattr("channels.telegram.surveys.client_ordelo_service", flaky)
    summary = await send_survey(bot, sid, DEFN, recips, sleep=no_sleep)
    assert summary.sent == 0 and "R1" in summary.unrecorded and flaky.attempts == 1


async def test_failed_record_of_a_failure_and_of_a_reminder_are_unrecorded(recording_bot, survey_db, monkeypatch):
    bot, session = recording_bot
    sid, recips = await setup(survey_db, riders=(("R1", 11),))
    session.fail = lambda m: forbidden() if isinstance(m, SendMessage) else None
    flaky = FlakyDb(survey_db, "t_survey_mark_failed", times=99)
    monkeypatch.setattr("channels.telegram.surveys.client_ordelo_service", flaky)
    summary = await send_survey(bot, sid, DEFN, recips, sleep=no_sleep)
    assert "R1" in summary.unrecorded and "blocked" in summary.errors["R1"]
    # reminder
    monkeypatch.setattr("channels.telegram.surveys.client_ordelo_service", survey_db)
    session.fail = None
    survey_db.recipient_of(sid, "R1").update(send_state="sent")
    targets = (await surveys.remind_targets(sid)).recipients
    flaky = FlakyDb(survey_db, "t_survey_mark_reminded", times=99)
    monkeypatch.setattr("channels.telegram.surveys.client_ordelo_service", flaky)
    summary = await send_reminders(bot, sid, DEFN, targets, sleep=no_sleep)
    assert "R1" in summary.unrecorded and summary.sent == 0


async def test_throttle_sleeps_between_messages(recording_bot, survey_db):
    bot, _ = recording_bot
    sid, recips = await setup(survey_db)
    slept: list[float] = []

    async def sleep(s):
        slept.append(s)

    await send_survey(bot, sid, DEFN, recips, sleep=sleep)
    assert len(slept) == 4 and min(slept) == pytest.approx(0.05)


async def test_reminder_sends_text_then_fresh_copy_of_unanswered_questions(recording_bot, survey_db):
    bot, session = recording_bot
    sid, recips = await setup(survey_db, riders=(("R1", 11), ("R2", 12)))
    await send_survey(bot, sid, DEFN, recips, sleep=no_sleep)
    await surveys.record_response(sid, 12, "q1", "y")
    session.calls.clear()
    targets = (await surveys.remind_targets(sid)).recipients
    summary = await send_reminders(bot, sid, DEFN, targets, sleep=no_sleep)
    assert (summary.sent, summary.failed) == (1, 0)
    assert session.sent_texts == ["Reminder", "Sound?"] and session.sends[0].chat_id == 11
    rec = survey_db.recipient_of(sid, "R1")
    assert rec["reminder_count"] == 1 and {"r1", "q1#1"} <= set(rec["message_ids"])
    # second reminder uses the next number
    targets = (await surveys.remind_targets(sid)).recipients
    await send_reminders(bot, sid, DEFN, targets, counts={"R1": 1}, sleep=no_sleep)
    assert {"r2", "q1#2"} <= set(survey_db.recipient_of(sid, "R1")["message_ids"])


async def test_failed_reminder_changes_nothing(recording_bot, survey_db):
    bot, session = recording_bot
    sid, recips = await setup(survey_db, riders=(("R1", 11),))
    await send_survey(bot, sid, DEFN, recips, sleep=no_sleep)
    session.fail = lambda m: forbidden() if isinstance(m, SendMessage) else None
    targets = (await surveys.remind_targets(sid)).recipients
    summary = await send_reminders(bot, sid, DEFN, targets, sleep=no_sleep)
    assert summary.failed == 1 and survey_db.recipient_of(sid, "R1")["reminder_count"] == 0
