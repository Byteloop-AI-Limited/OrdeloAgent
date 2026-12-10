"""ordelo_surveys/cli.py for a guided_demo file: dry-run prints every bubble, --report, refusals; and the wrong_kind exits."""

from __future__ import annotations

import copy
import json

import pytest

from ordelo_surveys import cli
from tests.ordelo_surveys.conftest import FakeSurveyDb, recording_bot  # noqa: F401  (fixture)
from tests.ordelo_surveys.demo.helpers import DEFN, DEMO_PATH
from tests.ordelo_surveys.test_storage import DEFN as SURVEY_DEFN

DEMO_FILE = str(DEMO_PATH)
INVITE_FILE = str(DEMO_PATH.with_name("rider-demo-invite.json"))


@pytest.fixture
def db(run_db, monkeypatch):
    run_db.add_rider("R1", 111, "Sam")
    run_db.add_rider("R2", 222, "Kim")
    return run_db


def test_dry_run_prints_every_bubble_and_touches_nothing(db, capsys):
    assert cli.main([DEMO_FILE, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert db.rpc_names == []
    for needle in ("DRY RUN", "rider-demo-v1", "Hi Alex", "[▶️ Start demo]", "[✅ Accept] [❌ Decline]", "Heads up!",
                   "Alex, pickup for order", "<b>Restaurant code is 23.</b>", "<b>Type 47 and send it.</b>", "[🔁 Replay demo]",
                   "[✅ Yes, I understand]", "[❓ No, I don't]", "ops alert", "Decline pop-up", "[Pickup Location] [Dropoff Location]"):
        assert needle in out, needle
    assert out.count("🧪 DEMO · Step") >= 10


def test_dry_run_is_the_default(db, capsys):
    assert cli.main([DEMO_FILE]) == 0 and "guided demo" in capsys.readouterr().out


def test_dry_run_needs_no_config_or_database():
    import subprocess
    import sys

    code = ("import sys; from ordelo_surveys.cli import main; rc = main(['ordelo_surveys/surveys/rider-demo-v1.json', '--dry-run']); "
            "print(rc, 'config' in sys.modules, 'ordelo.offer_reminders' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip().splitlines()[-1]
    assert out == "0 False False"


def test_the_invite_file_dry_runs_as_an_ordinary_survey(db, capsys):
    assert cli.main([INVITE_FILE, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "rider-demo-invite-2026-12" in out and "[m1] text" in out and "WARNING" not in out and db.rpc_names == []


@pytest.mark.parametrize("mode", ["--send", "--remind", "--close", "--retry-failed"])
def test_every_survey_mode_refuses_a_demo_file(db, capsys, mode):
    assert cli.main([DEMO_FILE, mode]) == 2
    err = capsys.readouterr().err
    assert "guided demo" in err and "/demo" in err and db.rpc_names == []


def test_an_invalid_demo_file_exits_2(db, tmp_path, capsys):
    bad = copy.deepcopy(DEFN)
    bad["dummy"]["restaurant_code"] = "77"
    p = tmp_path / "d.json"
    p.write_text(json.dumps(bad))
    assert cli.main([str(p), "--dry-run"]) == 2
    assert "backdoor" in capsys.readouterr().err
    assert cli.main([str(p), "--report"]) == 2


def test_report_prints_counts_and_one_row_per_rider(db, capsys):
    db.invited["inv-1"] = {"R1", "R2"}
    db.surveys[DEFN["slug"]] = dict(survey_id=1, kind="guided_demo", definition=DEFN)
    run = dict(run_id=1, survey_id=1, recipient_ref="R1", tuid=111, tcid=111, run_no=1, definition_sha="x", step="done",
               state="completed", abandon_reason=None, message_ids={}, answers={"q1": {"opt": "y", "at": "t"}},
               started_at=db.now, updated_at=db.now, expires_at=db.now, completed_at=db.now)
    db.runs[1] = run
    assert cli.main([DEMO_FILE, "--report", "--invite-slug", "inv-1"]) == 0
    out = capsys.readouterr().out
    assert "rider-demo-v1" in out and "guided_demo" in out
    assert "runs=1" in out and "latest_yes=1" in out and "invited=2" in out and "invited_not_run=1" in out
    assert "R1 | Sam | 1 | 1 | y |" in out and "R2 | Kim | 0 | 0 | - |" in out and out.strip().endswith("| yes")
    assert ("t_survey_run_report", {"p_slug": "rider-demo-v1", "p_invite_slug": "inv-1"}) in db.rpc_args


def test_report_without_an_invite_slug(db, capsys):
    db.surveys[DEFN["slug"]] = dict(survey_id=1, kind="guided_demo", definition=DEFN)
    assert cli.main([DEMO_FILE, "--report"]) == 0
    assert ("t_survey_run_report", {"p_slug": "rider-demo-v1", "p_invite_slug": None}) in db.rpc_args


def test_report_unknown_survey_and_wrong_kind_exit_1(db, capsys):
    assert cli.main([DEMO_FILE, "--report"]) == 1
    assert "unknown_survey" in capsys.readouterr().err
    db.set_kind(DEFN["slug"], "survey")
    assert cli.main([DEMO_FILE, "--report"]) == 1
    assert "wrong_kind" in capsys.readouterr().err


def test_report_database_error_exits_1_without_details(db, capsys):
    db.fail = True
    assert cli.main([DEMO_FILE, "--report"]) == 1
    err = capsys.readouterr().err
    assert "Demo report failed" in err and "run db down" not in err


# ---- wrong_kind on the ordinary survey commands ------------------------------------------------------------------
@pytest.fixture
def survey_db(monkeypatch):
    fake = FakeSurveyDb()
    monkeypatch.setattr("ordelo_surveys.storage.client_ordelo_service", fake)
    fake.add_rider("R1", 11)
    return fake


def survey_file(tmp_path, slug):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"slug": slug, "bot_key": "rider", "audience": "rider", "closes_at": None,
                             **copy.deepcopy(SURVEY_DEFN), "recipients": ["R1"]}))
    return str(p)


def test_send_of_a_slug_that_is_a_demo_exits_1_with_a_clear_message(survey_db, tmp_path, capsys):
    survey_db.demo_slugs.add("a-demo")
    assert cli.main([survey_file(tmp_path, "a-demo"), "--send"]) == 1
    err = capsys.readouterr().err
    assert "wrong_kind" in err and "guided demo" in err and "--report" in err


def test_wrong_kind_from_add_recipients_and_pending_exit_1(survey_db, tmp_path, capsys, monkeypatch):
    from ordelo_surveys import storage

    async def ok_upsert(*a, **k):
        return storage.UpsertOutcome("updated", 5)

    async def wk_add(*a, **k):
        return storage.RegisterOutcome("wrong_kind")

    monkeypatch.setattr(storage, "upsert_survey", ok_upsert)
    monkeypatch.setattr(storage, "add_recipients", wk_add)
    assert cli.main([survey_file(tmp_path, "a-demo"), "--send"]) == 1
    assert "guided demo" in capsys.readouterr().err

    async def ok_add(*a, **k):
        return storage.RegisterOutcome("ok", added=("R1",))

    async def wk_pending(*a, **k):
        return storage.Batch("wrong_kind")

    monkeypatch.setattr(storage, "add_recipients", ok_add)
    monkeypatch.setattr(storage, "pending_recipients", wk_pending)
    assert cli.main([survey_file(tmp_path, "a-demo"), "--send"]) == 1
    assert "guided demo" in capsys.readouterr().err


def test_remind_of_a_demo_slug_exits_1(survey_db, tmp_path, capsys, monkeypatch):
    from ordelo_surveys import storage

    async def wk(*a, **k):
        return storage.Batch("wrong_kind")

    monkeypatch.setattr(storage, "remind_targets", wk)
    # the survey must exist for --remind to reach remind_targets
    import asyncio
    asyncio.run(storage.upsert_survey("a-demo", "rider", "rider", SURVEY_DEFN, None, "t"))
    assert cli.main([survey_file(tmp_path, "a-demo"), "--remind"]) == 1
    assert "guided demo" in capsys.readouterr().err


async def test_storage_wrapper_passes_wrong_kind_through(survey_db):
    from ordelo_surveys import storage

    survey_db.demo_slugs.add("a-demo")
    assert (await storage.upsert_survey("a-demo", "rider", "rider", SURVEY_DEFN, None, "t")).result == "wrong_kind"
