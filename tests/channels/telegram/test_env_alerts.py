"""channels/telegram/env_alerts.py: what is down, claim/record contract (fake RPC), messages, sends, no secrets in logs."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from aiogram.exceptions import TelegramForbiddenError
from loguru import logger

from channels.telegram import env_alerts as ea
from ordelo.dashboard_links import Issued, PortalLink

SECRET_LINK = "https://portal.example/sys-admin/activate/SECRETTOKEN123?to=environment"
SECRET_TCID = 987654321


@pytest.fixture(autouse=True)
def fresh_process(monkeypatch):
    monkeypatch.setattr(ea, "_last_start", None)
    monkeypatch.setattr(ea, "_RETRY_WAIT", 0)


class FakeDb:
    """Mimics ordelo_env_on_test, env_watch_claim and env_watch_record."""

    def __init__(self, services=(), moved=False, action="none", names=(), recipients=None):
        self.on_test = {"services": [{"name": n, "since": "x", "actor": "a"} for n in services],
                        "restaurants": [], "app_url_moved": moved}
        self.claim_data = {"action": action, "names": list(names),
                           "recipients": [{"name": "Ann", "tuid": 11, "tcid": SECRET_TCID},
                                          {"name": "Bob", "tuid": 22, "tcid": 222}] if recipients is None else recipients}
        self.calls: list[tuple[str, dict]] = []
        self.fail: dict[str, Exception] = {}

    async def __call__(self, name, args):
        self.calls.append((name, args))
        if name in self.fail:
            raise self.fail[name]
        if name == "ordelo_env_on_test":
            return self.on_test
        if name == "env_watch_claim":
            return self.claim_data
        if name == "env_watch_record":
            return {"result": "recorded", "applied": True, "released": args["p_ok"] == 0}
        raise AssertionError(name)

    def named(self, name):
        return [a for n, a in self.calls if n == name]


def board(rows=None, services=("ordelo_api", "telegram_rider", "telegram_rest_admin", "restaurant_frontend"), raises=None):
    seen = []

    class Board:
        env = SimpleNamespace(services={n: object() for n in services})

        async def status(self, names=None):
            seen.append(list(names))
            if raises:
                raise raises
            return [r for r in (rows or []) if r["name"] in names]

    @asynccontextmanager
    async def opener():
        yield Board()

    opener.seen = seen
    return opener


def row(name, actual="test", health="down", error=None):
    return {"name": name, "kind": "service", "actual": actual, "health": health, "error": error}


class FakeBot:
    def __init__(self, fail_for=()):
        self.sent: list[dict] = []
        self.fail_for = set(fail_for)

    async def send_message(self, **kw):
        if kw["chat_id"] in self.fail_for:
            raise RuntimeError(f"boom {kw['text']} {kw['chat_id']}")
        self.sent.append(kw)


async def good_link(r, origin):
    return f"{origin}/link-for-{r.tuid}"


async def origin():
    return "https://portal.example"


def run(db, rows=None, bot=None, make_link=good_link, origin_reader=origin, opener=None):
    return ea.run_watch(open_board=opener or board(rows), rpc=db, bot=bot or FakeBot(), origin_reader=origin_reader,
                        make_link=make_link)


# --- what is down (point 2) -------------------------------------------------------------------


@pytest.mark.parametrize("rows,expected", [
    ([row("telegram_rider", "test", "down")], ["telegram_rider"]),                       # down
    ([row("telegram_rider", "test", "up")], []),                                         # test host answers
    ([row("telegram_rider", "prod", "down")], []),                                       # log says test, routed to prod now
    ([row("telegram_rider", "unknown", "unknown")], None),                               # unreadable alone
    ([row("telegram_rider", "test", "unknown")], None),                                  # health unreadable
    ([row("telegram_rider", "test", "down", error="TimeoutError")], None),               # per-row error
    ([], None),                                                                          # no row at all
    ([row("telegram_rider", "test", "down"), row("restaurant_frontend", "unknown", "unknown")], ["telegram_rider"]),  # one unreadable does not hide a down one
    ([row("telegram_rider", "test", "down"), row("restaurant_frontend", "test", "up")], ["telegram_rider"]),
    ([row("telegram_rider", "test", "up"), row("restaurant_frontend", "unknown", "unknown")], None),  # fine + unreadable: never []
    ([row("telegram_rider", "prod", "up"), row("restaurant_frontend", "test", "up")], []),
])
async def test_classify_each_case(rows, expected):
    names = sorted({r["name"] for r in rows}) or ["telegram_rider"]
    assert ea.classify(names, rows) == expected


async def test_down_names_are_sorted():
    rows = [row("telegram_rider"), row("ordelo_api")]
    assert ea.classify(["telegram_rider", "ordelo_api"], rows) == ["ordelo_api", "telegram_rider"]


async def test_claim_gets_down_names_from_the_rpc_and_status():
    db = FakeDb(services=["telegram_rider", "restaurant_frontend"])
    opener = board([row("telegram_rider"), row("restaurant_frontend", "test", "up")])
    assert await ea.find_down(opener, db) == ["telegram_rider"]
    assert opener.seen == [["restaurant_frontend", "telegram_rider"]]


async def test_app_url_moved_adds_ordelo_api():
    db = FakeDb(services=[], moved=True)
    assert await ea.find_down(board([row("ordelo_api")]), db) == ["ordelo_api"]
    db = FakeDb(services=[], moved=None)  # control url not set: nothing to add
    assert await ea.find_down(board([]), db) == []


async def test_nothing_on_test_is_all_fine_not_unknown():
    opener = board([])
    assert await ea.find_down(opener, FakeDb(services=[])) == []
    assert opener.seen == []  # no status call needed


async def test_rpc_failure_is_null_not_empty():
    db = FakeDb(services=["telegram_rider"])
    db.fail["ordelo_env_on_test"] = RuntimeError("x")
    assert await ea.find_down(board([row("telegram_rider")]), db) is None


async def test_bad_rpc_shape_is_null():
    db = FakeDb()
    db.on_test = {"oops": 1}
    assert await ea.find_down(board([]), db) is None


async def test_status_failure_is_null_not_empty():
    db = FakeDb(services=["telegram_rider"])
    assert await ea.find_down(board(raises=RuntimeError("x")), db) is None


async def test_a_name_missing_from_the_yaml_does_not_hide_a_real_outage():
    db = FakeDb(services=["old_service", "telegram_rider"])
    opener = board([row("telegram_rider")])
    assert await ea.find_down(opener, db) == ["telegram_rider"]
    assert opener.seen == [["telegram_rider"]]  # the stray name never reaches status()
    db = FakeDb(services=["old_service"])
    assert await ea.find_down(board([]), db) is None  # on its own it is unreadable, not fine


# --- claim: every action and shape -----------------------------------------------------------


async def test_action_none_sends_and_records_nothing():
    db = FakeDb(services=["telegram_rider"], action="none", recipients=[])
    bot = FakeBot()
    assert await run(db, [row("telegram_rider")], bot) == "none"
    assert bot.sent == [] and db.named("env_watch_record") == []
    assert db.named("env_watch_claim") == [{"p_down": ["telegram_rider"]}]


async def test_null_is_passed_when_the_check_could_not_be_made():
    db = FakeDb(services=["telegram_rider"])
    db.fail["ordelo_env_on_test"] = RuntimeError("x")
    await run(db, [])
    assert db.named("env_watch_claim") == [{"p_down": None}]


@pytest.mark.parametrize("action", ["alert", "repeat", "recovered"])
async def test_each_action_sends_one_message_per_person_then_records(action):
    db = FakeDb(services=["telegram_rider"], action=action, names=["telegram_rider"])
    bot = FakeBot()
    assert await run(db, [row("telegram_rider")], bot) == action
    assert [m["chat_id"] for m in bot.sent] == [SECRET_TCID, 222]
    assert db.named("env_watch_record") == [{"p_ok": 2, "p_failed": 0}]
    for m in bot.sent:
        assert m["parse_mode"] is None and m["link_preview_options"].is_disabled is True


async def test_claim_rejects_an_unknown_action():
    db = FakeDb(action="explode")
    with pytest.raises(RuntimeError):
        await ea.claim([], db)


async def test_personal_link_for_alert_and_repeat_none_for_recovered():
    for action, has_link in (("alert", True), ("repeat", True), ("recovered", False)):
        db = FakeDb(action=action, names=["telegram_rider"])
        bot = FakeBot()
        await run(db, [], bot)
        assert [("link-for-" in m["text"]) for m in bot.sent] == [has_link, has_link]
    db =FakeDb(action="alert", names=["telegram_rider"])
    bot = FakeBot()
    await run(db, [], bot)
    assert "link-for-11" in bot.sent[0]["text"] and "link-for-22" in bot.sent[1]["text"] and "link-for-22" not in bot.sent[0]["text"]


# --- record always (point 4) -----------------------------------------------------------------


async def test_no_recipients_records_zero_zero_and_logs_an_error():
    db = FakeDb(action="alert", names=["telegram_rider"], recipients=[])
    lines = []
    sink = logger.add(lambda m: lines.append(m.record["level"].name + " " + m.record["message"]), level="INFO")
    try:
        await run(db, [])
    finally:
        logger.remove(sink)
    assert db.named("env_watch_record") == [{"p_ok": 0, "p_failed": 0}]
    assert any(line.startswith("ERROR") and "no recipient" in line for line in lines)


async def test_one_failed_send_does_not_stop_the_others():
    db = FakeDb(action="alert", names=["telegram_rider"])
    bot = FakeBot(fail_for={SECRET_TCID})
    await run(db, [], bot)
    assert [m["chat_id"] for m in bot.sent] == [222]
    assert db.named("env_watch_record") == [{"p_ok": 1, "p_failed": 1}]


async def test_someone_not_reached_is_tried_once_more_and_nobody_twice():
    class OnceDown(FakeBot):
        tries = 0

        async def send_message(self, **kw):
            if kw["chat_id"] == SECRET_TCID:
                self.tries += 1
                if self.tries == 1:
                    raise RuntimeError("network")
            await super().send_message(**kw)

    db = FakeDb(action="alert", names=["telegram_rider"])
    bot = OnceDown()
    await run(db, [], bot)
    assert [m["chat_id"] for m in bot.sent] == [222, SECRET_TCID]
    assert db.named("env_watch_record") == [{"p_ok": 2, "p_failed": 0}]


async def test_a_chat_that_refuses_the_bot_is_not_tried_again():
    class Blocked(FakeBot):
        tries = 0

        async def send_message(self, **kw):
            if kw["chat_id"] == SECRET_TCID:
                self.tries += 1
                raise TelegramForbiddenError(method=None, message="blocked")
            await super().send_message(**kw)

    db = FakeDb(action="alert", names=["telegram_rider"])
    bot = Blocked()
    await run(db, [], bot)
    assert bot.tries == 1 and db.named("env_watch_record") == [{"p_ok": 1, "p_failed": 1}]


async def test_a_link_that_hangs_does_not_hold_the_message(monkeypatch):
    async def hangs(r, origin):
        await asyncio.sleep(30)

    monkeypatch.setattr(ea, "_LINK_TIMEOUT", 0.01)
    db = FakeDb(action="alert", names=["telegram_rider"])
    bot = FakeBot()
    await run(db, [], bot, make_link=hangs)
    assert len(bot.sent) == 2 and "could not make a sign-in link" in bot.sent[0]["text"]


async def test_every_send_failing_still_records():
    db = FakeDb(action="repeat", names=["telegram_rider"])
    await run(db, [], FakeBot(fail_for={SECRET_TCID, 222}))
    assert db.named("env_watch_record") == [{"p_ok": 0, "p_failed": 2}]


async def test_record_is_called_when_the_bot_cannot_be_built():
    db = FakeDb(action="alert", names=["telegram_rider"])

    async def bad_origin():
        raise RuntimeError("no key")

    await run(db, [], origin_reader=bad_origin)  # still sends, without links
    assert db.named("env_watch_record") == [{"p_ok": 2, "p_failed": 0}]


async def test_cancellation_mid_send_still_records_what_was_sent():
    db = FakeDb(action="alert", names=["telegram_rider"])
    started = asyncio.Event()

    class SlowBot(FakeBot):
        async def send_message(self, **kw):
            if kw["chat_id"] == 222:
                started.set()
                await asyncio.sleep(30)
            await super().send_message(**kw)

    task = asyncio.create_task(run(db, [], SlowBot()))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert db.named("env_watch_record") == [{"p_ok": 1, "p_failed": 1}]


async def test_a_record_that_fails_does_not_raise():
    db = FakeDb(action="alert", names=["telegram_rider"])
    db.fail["env_watch_record"] = RuntimeError("down")
    assert await run(db, []) == "alert"


# --- no link (point 6) -----------------------------------------------------------------------


async def test_link_that_cannot_be_issued_still_sends_with_a_fallback():
    async def broken(r, origin):
        raise ValueError("needs HTTPS")

    db = FakeDb(action="alert", names=["telegram_rider"])
    bot = FakeBot()
    await run(db, [], bot, make_link=broken)
    assert len(bot.sent) == 2
    for m in bot.sent:
        assert "could not make a sign-in link" in m["text"] and "/sysadmin" in m["text"] and "python -m ordelo_env" in m["text"]


@pytest.mark.parametrize("name", ["telegram_rest_admin", "restaurant_frontend"])
async def test_fallback_does_not_offer_sysadmin_when_it_would_not_work(name):
    async def none(r, origin):
        return None

    db = FakeDb(action="alert", names=[name])
    bot = FakeBot()
    await run(db, [], bot, make_link=none)
    assert "/sysadmin" not in bot.sent[0]["text"] and "python -m ordelo_env" in bot.sent[0]["text"]


async def test_make_link_uses_the_recipient_tuid_origin_and_environment(monkeypatch):
    seen = {}

    async def fake_issue(portal, actor, *, origin=None, to=None):
        seen.update(portal=portal, tuid=actor.tuid, wa=actor.wa_phone, origin=origin, to=to)
        return Issued("ok", (PortalLink("x", SECRET_LINK),))

    monkeypatch.setattr(ea, "issue", fake_issue)
    assert await ea._make_link(ea.Recipient("Ann", 11, 1), "https://portal.example") == SECRET_LINK
    assert seen == {"portal": "sys_admin", "tuid": 11, "wa": None, "origin": "https://portal.example", "to": "environment"}

    async def refused(*a, **k):
        return Issued("not_allowed")

    monkeypatch.setattr(ea, "issue", refused)
    assert await ea._make_link(ea.Recipient("Ann", 11, 1), "https://portal.example") is None
    assert await ea._make_link(ea.Recipient("Ann", None, 1), "https://portal.example") is None


# --- messages (exact text) -------------------------------------------------------------------


def test_message_texts():
    assert ea.render("alert", ("ordelo_api", "telegram_rider"), "https://p/x") == (
        "🚨 Part of Ordelo is not answering\n\n"
        "Sent to the test server, which is not answering: Ordelo backend, Rider Telegram bot.\n"
        "Orders can be missed until this is fixed.\n"
        "Switch it back to the normal servers on the Environment page.\n\n"
        "https://p/x\n"
        "The link is only for you, works once and expires in 30 minutes."
    )
    assert ea.render("repeat", ("telegram_rider",), "https://p/x").startswith("⏰ Reminder: part of Ordelo is still not answering\n")
    rec = ea.render("recovered", ("telegram_rider",), None)
    assert rec == (
        "✅ Ordelo is answering again.\n"
        "These were not answering and are fine now: Rider Telegram bot.\n"
        "Nothing to do."
    )
    assert "http" not in rec
    assert "mystery_service" in ea.render("alert", ("mystery_service",), None)  # unknown names stay readable


def test_a_command_line_only_service_gets_its_command_not_the_page():
    only = ea.render("alert", ("elas_waba",), "https://p/x")
    assert only.endswith("Not on the Environment page, switch it back with:\npython -m ordelo_env apply --to prod elas_waba")
    assert "https://p/x" not in only
    both = ea.render("alert", ("elas_waba", "ordelo_api"), "https://p/x")
    assert "apply --to prod elas_waba\nSwitch the rest back to the normal servers on the Environment page.\n\nhttps://p/x\n" in both


def test_labels_are_exactly_the_services_the_page_can_switch():
    env = yaml.safe_load((Path(__file__).parents[3] / "config/environments.yaml").read_text())
    assert set(ea.LABELS) == set(env["aliases"][env["portal"]])


# --- no secrets in logs (point 7) ------------------------------------------------------------


async def test_no_token_link_chat_id_or_message_in_any_log(caplog):
    async def leaky_link(r, origin):
        raise RuntimeError(f"cannot mint {SECRET_LINK}")

    lines: list[str] = []
    sink = logger.add(lambda m: lines.append(str(m)), level="DEBUG", diagnose=True, backtrace=True)
    caplog.set_level(logging.DEBUG)
    try:
        db = FakeDb(action="alert", names=["telegram_rider"])
        await run(db, [], FakeBot(fail_for={SECRET_TCID}), make_link=leaky_link)
        db2 = FakeDb(services=["telegram_rider"])
        db2.fail["env_watch_claim"] = RuntimeError(f"bad {SECRET_LINK} {SECRET_TCID}")
        await run(db2, [row("telegram_rider")])
    finally:
        logger.remove(sink)
    text = "\n".join(lines) + caplog.text
    assert lines  # the sink did see something
    for secret in ("SECRETTOKEN123", str(SECRET_TCID), "portal.example", "https://", "boom"):
        assert secret not in text


# --- deploy order and the lock ---------------------------------------------------------------


async def test_sql_not_applied_logs_one_clear_line_and_ends():
    class Missing(Exception):
        code = "PGRST202"

    db = FakeDb(services=["telegram_rider"])
    db.fail["env_watch_claim"] = Missing("function not found")
    lines = []
    sink = logger.add(lambda m: lines.append(m.record["message"]), level="ERROR")
    try:
        assert await run(db, [row("telegram_rider")]) == "error"
    finally:
        logger.remove(sink)
    assert len(lines) == 1 and "PGRST202" in lines[0] and "applied" in lines[0]
    assert db.named("env_watch_record") == []


async def test_a_second_check_while_one_runs_does_nothing(monkeypatch):
    gate = asyncio.Event()
    calls = []

    async def slow_run():
        calls.append(1)
        await gate.wait()
        return "none"

    monkeypatch.setattr(ea, "run_watch", slow_run)
    first = asyncio.create_task(ea.watch())
    await asyncio.sleep(0)
    assert ea.busy() is True
    assert await ea.watch() == "busy"
    gate.set()
    assert await first == "none"
    assert calls == [1] and ea._lock.locked() is False


async def test_a_second_check_soon_after_the_first_does_nothing(monkeypatch):
    calls = []

    async def quick_run():
        calls.append(1)
        return "none"

    clock = [1000.0]
    monkeypatch.setattr(ea, "run_watch", quick_run)
    monkeypatch.setattr(ea.time, "monotonic", lambda: clock[0])
    assert await ea.watch() == "none"
    clock[0] += 119
    assert ea.busy() is True and await ea.watch() == "busy"
    clock[0] += 181  # the job's next tick, 300 s after the first
    assert await ea.watch() == "none" and calls == [1, 1]


async def test_the_lock_is_released_after_a_failure(monkeypatch):
    async def boom():
        raise RuntimeError("x")

    monkeypatch.setattr(ea, "run_watch", boom)
    with pytest.raises(RuntimeError):
        await ea.watch()
    assert ea._lock.locked() is False
