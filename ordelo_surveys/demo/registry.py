"""
Guided demo registry: bot_key -> the adapter package, used by the operator CLI (ordelo_surveys/cli.py).
    . A demo file names its bot in "bot_key". This module maps that key to the adapter package, and loads the adapter's parts
      lazily: the pure parts (definition, render) need no config, so `--dry-run` works with no secrets; the router part imports
      the bot's modules (config) and is loaded only by the bot itself.
    . An adapter module part (definition.py) offers: validate_demo, REF_LABEL, START_HINT. Optional, with the rider's values as
      the CLI default: USAGE_HINT (what the refusal of --send and friends says is allowed), INVITE_SLUG_OK (False: --invite-slug
      is refused), MASK_REF (True: --report prints the ref masked, because it is a phone). Its render.py offers:
      storyboard(defn) and dry_run_header(defn, n_items).
    . rider -> ordelo_surveys/demo/rider/, rest_admin -> ordelo_surveys/demo/restaurant/. Both are ready. A bot_key with no
      package is DemoBotUnknown; ready(bot_key) is False for a key listed in PACKAGES but not in READY (none today).
  Classes/Functions:
    . KNOWN, ready, adapter_module, DemoBotUnknown
"""

from importlib import import_module
from types import ModuleType

PACKAGES = {
    "rider": "ordelo_surveys.demo.rider",
    "rest_admin": "ordelo_surveys.demo.restaurant",
}
READY = frozenset({"rider", "rest_admin"})
KNOWN = tuple(PACKAGES)


class DemoBotUnknown(KeyError):
    """The file's bot_key has no guided demo."""


def ready(bot_key) -> bool:
    return bot_key in READY


def adapter_module(bot_key, part: str) -> ModuleType:
    """The module `part` ("definition", "render" or "router") of the bot's adapter package."""
    if bot_key not in PACKAGES:
        raise DemoBotUnknown(str(bot_key))
    return import_module(f"{PACKAGES[bot_key]}.{part}")
