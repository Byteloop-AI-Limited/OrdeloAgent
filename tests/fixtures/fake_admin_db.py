"""In-memory mimic of the admin roster SQL (ordelo_datamodels/restaurant_admin/admin_roster.sql) for offline tests.

Same result vocabulary and rules as t_admin_link, t_admin_profile, admin_set_channels, admin_unlink_telegram and
admin_recipients, plus is_overwatch (overwatch set) and the portal RPCs of admin_dashboard/auth_sessions.sql: portal_access,
rest_admin_dashboard_mint, sys_admin_dashboard_mint. Change it together with the SQL (tests/sql/test_admin_roster_sql.py and
tests/sql/test_admin_dashboard_sql.py prove the SQL side).
Also fakes the membership and restaurant-mode RPC contracts for B1 wrapper tests.

Key Functions:
  - admin_db - fixture: patches client_ordelo_service in admin_links, admin_roster, dashboard_links and restaurant_mode
"""

from __future__ import annotations

from datetime import datetime, timezone
import re

import pytest


class _Resp:
    def __init__(self, data):
        self.data = data


class FakeAdminDb:
    """In-memory mimic of the roster SQL (admin_roster.sql): t_admin_link, t_admin_profile, admin_set_channels,
    admin_unlink_telegram, admin_recipients, admin_roster_status. Same result vocabulary and rules. Change it with the SQL."""

    def __init__(self):
        self.restaurants = {"ELAS": ("Ela's Kitchen", []), "WREN": ("Wren <Cafe>", [])}  # rest_ref -> (name, admins[])
        self.records: dict[str, dict] = {}  # phone -> record
        self.member_rows: list[dict] = []
        self.tester_rows: list[dict] = []
        self.modes = dict.fromkeys(self.restaurants, "live")
        self.regular_cities = dict.fromkeys(self.restaurants, "Salisbury")
        self.riders: set[str] = set()
        self.test_riders: list[dict] | None = None
        self.rpc_names: list[str] = []
        self.rpc_args: list[tuple[str, dict]] = []
        self.fail = False
        self.overwatch: set[str] = set()  # ordelo_config.overwatch_list (digits)
        self.minted: list[tuple] = []  # (role, phone, rest_ref) per successful mint

    @staticmethod
    def _digits(p):
        d = "".join(ch for ch in (p or "") if ch.isdigit())
        return d if 8 <= len(d) <= 15 else None

    def add_admin(self, phone, *rests):
        for r in rests or ("ELAS",):
            self.restaurants[r][1].append(phone)

    def record(self, phone, **kw):
        base = dict(phone=phone, channels=["whatsapp"], tuid=None, tcid=None, t_username=None, t_first_name=None)
        self.records[phone] = {**base, "name": None, **kw}
        return self.records[phone]

    def _rests(self, phone):
        return [{"rest_ref": k, "rest_name": n} for k, (n, adm) in sorted(self.restaurants.items())
                if any(self._digits(a) == phone for a in adm)]

    def _pending(self, phone):
        """admin_pending_restaurants: active regular/tester member, not on the roster in force."""
        admin = self._member_refs(phone)
        refs = admin | {row["rest_ref"] for row in self.tester_rows if row["phone"] == phone and row["removed_at"] is None}
        on_roster = {r["rest_ref"] for r in self._rests(phone)}
        return [{"rest_ref": k, "rest_name": self.restaurants[k][0], "role": "admin" if k in admin else "tester"}
                for k in sorted(refs - on_roster)]

    def _member_refs(self, phone):
        return {row["rest_ref"] for row in self.member_rows if row["phone"] == phone and row["removed_at"] is None}

    def _dashboard_rests(self, phone):
        """admin_session_authorised('rest_admin'): on the roster in force, or an active regular admin in any mode."""
        refs = {r["rest_ref"] for r in self._rests(phone)} | self._member_refs(phone)
        return [{"rest_ref": k, "rest_name": self.restaurants[k][0]} for k in sorted(refs)]

    def by_tuid(self, tuid):
        return next((r for r in self.records.values() if r["tuid"] == tuid), None)

    def _link(self, a):
        phone = self._digits(a["p_phone"])
        if phone is None or a["p_tuid"] is None or a["p_tcid"] is None:
            return {"result": "bad_phone"}
        if not self._rests(phone) and phone not in self.overwatch and not self._pending(phone):
            return {"result": "not_on_roster"}
        other = self.by_tuid(a["p_tuid"])
        if other and other["phone"] != phone:
            return {"result": "tuid_taken", "phone_last4": other["phone"][-4:]}
        r = self.records.get(phone) or self.record(phone)
        prev = (r["tuid"], r["t_username"])
        if r["tuid"] is None:
            r.update(tuid=a["p_tuid"], tcid=a["p_tcid"], t_username=a["p_username"], t_first_name=a["p_first_name"],
                     channels=["telegram"])
            result = "linked"
        elif r["tuid"] == a["p_tuid"]:
            r.update(tcid=a["p_tcid"], t_username=a["p_username"], t_first_name=a["p_first_name"])
            result = "already_linked"
        else:
            r.update(tuid=a["p_tuid"], tcid=a["p_tcid"], t_username=a["p_username"], t_first_name=a["p_first_name"])
            result = "relinked"
        out = {"result": result, "phone": phone, "channels": list(r["channels"]), "restaurants": self._rests(phone),
               "sys_admin": phone in self.overwatch, "pending": self._pending(phone)}
        if result == "relinked":
            out.update(previous_tuid=prev[0], previous_username=prev[1])
        return out

    def _profile(self, a):
        r = self.by_tuid(a["p_tuid"])
        if r is None:
            return {"result": "not_linked"}
        rests, pending = self._rests(r["phone"]), self._pending(r["phone"])
        ops = r["phone"] in self.overwatch
        result = "ok" if rests else "ops_only" if ops else "pending" if pending else "not_on_roster"
        return {"result": result, "phone": r["phone"], "channels": list(r["channels"]), "t_first_name": r["t_first_name"],
                "restaurants": rests, "sys_admin": ops, "pending": pending}

    def _actor_phone(self, a):
        if a.get("p_tuid") is not None:
            r = self.by_tuid(a["p_tuid"])
            return r and r["phone"]
        return self._digits(a.get("p_phone"))

    def _portal_access(self, a):
        phone = self._actor_phone(a)
        if phone is None:
            return {"result": "not_linked"}
        return {"result": "ok", "phone": phone, "restaurants": self._dashboard_rests(phone), "sys_admin": phone in self.overwatch}

    def _rest_mint(self, a):
        phone = self._actor_phone(a)
        if phone is None:
            return {"result": "not_linked"}
        ref = (a["p_rest_ref"] or "").upper()
        if not any(x["rest_ref"] == ref for x in self._dashboard_rests(phone)):
            return {"result": "not_allowed"}
        self.minted.append(("rest_admin", phone, ref))
        return {"result": "ok"}

    def _sys_mint(self, a):
        phone = self._actor_phone(a)
        if phone is None:
            return {"result": "not_linked"}
        if phone not in self.overwatch:
            return {"result": "not_allowed"}
        self.minted.append(("sys_admin", phone, None))
        return {"result": "ok"}

    def _set_channels(self, a):
        chans = sorted(set(a["p_channels"] or []))
        if not chans or not set(chans) <= {"whatsapp", "telegram"}:
            return {"result": "bad_channels"}
        r = self.records.get(self._digits(a["p_phone"]))
        if r is None:
            return {"result": "not_found"}
        if "telegram" in chans and r["tuid"] is None:
            return {"result": "not_linked", "channels": list(r["channels"])}
        r["channels"] = chans
        return {"result": "ok", "channels": chans}

    def _unlink(self, a):
        r = self.records.get(self._digits(a["p_phone"]))
        if r is None:
            return {"result": "not_found"}
        if r["tuid"] is None:
            return {"result": "not_linked"}
        r.update(tuid=None, tcid=None, t_username=None, t_first_name=None, channels=["whatsapp"])
        return {"result": "ok"}

    def _recipients(self, a):
        out = []
        for adm in self.restaurants[a["p_rest_ref"]][1]:
            phone = self._digits(adm)
            r = self.records.get(phone)
            chans = r["channels"] if r else ["whatsapp"]
            if phone and a["p_channel"] in chans and (a["p_channel"] != "telegram" or (r and r["tcid"])):
                out.append({"phone": phone, "tcid": r and r["tcid"], "tuid": r and r["tuid"],
                            "label": (r and r["t_first_name"]) or "…" + phone[-4:]})
        return out

    def _active_members(self, rest_ref):
        return sorted(
            (row for row in self.member_rows if row["rest_ref"] == rest_ref and row["removed_at"] is None),
            key=lambda row: row["ord"],
        )

    def _membership_add(self, a):
        ref, phone = a["p_rest_ref"], self._digits(a["p_phone"])
        if phone is None:
            return {"result": "bad_phone"}
        if ref not in self.restaurants:
            return {"result": "not_found"}
        rows = self._active_members(ref)
        if any(row["phone"] == phone for row in rows):
            return {"result": "already_member"}
        person = self.records.get(phone) or self.record(phone)
        if a["p_name"] is not None:
            person["name"] = a["p_name"]
        end = len(rows) + 1
        requested = a.get("p_position")
        pos = end if requested is None else min(end, max(1, requested))
        for row in rows[pos - 1:]:
            row["ord"] += 1
        self.member_rows.append({
            "id": len(self.member_rows) + 1, "rest_ref": ref, "phone": phone, "ord": pos,
            "added_by": a["p_by"], "added_at": datetime.now(timezone.utc).isoformat(),
            "removed_by": None, "removed_at": None,
        })
        self._project_members(ref)
        return {"result": "ok", "position": pos}

    def _membership_remove(self, a):
        ref, phone = a["p_rest_ref"], self._digits(a["p_phone"])
        if ref not in self.restaurants:
            return {"result": "not_found"}
        rows = self._active_members(ref)
        target = next((row for row in rows if row["phone"] == phone), None)
        if target is None:
            return {"result": "not_member"}
        if len(rows) == 1 and self.modes[ref] != "test":
            return {"result": "last_member"}
        target.update(removed_by=a["p_by"], removed_at=datetime.now(timezone.utc).isoformat())
        for pos, row in enumerate(self._active_members(ref), start=1):
            row["ord"] = pos
        self._project_members(ref)
        return {"result": "ok"}

    def _membership_reorder(self, a):
        ref, phones = a["p_rest_ref"], a["p_phones"]
        if ref not in self.restaurants:
            return {"result": "not_found"}
        members = {row["phone"]: row for row in self._active_members(ref)}
        if phones is None or len(phones) != len(members) or set(phones) != members.keys():
            return {"result": "mismatch"}
        for pos, phone in enumerate(phones, start=1):
            members[phone]["ord"] = pos
        self._project_members(ref)
        return {"result": "ok"}

    def _set_person_field(self, a, field):
        person = self.records.get(self._digits(a["p_phone"]))
        if person is None:
            return {"result": "not_found"}
        person[field] = a[f"p_{field}"]
        return {"result": "ok"}

    def _memberships(self, a):
        ref = a["p_rest_ref"]
        if ref not in self.restaurants:
            return {"result": "not_found", "members": [], "history": []}
        members = []
        for row in self._active_members(ref):
            person = self.records[row["phone"]]
            members.append({
                **{key: row[key] for key in ("phone", "ord", "added_at", "added_by")},
                "name": person["name"], "is_tester": any(t['rest_ref'] == ref and t['phone'] == row['phone']
                                                       and t['removed_at'] is None for t in self.tester_rows),
                "linked": person["tuid"] is not None, "channels": list(person["channels"]),
            })
        history = sorted(
            (row.copy() for row in self.member_rows if row["rest_ref"] == ref and row["removed_at"] is not None),
            key=lambda row: (row["removed_at"], row["id"]), reverse=True,
        )
        return {"result": "ok", "members": members, "history": history}

    def _project_members(self, ref):
        if self.modes[ref] != 'test':
            self.restaurants[ref][1][:] = [m['phone'] for m in self._active_members(ref)]

    def _project_testers(self, ref):
        if self.modes[ref] == 'test':
            self.restaurants[ref][1][:] = [t['phone'] for t in self.tester_rows
                                            if t['rest_ref'] == ref and t['removed_at'] is None]

    def _roster_status(self, a):
        ref = a['p_rest_ref']
        rows = []
        for raw in self.restaurants.get(ref, ('', []))[1]:
            phone = self._digits(raw)
            person = self.records.get(phone) or {}
            rows.append({'raw': raw, 'phone': phone, 'valid': phone is not None, 'name': person.get('name'),
                         'is_tester': any(t['rest_ref'] == ref and t['phone'] == phone and t['removed_at'] is None
                                          for t in self.tester_rows),
                         'linked': person.get('tuid') is not None, 't_username': person.get('t_username'),
                         't_first_name': person.get('t_first_name'), 't_linked_at': person.get('t_linked_at'),
                         'channels': list(person.get('channels') or ['whatsapp']), 'paused': False, 'legacy_invite': False})
        return rows

    def _tester_add(self, a):
        phone, ref = self._digits(a['p_phone']), a['p_rest_ref']
        if phone is None:
            return {'result': 'bad_phone'}
        if ref not in self.restaurants:
            return {'result': 'not_found'}
        if any(t['rest_ref'] == ref and t['phone'] == phone and t['removed_at'] is None for t in self.tester_rows):
            return {'result': 'already_tester'}
        person = self.records.get(phone) or self.record(phone)
        if a['p_name'] is not None:
            person['name'] = a['p_name']
        self.tester_rows.append({'id': len(self.tester_rows) + 1, 'rest_ref': ref, 'phone': phone,
                                 'added_by': a['p_by'], 'added_at': datetime.now(timezone.utc).isoformat(),
                                 'removed_at': None, 'removed_by': None})
        self._project_testers(ref)
        return {'result': 'ok'}

    def _tester_remove(self, a):
        ref, phone = a['p_rest_ref'], self._digits(a['p_phone'])
        if ref not in self.restaurants:
            return {'result': 'not_found'}
        active = [t for t in self.tester_rows if t['rest_ref'] == ref and t['removed_at'] is None]
        row = next((t for t in active if t['phone'] == phone), None)
        if row is None:
            return {'result': 'not_tester'}
        if len(active) == 1 and self.modes[ref] == 'test':
            return {'result': 'last_tester'}
        row.update(removed_at=datetime.now(timezone.utc).isoformat(), removed_by=a['p_by'])
        self._project_testers(ref)
        return {'result': 'ok'}

    def _testers(self, a):
        ref = a['p_rest_ref']
        if ref not in self.restaurants:
            return {'result': 'not_found', 'testers': [], 'history': []}
        rows = [t for t in self.tester_rows if t['rest_ref'] == ref]
        active = []
        for t in rows:
            if t['removed_at'] is None:
                person = self.records[t['phone']]
                active.append({**{k: t[k] for k in ('phone', 'added_at', 'added_by')},
                               'name': person['name'], 'linked': person['tuid'] is not None,
                               'channels': list(person['channels'])})
        return {'result': 'ok', 'testers': active, 'history': [t.copy() for t in reversed(rows) if t['removed_at']]}

    def _set_mode(self, a):
        ref, mode, riders = a["p_rest_ref"], a["p_mode"], self.test_riders
        if mode not in ("live", "test", "closed"):
            return {"result": "bad_mode"}
        if ref not in self.restaurants:
            return {"result": "not_found"}
        old = self.modes[ref]
        if old == mode:
            return {"result": "same_mode"}
        if mode == "live" and not self._active_members(ref):
            return {"result": "no_members"}
        if mode == 'test' and not any(t['rest_ref'] == ref and t['removed_at'] is None for t in self.tester_rows):
            return {'result': 'no_testers'}
        if mode == "test" or old == "test":
            if not isinstance(riders, list) or not riders:
                return {"result": "bad_riders"}
            ids = []
            for rider in riders:
                if not isinstance(rider, dict) or "town" in rider:
                    return {"result": "bad_riders"}
                rid, vehicle = rider.get("rider_id"), rider.get("vehicle_type")
                if not isinstance(rid, str) or not re.fullmatch(r"[0-9]{1,12}", rid):
                    return {"result": "bad_riders"}
                if vehicle is not None and (not isinstance(vehicle, str) or not vehicle.strip() or len(vehicle) > 15):
                    return {"result": "bad_riders"}
                ids.append(rid)
            if len(ids) != len(set(ids)):
                return {"result": "bad_riders"}
            if old == "test" and self.regular_cities[ref] in (None, "dummy"):
                return {"result": "no_regular_city"}
            if any(rid not in self.riders for rid in ids):
                return {"result": "bad_riders"}
        self.modes[ref] = mode
        if mode == 'test':
            self._project_testers(ref)
        elif old == 'test':
            self.restaurants[ref][1][:] = [m['phone'] for m in self._active_members(ref)]
        return {"result": "ok", "mode": mode}

    def rpc(self, name, args=None):
        if self.fail:
            raise RuntimeError("admin db down")
        self.rpc_names.append(name)
        self.rpc_args.append((name, dict(args or {})))
        fn = {"t_admin_link": self._link, "t_admin_profile": self._profile, "admin_set_channels": self._set_channels,
              "admin_unlink_telegram": self._unlink, "admin_recipients": self._recipients,
              "admin_roster_status": self._roster_status,
              "portal_access": self._portal_access, "rest_admin_dashboard_mint": self._rest_mint,
              "sys_admin_dashboard_mint": self._sys_mint, "admin_membership_add": self._membership_add,
              "admin_membership_remove": self._membership_remove, "admin_membership_reorder": self._membership_reorder,
              "admin_set_name": lambda a: self._set_person_field(a, "name"),
              "admin_tester_add": self._tester_add, "admin_tester_remove": self._tester_remove,
              "admin_testers": self._testers,
              "admin_memberships": self._memberships, "restaurant_set_mode": self._set_mode}[name]
        data = fn(args or {})
        return type("Q", (), {"execute": lambda self_: _Resp(data)})()


@pytest.fixture
def admin_db(monkeypatch):
    db = FakeAdminDb()
    monkeypatch.setattr("channels.telegram.admin_links.client_ordelo_service", db)
    monkeypatch.setattr("ordelo.admin_roster.client_ordelo_service", db)
    monkeypatch.setattr("ordelo.restaurant_mode.client_ordelo_service", db)
    monkeypatch.setattr("ordelo.dashboard_links.client_ordelo_service", db)

    async def app_url(role):
        return DASHBOARD_APP

    monkeypatch.setattr("ordelo.dashboard_links.get_dashboard_app_url_async", app_url)
    return db


DASHBOARD_APP = "https://restaurant-test.ordelo.app"
