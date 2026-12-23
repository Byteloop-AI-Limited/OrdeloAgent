"""A WhatsApp number's WABA alternate callback (one app subscription).

Read the app subscription's override_callback_uri, not a dashboard default or an
effective URL which can come from a different level of Meta's routing.
The write uses the same WABA/app scope as the deployment checker.

Default: the Bloop (rider/main) number, read from this repo's agent secret with
its existing client. A service with ``secret_name`` and ``token_setting`` reads
another number from that secret instead (``ordelo_agg_waba``: the Ordelo Agg
number in ``restaurant-agents-env``, as in restaurant-agents'
notebooks/update_callback_url.py). Without ``app_id_setting`` the WABA must have
exactly one app subscription.
"""

import asyncio
from collections.abc import Callable
from typing import Any

from ..model import Service
from . import Observation, UrlAdapter, WebhookStore


def _waba_settings() -> tuple[dict[str, Any], Any]:
    from aws_setting import agent_env
    from config.waba_setting import _sync_wa_client

    return agent_env, _sync_wa_client


def _secret_loader(settings: dict[str, str]) -> Callable[[], tuple[dict[str, Any], Any]]:
    def load() -> tuple[dict[str, Any], Any]:
        from pywa import WhatsApp as WhatsAppSync

        from aws_setting import get_agent_env

        env = get_agent_env(secret_name=settings["secret_name"])
        client = WhatsAppSync(
            token=str(env[settings["token_setting"]]),
            business_account_id=str(env[settings["account_id_setting"]]),
            phone_id=str(env[settings["phone_id_setting"]]),
        )
        return env, client

    return load


class WabaClient:
    def __init__(self, settings: dict[str, str], load: Callable | None = None):
        self.settings = settings
        self._loaded: tuple[dict[str, Any], Any] | None = None
        self.load = load or (_secret_loader(settings) if "secret_name" in settings else _waba_settings)

    def _subscription(self) -> tuple[Any, dict[str, Any], str, dict[str, Any]]:
        # Once per WabaClient (one command or web request): each load can read AWS and opens an HTTP client.
        if self._loaded is None:
            self._loaded = self.load()
        env, client = self._loaded
        account = str(env[self.settings["account_id_setting"]])
        phone = str(env[self.settings["phone_id_setting"]])
        if str(client.phone_id) != phone or str(client.business_account_id) != account:
            raise ValueError("WABA client does not match the configured phone/account")
        rows = client.api.get_waba_subscribed_apps(account)["data"]
        if "app_id_setting" in self.settings:
            app = str(env[self.settings["app_id_setting"]])
            matches = [row for row in rows if str(row["whatsapp_business_api_data"]["id"]) == app]
        else:
            matches = rows
        if len(matches) != 1:
            raise ValueError("configured WABA app subscription not found")
        return client, matches[0], account, env

    async def get_url(self) -> str | None:
        def read() -> str | None:
            _, subscription, _, _ = self._subscription()
            return subscription.get("override_callback_uri")

        return await asyncio.to_thread(read)

    async def set_url(self, url: str) -> bool:
        def write() -> bool:
            client, _, account, env = self._subscription()
            return client.override_waba_callback_url(
                callback_url=url, waba_id=account, verify_token=env[self.settings.get("verify_token_setting", "bloop_waa_verify_token")],
            ).success

        return await asyncio.to_thread(write)


class WabaAdapter(UrlAdapter):
    def __init__(self, service: Service, client: WebhookStore):
        super().__init__(service.values, service.health_path)
        self.client = client

    async def read_url(self) -> str | None:
        return await self.client.get_url()

    async def set_url(self, url: str, *, current: Observation) -> bool:
        return await self.client.set_url(url)
