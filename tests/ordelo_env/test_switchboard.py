"""The switching module through its public interface, with the adapters' own fakes."""

import asyncio
import json
import sys
import time
from dataclasses import asdict, replace

import pytest
from env_fakes import FakeHttp, Scenario

from ordelo_env.adapters import Observation
from ordelo_env.adapters.ordelo_config_url import ConfigUrlAdapter
from ordelo_env.adapters.restaurant import RestaurantAdapter
from ordelo_env.model import (
    BadState, NotSwitchable, RestaurantsUnavailable, Service, TooManyRestaurants, UnknownTarget, load_environments,
)
from ordelo_env.switchboard import READS_AT_ONCE, Outcome, Switchboard, build_switchboard

pytestmark = pytest.mark.asyncio

STACK = "ordelo_stack"
SECRET_URL = "https://manual.example/path?token=SECRET123"


@pytest.fixture
def s():
    return Scenario()


async def apply(s, names, to, *, actor="sys-admin:44700", force=False) -> Outcome:
    plan = await s.board.plan(names, to, force=force)
    return await s.board.apply(names, to, plan_id=plan.id, actor=actor, force=force)


# --- plan id and apply ------------------------------------------------------------------


async def test_a_plan_changed_since_it_was_shown_writes_nothing_and_returns_the_new_plan(s):
    plan = await s.board.plan(["ordelo_api"], "test")
    assert plan.rows[0]["result"] == "ready"
    s.config.values["ORDELO_APP_URL"] = "https://manual.example/"  # someone moved it by hand
    outcome = await s.board.apply(["ordelo_api"], "test", plan_id=plan.id, actor="a")
    assert outcome.result == "plan_changed" and outcome.rows == []
    assert outcome.summary == {"done": [], "failed": [], "skipped": []}
    assert outcome.plan.id != plan.id and outcome.plan.rows[0]["result"] == "unknown_actual_use_force"
    assert not s.audit.rows
    s.assert_no_writes()


async def test_an_unknown_or_empty_plan_id_writes_nothing(s):
    for bad in ("", "0" * 64):
        outcome = await s.board.apply(["ordelo_api"], "test", plan_id=bad, actor="a")
        assert outcome.result == "plan_changed"
    assert not s.audit.rows
    s.assert_no_writes()


async def test_the_matching_plan_applies_and_the_audit_names_the_actor(s):
    outcome = await apply(s, ["ordelo_api"], "test", actor="sys-admin:447700900123")
    assert outcome.result == "applied" and outcome.summary["done"] == ["ordelo_api"]
    assert [row["actor"] for row in s.audit.rows] == ["sys-admin:447700900123"]
    assert s.mode.options_calls == 0


async def test_the_plan_id_is_stable_and_follows_what_would_be_written(s):
    first, second = await s.board.plan([STACK], "test"), await s.board.plan([STACK], "test")
    assert first.id == second.id and len(first.id) == 64
    assert (await s.board.plan([STACK], "prod")).id != first.id  # all on prod: nothing to change, other rows
    await apply(s, ["ordelo_api"], "test")
    assert (await s.board.plan([STACK], "test")).id != first.id


async def test_the_plan_id_covers_the_raw_value_but_the_raw_value_is_never_returned(s):
    s.config.values["ORDELO_APP_URL"] = "https://manual.example/a?token=SECRET123"
    first = await s.board.plan(["ordelo_api"], "test", force=True)
    s.config.values["ORDELO_APP_URL"] = "https://manual.example/b?token=SECRET123"
    second = await s.board.plan(["ordelo_api"], "test", force=True)
    assert first.rows == second.rows and first.id != second.id  # only the hidden value differs
    # A stale plan is refused even though every printed field is the same.
    outcome = await s.board.apply(["ordelo_api"], "test", plan_id=first.id, actor="a")
    assert outcome.result == "plan_changed"
    s.config.values["ORDELO_APP_URL"] = SECRET_URL
    plan = await s.board.plan(["ordelo_api"], "test", force=True)
    outcome = await s.board.apply(["ordelo_api"], "test", plan_id=plan.id, actor="a", force=True)
    assert outcome.result == "applied"
    seen = json.dumps([asdict(plan), asdict(outcome), s.audit.rows, repr(plan), repr(outcome)], default=str)
    assert "SECRET123" not in seen and "/path" not in seen


# --- resets after all writes --------------------------------------------------------------


async def test_resets_run_once_after_the_last_write_against_the_urls_now_in_force(s):
    events = []
    replace_url, post = s.config.replace_url, s.http.post

    async def logged_replace(key, old, new):
        events.append(("write", key))
        return await replace_url(key, old, new)

    async def logged_post(url, **kw):
        events.append(("reset", url))
        return await post(url, **kw)

    s.config.replace_url, s.http.post = logged_replace, logged_post
    outcome = await apply(s, ["ordelo_api", "restaurant_frontend", "ordelo_wa_api"], "test")
    assert outcome.summary["done"] == ["ordelo_api", "restaurant_frontend", "ordelo_wa_api"]
    kinds = [kind for kind, _ in events]
    assert kinds == ["write"] * 3 + ["reset"] * 5  # no reset before the last write
    urls = [url for kind, url in events if kind == "reset"]
    assert len(urls) == len(set(urls))  # the shared frontend and backend resets run once each
    # The frontend reset goes to the host in force AFTER the writes, not the prod one.
    assert "https://restaurant-test.ordelo.app/api/reset-config-cache" in urls
    assert all(not url.startswith("https://restaurant.ordelo.app") for url in urls)


async def test_the_ok_audit_row_exists_even_when_a_later_step_crashes(s):
    class Crash(BaseException):
        pass

    async def post(url, **kw):
        raise Crash

    s.http.post = post
    plan = await s.board.plan(["ordelo_api", "ordelo_wa_api"], "test")
    with pytest.raises(Crash):
        await s.board.apply(["ordelo_api", "ordelo_wa_api"], "test", plan_id=plan.id, actor="a")
    assert [(row["name"], row["result"]) for row in s.audit.rows] == [("ordelo_api", "ok"), ("ordelo_wa_api", "ok")]
    assert len(s.config.writes) == 2


async def test_a_failed_reset_adds_a_reset_failed_row_for_that_target_only_and_can_be_retried(s):
    # ordelo_wa_api's reset goes to the backend, which ordelo_api has just moved to its test host.
    s.http.post_results["https://rider-agent-test.ordelo.app/internal/cache/reset"] = 503
    outcome = await apply(s, ["ordelo_api", "ordelo_wa_api"], "test")
    rows = {row["name"]: row for row in outcome.rows}
    assert rows["ordelo_api"]["result"] == "ok" and rows["ordelo_wa_api"]["result"] == "reset_failed"
    assert outcome.summary == {"done": ["ordelo_api"], "failed": ["ordelo_wa_api"], "skipped": []}
    assert [(row["name"], row["result"]) for row in s.audit.rows] == [
        ("ordelo_api", "ok"), ("ordelo_wa_api", "ok"), ("ordelo_wa_api", "reset_failed"),
    ]
    assert rows["ordelo_wa_api"]["detail"]["resets"][0]["http_status"] == 503
    s.http.post_results.clear()
    writes = len(s.config.writes)
    retry = await s.board.plan(["ordelo_wa_api"], "test")
    assert retry.rows[0]["changes"] == ["retry_cache_resets"]
    outcome = await s.board.apply(["ordelo_wa_api"], "test", plan_id=retry.id, actor="a")
    assert outcome.rows[0]["result"] == "ok" and outcome.rows[0]["detail"]["retry"] is True
    assert len(s.config.writes) == writes and s.audit.rows[-1]["result"] == "ok"
    assert (await s.board.plan(["ordelo_wa_api"], "test")).rows[0]["result"] == "unchanged"


async def test_a_retry_runs_with_a_fresh_write_and_shares_resets_with_it(s):
    s.http.post_results["https://rider-agent.ordelo.app/internal/cache/reset"] = 503
    await apply(s, ["ordelo_wa_api"], "test")
    s.http.post_results.clear()
    s.http.posts.clear()
    outcome = await apply(s, ["ordelo_wa_api", "restaurant_frontend"], "test")
    assert [row["result"] for row in outcome.rows] == ["ok", "ok"]
    urls = [url for url, _ in s.http.posts]
    assert urls.count("https://rider-agent.ordelo.app/internal/cache/reset") == 1  # backend reset shared


async def test_if_the_ok_row_cannot_be_saved_the_resets_still_run_and_the_failure_shows(s):
    s.audit.writes_fail = True
    s.http.post_results["https://restaurant.ordelo.app/api/reset-config-cache"] = 503
    outcome = await apply(s, ["ordelo_api"], "test")
    assert outcome.rows[0]["result"] == "audit_failed" and outcome.summary["failed"] == ["ordelo_api"]
    # The failed reset must not hide behind the failed change log.
    assert outcome.rows[0]["detail"]["apply_result"] == "reset_failed"
    assert outcome.rows[0]["detail"]["resets"][0]["result"] == "failed"
    assert len(s.http.posts) == 1


# --- drift --------------------------------------------------------------------------------


async def test_a_run_of_refused_attempts_is_not_drift(s):
    await s.audit.append({"target_kind": "service", "name": "ordelo_api", "from_value": "test",
                          "to_value": "prod", "result": "ok"})
    for _ in range(3):
        await s.audit.append({"target_kind": "service", "name": "ordelo_api", "from_value": "prod",
                              "to_value": "test", "result": "write_rejected"})
    [row] = await s.board.status(["ordelo_api"])
    assert row["actual"] == "prod" and row["expected"] == "prod" and row["drift"] is False
    assert row["since"] == "audit-time-1"


async def test_a_reset_failed_row_counts_as_committed_for_drift(s):
    s.http.post_results["https://restaurant.ordelo.app/api/reset-config-cache"] = 503
    outcome = await apply(s, ["ordelo_api"], "test")
    assert outcome.rows[0]["result"] == "reset_failed"
    await s.audit.append({"target_kind": "service", "name": "ordelo_api", "to_value": "prod", "result": "write_rejected"})
    [row] = await s.board.status(["ordelo_api"])
    assert row["actual"] == row["expected"] == "test" and row["drift"] is False


# --- status -------------------------------------------------------------------------------


async def test_one_slow_read_does_not_block_the_others_and_shows_only_a_class_name():
    s = Scenario(status_timeout=0.2)

    async def never():
        await asyncio.sleep(30)

    s.hooks["telegram_rider"].get_url = never

    async def broken():
        raise RuntimeError("token=SECRET123")

    s.hooks["telegram_rest_admin"].get_url = broken
    started = time.monotonic()
    rows = {row["name"]: row for row in await s.board.status()}
    assert time.monotonic() - started < 5
    assert rows["telegram_rider"]["error"] == "TimeoutError" and rows["telegram_rider"]["actual"] == "unknown"
    assert rows["telegram_rest_admin"]["error"] == "RuntimeError" and rows["telegram_rest_admin"]["actual"] == "unknown"
    assert rows["ordelo_api"]["error"] is None and rows["ordelo_api"]["actual"] == "prod"
    assert rows["STRK"]["actual"] == "test"
    assert "SECRET123" not in json.dumps(rows)


async def test_status_leaves_threads_for_the_live_app():
    s = Scenario()
    running = peak = 0

    async def slow(*a, **kw):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.02)
        running -= 1
        return "prod", "t"

    s.mode.read_mode = slow
    await s.board.status(["STRK", "CRDO", "CHAI", "CRMS", "ELAS", "CHKS"])
    assert peak == READS_AT_ONCE


async def test_status_reads_all_targets_concurrently():
    s = Scenario(status_timeout=5)
    delay = 0.3

    async def slow(*a, **kw):
        await asyncio.sleep(delay)
        return "prod", "t"

    s.mode.read_mode = slow
    started = time.monotonic()
    rows = await s.board.status(["STRK", "CRDO", "CHAI", "CRMS"])
    assert len(rows) == 4 and time.monotonic() - started < delay * 3


async def test_planning_reads_all_targets_concurrently_and_keeps_the_order(s):
    delay = 0.3

    async def slow():
        await asyncio.sleep(delay)
        return "https://rider-agent.ordelo.app/x"

    names = ["telegram_rider", "telegram_rest_admin"]
    for name in names:
        s.hooks[name].get_url = slow
    started = time.monotonic()
    plan = await s.board.plan(names, "prod")
    assert time.monotonic() - started < delay * 1.8
    assert [row["name"] for row in plan.rows] == names


async def test_a_restaurant_read_that_fails_reports_the_class_name_only(s):
    async def broken(ref):
        raise ConnectionError("postgres://user:pw@host")

    s.mode.read_mode = broken
    [row] = await s.board.status(["STRK"])
    assert row["error"] == "ConnectionError" and row["actual"] == "unknown"
    assert "pw@host" not in json.dumps(row)


async def test_status_with_a_name_returns_only_that_target_in_order(s):
    rows = await s.board.status(["telegram_rest_admin", "ordelo_api"])
    assert [row["name"] for row in rows] == ["telegram_rest_admin", "ordelo_api"]
    assert s.mode.options_calls == 0


# --- restaurants from the database ----------------------------------------------------------


async def test_service_commands_never_read_the_restaurant_list(s):
    s.mode.options_error = RuntimeError("down")
    outcome = await apply(s, [STACK], "test")
    assert outcome.result == "applied" and not outcome.summary["failed"]
    assert s.mode.options_calls == 0
    assert len(await s.board.status(["ordelo_api"])) == 1 and s.mode.options_calls == 0


async def test_when_the_list_cannot_be_read_status_keeps_the_services_and_says_why(s):
    s.mode.options_error = RuntimeError("password=SECRET123")
    rows = await s.board.status()
    assert [row["name"] for row in rows[:-1]] == list(s.env.services)
    assert rows[-1]["name"] == "restaurants" and rows[-1]["kind"] == "restaurant_list"
    assert "RuntimeError" in rows[-1]["error"] and "SECRET123" not in json.dumps(rows)


async def test_a_restaurant_name_fails_with_a_clear_message_when_the_list_cannot_be_read(s):
    s.mode.options_error = RuntimeError("password=SECRET123")
    with pytest.raises(RestaurantsUnavailable, match="restaurant list could not be read") as exc:
        await s.board.plan(["STRK"], "test")
    assert exc.value.code == "restaurants_unavailable" and "SECRET123" not in str(exc.value)
    with pytest.raises(RestaurantsUnavailable):
        await s.board.resolve(["strk"])
    s.assert_no_writes()


async def test_restaurants_come_from_the_list_and_it_is_read_once_per_switchboard(s):
    s.mode.values["NEWR"] = "live"  # a restaurant the YAML has never heard of
    assert await s.board.resolve(["newr"]) == ["NEWR"]
    outcome = await apply(s, ["NEWR"], "closed")
    assert outcome.result == "applied" and s.mode.calls == [("NEWR", "closed", "sys-admin:44700")]
    assert s.mode.options_calls == 1
    assert [row["rest_ref"] for row in await s.board.restaurant_options()][-1] == "NEWR"


async def test_a_restaurant_adapter_is_built_for_the_switchboard_not_the_yaml(s):
    adapter = s.board._adapter("STRK")
    assert isinstance(adapter, RestaurantAdapter) and adapter.restaurant.rest_ref == "STRK"


# --- who can be switched -----------------------------------------------------------------


async def test_switchable_is_the_portal_alias_or_a_restaurant(s):
    assert s.env.stack == s.env.aliases[s.env.portal] and len(s.env.stack) == 7
    for name in s.env.stack:
        assert await s.board.switchable(name)
    assert await s.board.switchable("STRK") and await s.board.switchable("CHKS")
    for name in ("elas_agent", "elas_waba", "sfcs_agent", "bnat_agent", "wren_agent", "ordelo_stack", "NOPE"):
        assert not await s.board.switchable(name)


async def test_portal_only_names_the_whole_stack_a_member_or_a_restaurant(s):
    assert await s.board.resolve([STACK], portal_only=True) == s.env.stack
    assert await s.board.resolve(["telegram_rider"], portal_only=True) == ["telegram_rider"]
    assert await s.board.resolve(["strk"], to="live", portal_only=True) == ["STRK"]


@pytest.mark.parametrize("names", [["all"], ["elas_waba"], ["wren_agent"], [STACK, "elas_agent"], ["sfcs_agent"]])
async def test_portal_only_refuses_every_other_service_with_a_403_code(s, names):
    with pytest.raises(NotSwitchable) as exc:
        await s.board.resolve(names, portal_only=True)
    assert exc.value.code == "not_switchable"


@pytest.mark.parametrize("names,error", [
    (["NOPE"], UnknownTarget), (["STRK", "CRDO"], TooManyRestaurants), (["STRK", "strk"], TooManyRestaurants),
])
async def test_bad_targets_have_typed_errors_with_the_bad_target_code(s, names, error):
    with pytest.raises(error) as exc:
        await s.board.resolve(names)
    assert exc.value.code == "bad_target" and isinstance(exc.value, ValueError)


async def test_a_state_that_does_not_exist_for_the_kind_is_a_bad_state(s):
    with pytest.raises(BadState):
        await s.board.resolve(["STRK"], to="prod")
    with pytest.raises(BadState):
        await s.board.resolve(["ordelo_api"], to="closed")


# --- the rules kept from before ------------------------------------------------------------


async def test_an_unknown_state_needs_force_and_the_force_is_part_of_the_plan(s):
    s.config.values["ORDELO_APP_URL"] = "https://manual.example/"
    refused = await s.board.plan(["ordelo_api"], "test")
    forced = await s.board.plan(["ordelo_api"], "test", force=True)
    assert refused.rows[0]["result"] == "unknown_actual_use_force" and forced.rows[0]["result"] == "ready"
    assert refused.id != forced.id
    outcome = await s.board.apply(["ordelo_api"], "test", plan_id=refused.id, actor="a")
    assert outcome.summary["failed"] == ["ordelo_api"] and not s.audit.rows


async def test_an_unhealthy_test_host_blocks_a_switch_to_test_but_not_to_prod(s):
    s.http.get_results["https://rider-agent-test.ordelo.app/docs"] = 503
    plan = await s.board.plan(["telegram_rider"], "test")
    assert plan.rows[0]["result"] == "test_host_unhealthy" and plan.rows[0]["health"] == "down"
    outcome = await s.board.apply(["telegram_rider"], "test", plan_id=plan.id, actor="a")
    assert outcome.summary["failed"] == ["telegram_rider"] and not s.audit.rows
    s.assert_no_writes()


async def test_a_service_without_a_prod_address_is_target_unconfigured():
    s = Scenario()
    wren = s.env.services["wren_agent"]
    unconfigured = Service(wren.kind, {**wren.values, "prod": None}, wren.health_path, wren.settings)
    adapters = {**s.runtime.adapters, "wren_agent": ConfigUrlAdapter(unconfigured, s.config, s.http)}
    env = replace(s.env, services={**s.env.services, "wren_agent": unconfigured})
    board = Switchboard(replace(s.runtime, adapters=adapters), env)
    s.config.values["WREN_APP_URL"] = wren.values["test"]
    plan = await board.plan(["wren_agent"], "prod")
    assert plan.rows[0]["result"] == "target_unconfigured"


async def test_a_config_value_changed_between_plan_and_write_is_rejected_by_compare_and_set(s):
    s.config.rejected.add("ORDELO_APP_URL")
    outcome = await apply(s, ["ordelo_api"], "test")
    assert outcome.rows[0]["result"] == "write_rejected" and s.config.values["ORDELO_APP_URL"] != s.env.services["ordelo_api"].values["test"]


async def test_at_most_one_restaurant_per_switch(s):
    with pytest.raises(TooManyRestaurants):
        await s.board.plan(["STRK", "CRDO"], "closed")
    s.assert_no_writes()


# --- the yaml and the builder ----------------------------------------------------------------


async def test_wren_is_a_test_service_with_the_same_hosts_as_elas():
    env = load_environments()
    wren, elas = env.services["wren_agent"], env.services["elas_agent"]
    assert (wren.values, wren.health_path) == (elas.values, elas.health_path)
    assert env.portal == "ordelo_stack" and "wren_agent" not in env.stack and not hasattr(env, "restaurants")


async def test_build_switchboard_needs_no_settings_and_no_network(monkeypatch):
    for module in ("aws_setting", "config"):
        monkeypatch.setitem(sys.modules, module, None)
    board = build_switchboard(FakeHttp())
    assert isinstance(board, Switchboard) and set(board.runtime.adapters) == set(load_environments().services)


async def test_observation_error_is_a_class_name_only(s):
    async def broken():
        raise RuntimeError("token=SECRET123")

    s.hooks["telegram_rider"].get_url = broken
    observed = await s.runtime.adapters["telegram_rider"].observe()
    assert observed == Observation(error="RuntimeError") and "SECRET123" not in repr(observed)
