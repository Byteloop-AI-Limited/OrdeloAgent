"""Tests for the ordelo-restaurant-update skill script (.claude/skills/ordelo-restaurant-update/scripts/rest_update.py).

A FakeDb mimics the RPC contracts in ordelo_datamodels/restaurant_admin/{admin_membership,admin_roster,
restaurant_settings,restaurant_service_hours}.sql and records every call, so no test reaches a database.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / ".claude/skills/ordelo-restaurant-update/scripts/rest_update.py"
_spec = importlib.util.spec_from_file_location("rest_update", SCRIPT)
ru = importlib.util.module_from_spec(_spec)
sys.modules["rest_update"] = ru
_spec.loader.exec_module(ru)

PHONE = "447700900123"
OTHER = "447700900456"


class FakeDb:
    """Records calls; answers like the live functions for one restaurant."""

    def __init__(self, mode="live", members=(OTHER,), riders=("orpington",), others=(), person=None, overwatch=False,
                 results=None, state=None, valid=True, day_hours=None, test_refs=("STRK",), testers=()):
        self.mode = mode
        self.members = list(members)
        self.riders = riders
        self.others = others
        self.person_row = person
        self.overwatch = overwatch
        self.results = results or {}
        self.state = state
        self.valid = valid
        self.day_hours = day_hours if day_hours is not None else [["12:00", "15:00"], ["17:00", "22:00"]]
        self.test_refs = test_refs
        self.testers = testers
        self.calls: list[tuple[str, str, dict]] = []
        self.paths: list[dict] = []

    def select(self, table, columns, **eq):
        self.calls.append(("select", table, eq))
        if table == "restaurant_master" and "mode" in eq:
            return [{"rest_ref": r} for r in self.test_refs] if eq["mode"] == "test" else []
        if table == "restaurant_master":
            if eq.get("rest_ref") != "CRDO":
                return []
            return [{"rest_ref": "CRDO", "rest_name": "Cafe Rodo", "mode": self.mode, "city": "Orpington",
                     "regular_city": "Orpington", "auto_accept": False, "admins": self.members,
                     "regular_hours_json": {"mon": [["12:00", "22:00"]]}, "service_hours_json": {}}]
        if table == "admin_roster":
            return [{"rest_ref": r} for r in self.others] + ([{"rest_ref": "CRDO"}] if eq["phone"] in self.members else [])
        if table == "restaurant_tester_membership":
            return [{"rest_ref": "CRDO"}] if eq.get('phone') in self.testers else []
        if table == "restaurant_admin":
            return [self.person_row] if self.person_row else []
        if table == "rider_master":
            return [{"town": t} for t in self.riders]
        if table == "ordelo_config":
            return [{"config_value": "OrdeloRestaurantBot"}]
        raise AssertionError(table)

    def rpc(self, name, args):
        self.calls.append(("rpc", name, args))
        if name == "is_overwatch":
            return self.overwatch
        if name == "service_hours_valid_day":
            return self.valid
        if name == "service_hours_day":
            return self.day_hours
        if name == "restaurant_acceptance_state":
            states = self.state if isinstance(self.state, list) else [self.state]
            return states[min(sum(1 for c in self.calls if c[1] == name) - 1, len(states) - 1)]
        if name in self.results:
            value = self.results[name]
            return value.pop(0) if isinstance(value, list) else value
        return True

    def call(self, name, args):
        if name == "admin_memberships":
            self.calls.append(("call", name, args))
            return {"result": "ok", "members": [{"phone": p} for p in self.members], "history": []}
        if name == "admin_roster_status":
            self.calls.append(("call", name, args))
            return [{"phone": p, "linked": False} for p in self.members]
        if name == 'admin_testers':
            self.calls.append(('call', name, args))
            return {'result': 'ok', 'testers': [{'phone': p} for p in self.testers], 'history': []}
        self.calls.append(("write", name, args))
        self.paths.append({"rpc": name, "path": "admin_roster"})
        result = self.results.get(name, {"result": "ok"})
        if isinstance(result, list):
            result = result.pop(0)
        if name == "admin_membership_add" and result.get("result") == "ok":
            self.members.append(args["p_phone"])
        return result

    def writes(self):
        return [c for c in self.calls if c[0] == "write" or (c[0] == "rpc" and c[1] in (
            "restaurant_setting_change", "restaurant_acceptance_apply"))]


def run(argv, db):
    out = io.StringIO()
    code = ru.main(argv, db=db, out=out)
    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    return code, lines, out.getvalue()


BY = ["--by", "operator:lohith"]


# ---------------------------------------------------------------- pure helpers


@pytest.mark.parametrize("raw,expected", [
    ("07700 900123", PHONE), ("+44 7700 900123", PHONE), ("0044 7700 900123", PHONE), ("(44) 7700-900123", PHONE),
    ("447700900123", PHONE), ("+1 415 555 0100", "14155550100"),
])
def test_normalise_phone(raw, expected):
    assert ru.normalise_phone(raw) == expected


@pytest.mark.parametrize("raw", ["12345", "0123456", "+44 1234567890123456", "", "07700 90012"])
def test_normalise_phone_rejects(raw):
    with pytest.raises(ru.InputError):
        ru.normalise_phone(raw)


def test_mask_phone():
    assert ru.mask_phone(PHONE) == "4477•••••123"


def test_rest_ref_and_by():
    assert ru.check_rest_ref(" crdo ") == "CRDO"
    for bad in ("CR DO", "C", "CRDO%", "' or 1=1"):
        with pytest.raises(ru.InputError):
            ru.check_rest_ref(bad)
    with pytest.raises(ru.InputError):
        ru.check_by("lohith")
    assert ru.check_by("operator:lohith") == "operator:lohith"


def test_date_window():
    today = dt.date(2026, 12, 15)
    assert ru.check_date("2026-12-15", today) == today
    assert ru.check_date("2027-03-15", today) == dt.date(2027, 3, 15)
    for bad in ("2026-12-14", "2027-03-16", "15/12/2026"):
        with pytest.raises(ru.InputError):
            ru.check_date(bad, today)


@pytest.mark.parametrize("cut,expected", [
    ("14:00", [["12:00", "14:00"]]),
    ("15:00", [["12:00", "15:00"]]),
    ("18:00", [["12:00", "15:00"], ["17:00", "18:00"]]),
    ("11:00", []),
])
def test_early_close_matches_sql(cut, expected):
    assert ru.early_close([["12:00", "15:00"], ["17:00", "22:00"]], cut) == expected


def test_minutes_helpers():
    assert ru.own_minutes(None) is None and ru.own_minutes("") is None and ru.own_minutes(25) == 25
    assert ru.parse_minutes(None, 30) == 30 and ru.parse_minutes("default", 30) is None
    assert ru.parse_minutes("45", None) == 45


def test_script_never_writes_tables_or_reads_switches():
    source = SCRIPT.read_text()
    for banned in (".update(", ".insert(", ".upsert(", ".delete(", "ilike", ".like(", "REST_DASHBOARD_HOURS_EDITS",
                   "hours_edits_enabled"):
        assert banned not in source, banned


# ---------------------------------------------------------------- admin add (primary flow)


def test_admin_add_live():
    db = FakeDb()
    code, lines, raw = run(["admin-add", "--rest-ref", "CRDO", "--phone", "07700 900123", "--name", "Asha", *BY], db)
    assert code == 0
    add = [c for c in db.writes() if c[1] == "admin_membership_add"]
    assert add == [("write", "admin_membership_add", {"p_rest_ref": "CRDO", "p_phone": PHONE, "p_name": "Asha",
                                                      "p_by": "operator:lohith", "p_position": None})]
    report = lines[-1]
    assert report["on_roster_in_force"] is True
    handoff = report["handoff"]
    assert handoff["link"] == "https://t.me/OrdeloRestaurantBot?start=admin"
    for text in ("Start", "Share my phone number", "/manage", "/demo"):
        assert text in handoff["message"]
    assert PHONE not in raw  # masked


def test_admin_add_test_mode_is_a_note_not_a_stop():
    db = FakeDb(mode="test")
    code, lines, _ = run(["admin-add", "--rest-ref", "CRDO", "--phone", "07700900123", "--name", "Asha", *BY], db)
    assert code == 0
    assert any(c[1] == "admin_membership_add" for c in db.writes())
    assert any("test mode" in n for n in lines[-1]["notes"])
    assert "can link now" in lines[-1]["handoff"]["note"] and "not_on_roster" not in lines[-1]["handoff"]["note"]


def test_admin_add_notes_name_overwrite_and_other_restaurants():
    db = FakeDb(others=("STRK",), person={"phone": PHONE, "name": "Old", "is_tester": False, "tuid": 5})
    code, lines, _ = run(["admin-add", "--rest-ref", "CRDO", "--phone", PHONE, "--name", "Asha", *BY], db)
    notes = " ".join(lines[-1]["notes"])
    assert code == 0 and "STRK" in notes and "'Old'" in notes and "linked to Telegram" in notes


def test_admin_add_unknown_rest_ref_writes_nothing():
    db = FakeDb()
    code, lines, _ = run(["admin-add", "--rest-ref", "NOPE", "--phone", PHONE, "--name", "Asha", *BY], db)
    assert code == 2 and lines[-1]["step"] == "bad_input" and db.writes() == []


def test_admin_add_dry_run_writes_nothing():
    db = FakeDb()
    code, lines, _ = run(["admin-add", "--rest-ref", "CRDO", "--phone", PHONE, "--name", "Asha", "--dry-run", *BY], db)
    assert code == 0 and db.writes() == []
    assert any(line["step"] == "planned" for line in lines)


def test_admin_add_already_member_skips_write():
    db = FakeDb(members=(PHONE,))
    code, _, _ = run(["admin-add", "--rest-ref", "CRDO", "--phone", PHONE, "--name", "Asha", *BY], db)
    assert code == 0 and db.writes() == []


# ---------------------------------------------------------------- other admin commands


def test_admin_remove_last_member_is_reported():
    db = FakeDb(members=(PHONE,), results={"admin_membership_remove": {"result": "last_member"}})
    code, lines, _ = run(["admin-remove", "--rest-ref", "CRDO", "--phone", PHONE, *BY], db)
    assert code == 3
    assert any(line.get("result") == {"result": "last_member"} for line in lines)


def test_admin_unlink_shared_phone_runs_with_a_note():
    db = FakeDb(members=(PHONE,), others=("STRK",), person={"phone": PHONE, "tuid": 9})
    code, lines, _ = run(["admin-unlink", "--rest-ref", "CRDO", "--phone", PHONE, *BY], db)
    assert code == 0 and any(c[1] == "admin_unlink_telegram" for c in db.writes())
    assert any("STRK" in n for n in lines[-1]["notes"])


def test_person_commands_need_membership_of_the_rest_ref():
    db = FakeDb(members=(OTHER,))
    code, _, _ = run(["admin-name", "--rest-ref", "CRDO", "--phone", PHONE, "--name", "X", *BY], db)
    assert code == 2 and db.writes() == []


def test_admin_tester_add_is_scoped_to_restaurant():
    db = FakeDb()
    code, _, _ = run(['admin-tester', '--rest-ref', 'CRDO', '--phone', PHONE, '--name', 'Asha', '--set', 'on', *BY], db)
    assert code == 0
    assert db.writes() == [('write', 'admin_tester_add', {'p_rest_ref': 'CRDO', 'p_phone': PHONE,
                                                           'p_name': 'Asha', 'p_by': 'operator:lohith'})]


def test_admin_tester_off_last_in_test_is_reported():
    db = FakeDb(mode='test', testers=(PHONE,), results={'admin_tester_remove': {'result': 'last_tester'}})
    code, lines, _ = run(['admin-tester', '--rest-ref', 'CRDO', '--phone', PHONE, '--set', 'off', *BY], db)
    assert code == 3 and db.writes()[0][1] == 'admin_tester_remove'
    assert any('last tester' in note for note in lines[-1]['notes'])


def test_admin_tester_unchanged_skips_write():
    db = FakeDb(testers=(PHONE,))
    code, _, _ = run(['admin-tester', '--rest-ref', 'CRDO', '--phone', PHONE, '--set', 'on', *BY], db)
    assert code == 0 and db.writes() == []


def test_admin_tester_unknown_restaurant_writes_nothing():
    db = FakeDb()
    code, _, _ = run(['admin-tester', '--rest-ref', 'NONE', '--phone', PHONE, '--set', 'on', *BY], db)
    assert code == 2 and db.writes() == []


# ---------------------------------------------------------------- city and hours


def test_city_with_no_riders_still_writes_with_a_note():
    db = FakeDb(riders=("salisbury",))
    code, lines, _ = run(["city", "--rest-ref", "CRDO", "--city", " Bromley ", *BY], db)
    assert code == 0
    change = [c for c in db.writes() if c[1] == "restaurant_setting_change"][0][2]
    assert change["p_setting"] == "city" and change["p_new"] == "Bromley" and change["p_via"] == "operator"
    assert any("No active riders" in n for n in lines[-1]["notes"])


def test_hours_week_needs_all_seven_days():
    db = FakeDb()
    code, _, _ = run(["hours-week", "--rest-ref", "CRDO", "--json", '{"mon": []}', *BY], db)
    assert code == 2 and db.writes() == []


def test_hours_day_invalid_intervals_are_bad_input():
    db = FakeDb(valid=False)
    code, _, _ = run(["hours-day", "--rest-ref", "CRDO", "--day", "mon", "--intervals", '[["22:00","12:00"]]', *BY], db)
    assert code == 2 and db.writes() == []


def test_hours_day_writes_one_weekday():
    db = FakeDb()
    code, _, _ = run(["hours-day", "--rest-ref", "CRDO", "--day", "tue", "--intervals", '[["11:00","21:00"]]', *BY], db)
    change = [c for c in db.writes() if c[1] == "restaurant_setting_change"][0][2]
    assert code == 0 and change["p_setting"] == "hours_weekly" and change["p_key"] == "tue"


def test_date_close_early_uses_service_hours_day(monkeypatch):
    monkeypatch.setattr(ru, "london_today", lambda: dt.date(2026, 12, 15))
    db = FakeDb()
    code, _, _ = run(["date-close", "--rest-ref", "CRDO", "--date", "2026-12-24", "--from", "18:00", *BY], db)
    change = [c for c in db.writes() if c[1] == "restaurant_setting_change"][0][2]
    assert code == 0 and change["p_setting"] == "hours_date" and change["p_key"] == "2026-12-24"
    assert change["p_new"] == [["12:00", "15:00"], ["17:00", "18:00"]]


def test_date_close_all_day_and_clear(monkeypatch):
    monkeypatch.setattr(ru, "london_today", lambda: dt.date(2026, 12, 15))
    db = FakeDb()
    run(["date-close", "--rest-ref", "CRDO", "--date", "2026-12-25", *BY], db)
    run(["date-clear", "--rest-ref", "CRDO", "--date", "2026-12-25", *BY], db)
    values = [c[2]["p_new"] for c in db.writes()]
    assert values == [[["00:00", "00:01"]], None]


# ---------------------------------------------------------------- acceptance


def _state(own_delivery=None, version="v1"):
    return {"result": "ok", "auto_accept": False, "version": version,
            "delivery": {"minutes": 30, "inherited": own_delivery is None, "own": own_delivery},
            "collection": {"minutes": 20, "inherited": True, "own": ""}}


def test_acceptance_keeps_inherited_defaults_unpinned():
    db = FakeDb(state=_state(), results={"restaurant_acceptance_apply": {"result": "ok"}})
    code, _, _ = run(["acceptance", "--rest-ref", "CRDO", "--auto-accept", "on", *BY], db)
    apply = [c for c in db.writes() if c[1] == "restaurant_acceptance_apply"][0][2]
    assert code == 0 and apply["p_auto_accept"] is True
    assert apply["p_delivery_minutes"] is None and apply["p_collection_minutes"] is None
    assert apply["p_version"] == "v1" and apply["p_via"] == "operator"


def test_acceptance_retries_once_when_stale():
    db = FakeDb(state=[_state(version="v1"), _state(own_delivery=25, version="v2")],
                results={"restaurant_acceptance_apply": [{"result": "stale"}, {"result": "ok"}]})
    code, _, _ = run(["acceptance", "--rest-ref", "CRDO", "--collection-min", "15", *BY], db)
    applies = [c[2] for c in db.writes() if c[1] == "restaurant_acceptance_apply"]
    assert code == 0 and [a["p_version"] for a in applies] == ["v1", "v2"]
    assert applies[1]["p_delivery_minutes"] == 25 and applies[1]["p_collection_minutes"] == 15


# ---------------------------------------------------------------- database paths


def test_db_call_uses_admin_roster_wrapper(monkeypatch):
    import ordelo.admin_roster as admin_roster

    seen = {}

    async def fake_add(rest_ref, phone, name, by, position):
        seen["args"] = (rest_ref, phone, name, by, position)
        return admin_roster.MembershipOutcome("ok", 2)

    monkeypatch.setattr(admin_roster, "membership_add", fake_add)
    db = ru.Db(bootstrap=object())
    result = db.call("admin_membership_add", {"p_rest_ref": "CRDO", "p_phone": PHONE, "p_name": "A", "p_by": "operator:x",
                                              "p_position": None})
    assert result == {"result": "ok", "position": 2}
    assert db.paths[-1]["path"] == "admin_roster" and seen["args"][0] == "CRDO"


def test_db_call_falls_back_to_bootstrap_when_admin_roster_cannot_load(monkeypatch):
    monkeypatch.setitem(sys.modules, "ordelo.admin_roster", None)  # import raises ImportError

    class FakeBootstrap:
        def execute_with_fallback(self, build, service=False):
            assert service is True

            class Client:
                def rpc(self, name, args):
                    class Q:
                        def execute(self):
                            return type("R", (), {"data": {"result": "ok", "via": name}})()
                    return Q()
            return build(Client())

    db = ru.Db(bootstrap=FakeBootstrap())
    assert db.call("admin_membership_remove", {"p_rest_ref": "CRDO", "p_phone": PHONE, "p_by": "operator:x"}) == {
        "result": "ok", "via": "admin_membership_remove"}
    assert db.paths[-1]["path"] == "bootstrap" and "admin_roster unavailable" in db.paths[-1]["why"]
