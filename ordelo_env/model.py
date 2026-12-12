"""Non-secret service destinations and restaurant rider profiles."""

from dataclasses import dataclass
from pathlib import Path
from typing import NotRequired, TypedDict
from urllib.parse import urlsplit

UNKNOWN = "unknown"
SERVICE_STATES = ("test", "prod")
RESTAURANT_STATES = ("live", "test", "closed")
DEFAULT_FILE = Path(__file__).resolve().parent.parent / "config" / "environments.yaml"


class Rider(TypedDict):
    rider_id: str
    vehicle_type: NotRequired[str]


def origin(url: str | None) -> str | None:
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        return f"{parsed.scheme}://{parsed.netloc}"
    except ValueError:
        return None


@dataclass(frozen=True)
class Service:
    kind: str
    values: dict[str, str | None]
    health_path: str
    settings: dict[str, str]


@dataclass(frozen=True)
class Restaurant:
    rest_ref: str
    riders: tuple[Rider, ...]


@dataclass(frozen=True)
class Environments:
    services: dict[str, Service]
    restaurants: dict[str, Restaurant]
    aliases: dict[str, list[str]]

    def select(self, names: list[str], *, for_status: bool = False) -> list[str]:
        if not names:
            return [*self.services, *self.restaurants] if for_status else []
        selected: list[str] = []
        for supplied in names:
            name = supplied.upper() if supplied.upper() in self.restaurants else supplied.lower()
            if name == "all":
                selected.extend(self.services)
            elif name in self.aliases:
                selected.extend(self.aliases[name])
            elif name in self.services or name in self.restaurants:
                selected.append(name)
            else:
                raise ValueError(f"unknown target: {supplied}")
        restaurants = [name for name in selected if name in self.restaurants]
        if not for_status and len(restaurants) > 1:
            raise ValueError("name at most one restaurant per command")
        return list(dict.fromkeys(selected))


def load_environments(path: Path = DEFAULT_FILE) -> Environments:
    import yaml

    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    settings_for = {
        "ordelo_config_url": ("config_key",),
        "waba_webhook": ("account_id_setting", "phone_id_setting", "app_id_setting"),
        "telegram_webhook": ("bot_key",),
    }
    services = {}
    for name, row in document["services"].items():
        values = {state: row[state] for state in SERVICE_STATES}
        if any(value is not None and not origin(value) for value in values.values()):
            raise ValueError(f"{name}: invalid destination URL")
        if values["test"] and values["prod"] and values["test"].rstrip("/") == values["prod"].rstrip("/"):
            raise ValueError(f"{name}: test and prod destinations must differ")
        health_path = row.get("health_path", "/healthz")
        if not health_path.startswith("/") or health_path.startswith("//"):
            raise ValueError(f"{name}: health_path must be a path on the destination")
        kind = row["kind"]
        services[name] = Service(kind, values, health_path, {key: row[key] for key in settings_for[kind]})
    restaurants = {}
    for name, row in document["restaurants"].items():
        if row["kind"] != "restaurant" or row["rest_ref"] != name:
            raise ValueError(f"{name}: restaurant entry must match rest_ref")
        restaurants[name] = Restaurant(row["rest_ref"], tuple(row["riders"]))
    aliases = document.get("aliases", {})
    for name, targets in aliases.items():
        if name in services or name == "all" or not targets or any(target not in services for target in targets):
            raise ValueError(f"{name}: aliases may only name services")
    return Environments(services, restaurants, aliases)
