"""
Restaurant-admin bot identity: link a Telegram account to an admin record by a verified phone number.
    . Thin async wrapper over SQL functions (RPCs). The rules live in the database, not here (CLAUDE.md, RPC pattern).
    . RPCs are DEFINED in: ordelo_datamodels/restaurant_admin/admin_roster.sql
      (keep this list and that file's header in sync whenever either changes)
    . Python function -> RPC it calls:
        link    -> t_admin_link(p_tuid, p_tcid, p_phone, p_username, p_first_name)   link / move; refuses phones on no list,
                                                                                     with no active membership and not in
                                                                                     overwatch_list
        profile -> t_admin_profile(p_tuid)                                           who this Telegram account is
    . sys_admin (both outcomes): the phone is in ordelo_config.overwatch_list (is_overwatch). An overwatch phone on no
      restaurant list links with restaurants=() and profiles as 'ops_only': it may open the sys-admin dashboard only.
    . pending (both outcomes): restaurants where the phone is an active regular or tester member but not on the roster in
      force (e.g. a regular admin of a restaurant in test mode; admin_pending_restaurants), each with role admin | tester.
      Linking never depends on the restaurant's mode; such a phone links with restaurants=() and profiles as 'pending':
      no order cards until the mode changes, but a role-admin entry's dashboard opens now (/manage; portal_access and
      admin_session_authorised in ordelo_datamodels/admin_dashboard/auth_sessions.sql).
    . Table behind them: restaurant_admin (restaurant_admin/admin_roster.sql): tuid authorises, tcid addresses
    . Callers MUST have checked contact.user_id == from_user.id before link(); the phone is never taken from text
    . Called by: channels/telegram/rest_admin/router.py, channels/telegram/rest_admin/channels.py
    . Uses client_ordelo_service: the RPCs are service-role only (anon is denied)
    . Supabase REST is synchronous, so every call runs in asyncio.to_thread (CLAUDE.md rule)
    . Mirrors channels/telegram/rider_links.py (the rider bot's identity wrapper)
  Classes/Functions:
    . AdminRestaurant, AdminLink, AdminProfile (is_admin, is_ops_only, is_pending)
    . link, profile

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . t_admin_link (function, ordelo_datamodels/restaurant_admin/admin_roster.sql): calls (name passed to a helper)
  . t_admin_profile (function, ordelo_datamodels/restaurant_admin/admin_roster.sql): calls (name passed to a helper)
(end of database objects)
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from config import client_ordelo_service

# t_admin_link results: linked | relinked | already_linked | not_on_roster | tuid_taken | bad_phone
LINKED_RESULTS = frozenset({"linked", "relinked", "already_linked"})


@dataclass(frozen=True)
class AdminRestaurant:
    rest_ref: str
    rest_name: str
    role: str = "admin"  # pending entries only: admin (regular admin, restaurant in test) | tester (restaurant not in test)


@dataclass(frozen=True)
class AdminLink:
    """Outcome of t_admin_link (fields absent from a result stay at their defaults)."""

    result: str
    phone: str | None = None
    channels: tuple[str, ...] = ()
    restaurants: tuple[AdminRestaurant, ...] = ()
    pending: tuple[AdminRestaurant, ...] = ()
    previous_tuid: int | None = None
    previous_username: str | None = None
    phone_last4: str | None = None
    sys_admin: bool = False

    @property
    def is_linked(self) -> bool:
        return self.result in LINKED_RESULTS


@dataclass(frozen=True)
class AdminProfile:
    """Outcome of t_admin_profile."""

    result: str  # ok | ops_only | pending | not_linked | not_on_roster
    phone: str | None = None
    channels: tuple[str, ...] = ()
    t_first_name: str | None = None
    restaurants: tuple[AdminRestaurant, ...] = ()
    sys_admin: bool = False
    pending: tuple[AdminRestaurant, ...] = ()

    @property
    def is_admin(self) -> bool:
        return self.result == "ok"

    @property
    def is_ops_only(self) -> bool:
        """Linked overwatch member who admins no restaurant: sys-admin dashboard only."""
        return self.result == "ops_only"

    @property
    def is_pending(self) -> bool:
        """Linked member of restaurants whose mode puts the other list in force (e.g. in test): no authority yet."""
        return self.result == "pending"


def _checked(data: Any) -> dict:
    if not isinstance(data, dict) or "result" not in data:
        raise RuntimeError(f"unexpected admin RPC response: {data!r}")
    return data


def _restaurants(data: dict, key: str = "restaurants") -> tuple[AdminRestaurant, ...]:
    return tuple(AdminRestaurant(r["rest_ref"], r["rest_name"], r.get("role") or "admin") for r in data.get(key) or ())


async def _rpc(name: str, args: dict) -> Any:
    resp = await asyncio.to_thread(lambda: client_ordelo_service.rpc(name, args).execute())
    return resp.data


async def link(tuid: int, tcid: int, phone: str, username: str | None, first_name: str | None) -> AdminLink:
    data = _checked(
        await _rpc(
            "t_admin_link",
            {"p_tuid": tuid, "p_tcid": tcid, "p_phone": phone, "p_username": username, "p_first_name": first_name},
        )
    )
    return AdminLink(
        result=data["result"],
        phone=data.get("phone"),
        channels=tuple(data.get("channels") or ()),
        restaurants=_restaurants(data),
        pending=_restaurants(data, "pending"),
        previous_tuid=data.get("previous_tuid"),
        previous_username=data.get("previous_username"),
        phone_last4=data.get("phone_last4"),
        sys_admin=bool(data.get("sys_admin")),
    )


async def profile(tuid: int) -> AdminProfile:
    data = _checked(await _rpc("t_admin_profile", {"p_tuid": tuid}))
    return AdminProfile(
        result=data["result"],
        phone=data.get("phone"),
        channels=tuple(data.get("channels") or ()),
        t_first_name=data.get("t_first_name"),
        restaurants=_restaurants(data),
        sys_admin=bool(data.get("sys_admin")),
        pending=_restaurants(data, "pending"),
    )
