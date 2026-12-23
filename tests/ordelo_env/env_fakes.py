"""Fakes for the switching module: every adapter seam, the audit and the restaurant list."""

from dataclasses import dataclass, field

from ordelo_env.adapters import Result
from ordelo_env.adapters.ordelo_config_url import ConfigUrlAdapter
from ordelo_env.adapters.telegram_webhook import TelegramAdapter
from ordelo_env.adapters.waba_webhook import WabaAdapter
from ordelo_env.cli import Runtime
from ordelo_env.model import load_environments
from ordelo_env.switchboard import Switchboard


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
    """The restaurant seam: modes, set_mode and the `restaurant_mode_options` list."""

    values: dict
    reads: list = field(default_factory=list)
    calls: list = field(default_factory=list)
    response: str = "ok"
    options_calls: int = 0
    options_error: Exception | None = None

    async def read_mode(self, ref):
        self.reads.append(ref)
        return self.values[ref], "db-mode-time"

    async def set_mode(self, ref, mode, actor):
        self.calls.append((ref, mode, actor))
        if self.response == "ok":
            self.values[ref] = mode
        return Result(self.response)

    async def options(self):
        self.options_calls += 1
        if self.options_error:
            raise self.options_error
        return [
            {"rest_ref": ref, "rest_name": ref.title(), "mode": mode, "test_blocked": [], "live_blocked": []}
            for ref, mode in self.values.items()
        ]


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
    """Every service on prod, six restaurants, all through the real adapters and the real YAML."""

    def __init__(self, **board_options):
        self.env = load_environments()
        self.http, self.audit = FakeHttp(), FakeAudit()
        self.hooks = {}
        self.config = FakeConfig({
            spec.settings["config_key"]: spec.values["prod"] or spec.values["test"]
            for spec in self.env.services.values() if spec.kind == "ordelo_config_url"
        })
        self.mode = FakeMode({
            "STRK": "test", "CRDO": "test", "CHAI": "live", "CRMS": "live", "BNAT": "test", "INDI": "closed",
            "ELAS": "live", "CHKS": "live",
        })
        adapters = {}
        for name, spec in self.env.services.items():
            if spec.kind == "ordelo_config_url":
                adapters[name] = ConfigUrlAdapter(spec, self.config, self.http)
            else:
                hook = self.hooks[name] = FakeWebhook(spec.values["prod"])
                cls = WabaAdapter if spec.kind == "waba_webhook" else TelegramAdapter
                adapters[name] = cls(spec, hook)
        self.runtime = Runtime(adapters, self.audit, self.http, self.mode, self.config)
        self.board = Switchboard(self.runtime, self.env, **board_options)

    def assert_no_writes(self):
        assert not self.config.writes and not self.mode.calls and not self.http.posts
        assert all(not hook.writes for hook in self.hooks.values())
