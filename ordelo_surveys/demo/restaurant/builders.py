"""
Restaurant guided demo: the ONE place that imports the real order-card and kitchen-receipt models (plan section 5.2).
    . The models (Card, Facts, Actor, Viewer, Accepted, PickupChosen, PICKUP_MINUTES, Receipt, ReceiptFacts, Line) are imported
      lazily INSIDE functions, never at module level: importing channels.telegram.rest_admin.order_cards runs the package
      __init__, which pulls in the store and config (AWS secrets). So `import ordelo_surveys.demo.restaurant.builders` is free.
    . models() loads them once. When the configuration is already loaded (the bot, the tests) it imports the real packages.
      When it is not (the operator CLI `--dry-run` from a bare shell) it uses an OFFLINE import shim: the two package
      __init__ files and utils_common.order_management.restaurant_actions are replaced by empty stand-ins only while
      model.py (order cards) and model.py (receipts) are imported, then removed again. model.py is the same file either way,
      so a dry run shows exactly what the bot sends, and nothing needs secrets or the network. If a future change makes the
      models import more heavy modules, the shim fails with a clear ModelsUnavailable ("prepare the shell as in
      docs/local-testing-runbook.md"); a test runs `--dry-run` in a bare interpreter to catch that early.
    . card_view / receipt_view build the REAL View (text, keyboard with ord: callbacks, rich form) for the dummy order.
      ordelo_surveys/demo/restaurant/render.py then translates it: banner on top, every OrderAction replaced by a DemoTap.
      receipt_view also passes the demo's acceptance and actual pickup event times into ReceiptFacts when they are known.
    . The admin's phone (from the run) is used for BOTH Actor and Viewer, so 'You accepted' and the pickup buttons appear
      (Card._is_decider). It never appears in any text.
  Classes/Functions:
    . ModelsUnavailable
    . models, pickup_minutes, card_view, receipt_view
"""

from __future__ import annotations

import sys
import types
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

_MODELS: SimpleNamespace | None = None
_PKG = "channels.telegram.rest_admin"


class ModelsUnavailable(RuntimeError):
    """The real card and receipt models cannot be imported here (the offline shim failed too)."""


def _import_real() -> SimpleNamespace:
    from channels.telegram.rest_admin.order_cards.model import (
        PICKUP_MINUTES, Accepted, Actor, Card, Facts, PickupChosen, Viewer, toast,
    )
    from channels.telegram.rest_admin.receipts.model import Line, Receipt, ReceiptFacts

    return SimpleNamespace(
        Card=Card, Facts=Facts, Actor=Actor, Viewer=Viewer, Accepted=Accepted, PickupChosen=PickupChosen,
        PICKUP_MINUTES=PICKUP_MINUTES, Receipt=Receipt, ReceiptFacts=ReceiptFacts, Line=Line, toast=toast,
    )


def _import_offline() -> SimpleNamespace:
    """Import the two model.py files without running the package __init__ files (which import config).

    Stand-in modules are registered in sys.modules for the two packages and for restaurant_actions (receipts/model.py imports
    ActionOutcome from it, only for a type annotation), the import runs, and the stand-ins are removed again whatever happens."""
    import channels.telegram.rest_admin as rest_admin_pkg  # light: its __init__ is a docstring
    import utils_common.order_management  # noqa: F401  (light: lets kitchen_instructions and tz_utils import normally)

    root = Path(rest_admin_pkg.__file__).resolve().parent
    stand_ins: dict[str, types.ModuleType] = {}
    for name in (f"{_PKG}.order_cards", f"{_PKG}.receipts"):
        pkg = types.ModuleType(name)
        pkg.__path__ = [str(root / name.rsplit(".", 1)[1])]  # type: ignore[attr-defined]
        stand_ins[name] = pkg
    actions = types.ModuleType("utils_common.order_management.restaurant_actions")
    actions.ActionOutcome = type("ActionOutcome", (), {})  # type: ignore[attr-defined]
    stand_ins[actions.__name__] = actions
    added = [n for n in stand_ins if n not in sys.modules]
    for n in added:
        sys.modules[n] = stand_ins[n]
    try:
        return _import_real()
    finally:
        for n in added:
            sys.modules.pop(n, None)


def models() -> SimpleNamespace:
    """The real models, loaded once. See the module docstring for the offline shim."""
    global _MODELS
    if _MODELS is None:
        try:
            _MODELS = _import_real() if "config" in sys.modules else _import_offline()
        except ModelsUnavailable:
            raise
        except Exception as e:  # noqa: BLE001
            raise ModelsUnavailable(
                f"Cannot load the real order card and receipt models ({type(e).__name__}: {e}). Prepare the shell as in "
                "docs/local-testing-runbook.md (activate the venv, set PYTHONPATH, run envLoad) and try again."
            ) from e
    return _MODELS


def pickup_minutes() -> tuple[int, ...]:
    """The real PICKUP_MINUTES of the order card (the demo's three pickup buttons)."""
    return tuple(models().PICKUP_MINUTES)


def _dummy_items(dummy: dict) -> list[dict]:
    return list(dummy["items"])


def card_view(dummy: dict, name: str, phone: str, ordered_at: datetime, status: str, pickup_at: datetime | None = None) -> Any:
    """The real order-card View for the dummy order. status: awaiting | accepted | pickup_set (pickup_set needs pickup_at)."""
    m = models()
    facts = m.Facts(
        order_number=dummy["order_number"], order_type=dummy["order_type"], rest_name=dummy["rest_name"],
        total=f"£{dummy['total']}", items=tuple(f"{i['qty']}x {i['name']}" for i in _dummy_items(dummy)), ordered_at=ordered_at,
    )
    actor = m.Actor(name, phone)
    card = m.Card(facts)
    if status in ("accepted", "pickup_set"):
        card = card.apply(m.Accepted(actor))
    if status == "pickup_set":
        if pickup_at is None:
            raise ValueError("pickup_set needs a pickup time")
        card = card.apply(m.PickupChosen(pickup_at, actor))
    if card.status != status:
        raise RuntimeError(f"demo order card is {card.status}, expected {status}")
    return card.view(m.Viewer(phone))


def _london_hhmi(at: datetime) -> str:
    """'09:49': the pickup time in Europe/London, as the status key open@HH:MI of t_receipt_status() has it."""
    return at.astimezone(ZoneInfo("Europe/London")).strftime("%H:%M")


def receipt_view(dummy: dict, name: str, phone: str, kind: str, pickup_at: datetime, completed_at: datetime | None = None,
                 accepted_at: datetime | None = None, rider_picked_up_at: datetime | None = None) -> Any:
    """The real kitchen-receipt View (HTML + rich) for the dummy order. kind: open | picked_up | done.

    The rider has a name and NO id (the real line would add the rider's phone) and the customer has an address and NO phone."""
    m = models()
    fact_values = dict(
        order_number=dummy["order_number"], order_type=dummy["order_type"], rest_name=dummy["rest_name"],
        rest_code=int(dummy["restaurant_code"]), pickup_at=pickup_at, pickup_initial=pickup_at, pickup_adjusted_by=None,
        ready_at=None, ready_by=None, rider_id=None, rider_name=dummy["rider_name"], customer_address=dummy["customer_address"],
        customer_phone=None,
        items=tuple(m.Line(i["qty"], i["name"], float(i["line_total"])) for i in _dummy_items(dummy)),
        small_order_fee=None, total=float(dummy["total"]), notes=None, pay_at_restaurant=False,
        completed_at=completed_at if kind == "done" else None, accepted_by=m.Actor(name, phone), accepted_at=accepted_at,
        rider_picked_up_at=rider_picked_up_at,
        customer_owner="restaurant",  # the practice order shows the direct-storefront customer line (ADR 0022)
    )
    facts = m.ReceiptFacts(**fact_values)
    status = f"open@{_london_hhmi(pickup_at)}" if kind == "open" else kind
    return m.Receipt(status, facts).view(m.Viewer(phone))


def tap_toast(action: str, pickup_at: datetime | None = None) -> str:
    """The real order card's toast for a successful tap (order_cards/model.py toast()): "Accepted — pick a time" for acc,
    "Pickup 9:49 AM" for pk. Built from a duck-typed outcome, so the demo shows exactly the words a real tap shows."""
    outcome = SimpleNamespace(result="ok", action=action, pickup_at=pickup_at)
    return models().toast(outcome)[0]
