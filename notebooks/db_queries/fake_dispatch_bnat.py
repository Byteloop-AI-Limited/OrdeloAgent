"""Interactive WhatsApp template sender for a simulated Burger Nation rider offer.

Run the cells individually with the OrdeloAgent Jupyter kernel. See the
send limit in docs/telegram-layer.md ("Burger Nation WhatsApp rider handoff") before sending.
"""

# %% Setup
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal

from pywa.types.templates import BodyText, HeaderText, QuickReplyButton, TemplateLanguage
from pywa_async import WhatsApp
from pywa_async.types import SentTemplate

from channels.telegram.rider_invites import normalize_phone
from utils_common.tz_utils import UK_TZ
from utils_common.waba_utils.wa_senders import CallbackButtonData, SIM_ORDER_ACCEPT, SIM_ORDER_DECLINE

TEMPLATE_NAME = "wa_order_sim"


@dataclass(frozen=True)
class SimulatedOffer:
    pickup_london_time: time
    dropoff_name: str
    street: str
    postcode: str
    order_suffix: str
    distance_miles: Decimal
    payout: Decimal

    def template_values(self) -> tuple[str, tuple[str, ...]]:
        if self.pickup_london_time.tzinfo is not None:
            raise ValueError("Use a London wall-clock pickup time.")
        if self.pickup_london_time.hour < 12:
            raise ValueError("The WhatsApp template prints PM and requires a pickup from noon to midnight.")
        pickup = self.pickup_london_time.strftime("%I:%M").lstrip("0")
        summary = f"{self.distance_miles:g} miles, £{self.payout:.2f}, @{pickup} PM"
        suffix = self.order_suffix.strip()
        if not suffix or suffix.upper().startswith("BNAT-") or suffix.endswith("-07"):
            raise ValueError("Supply only the variable order suffix, without BNAT- or -07.")
        return summary, (pickup, self.dropoff_name, self.street, self.postcode, suffix)


def preview_simulated_order(recipient: str, offer: SimulatedOffer) -> dict:
    phone = normalize_phone(recipient)
    header, body = offer.template_values()
    pickup, name, street, postcode, suffix = body
    return {
        "recipient": f"••••{phone[-4:]}",
        "template": TEMPLATE_NAME,
        "header": header,
        "pickup": f"{pickup} PM, Burger Nation, 261 High St. Orpington BR6 0NW",
        "dropoff": f"{name}, {street}, Orpington {postcode}",
        "order": f"BNAT-{suffix}-07",
        "vehicle_type": "car",
    }


async def send_simulated_order(wa: WhatsApp, recipient: str, offer: SimulatedOffer) -> SentTemplate:
    phone = normalize_phone(recipient)
    header, body = offer.template_values()
    return await wa.send_template(
        to=phone,
        name=TEMPLATE_NAME,
        language=TemplateLanguage.ENGLISH,
        params=[
            HeaderText.params(header),
            BodyText.params(*body),
            QuickReplyButton.params(
                callback_data=CallbackButtonData(action=SIM_ORDER_ACCEPT).model_dump_json(),
                index=0,
            ),
            QuickReplyButton.params(
                callback_data=CallbackButtonData(action=SIM_ORDER_DECLINE).model_dump_json(),
                index=1,
            ),
        ],
    )


# %% Edit these inputs
# Rerun this cell to refresh the pickup time before previewing and sending.
recipients = [
    # ("Lohith", "447448440754"),
    ("Amar", "447747200220"),
    ("Majid", "447495654065"),
    ("Leonardo", "447768519536"),
    ("Rehan", "447765522420"),
    ("Rakesh", "447578401831"),
    ("Muhammad", "447984211602"),
]
offer = SimulatedOffer(
    pickup_london_time=(
        datetime.now(timezone.utc) + timedelta(minutes=25)
    ).astimezone(UK_TZ).time(),
    dropoff_name="Tarik",
    street="The Small Hall, Charterhouse Rd, Orpington",
    postcode=" BR6 9ET",
    order_suffix="TKST",
    distance_miles=Decimal("0.45"),
    payout=Decimal("7.25"),
)

# %% Preview all recipients
for name, recipient in recipients:
    print(f"\n{name}")
    print(preview_simulated_order(recipient, offer))

# %% Send one marketing message per rider
# Run this cell once after checking the previews. For live verification, use
# the dedicated test recipient and count each API submission, including a
# timeout, toward the three-attempt limit.
from config.waba_setting import _async_wa_client

for name, recipient in recipients:
    print(f"Submitting message for {name}")
    sent = await send_simulated_order(_async_wa_client, recipient, offer)
    print(f"WhatsApp accepted message {sent.id} for {name}")
