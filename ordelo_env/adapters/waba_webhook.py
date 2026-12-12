"""The legacy Bloop phone's WABA alternate callback (one app subscription).

Read the named app's override_callback_uri, not a dashboard default or an
effective URL which can come from a different level of Meta's routing.
The write uses the same WABA/app scope as the deployment checker.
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


class WabaClient:
    def __init__(
        self, settings: dict[str, str], load: Callable = _waba_settings,
    ):
        self.settings = settings
        self.load = load

    def _subscription(self) -> tuple[Any, dict[str, Any], str, dict[str, Any]]:
        env, client = self.load()
        account = str(env[self.settings["account_id_setting"]])
        phone = str(env[self.settings["phone_id_setting"]])
        app = str(env[self.settings["app_id_setting"]])
        if str(client.phone_id) != phone or str(client.business_account_id) != account:
            raise ValueError("WABA client does not match the configured phone/account")
        rows = client.api.get_waba_subscribed_apps(account)["data"]
        matches = [row for row in rows if str(row["whatsapp_business_api_data"]["id"]) == app]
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
                callback_url=url, waba_id=account, verify_token=env["bloop_waa_verify_token"],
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
