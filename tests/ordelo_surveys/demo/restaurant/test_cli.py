"""ordelo_surveys/cli.py for the restaurant guided_demo file.
    . Dry-run of the current rich/HTML receipt, --report (phone masked), refusals, and wrong_kind both ways.
"""

from __future__ import annotations

import copy
import json
import subprocess
import sys

import pytest

from ordelo_surveys import cli
from ordelo_surveys.demo.restaurant import builders
from tests.ordelo_surveys.conftest import FakeSurveyDb
from tests.ordelo_surveys.test_storage import DEFN as SURVEY_DEFN

from .conftest import RDEFN, RESTAURANT_PATH

FILE = str(RESTAURANT_PATH)
PHONE = "447700900101"


@pytest.fixture
def db(run_db):
    run_db.add_admin(PHONE, 111, "Ada")
    run_db.add_admin("447700900202", 222, "Bea")
    return run_db


def test_dry_run_prints_every_bubble_keyboard_and_popup_and_touches_nothing(db, capsys):
    assert cli.main([FILE, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert db.rpc_names == []
    for needle in (
        "DRY RUN", "restaurant-demo-v1", "rest_admin/restaurant_admin", "[▶️ Start demo]", "🔔 New order — accept or decline",
        "[✅ Accept] [❌ Decline]", "Decline pop-up", "In a real order, Decline turns the order down", "✅ You accepted — choose a pickup time",
        "(+5, +15, +25 min)", "Don&#x27;t start cooking yet", "[Next ▶]", "RICH form", "HTML fallback", "[Refresh status]",
        "▸ Progress · step 2 of 5 (folded)", "🔑 Restaurant code: 23", "🛵 Rider: Sam (demo rider)",
        "When the delivery rider arrives at the pickup time, share the 2 digit code", "status refresh pop-up",
        "In a real order, tapping the status refreshes it.", "Sam (demo rider) picked up", "✅ Delivered — <b>DEMO-0001</b>",
        "[👍 Yes, all clear]", "[🤔 Not quite yet]", "[🔁 Replay]", "ops alert",
    ):
        assert needle in out, needle
    assert out.count("🧪 DEMO · Step") >= 10 and "Ready –" not in out and "(+10)" not in out and "(+20)" not in out
    assert "447700900123" not in out and "ord:" not in out


def test_dry_run_is_the_default_and_a_prepared_shell_is_not_needed(db, capsys):
    assert cli.main([FILE]) == 0 and "guided demo" in capsys.readouterr().out


def test_dry_run_from_a_bare_interpreter_needs_no_config_or_secrets_and_leaves_no_stand_in_modules():
    """The offline import shim (builders.py): no aws_setting, no config, no network; the stand-in packages are removed again."""
    code = (
        "import sys; from ordelo_surveys.cli import main; rc = main(['ordelo_surveys/surveys/restaurant-demo-v1.json', '--dry-run']); "
        "print(rc, 'config' in sys.modules, 'aws_setting' in sys.modules, "
        "'channels.telegram.rest_admin.order_cards' in sys.modules, 'channels.telegram.rest_admin.receipts' in sys.modules, "
        "'utils_common.order_management.restaurant_actions' in sys.modules)"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env={"PYTHONPATH": ".", "PATH": ""})
    assert proc.stdout.strip().splitlines()[-1] == "0 False False False False False", proc.stderr
    assert "🔔 New order" in proc.stdout and "RICH form" in proc.stdout


def test_dry_run_says_what_to_do_when_the_real_models_cannot_be_loaded(db, capsys, monkeypatch):
    def broken():
        raise ImportError("no such module")

    monkeypatch.setattr(builders, "_MODELS", None)
    monkeypatch.setattr(builders, "_import_real", broken)
    assert cli.main([FILE, "--dry-run"]) == 2
    err = capsys.readouterr().err
    assert "Cannot render the demo" in err and "docs/local-testing-runbook.md" in err and "no such module" in err


@pytest.mark.parametrize("mode", ["--send", "--remind", "--close", "--retry-failed"])
def test_every_survey_mode_refuses_the_restaurant_demo_file(db, capsys, mode):
    assert cli.main([FILE, mode]) == 2
    err = capsys.readouterr().err
    assert "guided demo" in err and "Admins start it themselves with /demo." in err and "Use --dry-run or --report." in err
    assert "--invite-slug SLUG" not in err and db.rpc_names == []


@pytest.mark.parametrize("mode", ["--dry-run", "--report"])
def test_invite_slug_is_refused_for_the_restaurant_file(db, capsys, mode):
    assert cli.main([FILE, mode, "--invite-slug", "inv-1"]) == 2
    err = capsys.readouterr().err
    assert "--invite-slug is not available for restaurant-demo-v1" in err and "Admins start it themselves with /demo." in err
    assert db.rpc_names == []


def test_an_invalid_restaurant_file_exits_2(db, tmp_path, capsys):
    bad = copy.deepcopy(RDEFN)
    bad["dummy"]["restaurant_code"] = "77"
    p = tmp_path / "d.json"
    p.write_text(json.dumps(bad))
    assert cli.main([str(p), "--dry-run"]) == 2
    assert "backdoor" in capsys.readouterr().err
    assert cli.main([str(p), "--report"]) == 2 and db.rpc_names == []


def seed(db, runs=1, answer="y"):
    db.surveys[RDEFN["slug"]] = dict(survey_id=1, kind="guided_demo", definition=RDEFN, bot_key="rest_admin")
    for i in range(1, runs + 1):
        db.runs[i] = dict(run_id=i, survey_id=1, recipient_ref=PHONE, tuid=111, tcid=111, run_no=i, definition_sha="x", step="done",
                          state="completed", abandon_reason=None, message_ids={}, answers={"q1": {"opt": answer, "at": "t"}},
                          started_at=db.now, updated_at=db.now, expires_at=db.now, completed_at=db.now)


def test_report_masks_the_phone_and_shows_name_runs_and_latest_answer(db, capsys):
    seed(db, runs=2, answer="n")
    assert cli.main([FILE, "--report"]) == 0
    out = capsys.readouterr().out
    assert "restaurant-demo-v1" in out and "guided_demo" in out and "people=1" in out and "runs=2" in out and "latest_no=1" in out
    assert "riders=" not in out
    assert "admin | name | runs | completed | latest answer" in out
    assert "…0101 | Ada | 2 | 2 | n |" in out
    assert PHONE not in out and "7700900101" not in out
    assert ("t_survey_run_report", {"p_slug": "restaurant-demo-v1", "p_invite_slug": None}) in db.rpc_args


def test_report_with_no_runs_yet_prints_the_empty_table(db, capsys):
    db.surveys[RDEFN["slug"]] = dict(survey_id=1, kind="guided_demo", definition=RDEFN, bot_key="rest_admin")
    assert cli.main([FILE, "--report"]) == 0
    out = capsys.readouterr().out
    assert "people=0" in out and "admin | name" in out and "…" not in out


def test_report_unknown_survey_and_database_error(db, capsys):
    assert cli.main([FILE, "--report"]) == 1
    assert "unknown_survey" in capsys.readouterr().err
    db.fail = True
    assert cli.main([FILE, "--report"]) == 1
    err = capsys.readouterr().err
    assert "Demo report failed" in err and "run db down" not in err


# ---- wrong_kind, both ways -------------------------------------------------------------------------------------------------------
def test_report_of_a_slug_that_is_a_survey_not_a_demo_exits_1(db, capsys):
    db.set_kind(RDEFN["slug"], "survey")
    assert cli.main([FILE, "--report"]) == 1
    assert "wrong_kind" in capsys.readouterr().err


@pytest.fixture
def survey_db(monkeypatch):
    fake = FakeSurveyDb()
    monkeypatch.setattr("ordelo_surveys.storage.client_ordelo_service", fake)
    fake.add_rider("R1", 11)
    return fake


def test_send_of_a_survey_file_that_uses_the_restaurant_demo_slug_exits_1_with_a_clear_message(survey_db, tmp_path, capsys):
    survey_db.demo_slugs.add(RDEFN["slug"])
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"slug": RDEFN["slug"], "bot_key": "rider", "audience": "rider", "closes_at": None,
                             **copy.deepcopy(SURVEY_DEFN), "recipients": ["R1"]}))
    assert cli.main([str(p), "--send"]) == 1
    err = capsys.readouterr().err
    assert "wrong_kind" in err and "guided demo" in err and "--report" in err
