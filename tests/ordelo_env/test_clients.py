import sys
from types import ModuleType, SimpleNamespace

import httpx
import pytest

from ordelo_env.adapters.ordelo_config_url import ConfigClient
from ordelo_env.adapters.restaurant import RestaurantClient
from ordelo_env.adapters.telegram_webhook import TelegramAdapter, TelegramClient
from ordelo_env.adapters.waba_webhook import WabaAdapter, WabaClient
from ordelo_env.cli import AuditClient, main
from ordelo_env.model import load_environments


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class FakeBotApi:
    def __init__(self, values):
        self.values = values
        self.calls = []

    async def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        token = url.split("/bot", 1)[1].split("/", 1)[0]
        return FakeResponse({"ok": True, "result": {"url": self.values[token]}})

    async def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        return FakeResponse({"ok": True, "result": True})


@pytest.mark.asyncio
async def test_telegram_get_webhook_info_and_set_use_the_individual_bot_secret():
    rider, admin = (load_environments().services[name] for name in ("telegram_rider", "telegram_rest_admin"))
    values = {"rider-token": rider.values["prod"], "admin-token": admin.values["test"]}
    http = FakeBotApi(values)
    settings = {
        "tgram_rider_bot_token": "rider-token", "tgram_rest_admin_bot_token": "admin-token",
        "tgram_rider_webhook_secret": "rider-secret", "tgram_rest_admin_webhook_secret": "admin-secret",
    }
    rider_adapter = TelegramAdapter(rider, TelegramClient("rider", http, lambda: settings))
    admin_adapter = TelegramAdapter(admin, TelegramClient("rest_admin", http, lambda: settings))
    assert await rider_adapter.read_actual() == "prod"
    assert await admin_adapter.read_actual() == "test"
    assert [c.destination for c in await rider_adapter.plan("test")] == [rider.values["test"]]
    assert all(method == "GET" for method, *_ in http.calls)
    assert (await rider_adapter.apply("test")).result == "ok"
    assert http.calls[-1] == ("POST", "https://api.telegram.org/botrider-token/setWebhook", {
        "timeout": 10, "json": {
            "url": rider.values["test"], "secret_token": "rider-secret", "allowed_updates": ["message", "callback_query"],
        },
    })
    assert http.calls[0][1].endswith("/botrider-token/getWebhookInfo")
    assert http.calls[1][1].endswith("/botadmin-token/getWebhookInfo")
    values["rider-token"] += "/"
    assert await rider_adapter.read_actual() == "unknown"


class FakeGraph:
    phone_id = "10"
    business_account_id = "20"

    def __init__(self, rows):
        self.rows = rows
        self.api = self
        self.reads = []
        self.writes = []

    def get_waba_subscribed_apps(self, account):
        self.reads.append(account)
        return {"data": self.rows}

    def override_waba_callback_url(self, **kwargs):
        self.writes.append(kwargs)
        return SimpleNamespace(success=True)


@pytest.mark.asyncio
async def test_waba_reads_only_the_named_app_override_and_writes_at_legacy_scope():
    service = load_environments().services["ordelo-backend"]
    graph = FakeGraph([
        {"whatsapp_business_api_data": {"id": "other"}, "override_callback_uri": service.values["test"]},
        {"whatsapp_business_api_data": {"id": "30"}, "override_callback_uri": service.values["prod"]},
    ])
    env = {
        "bloop_waa_phone_id": "10", "bloop_waa_account_id": "20", "bloop_waa_app_id": "30",
        "bloop_waa_verify_token": "verify-token",
    }
    adapter = WabaAdapter(service, WabaClient(service.settings, lambda: (env, graph)))
    assert await adapter.read_actual() == "prod"
    assert (await adapter.apply("test")).result == "ok"
    assert graph.writes == [{"callback_url": service.values["test"], "verify_token": "verify-token", "waba_id": "20"}]
    assert all(account == "20" for account in graph.reads)
    del graph.rows[1]["override_callback_uri"]
    assert await adapter.read_actual() == "unknown"
    assert (await adapter.apply("prod")).result == "unknown_actual_use_force"
    graph.phone_id = "999"
    assert await adapter.read_actual() == "unknown"
    assert len(graph.writes) == 1


class FakePostgrest:
    def __init__(self):
        self.calls = []
        self.data = None

    def __getattr__(self, method):
        def call(*args, **kwargs):
            self.calls.append((method, args, kwargs))
            return SimpleNamespace(data=self.data) if method == "execute" else self

        return call


@pytest.mark.asyncio
async def test_audit_is_service_client_table_crud_without_an_rpc():
    db = FakePostgrest()
    audit = AuditClient(lambda: db)
    db.data = [{"at": "time", "result": "reset_failed", "to_value": "closed"}]
    assert await audit.latest("restaurant", "STRK", committed_only=True) == db.data[0]
    assert db.calls == [
        ("table", ("ordelo_env_switch_log",), {}), ("select", ("at,to_value,result",), {}),
        ("eq", ("target_kind", "restaurant"), {}), ("eq", ("name", "STRK"), {}),
        ("in_", ("result", ["ok", "reset_failed"]), {}), ("order", ("id",), {"desc": True}),
        ("limit", (1,), {}), ("execute", (), {}),
    ]
    db.calls.clear()
    row = {"actor": "operator", "name": "STRK"}
    await audit.append(row)
    assert db.calls == [("table", ("ordelo_env_switch_log",), {}), ("insert", (row,), {}), ("execute", (), {})]


class FakeAuditTable:
    """Applies eq / in_ / order / limit in the order they are called, as PostgREST does."""

    def __init__(self, rows):
        self.rows = rows
        self.selected = rows

    def table(self, name):
        return self

    def select(self, columns):
        self.selected = list(self.rows)
        return self

    def eq(self, column, value):
        self.selected = [row for row in self.selected if row[column] == value]
        return self

    def in_(self, column, values):
        self.selected = [row for row in self.selected if row[column] in values]
        return self

    def order(self, column, desc=False):
        self.selected = sorted(self.selected, key=lambda row: row[column], reverse=desc)
        return self

    def limit(self, count):
        self.selected = self.selected[:count]
        return self

    def execute(self):
        return SimpleNamespace(data=self.selected)


@pytest.mark.asyncio
async def test_a_run_of_failed_attempts_cannot_hide_the_last_committed_audit_row():
    rows = [{"id": 1, "target_kind": "service", "name": "ordelo_api", "at": "t1", "to_value": "prod", "result": "ok"}]
    rows += [
        {"id": 2 + n, "target_kind": "service", "name": "ordelo_api", "at": f"t{2 + n}", "to_value": "test",
         "result": "write_rejected"} for n in range(5)
    ]
    audit = AuditClient(lambda: FakeAuditTable(rows))
    assert (await audit.latest("service", "ordelo_api"))["result"] == "write_rejected"
    committed = await audit.latest("service", "ordelo_api", committed_only=True)
    assert committed["to_value"] == "prod" and committed["at"] == "t1"
    assert await audit.latest("service", "other", committed_only=True) is None


@pytest.mark.asyncio
async def test_restaurant_options_calls_the_rpc_and_wants_a_list():
    db = FakePostgrest()
    db.data = [{"rest_ref": "STRK", "mode": "live"}]
    assert await RestaurantClient(lambda: db).options() == db.data
    assert db.calls == [("rpc", ("restaurant_mode_options", {}), {}), ("execute", (), {})]
    db.data = {"not": "a list"}
    with pytest.raises(ValueError):
        await RestaurantClient(lambda: db).options()


@pytest.mark.asyncio
async def test_config_replacement_compares_old_value_and_restaurant_uses_wrapper(monkeypatch):
    db = FakePostgrest()
    db.data = []
    config = ConfigClient(lambda: db)
    assert not await config.replace_url("ORDELO_APP_URL", "old", "new")
    assert db.calls == [
        ("table", ("ordelo_config",), {}), ("update", ({"config_value": "new"},), {}),
        ("eq", ("config_key", "ORDELO_APP_URL"), {}), ("eq", ("config_value", "old"), {}), ("execute", (), {}),
    ]
    calls = []

    async def set_mode(ref, mode, *, by):
        calls.append((ref, mode, by))
        return SimpleNamespace(result="ok", details={})

    fake_module = ModuleType("ordelo.restaurant_mode")
    fake_module.set_mode = set_mode
    monkeypatch.setitem(sys.modules, fake_module.__name__, fake_module)
    assert (await RestaurantClient(lambda: db).set_mode("STRK", "test", "operator")).result == "ok"
    assert calls == [("STRK", "test", "operator")]


@pytest.mark.parametrize("argv", [["--help"], ["plan", "--help"]])
def test_help_does_not_load_environment_or_network(monkeypatch, capsys, argv):
    monkeypatch.setitem(sys.modules, "aws_setting", None)
    monkeypatch.setitem(sys.modules, "config", None)
    monkeypatch.setitem(sys.modules, "httpx", None)
    monkeypatch.setitem(sys.modules, "yaml", None)
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 0
    assert "usage: ordelo-env" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_ordelo_agg_waba_uses_its_own_keys_and_the_single_subscription():
    service = load_environments().services["ordelo_agg_waba"]
    assert service.settings["secret_name"] == "restaurant-agents-env"
    assert "app_id_setting" not in service.settings
    graph = FakeGraph([{"whatsapp_business_api_data": {"id": "any"}, "override_callback_uri": service.values["test"]}])
    env = {"ordelo_wa_waa_phone_id": "10", "ordelo_wa_waa_account_id": "20", "ordelo_wa_waa_verify_token": "agg-verify"}
    adapter = WabaAdapter(service, WabaClient(service.settings, lambda: (env, graph)))
    assert await adapter.read_actual() == "test"
    assert (await adapter.apply("prod")).result == "ok"
    assert graph.writes == [{"callback_url": service.values["prod"], "verify_token": "agg-verify", "waba_id": "20"}]
    graph.rows.append({"whatsapp_business_api_data": {"id": "second"}, "override_callback_uri": service.values["prod"]})
    assert await adapter.read_actual() == "unknown"


def test_local_loop_alias_names_the_six_loop_services():
    env = load_environments()
    assert env.select(["local_loop"]) == [
        "ordelo_api", "restaurant_frontend", "ordelo_wa_api", "ordelo_agg_waba", "telegram_rider", "telegram_rest_admin",
    ]


async def test_the_bot_token_never_reaches_the_logs_when_the_app_logs_at_info(caplog):
    # httpx logs each request's full URL at INFO, and Telegram's URL holds the token.
    reply = httpx.Response(200, json={"ok": True, "result": {"url": "https://rider-agent.ordelo.app/x"}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _request: reply)) as http:
        client = TelegramClient("rider", http, lambda: {"tgram_rider_bot_token": "123:SECRET", "tgram_rider_webhook_secret": "s"})
        with caplog.at_level("INFO"):
            assert await client.get_url() == "https://rider-agent.ordelo.app/x"
            await http.get("https://other.example/seen")
    assert "SECRET" not in caplog.text
    assert "other.example/seen" in caplog.text  # other request lines are kept


async def test_waba_settings_are_loaded_once_per_client():
    service = load_environments().services["ordelo_agg_waba"]
    graph = FakeGraph([{"whatsapp_business_api_data": {"id": "any"}, "override_callback_uri": service.values["test"]}])
    env = {"ordelo_wa_waa_phone_id": "10", "ordelo_wa_waa_account_id": "20", "ordelo_wa_waa_verify_token": "v"}
    loads = []
    client = WabaClient(service.settings, lambda: loads.append(1) or (env, graph))
    await client.get_url()
    await client.get_url()
    assert loads == [1]
