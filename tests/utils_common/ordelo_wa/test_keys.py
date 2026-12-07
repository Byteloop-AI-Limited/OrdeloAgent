"""S0.1 contract: ORDELO_WA literal key, thread IDs, profile keys, recipient guard.

Key Functions:
  - test_peer_thread_id_round_trips_and_keeps_the_underscore
  - test_parse_rejects_anything_but_exact_canonical_peer_ids
  - test_profile_key_is_distinct_from_phone_w_id_and_thread_id
  - test_profile_key_can_never_become_a_message_recipient
"""

from __future__ import annotations

import uuid

import pytest

from utils_common.order_management.customer_keys import is_web_customer_key, new_web_customer_key
from utils_common.ordelo_wa import keys

U = uuid.UUID("0b5d6f0e-3c1a-4b8e-9f2d-7a6c5e4d3b21")


def test_literal_app_key_and_config_key() -> None:
    assert keys.ORDELO_WA_APP_KEY == "ORDELO_WA"
    assert keys.ORDELO_WA_APP_URL_CONFIG_KEY == "ORDELO_WA_APP_URL"
    assert len(keys.ORDELO_WA_APP_URL_CONFIG_KEY) <= 100  # ordelo_config.config_key varchar(100)
    assert len(keys.ORDELO_WA_APP_KEY) > 4  # never fits restaurant_master.rest_ref varchar(4)


def test_peer_thread_id_round_trips_and_keeps_the_underscore() -> None:
    thread_id = keys.format_peer_thread_id(U)
    assert thread_id == f"ORDELO_WA-{U}"
    assert len(thread_id) == 46
    assert keys.parse_peer_thread_id(thread_id) == U
    # First-hyphen split: the app key survives intact, the rest is the uuid.
    assert thread_id.split("-", 1) == ["ORDELO_WA", str(U)]
    assert keys.is_peer_thread_id(thread_id)


@pytest.mark.parametrize(
    "candidate",
    [
        None,
        "",
        str(U),  # bare uuid from the registry create_thread variant
        f"SFCS-{U}",  # restaurant prefixed thread
        f"ORDELO-{U}",  # operations app
        f"WEB-{U}",  # web checkout thread
        f"ordelo_wa-{U}",  # wrong case
        f"Ordelo_Wa-{U}",
        f"ORDELO-WA-{U}",  # hyphen instead of underscore
        f"ORDELO_WA-{str(U).upper()}",  # non-canonical uuid
        f"ORDELO_WA-{U.hex}",  # uuid without hyphens
        "ORDELO_WA-",
        "ORDELO_WA-not-a-uuid",
        f" ORDELO_WA-{U}",
        f"ORDELO_WA-{U}-extra",
    ],
)
def test_parse_rejects_anything_but_exact_canonical_peer_ids(candidate) -> None:
    assert keys.is_peer_thread_id(candidate) is False
    with pytest.raises(ValueError):
        keys.parse_peer_thread_id(candidate)


def test_format_requires_a_uuid() -> None:
    with pytest.raises(TypeError):
        keys.format_peer_thread_id(str(U))  # type: ignore[arg-type]


def test_profile_key_is_distinct_from_phone_w_id_and_thread_id() -> None:
    profile_key = keys.new_profile_key()
    assert len(profile_key) == 12  # fits customer_master key varchar(12)
    assert keys.is_profile_key(profile_key)
    assert not is_web_customer_key(profile_key)
    assert not keys.is_profile_key(new_web_customer_key())
    assert not keys.is_profile_key("447400000000")
    assert not keys.is_profile_key(keys.format_peer_thread_id(U))


@pytest.mark.parametrize(
    "value",
    [
        keys.new_profile_key(),
        new_web_customer_key(),
        f"ORDELO_WA-{U}",
        "",
        None,
        "+447400000000",
        "0447400000000",
        "4474",
    ],
)
def test_profile_key_can_never_become_a_message_recipient(value) -> None:
    with pytest.raises(ValueError):
        keys.require_message_recipient(value)


def test_whatsapp_number_is_an_admitted_recipient() -> None:
    assert keys.require_message_recipient("447400000000") == "447400000000"
