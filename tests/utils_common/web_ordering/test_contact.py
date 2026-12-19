"""normalise_contact mirrors the storefront's parseContact (restaurant-frontend lib/web/contact.ts)."""
import pytest

from utils_common.web_ordering.common import WebError
from utils_common.web_ordering.contact import Contact, normalise_contact


@pytest.mark.parametrize("phone,expected", [
    ("07700 900123", "447700900123"),
    ("+44 7700 900123", "447700900123"),
    ("447700900123", "447700900123"),  # no '+': not a GB national number, read as international
    ("0044 7700 900123", "447700900123"),
    ("(07700) 900-123", "447700900123"),
    ("+353 85 123 4567", "353851234567"),
    ("+91 98765 43210", "919876543210"),
    ("  07700900123  ", "447700900123"),
])
def test_phone_is_stored_as_digits_only_e164(phone, expected):
    assert normalise_contact("Ann", phone) == Contact("Ann", expected)


@pytest.mark.parametrize("phone,code", [
    ("12", "invalid"), ("", "required"), ("   ", "required"), ("abc", "invalid"),
    ("07700 900123 ext 4", "invalid"), ("+0 123", "invalid"), ("0", "invalid"),
])
def test_bad_phone(phone, code):
    with pytest.raises(WebError) as caught:
        normalise_contact("Ann", phone)
    assert (caught.value.status, caught.value.body) == (422, {"error": "invalid_contact", "fields": {"phone": code}})


@pytest.mark.parametrize("name,expected", [("  Ann  ", "Ann"), ("Ann   Marie\tLee", "Ann Marie Lee"), ("A" * 60, "A" * 60)])
def test_name_is_trimmed_and_collapsed(name, expected):
    assert normalise_contact(name, "07700 900123").name == expected


@pytest.mark.parametrize("name,code", [
    ("", "required"), ("   ", "required"), ("A" * 61, "too_long"),
    ("12345", "invalid"), ("+44 (0) 7700", "invalid"),
    ("http://x.io", "invalid"), ("see www.x", "invalid"), ("Bob shop.COM", "invalid"),
])
def test_bad_name(name, code):
    with pytest.raises(WebError) as caught:
        normalise_contact(name, "07700 900123")
    assert caught.value.body == {"error": "invalid_contact", "fields": {"name": code}}


def test_both_fields_reported_and_non_strings_are_required():
    with pytest.raises(WebError) as caught:
        normalise_contact(None, None)
    assert caught.value.body["fields"] == {"name": "required", "phone": "required"}


def test_stored_value_round_trips_without_becoming_gb_national():
    stored = normalise_contact("Ann", "+353 85 123 4567").phone
    assert normalise_contact("Ann", stored).phone == stored
