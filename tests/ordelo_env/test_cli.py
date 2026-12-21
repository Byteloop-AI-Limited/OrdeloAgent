import io
import json
from dataclasses import dataclass, field

import pytest

from ordelo_env.adapters import Result
from ordelo_env.adapters.ordelo_config_url import ConfigUrlAdapter
from ordelo_env.adapters.restaurant import RestaurantAdapter
from ordelo_env.adapters.telegram_webhook import TelegramAdapter
from ordelo_env.adapters.waba_webhook import WabaAdapter
from ordelo_env.cli import Runtime, parser, run, select_names
from ordelo_env.model import load_environments

pytestmark = pytest.mark.asyncio


@dataclass
class FakeResponse:
    status_code: int = 200


@dataclass
class FakeHttp:
    get_results: dict = field(default_factory=dict)
    post_results: dict = field(default_factory=dict)
    gets: list = field(default_factory=list)
    posts: list = field(default_factory=list)

    @staticmethod
    def response(results, url):
        result = results.get(url, 200)
        if isinstance(result, Exception):
            raise result
        return FakeResponse(result)

    async def get(self, url, **kw):
        self.gets.append((url, kw))
        return self.response(self.get_results, url)

    async def post(self, url, **kw):
        self.posts.append((url, kw))
        return self.response(self.post_results, url)


@dataclass
class FakeConfig:
    values: dict
    reads: list = field(default_factory=list)
    writes: list = field(default_factory=list)
    rejected: set = field(default_factory=set)

    async def read_url(self, key):
        self.reads.append(key)
        return self.values.get(key)

    async def replace_url(self, key, old, new):
        self.writes.append((key, old, new))
        if key in self.rejected or self.values.get(key) != old:
            return False
        self.values[key] = new
        return True


@dataclass
class FakeWebhook:
    url: str
    reads: int = 0
    writes: list = field(default_factory=list)
    fail: bool = False

    async def get_url(self):
        self.reads += 1
        return self.url

    async def set_url(self, url):
        self.writes.append(url)
        if self.fail:
            raise RuntimeError("sensitive client message")
        self.url = url
        return True


@dataclass
class FakeMode:
    values: dict
    reads: list = field(default_factory=list)
    calls: list = field(default_factory=list)
    response: str = "ok"

    async def read_mode(self, ref):
        self.reads.append(ref)
        return self.values[ref], "db-mode-time"

    async def set_mode(self, ref, mode, actor):
        self.calls.append((ref, mode, actor))
        if self.response == "ok":
            self.values[ref] = mode
        return Result(self.response)


@dataclass
class FakeAudit:
    rows: list = field(default_factory=list)
    reads_fail: bool = False
    writes_fail: bool = False

    async def latest(self, kind, name, *, committed_only=False):
        if self.reads_fail:
            raise RuntimeError("audit down")
        return next((
            row for row in reversed(self.rows) if row["target_kind"] == kind and row["name"] == name
            and (not committed_only or row["result"] in ("ok", "reset_failed"))
        ), None)

    async def append(self, row):
        if self.writes_fail:
            raise RuntimeError("audit insert failed")
        self.rows.append({**row, "at": f"audit-time-{len(self.rows) + 1}"})


class Scenario:
    def __init__(self):
        self.env = load_environments()
        self.http, self.audit = FakeHttp(), FakeAudit()
        self.hooks = {}
        self.config = FakeConfig({
            spec.settings["config_key"]: spec.values["prod"] or spec.values["test"]
            for spec in self.env.services.values() if spec.kind == "ordelo_config_url"
        })
        self.mode = FakeMode({"STRK": "test", "CRDO": "test", "CHAI": "live", "CRMS": "live", "BNAT": "test", "INDI": "closed"})
        adapters = {}
        for name, spec in self.env.services.items():
            if spec.kind == "ordelo_config_url":
                adapters[name] = ConfigUrlAdapter(spec, self.config, self.http)
            else:
                hook = self.hooks[name] = FakeWebhook(spec.values["prod"])
                cls = WabaAdapter if spec.kind == "waba_webhook" else TelegramAdapter
                adapters[name] = cls(spec, hook)
        for name, restaurant in self.env.restaurants.items():
            adapters[name] = RestaurantAdapter(restaurant, self.mode, self.config, self.http)
        self.runtime = Runtime(adapters, self.audit, self.http, "test-operator")

    async def cli(self, argv, *, reply=None, json_output=True):
        def confirm():
            if reply is None:
                pytest.fail("unexpected confirmation prompt")
            return reply

        out, err = io.StringIO(), io.StringIO()
        args = parser().parse_args([*argv.split(), *(["--json"] if json_output else [])])
        code = await run(args, select_names(args, self.env), self.runtime, output=out, error=err, confirm=confirm)
        return code, json.loads(out.getvalue()) if json_output else out.getvalue(), err.getvalue()

    def assert_no_writes(self):
        assert not self.config.writes and not self.mode.calls and not self.http.posts
        assert all(not hook.writes for hook in self.hooks.values())


@pytest.fixture
def s():
    return Scenario()


async def test_stale_yaml_riders_are_rejected(tmp_path):
    path = tmp_path / 'environments.yaml'
    path.write_text('services: {}\nrestaurants:\n  STRK:\n    kind: restaurant\n    rest_ref: STRK\n    riders: []\n')
    with pytest.raises(ValueError, match='riders belong in ordelo_config.test_riders'):
        load_environments(path)


async def test_status_reads_independent_mixed_state_and_shows_drift(s):
    await s.audit.append({"target_kind": "service", "name": "telegram_rider", "to_value": "prod", "result": "ok"})
    s.hooks["telegram_rider"].url = s.env.services["telegram_rider"].values["test"]
    s.hooks["ordelo-backend"].url = ""
    s.http.get_results["https://rider-agent-test.ordelo.app/docs"] = TimeoutError()
    code, output, _ = await s.cli("status")
    rows = {row["name"]: row for row in output}
    assert code == 0
    assert set(rows) == set(s.env.services) | set(s.env.restaurants)
    assert rows["telegram_rider"] == {
        "name": "telegram_rider", "kind": "service", "actual": "test", "expected": "prod",
        "since": "audit-time-1", "host": "rider-agent-test.ordelo.app", "health": "down",
        "drift": True, "mode_since": None, "audit": "ok",
    }
    assert rows["telegram_rest_admin"]["actual"] == "prod"
    assert rows["STRK"]["mode_since"] == "db-mode-time"
    assert rows["ordelo-backend"]["actual"] == rows["ordelo-backend"]["health"] == "unknown"
    assert all(kwargs["timeout"] == 5 for _, kwargs in s.http.gets)
    assert "https://elas-agg.ordelo.app/docs" in [url for url, _ in s.http.gets]
    assert "https://restaurant.ordelo.app/restaurant/elas" in [url for url, _ in s.http.gets]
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
    wren = next(row for row in output if row["name"] == "wren_agent")
    assert wren["result"] == "target_unconfigured"
    assert not s.mode.reads and not s.audit.rows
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
    assert s.config.reads == ["ORDELO_APP_URL", "RESTAURANT_MENU_APP_URL"] and not s.mode.reads
    assert s.http.posts == [("https://restaurant.ordelo.app/api/reset-config-cache",
                             {"params": {}, "timeout": 5, "follow_redirects": False})]
    assert all(not hook.reads and not hook.writes for hook in s.hooks.values())
    assert s.audit.rows == [{
        "actor": "test-operator", "target_kind": "service", "name": "ordelo_api", "from_value": "prod",
        "to_value": "test", "result": "ok", "detail": {"resets": [{
            "key": "RESTAURANT_MENU_APP_URL", "path": "/api/reset-config-cache", "params": {},
            "host": "https://restaurant.ordelo.app", "http_status": 200, "result": "ok",
        }]}, "at": "audit-time-1",
    }]
    code, out, _ = await s.cli("apply --to test ordelo_api")
    assert code == 0 and out["changes"][0]["result"] == "unchanged"
    assert len(s.audit.rows) == len(s.config.writes) == len(s.http.gets) == 1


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
    assert not s.mode.reads and not s.mode.calls
    assert len(s.http.posts) == 7  # + the menu-URL cache resets of ELAS, SFCS and BNAT
    assert all(row["target_kind"] == "service" for row in s.audit.rows)


@pytest.mark.parametrize("argv", ["apply --to prod STRK", "plan --to test STRK CRDO", "plan --to test STRK STRK",
                                   "plan --to closed all", "status not_known"])
async def test_validation_rejects_wrong_kind_or_multiple_restaurants(s, argv):
    with pytest.raises(ValueError):
        select_names(parser().parse_args(argv.split()), s.env)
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
    assert out["changes"][0]["result"] == s.audit.rows[-1]["result"] == "reset_failed"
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
    assert len(s.mode.calls) == 2 and len(s.http.posts) == 4 and len(s.audit.rows) == 3
    _, out, _ = await s.cli("apply --to closed STRK")
    assert out["changes"][0]["result"] == "unchanged"
    assert len(s.mode.calls) == 2 and len(s.http.posts) == 4 and len(s.audit.rows) == 3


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


def test_no_alias_can_route_the_shared_elas_number_to_the_laptop(s):
    """ELAS shares port 3101 with the peer and BNAT, and its number is live: it is always named on its own."""
    assert all(not {"elas_agent", "elas_waba"} & set(targets) for targets in s.env.aliases.values())
    assert {"ELAS", "CHKS"} <= set(s.env.restaurants)
