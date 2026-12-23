"""Read and set a single Telegram Bot API webhook, without registering other bots."""

import asyncio
import logging
import os
from collections.abc import Callable
from typing import Any

from ..model import Service
from . import HttpClient, Observation, UrlAdapter, WebhookStore


def _without_bot_urls(record: logging.LogRecord) -> bool:
    return "api.telegram.org" not in record.getMessage()


# Telegram puts the bot token in the URL, and httpx logs every URL at INFO. The web app runs at INFO, so drop those lines.
logging.getLogger("httpx").addFilter(_without_bot_urls)


def _settings() -> dict[str, Any]:
    from aws_setting import agent_env

    return agent_env


class TelegramClient:
    def __init__(self, bot_key: str, http: HttpClient, settings: Callable = _settings):
        self.bot_key = bot_key
        self.http = http
        self.settings = settings

    async def _credentials(self, setting: str) -> str:
        key = f"tgram_{self.bot_key}_{setting}"
        env = await asyncio.to_thread(self.settings)
        value = env.get(key) or os.environ.get(key.upper())
        if not value:
            raise ValueError(f"missing {key}")
        return value

    async def _url(self, method: str) -> str:
        token = await self._credentials("bot_token")
        return f"https://api.telegram.org/bot{token}/{method}"

    async def get_url(self) -> str | None:
        response = await self.http.get(await self._url("getWebhookInfo"), timeout=10)
        response.raise_for_status()
        payload = response.json()
        if payload["ok"] is not True:
            raise RuntimeError("getWebhookInfo rejected")
        return payload["result"]["url"]

    async def set_url(self, url: str) -> bool:
        # Both current dispatchers consume messages and callback queries. Send
        # this explicitly so a previous webhook's filter cannot drop button taps.
        response = await self.http.post(
            await self._url("setWebhook"), timeout=10,
            json={
                "url": url,
                "secret_token": await self._credentials("webhook_secret"),
                "allowed_updates": ["message", "callback_query"],
            },
        )
        response.raise_for_status()
        payload = response.json()
        return payload["ok"] is True and payload["result"] is True


class TelegramAdapter(UrlAdapter):
    @staticmethod
    def normalize(url: str) -> str:
        # These are exact POST routes, not host-only URLs.
        return url

    def __init__(self, service: Service, client: WebhookStore):
        super().__init__(service.values, service.health_path)
        self.client = client

    async def read_url(self) -> str | None:
        return await self.client.get_url()

    async def set_url(self, url: str, *, current: Observation) -> bool:
        return await self.client.set_url(url)
