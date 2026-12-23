import io
import json

import pytest
from env_fakes import Scenario

from ordelo_env.cli import parser, run
from ordelo_env.model import UnknownTarget, load_environments

pytestmark = pytest.mark.asyncio


class CliScenario(Scenario):
    async def cli(self, argv, *, reply=None, json_output=True):
        def confirm():
            if reply is None:
                pytest.fail("unexpected confirmation prompt")
            return reply

        out, err = io.StringIO(), io.StringIO()
        args = parser().parse_args([*argv.split(), *(["--json"] if json_output else [])])
        code = await run(args, self.board, output=out, error=err, confirm=confirm, actor="test-operator")
        return code, json.loads(out.getvalue()) if json_output else out.getvalue(), err.getvalue()


@pytest.fixture
def s():
    return CliScenario()


async def test_stale_yaml_restaurants_are_rejected(tmp_path):
    path = tmp_path / 'environments.yaml'
    path.write_text('services: {}\nportal: x\nrestaurants:\n  STRK:\n    kind: restaurant\n    rest_ref: STRK\n')
    with pytest.raises(ValueError, match='restaurants come from the database'):
        load_environments(path)


async def test_status_reads_independent_mixed_state_and_shows_drift(s):
    await s.audit.append({"target_kind": "service", "name": "telegram_rider", "to_value": "prod", "result": "ok"})
    s.hooks["telegram_rider"].url = s.env.services["telegram_rider"].values["test"]
    s.hooks["ordelo-backend"].url = ""
    s.http.get_results["https://rider-agent-test.ordelo.app/docs"] = TimeoutError()
    code, output, _ = await s.cli("status")
    rows = {row["name"]: row for row in output}
    assert code == 0
    assert set(rows) == set(s.env.services) | set(s.mode.values)
    assert rows["telegram_rider"] == {
        "name": "telegram_rider", "kind": "service", "actual": "test", "expected": "prod",
        "since": "audit-time-1", "host": "rider-agent-test.ordelo.app", "health": "down",
        "drift": True, "mode_since": None, "audit": "ok", "error": None,
    }
    assert rows["telegram_rest_admin"]["actual"] == "prod"
    assert rows["STRK"]["mode_since"] == "db-mode-time"
    assert rows["ordelo-backend"]["actual"] == rows["ordelo-backend"]["health"] == "unknown"
    assert all(kwargs["timeout"] == 5 for _, kwargs in s.http.gets)
    # ELAS moved to its Fly app on 21 Dec 2026; WREN shares that host, and one probe serves both.
    probed = [url for url, _ in s.http.gets]
    assert probed.count("https://elas-agent.fly.dev/docs") == 1
    assert "https://restaurant.ordelo.app/restaurant/elas" in probed
    assert all(hook.reads == 1 for hook in s.hooks.values())
    assert len(s.audit.rows) == 1
    s.assert_no_writes()


async def test_status_flags_manual_unknown_url_as_drift_without_probing_it(s):
    await s.audit.append({"target_kind": "service", "name": "ordelo_api", "to_value": "prod", "result": "ok"})
    s.config.values["ORDELO_APP_URL"] = "https://manual.example/"
    _, rows, _ = await s.cli("status ordelo_api")
    assert rows[0]["actual"] == rows[0]["health"] == "unknown"
    assert rows[0]["host"] == "manual.example" and rows[0]["drift"] is True
    assert not s.http.gets
    assert len(s.audit.rows) == 1
    s.assert_no_writes()


async def test_plan_all_lists_services_only_and_is_read_only(s):
    code, output, _ = await s.cli("plan --to prod all")
    assert code == 0
    assert [row["name"] for row in output] == list(s.env.services)
    assert not s.mode.reads and not s.audit.rows and not s.mode.options_calls
    s.assert_no_writes()


async def test_plan_telegram_alias_text_and_no_writes(s):
    code, out, err = await s.cli("plan --to test telegram", json_output=False)
    assert code == 0 and not err
    assert "telegram_rider" in out and "telegram_rest_admin" in out and "switch" in out
    assert all(name not in out for name in ("ordelo_api", "STRK", "ordelo-backend"))
    assert not s.audit.rows
    s.assert_no_writes()


async def test_ordelo_api_switch_is_isolated_and_repeat_is_noop(s):
    code, out, err = await s.cli("apply --to test ordelo_api")
    assert code == 0 and not err
    assert out["summary"] == {"done": ["ordelo_api"], "failed": [], "skipped": []}
    assert s.config.writes == [("ORDELO_APP_URL", "https://rider-agent.ordelo.app", "https://rider-agent-test.ordelo.app")]
    # Read for the plan shown, read again by apply's own plan, then the reset target after the write.
    assert s.config.reads == ["ORDELO_APP_URL", "ORDELO_APP_URL", "RESTAURANT_MENU_APP_URL"] and not s.mode.reads
    assert s.http.posts == [("https://restaurant.ordelo.app/api/reset-config-cache",
                             {"params": {}, "timeout": 5, "follow_redirects": False})]
    assert all(not hook.reads and not hook.writes for hook in s.hooks.values())
    # The ok row is written at once, before the resets; their result is in the printed row.
    assert s.audit.rows == [{
        "actor": "test-operator", "target_kind": "service", "name": "ordelo_api", "from_value": "prod",
        "to_value": "test", "result": "ok", "detail": {}, "at": "audit-time-1",
    }]
    assert out["changes"][0]["detail"] == {"resets": [{
        "key": "RESTAURANT_MENU_APP_URL", "path": "/api/reset-config-cache", "params": {},
        "host": "https://restaurant.ordelo.app", "http_status": 200, "result": "ok",
    }]}
    code, out, _ = await s.cli("apply --to test ordelo_api")
    assert code == 0 and out["changes"][0]["result"] == "unchanged"
    # Two health probes (the plan shown, and apply's own plan) and one write.
    assert len(s.audit.rows) == len(s.config.writes) == 1 and len(s.http.gets) == 2


async def test_unknown_actual_requires_force(s):
    s.config.values["ORDELO_APP_URL"] = "https://manual.example/"
    code, out, _ = await s.cli("apply --to test ordelo_api")
    assert code == 1 and out["changes"][0]["result"] == "unknown_actual_use_force"
    assert not s.audit.rows and not s.http.gets
    s.assert_no_writes()
    code, out, _ = await s.cli("apply --to test ordelo_api --force")
    assert code == 0 and out["changes"][0]["result"] == "ok"
    assert s.audit.rows[-1]["from_value"] == "unknown"
    assert s.config.writes[0][1] == "https://manual.example/"


@pytest.mark.parametrize("unhealthy", [301, 503, TimeoutError()])
async def test_unhealthy_test_host_is_refused_before_any_write(s, unhealthy):
    s.http.get_results["https://rider-agent-test.ordelo.app/docs"] = unhealthy
    code, out, _ = await s.cli("apply --to test ordelo-backend --force")
    assert code == 1 and out["changes"][0]["result"] == "test_host_unhealthy"
    assert not s.audit.rows
    s.assert_no_writes()


async def test_multiple_changes_need_confirmation_and_decline_writes_nothing(s):
    code, out, err = await s.cli("apply --to test telegram", reply="no")
    assert code == 1 and "Apply these changes?" in err
    assert out["summary"]["skipped"] == ["telegram_rider", "telegram_rest_admin"]
    assert not s.audit.rows
    s.assert_no_writes()
    code, out, err = await s.cli("apply --to test telegram", reply="yes")
    assert code == 0 and "Apply these changes?" in err
    assert out["summary"]["done"] == ["telegram_rider", "telegram_rest_admin"]
    assert len(s.audit.rows) == 2


async def test_partial_failure_yes_skips_confirmation_and_other_writes_continue(s):
    s.hooks["telegram_rider"].fail = True
    s.config.values["WREN_APP_URL"] = s.env.services["wren_agent"].values["test"]
    code, out, err = await s.cli("apply --to test telegram ordelo_api wren_agent --yes")
    assert code == 1 and not err
    assert out["summary"] == {
        "done": ["telegram_rest_admin", "ordelo_api"], "failed": ["telegram_rider"], "skipped": ["wren_agent"],
    }
    assert len(s.hooks["telegram_rest_admin"].writes) == 1
    assert [row["result"] for row in s.audit.rows] == ["apply_error", "ok", "ok"]
    assert s.audit.rows[0]["detail"] == {"reason": "RuntimeError"}


async def test_apply_all_never_reads_or_switches_restaurant(s):
    code, out, _ = await s.cli("apply --to test all --yes")
    assert code == 0
    assert {row["name"] for row in out["changes"]} == set(s.env.services)
    assert not s.mode.reads and not s.mode.calls and not s.mode.options_calls
    # Resets run once each: the same frontend and backend resets are shared by several services.
    assert len(s.http.posts) == 5
    assert all(row["target_kind"] == "service" for row in s.audit.rows)


@pytest.mark.parametrize("argv", ["apply --to prod STRK", "plan --to test STRK CRDO", "plan --to test STRK STRK",
                                   "plan --to closed all", "status not_known"])
async def test_validation_rejects_wrong_kind_or_multiple_restaurants(s, argv):
    args = parser().parse_args(argv.split())
    with pytest.raises(ValueError):
        await s.board.resolve(args.names, to=getattr(args, "to", None), for_status=args.command == "status")
    s.assert_no_writes()


async def test_restaurant_leaving_and_entering_test_reports_resets(s):
    # A ref-specific agent is reset only when its URL row exists.
    s.config.values["STRK_APP_URL"] = "https://crdo-agent.example/"
    code, plan, _ = await s.cli("plan --to closed STRK")
    assert code == 0 and plan[0]["changes"] == ["set_mode_and_reset_caches"]
    assert not s.audit.rows
    s.assert_no_writes()
    for target in ("closed", "test"):
        code, out, _ = await s.cli(f"apply --to {target} STRK")
        assert code == 0 and out["changes"][0]["result"] == "ok"
        assert s.mode.calls[-1] == ("STRK", target, "test-operator")
        assert s.audit.rows[-1]["target_kind"] == "restaurant"
        resets = out["changes"][0]["detail"]["resets"]
        assert [reset["http_status"] for reset in resets] == [200, 200, 200]
        assert s.http.posts[-3:] == [
            ("https://rider-agent.ordelo.app/internal/cache/reset",
             {"params": {"rest_ref": "STRK"}, "timeout": 5, "follow_redirects": False}),
            ("https://crdo-agent.example/internal/cache/reset",
             {"params": {"scope": "restaurant_master"}, "timeout": 5, "follow_redirects": False}),
            ("https://restaurant.ordelo.app/api/reset-config-cache",
             {"params": {}, "timeout": 5, "follow_redirects": False}),
        ]
    code, out, _ = await s.cli("apply --to test STRK")
    assert code == 0 and out["changes"][0]["result"] == "unchanged"
    assert len(s.mode.calls) == len(s.audit.rows) == 2 and len(s.http.posts) == 6
    code, out, _ = await s.cli("status STRK")
    assert out[0]["since"] == "audit-time-2" and out[0]["drift"] is False


@pytest.mark.parametrize("result", ["no_members", "not_found", "bad_mode", "no_regular_city", "bad_riders", "same_mode"])
async def test_every_non_ok_rpc_result_is_audited_without_resets(s, result):
    s.mode.response = result
    code, out, _ = await s.cli("apply --to live STRK")
    expected = "unchanged" if result == "same_mode" else result
    assert code == (0 if result == "same_mode" else 1)
    assert out["changes"][0]["result"] == s.audit.rows[0]["result"] == expected
    assert out["changes"][0]["detail"]["mode_result"] == result
    assert not s.http.posts


async def test_committed_switch_with_reset_failure_can_retry_without_mode_write(s):
    s.http.post_results["https://rider-agent.ordelo.app/internal/cache/reset"] = 503
    code, out, _ = await s.cli("apply --to closed STRK")
    assert code == 1 and s.mode.values["STRK"] == "closed"
    # The switch is audited as ok at once; the failed resets add a second, reset_failed row.
    assert [row["result"] for row in s.audit.rows] == ["ok", "reset_failed"]
    assert out["changes"][0]["result"] == "reset_failed"
    resets = out["changes"][0]["detail"]["resets"]
    assert [row["result"] for row in resets] == ["failed", "skipped", "ok"]
    assert resets[0]["http_status"] == 503
    _, plan, _ = await s.cli("plan --to closed STRK")
    assert plan[0]["changes"] == ["retry_cache_resets"] and len(s.http.posts) == 2
    # An intervening refused switch must not erase the pending retry.
    s.mode.response = "no_members"
    await s.cli("apply --to live STRK")
    s.http.post_results.clear()
    code, out, _ = await s.cli("apply --to closed STRK")
    assert code == 0 and out["changes"][0]["detail"]["retry"] is True
    assert len(s.mode.calls) == 2 and len(s.http.posts) == 4 and len(s.audit.rows) == 4
    assert s.audit.rows[-1]["result"] == "ok"
    _, out, _ = await s.cli("apply --to closed STRK")
    assert out["changes"][0]["result"] == "unchanged"
    assert len(s.mode.calls) == 2 and len(s.http.posts) == 4 and len(s.audit.rows) == 4


async def test_audit_unavailable_fails_closed_and_append_failure_is_reported(s):
    s.audit.reads_fail = True
    code, out, _ = await s.cli("apply --to test ordelo_api")
    assert code == 1 and out["changes"][0]["result"] == "audit_unavailable"
    s.assert_no_writes()
    s.audit.reads_fail = False
    s.audit.writes_fail = True
    code, out, _ = await s.cli("apply --to test ordelo_api")
    assert code == 1 and out["changes"][0]["result"] == "audit_failed"
    assert out["changes"][0]["detail"]["apply_result"] == "ok" and len(s.config.writes) == 1


@pytest.mark.parametrize("name,key,expected_urls", [
    ("ordelo_wa_api", "ORDELO_WA_APP_URL", ["https://rider-agent.ordelo.app/internal/cache/reset"]),
    ("restaurant_frontend", "RESTAURANT_MENU_APP_URL", [
        "https://rider-agent.ordelo.app/internal/cache/reset",
        "https://restaurant-test.ordelo.app/api/reset-config-cache",
        # the restaurant apps cache the menu host for an hour (RESTAURANT_MENU only)
        "https://elas-agent.fly.dev/internal/cache/reset",
        "https://sfcs-agent.fly.dev/internal/cache/reset",
        "https://bnat-agent.fly.dev/internal/cache/reset",
    ]),
])
async def test_url_switch_resets_dependent_services_after_write(s, name, key, expected_urls):
    original_post = s.http.post

    async def post(url, **kwargs):
        assert s.config.values[key] == s.env.services[name].values["test"]
        return await original_post(url, **kwargs)

    s.http.post = post
    _, plan, _ = await s.cli(f"plan --to test {name}")
    assert plan[0]["changes"] == ["switch", "reset_caches"]
    s.assert_no_writes()
    code, result, _ = await s.cli(f"apply --to test {name}")
    assert code == 0 and result["changes"][0]["result"] == "ok"
    assert [url for url, _ in s.http.posts] == expected_urls


async def test_service_reset_failure_retries_without_rewriting_url(s):
    url = "https://restaurant.ordelo.app/api/reset-config-cache"
    s.http.post_results[url] = 503
    code, result, _ = await s.cli("apply --to test ordelo_api")
    assert code == 1 and result["changes"][0]["result"] == "reset_failed"
    assert s.config.values["ORDELO_APP_URL"] == s.env.services["ordelo_api"].values["test"]
    _, plan, _ = await s.cli("plan --to test ordelo_api")
    assert plan[0]["changes"] == ["retry_cache_resets"]
    s.http.post_results.clear()
    code, result, _ = await s.cli("apply --to test ordelo_api")
    assert code == 0 and result["changes"][0]["detail"]["retry"] is True
    assert len(s.config.writes) == 1 and len(s.http.posts) == 2
    _, result, _ = await s.cli("apply --to test ordelo_api")
    assert result["changes"][0]["result"] == "unchanged"
    assert len(s.http.posts) == 2


async def test_a_plan_that_changed_between_showing_and_applying_prints_the_new_plan(s):
    """The CLI hands apply the id of the plan it showed; a change in between writes nothing."""
    original = s.board.plan

    async def plan_then_change(*args, **kwargs):
        shown = await original(*args, **kwargs)
        s.config.values["ORDELO_APP_URL"] = "https://manual.example/"
        return shown

    s.board.plan = plan_then_change
    code, out, err = await s.cli("apply --to test ordelo_api --yes")
    assert code == 1 and out["result"] == "plan_changed" and "Nothing was written" in err
    assert out["changes"][0]["result"] == "unknown_actual_use_force"
    assert not s.audit.rows
    s.assert_no_writes()


async def test_a_name_that_is_not_a_service_is_checked_against_the_database_list(s):
    code, out, _ = await s.cli("plan --to live elas")
    assert code == 0 and out[0]["name"] == "ELAS" and s.mode.options_calls == 1
    with pytest.raises(UnknownTarget, match="unknown target: nope"):
        await s.cli("plan --to live nope")


async def test_no_alias_can_route_the_shared_elas_number_to_the_laptop():
    """ELAS shares port 3101 with the peer and BNAT, and its number is live: it is always named on its own."""
    env = load_environments()
    assert all(not {"elas_agent", "elas_waba"} & set(targets) for targets in env.aliases.values())
    assert env.stack == env.aliases["ordelo_stack"]
