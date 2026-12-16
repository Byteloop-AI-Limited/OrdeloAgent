"""ordelo/admin_roster.py: recipients, the fail-open WhatsApp list, and the channel calls."""

from __future__ import annotations

import pytest

from ordelo import admin_roster

ADA, BOB = "447700900401", "447700900402"


async def test_recipients_keep_the_rpc_order(admin_db):
    admin_db.add_admin(BOB)
    admin_db.add_admin(ADA)
    out = await admin_roster.recipients("ELAS", "whatsapp")
    assert [r.phone for r in out] == [BOB, ADA]
    assert admin_db.rpc_args[-1] == ("admin_recipients", {"p_rest_ref": "ELAS", "p_channel": "whatsapp"})


async def test_whatsapp_phones_follow_the_channels_and_telegram_only_admins_drop_out(admin_db):
    admin_db.add_admin(ADA)
    admin_db.add_admin(BOB)
    admin_db.record(ADA, tuid=1, tcid=1, channels=["telegram"])
    assert await admin_roster.whatsapp_phones("ELAS") == [BOB]


async def test_whatsapp_phones_fail_open_to_the_raw_admins_list_in_order_deduped(admin_db):
    admin_db.fail = True
    assert await admin_roster.whatsapp_phones("ELAS", fallback=[BOB, ADA, BOB, ""]) == [BOB, ADA]


async def test_whatsapp_phones_without_a_restaurant_returns_the_fallback(admin_db):
    assert await admin_roster.whatsapp_phones(None, fallback=[ADA]) == [ADA]
    assert admin_db.rpc_names == []


async def test_whatsapp_phones_read_restaurant_master_when_no_fallback_is_given(admin_db, monkeypatch):
    from ordelo_datamodels.restaurant_master_pymodel import RestaurantMaster

    admin_db.fail = True
    monkeypatch.setattr(RestaurantMaster, "get_admins_for", classmethod(lambda cls, rest_ref: [ADA, BOB]))
    assert await admin_roster.whatsapp_phones("ELAS") == [ADA, BOB]


async def test_whatsapp_phones_never_raise_even_when_the_fallback_read_fails(admin_db, monkeypatch):
    from ordelo_datamodels.restaurant_master_pymodel import RestaurantMaster

    admin_db.fail = True

    def boom(cls, rest_ref):
        raise RuntimeError("db down")

    monkeypatch.setattr(RestaurantMaster, "get_admins_for", classmethod(boom))
    with pytest.raises(RuntimeError):
        await admin_roster.whatsapp_phones("ELAS")  # the single remaining failure mode is documented: no list at all


async def test_set_channels_and_unlink(admin_db):
    admin_db.add_admin(ADA)
    admin_db.record(ADA, tuid=1, tcid=1, channels=["telegram"])
    out = await admin_roster.set_channels(ADA, ["telegram", "whatsapp"], by="telegram:1")
    assert out.ok and out.channels == ("telegram", "whatsapp")
    assert admin_db.rpc_args[-1] == ("admin_set_channels", {"p_phone": ADA, "p_channels": ["telegram", "whatsapp"],
                                                           "p_by": "telegram:1"})
    assert (await admin_roster.set_channels(ADA, [], by="x")).result == "bad_channels"
    assert (await admin_roster.unlink_telegram(ADA, by="operator")).ok
    assert (await admin_roster.unlink_telegram(ADA, by="operator")).result == "not_linked"
    assert (await admin_roster.set_channels("447700900499", ["whatsapp"], by="x")).result == "not_found"


async def test_membership_add_positions_and_refusals(admin_db):
    assert (await admin_roster.membership_add("ELAS", "bad")).result == "bad_phone"
    assert (await admin_roster.membership_add("NONE", ADA)).result == "not_found"
    added = await admin_roster.membership_add("ELAS", "+44 7700 900401", name="Ada", by="operator")
    assert added.ok and added.position == 1
    assert admin_db.rpc_args[-1] == ("admin_membership_add", {
        "p_rest_ref": "ELAS", "p_phone": "+44 7700 900401", "p_name": "Ada",
        "p_by": "operator", "p_position": None,
    })
    assert (await admin_roster.membership_add("ELAS", ADA, name="Ignored")).result == "already_member"
    assert (await admin_roster.membership_add("ELAS", BOB, position=1)).position == 1
    members = (await admin_roster.memberships("ELAS")).members
    assert [(m.phone, m.ord, m.name) for m in members] == [(BOB, 1, None), (ADA, 2, "Ada")]


async def test_membership_remove_and_history(admin_db):
    by = "operator"
    assert (await admin_roster.membership_remove("NONE", ADA, by)).result == "not_found"
    assert (await admin_roster.membership_remove("ELAS", ADA, by)).result == "not_member"
    await admin_roster.membership_add("ELAS", ADA, by=by)
    assert (await admin_roster.membership_remove("ELAS", ADA, by)).result == "last_member"
    await admin_roster.membership_add("ELAS", BOB)
    assert (await admin_roster.membership_remove("ELAS", ADA, "remover")).ok
    assert admin_db.rpc_args[-1] == ("admin_membership_remove", {
        "p_rest_ref": "ELAS", "p_phone": ADA, "p_by": "remover",
    })
    listing = await admin_roster.memberships("ELAS")
    assert admin_db.rpc_args[-1] == ("admin_memberships", {"p_rest_ref": "ELAS"})
    assert listing.ok and [(m.phone, m.ord) for m in listing.members] == [(BOB, 1)]
    removed, = listing.history
    assert (removed["phone"], removed["ord"], removed["added_by"], removed["removed_by"]) == (ADA, 1, by, "remover")
    assert removed["added_at"] and removed["removed_at"]
    assert await admin_roster.memberships("NONE") == admin_roster.MembershipsOutcome("not_found")


async def test_membership_reorder_requires_the_exact_active_phones(admin_db):
    await admin_roster.membership_add("ELAS", ADA)
    await admin_roster.membership_add("ELAS", BOB)
    assert (await admin_roster.membership_reorder("NONE", (ADA, BOB), "operator")).result == "not_found"
    assert (await admin_roster.membership_reorder("ELAS", (ADA, ADA), "operator")).result == "mismatch"
    assert (await admin_roster.membership_reorder("ELAS", (BOB, ADA), "operator")).ok
    assert admin_db.rpc_args[-1] == ("admin_membership_reorder", {
        "p_rest_ref": "ELAS", "p_phones": [BOB, ADA], "p_by": "operator",
    })
    assert [m.phone for m in (await admin_roster.memberships("ELAS")).members] == [BOB, ADA]


async def test_name_and_tester_change_person_fields_not_links(admin_db):
    assert (await admin_roster.set_name(ADA, "Ada", "operator")).result == "not_found"
    assert (await admin_roster.tester_add('NONE', ADA, None, 'operator')).result == 'not_found'
    admin_db.record(ADA, tuid=1, tcid=2, channels=["telegram"], t_first_name="Telegram Ada")
    await admin_roster.membership_add("ELAS", ADA, by="operator")
    assert (await admin_roster.set_name(ADA, "Ada", "operator")).ok
    assert admin_db.rpc_args[-1] == ("admin_set_name", {"p_phone": ADA, "p_name": "Ada", "p_by": "operator"})
    assert (await admin_roster.tester_add('ELAS', ADA, None, 'operator')).ok
    assert admin_db.rpc_args[-1] == ('admin_tester_add', {'p_rest_ref': 'ELAS', 'p_phone': ADA, 'p_name': None, 'p_by': 'operator'})
    assert (await admin_roster.testers('ELAS')).testers[0]['phone'] == ADA
    assert (await admin_roster.testers('WREN')).testers == ()
    assert (await admin_roster.roster_status('ELAS'))[0]['is_tester'] is True
    member, = (await admin_roster.memberships("ELAS")).members
    assert member == admin_roster.Member(ADA, 1, "Ada", True, True, ("telegram",), member.added_at, "operator")
    assert member.added_at and admin_db.records[ADA]["t_first_name"] == "Telegram Ada"
    assert (await admin_roster.set_name(ADA, None, "operator")).ok
    assert (await admin_roster.tester_remove('ELAS', ADA, 'operator')).ok
    member, = (await admin_roster.memberships("ELAS")).members
    assert member.name is None and not member.is_tester


async def test_tester_rpc_refusals_and_history(admin_db):
    assert (await admin_roster.tester_add('ELAS', 'bad', None, 'x')).result == 'bad_phone'
    assert (await admin_roster.tester_remove('NONE', ADA, 'x')).result == 'not_found'
    assert (await admin_roster.tester_remove('ELAS', ADA, 'x')).result == 'not_tester'
    assert (await admin_roster.tester_add('ELAS', ADA, 'Ada', 'x')).ok
    assert (await admin_roster.tester_add('ELAS', ADA, None, 'x')).result == 'already_tester'
    admin_db.modes['ELAS'] = 'test'
    assert (await admin_roster.tester_remove('ELAS', ADA, 'x')).result == 'last_tester'
    admin_db.modes['ELAS'] = 'closed'
    assert (await admin_roster.tester_remove('ELAS', ADA, 'x')).ok
    assert len((await admin_roster.testers('ELAS')).history) == 1
    assert (await admin_roster.testers('NONE')).result == 'not_found'
