"""Switch adapter contract and shared health checks."""

from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlsplit

from ..model import UNKNOWN, origin

TIMEOUT = 5.0


class HttpClient(Protocol):
    async def get(self, url: str, **kwargs: Any) -> Any: ...
    async def post(self, url: str, **kwargs: Any) -> Any: ...


class WebhookStore(Protocol):
    async def get_url(self) -> str | None: ...
    async def set_url(self, url: str) -> bool: ...


@dataclass(frozen=True)
class Observation:
    actual: str = UNKNOWN
    url: str | None = None
    since: str | None = None
    # An opaque comparison token for an ordelo_config conditional update.
    raw: str | None = field(default=None, repr=False)
    # Class name of the exception that made a read fail. Never its text: it can hold a URL or a token.
    error: str | None = None


@dataclass(frozen=True)
class Change:
    action: str
    destination: str | None = None


@dataclass(frozen=True)
class ResetTarget:
    """One cache reset a write needs. The switchboard runs these once, after every write."""

    key: str  # ordelo_config key holding the host to call
    path: str
    params: tuple[tuple[str, str], ...] = ()
    optional: bool = False  # skipped when the key has no value

    @property
    def identity(self) -> tuple[str, str, tuple[tuple[str, str], ...]]:
        return self.key, self.path, self.params


def reset_target(key: str, path: str, params: dict[str, str] | None = None, optional: bool = False) -> ResetTarget:
    return ResetTarget(key, path, tuple(sorted((params or {}).items())), optional)


@dataclass(frozen=True)
class Result:
    result: str
    detail: dict[str, Any] = field(default_factory=dict)
    # Resets to run after all writes, only when `result` is "ok".
    resets: tuple[ResetTarget, ...] = ()


async def health(http: HttpClient, url: str | None, path: str) -> str:
    base = origin(url)
    if not base:
        return UNKNOWN
    try:
        response = await http.get(base + path, timeout=TIMEOUT, follow_redirects=False)
        return "up" if 200 <= response.status_code < 300 else "down"
    except Exception:
        # Do not print client errors: request URLs can contain credentials.
        return "down"


class Adapter:
    health_path = "/healthz"

    async def observe(self) -> Observation:
        raise NotImplementedError

    async def read_actual(self) -> str:
        return (await self.observe()).actual

    async def plan(
        self, target: str, *, current: Observation | None = None, retry_reset: bool = False
    ) -> list[Change]:
        raise NotImplementedError

    async def apply(
        self, target: str, *, current: Observation | None = None, actor: str = "ordelo-env", retry_reset: bool = False
    ) -> Result:
        """Perform a change after the CLI has checked preconditions and obtained consent."""
        raise NotImplementedError


class UrlAdapter(Adapter):
    def __init__(self, values: dict[str, str | None], health_path: str):
        self.values = values
        self.health_path = health_path

    async def read_url(self) -> str | None:
        raise NotImplementedError

    @staticmethod
    def normalize(url: str) -> str:
        return url.rstrip("/")

    async def observe(self) -> Observation:
        try:
            raw = await self.read_url()
            if raw is None:
                return Observation()
            key = self.normalize(raw)
            for state, url in self.values.items():
                if url and self.normalize(url) == key:
                    return Observation(state, url, raw=raw)
            # Show only the origin of an unrecognized URL, never its path/query.
            return Observation(url=origin(raw), raw=raw)
        except Exception as exc:
            return Observation(error=type(exc).__name__)

    async def plan(
        self, target: str, *, current: Observation | None = None, retry_reset: bool = False
    ) -> list[Change]:
        current = current if current is not None else await self.observe()
        if current.actual == target:
            return []
        return [Change("switch", self.values[target])]

    async def set_url(self, url: str, *, current: Observation) -> bool:
        raise NotImplementedError

    async def apply(
        self, target: str, *, current: Observation | None = None, actor: str = "ordelo-env", retry_reset: bool = False
    ) -> Result:
        if current is None:
            current = await self.observe()
            if current.actual == UNKNOWN:
                return Result("unknown_actual_use_force")
        if current.actual == target:
            return Result("unchanged")
        url = self.values[target]
        if url is None:
            return Result("target_unconfigured")
        if not await self.set_url(url, current=current):
            return Result("write_rejected")
        return Result("ok")


def hostname(url: str | None) -> str | None:
    base = origin(url)
    return urlsplit(base).netloc if base else None
