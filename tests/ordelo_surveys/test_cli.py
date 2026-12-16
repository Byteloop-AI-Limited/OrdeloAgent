"""ordelo_surveys/cli.py with fakes: dry-run writes nothing, send/report/--only/close/retry/remind."""

from __future__ import annotations

import copy
import json

import pytest

from ordelo_surveys import cli as send_survey
from ordelo_surveys import storage as surveys
from tests.ordelo_surveys.conftest import FakeSurveyDb, recording_bot  # noqa: F401  (fixture)
from tests.ordelo_surveys.test_storage import DEFN


@pytest.fixture
def db(monkeypatch):
    fake = FakeSurveyDb()
    monkeypatch.setattr("ordelo_surveys.storage.client_ordelo_service", fake)
    for i, ref in enumerate(["R1", "R2", "R3"], 1):
        fake.add_rider(ref, 10 + i, name=f"Rider{i}")
    fake.add_rider("R4", linked=False)
    return fake


@pytest.fixture
def bot(monkeypatch, recording_bot):  # noqa: F811
    b, session = recording_bot
    monkeypatch.setattr(send_survey, "_bot", lambda bot_key="rider": b)
    return session


def write(tmp_path, recipients=("R1", "R2"), **over):
    data = {"slug": "golive-1", "bot_key": "rider", "audience": "rider", "closes_at": None, **copy.deepcopy(DEFN),
            "recipients": list(recipients), **over}
    p = tmp_path / "s.json"
    p.write_text(json.dumps(data))
    return str(p)


def test_dry_run_is_default_and_touches_nothing(db, tmp_path, capsys):
    assert send_survey.main([write(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "R1, R2" in out and "[q1]" in out
    assert db.rpc_names == []


def test_invalid_file_exits_2(db, tmp_path, capsys):
    path = write(tmp_path, messages=[])
    assert send_survey.main([path, "--send"]) == 2
    assert "Invalid survey file" in capsys.readouterr().err and db.rpc_names == []


def test_missing_file_exits_2(db, tmp_path, capsys):
    assert send_survey.main([str(tmp_path / "nope.json")]) == 2


def test_the_shipped_golive_file_validates(db, capsys):
    assert send_survey.main(["ordelo_surveys/surveys/golive-readiness.json"]) == 0
    assert "WARNING: fill in <DATE>" in capsys.readouterr().out


def test_golive_campaign_sends_one_ready_card_from_the_rider_bot(db, recording_bot, monkeypatch, capsys):
    b, session = recording_bot
    selected_bots = []

    def select_bot(bot_key):
        selected_bots.append(bot_key)
        return b

    monkeypatch.setattr(send_survey, "_bot", select_bot)
    args = ["ordelo_surveys/surveys/golive-6pm-readiness.json", "--send"]
    assert send_survey.main(args, rider_ids=["R1", "R1"]) == 0
    assert send_survey.main(args, rider_ids=["R1"]) == 0
    assert selected_bots == ["rider", "rider"]
    msg, = session.sends
    assert msg.chat_id == 11
    buttons = [button for row in msg.reply_markup.inline_keyboard for button in row]
    assert [b.callback_data for b in buttons[:2]] == ["sv1:1:ready6pm:ready", "sv1:1:ready6pm:unavail"]
    assert buttons[2].url == "https://t.me/ByteloopRidersBot?start=rider_demo"
    asyncio_run(surveys.record_response(1, 11, "ready6pm", "ready", bot_key="rider"))
    assert send_survey.main([args[0], "--report"]) == 0
    assert "Yes, I’ll be ready=1, I’m unavailable=0" in capsys.readouterr().out


def test_unfilled_placeholders_find_raw_and_escaped_markers_but_not_html_tags():
    data = {"messages": [{"id": "m1", "text": "<b>Live on &lt;DATE&gt;</b>"},
                         {"id": "q1", "text": "Ok?", "options": [{"key": "y", "label": "Yes <TOWN>"}]}],
            "reminder_text": "<i>hi</i>"}
    assert send_survey.unfilled_placeholders(data) == ["<DATE>", "<TOWN>"]
    assert send_survey.unfilled_placeholders({"messages": [{"id": "m1", "text": "<b>Live 20 Dec</b>"}]}) == []


def test_send_refuses_a_file_with_an_unfilled_placeholder(db, bot, tmp_path, capsys):
    messages = copy.deepcopy(DEFN["messages"])
    messages[0]["text"] = "Live on &lt;DATE&gt;"
    path = write(tmp_path, recipients=("R1",), messages=messages)
    assert send_survey.main([path, "--send"]) == 2
    assert "Refusing to send" in capsys.readouterr().err
    assert db.rpc_names == []


def test_send_registers_sends_and_reports(db, bot, tmp_path, capsys):
    path = write(tmp_path, recipients=("R1", "R2", "R4", "R9"))
    assert send_survey.main([path, "--send"]) == 3  # sends succeeded, but R4 and R9 got nothing
    cap = capsys.readouterr()
    out = cap.out
    assert "created" in out and "not linked to Telegram: R4" in out and "unknown rider id: R9" in out
    assert "Sent: 2  Failed: 0  Unrecorded: 0" in out
    assert "R4, R9" in cap.err and "NOT registered" in cap.err
    assert len(bot.sends) == 4
    assert send_survey.main([path, "--send"]) == 3  # re-run: nobody pending, nothing re-sent
    assert len(bot.sends) == 4
    assert send_survey.main([path, "--report"]) == 0
    assert "sent=2" in capsys.readouterr().out


def test_only_restricts_recipients(db, bot, tmp_path, capsys):
    path = write(tmp_path)
    assert send_survey.main([path, "--send", "--only", "R2"]) == 0
    assert {c.chat_id for c in bot.sends} == {12}
    assert db.recipient_of(1, "R1") is None
    assert send_survey.main([path, "--send", "--only", "R7"]) == 2


def test_definition_locked_stops_send(db, bot, tmp_path, capsys):
    send_survey.main([write(tmp_path), "--send"])
    capsys.readouterr()
    assert send_survey.main([write(tmp_path, reminder_text="changed"), "--send"]) == 1
    err = capsys.readouterr().err
    assert "definition_locked" in err and "NEW slug" in err and "already sent to" in err


def test_blocked_recipient_gives_exit_1_and_retry_failed(db, bot, tmp_path, capsys):
    from aiogram.exceptions import TelegramForbiddenError
    from aiogram.methods import SendMessage

    bot.fail = lambda m: (TelegramForbiddenError(method=m, message="Forbidden: bot was blocked by the user")
                          if isinstance(m, SendMessage) and m.chat_id == 11 else None)
    path = write(tmp_path)
    assert send_survey.main([path, "--send"]) == 1
    assert "failed R1" in capsys.readouterr().out
    assert send_survey.main([path, "--retry-failed"]) == 0
    assert "pending: 1" in capsys.readouterr().out
    bot.fail = None
    assert send_survey.main([path, "--send"]) == 0
    assert db.recipient_of(1, "R1")["send_state"] == "sent"


def test_remind_and_close(db, bot, tmp_path, capsys):
    path = write(tmp_path)
    send_survey.main([path, "--send"])
    asyncio_run(surveys.record_response(1, 12, "q1", "y"))
    bot.calls.clear()
    assert send_survey.main([path, "--remind"]) == 0
    assert bot.sent_texts == ["Reminder", "Sound?"] and db.recipient_of(1, "R1")["reminder_count"] == 1
    assert send_survey.main([path, "--close"]) == 0
    assert "closed" in capsys.readouterr().out
    assert send_survey.main([path, "--remind"]) == 1


def test_duplicate_tuid_exits_3(db, bot, tmp_path, capsys):
    db.add_rider("R5", 11)  # same Telegram user as R1
    assert send_survey.main([write(tmp_path, recipients=("R1", "R5")), "--send"]) == 3
    cap = capsys.readouterr()
    assert "duplicate tuid): R5" in cap.out and "R5" in cap.err


@pytest.mark.parametrize("closes", ["2030-01-01T00:00:00", "tomorrow", 5, "2030-01-01"])
def test_closes_at_needs_an_iso_offset(db, tmp_path, capsys, closes):
    assert send_survey.main([write(tmp_path, closes_at=closes), "--send"]) == 2
    assert "closes_at" in capsys.readouterr().err and db.rpc_names == []


@pytest.mark.parametrize("closes", [None, "2030-01-01T00:00:00+00:00", "2030-01-01T00:00:00Z"])
def test_closes_at_with_offset_is_accepted(db, tmp_path, closes):
    assert send_survey.main([write(tmp_path, closes_at=closes)]) == 0


def test_unrecorded_send_prints_ids_loudly_and_exits_1(db, bot, tmp_path, capsys, monkeypatch):
    from tests.ordelo_surveys.test_send import FlakyDb

    monkeypatch.setattr("ordelo_surveys.storage.client_ordelo_service", FlakyDb(db, "t_survey_mark_sent", times=99))
    monkeypatch.setattr("ordelo_surveys.send.RECORD_BACKOFF", 0)
    assert send_survey.main([write(tmp_path, recipients=("R1",)), "--send"]) == 1
    cap = capsys.readouterr()
    assert "Unrecorded: 1" in cap.out and "NOT RECORDED" in cap.err and "rider R1" in cap.err and '"m1"' in cap.err
    assert "secret" not in cap.err + cap.out


def test_the_bot_session_is_closed(db, bot, tmp_path, monkeypatch):
    closed = []
    b = send_survey._bot()

    async def close():
        closed.append(1)

    monkeypatch.setattr(b.session, "close", close)
    assert send_survey.main([write(tmp_path), "--send"]) == 0
    assert closed == [1]


def test_dry_run_does_not_import_config(tmp_path):
    import subprocess
    import sys

    path = write(tmp_path)
    code = (
        "import sys\n"
        "from ordelo_surveys import cli as send_survey\n"
        f"rc = send_survey.main([{path!r}, '--dry-run'])\n"
        "bad = [m for m in ('config', 'ordelo_surveys.storage', 'ordelo_surveys.send', 'aiogram', 'supabase') if m in sys.modules]\n"
        "print('BAD', bad)\n"
        "raise SystemExit(rc or (1 if bad else 0))\n"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "BAD []" in r.stdout


def test_report_unknown_survey(db, tmp_path, capsys):
    assert send_survey.main([write(tmp_path), "--report"]) == 1
    assert "Unknown survey" in capsys.readouterr().err


def test_db_failure_prints_no_details(db, bot, tmp_path, capsys):
    db.fail = True
    assert send_survey.main([write(tmp_path), "--send"]) == 1
    err = capsys.readouterr().err
    assert "survey db down" not in err and "Traceback" not in err


def asyncio_run(coro):
    import asyncio

    return asyncio.run(coro)


def test_scripts_shim_still_exposes_main():
    from scripts import send_survey as shim

    assert shim.main is send_survey.main
