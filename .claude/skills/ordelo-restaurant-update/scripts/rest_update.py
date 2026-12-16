#!/usr/bin/env python3
"""Change one existing restaurant's settings through the audited database functions (ordelo-restaurant-update skill).

Every write is one RPC whose restaurant is a single, exact rest_ref that was read back first. The script never writes a
table directly: it calls database functions and runs read-only, equality-filtered selects. Plan:
plans/restaurant-update-skill-plan.md. Function contracts: ../references/rpc-contracts.md.

Paths to the database
  - Admin and roster functions go through the wrappers in ordelo/admin_roster.py (asyncio.run). If that module cannot be
    imported, the same function is called through the database-operations bootstrap instead; the output says which
    path ran ("path": "admin_roster" | "bootstrap"). A failure after a call was sent is reported, never retried.
  - Every other function and every read uses the database-operations bootstrap (_bootstrap.execute_with_fallback) with
    the service-role client, because these functions are granted to service_role only.

Run from the repo root after: source .venv/bin/activate && export PYTHONPATH="$PWD" && envLoad
  python .claude/skills/ordelo-restaurant-update/scripts/rest_update.py <command> --help

Exit codes: 0 ok or no change, 2 bad input, 3 the database answered with a result other than ok.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import datetime as dt
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
ALL_DAY_CLOSED = [["00:00", "00:01"]]
REST_REF_RE = re.compile(r"^[A-Z0-9]{2,10}$")
BY_RE = re.compile(r"^operator:[a-z0-9._-]{2,32}$")
TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
PHONE_LIKE_RE = re.compile(r"^\+?\d{8,15}$")
LONDON = ZoneInfo("Europe/London")
DATE_WINDOW_DAYS = 90
BOT_KEY = "TGRAM_REST_ADMIN_BOT_USERNAME"

# RPC name -> (ordelo.admin_roster wrapper, how to build its positional args from the RPC args)
WRAPPERS: dict[str, tuple[str, Callable[[dict], tuple]]] = {
    "admin_membership_add": ("membership_add", lambda a: (a["p_rest_ref"], a["p_phone"], a["p_name"], a["p_by"], a["p_position"])),
    "admin_membership_remove": ("membership_remove", lambda a: (a["p_rest_ref"], a["p_phone"], a["p_by"])),
    "admin_membership_reorder": ("membership_reorder", lambda a: (a["p_rest_ref"], a["p_phones"], a["p_by"])),
    "admin_set_name": ("set_name", lambda a: (a["p_phone"], a["p_name"], a["p_by"])),
    "admin_set_channels": ("set_channels", lambda a: (a["p_phone"], a["p_channels"], a["p_by"])),
    "admin_unlink_telegram": ("unlink_telegram", lambda a: (a["p_phone"], a["p_by"])),
    "admin_tester_add": ("tester_add", lambda a: (a["p_rest_ref"], a["p_phone"], a["p_name"], a["p_by"])),
    "admin_tester_remove": ("tester_remove", lambda a: (a["p_rest_ref"], a["p_phone"], a["p_by"])),
    "admin_testers": ("testers", lambda a: (a["p_rest_ref"],)),
    "admin_memberships": ("memberships", lambda a: (a["p_rest_ref"],)),
    "admin_roster_status": ("roster_status", lambda a: (a["p_rest_ref"],)),
}


class InputError(Exception):
    """Bad input: unknown rest_ref, unreadable phone, hours or date. Exit code 2."""


# --------------------------------------------------------------------------------------------- pure helpers


def normalise_phone(raw: str) -> str:
    """Digits in international form, no '+'. A UK 0-prefixed 11-digit number becomes 44...; others need a country code."""
    text = (raw or "").strip()
    digits = re.sub(r"\D", "", text)
    if text.startswith("00"):
        digits = digits[2:]
    elif not text.startswith("+") and digits.startswith("0"):
        if len(digits) != 11:
            raise InputError(f"phone {raw!r}: a 0-prefixed number must be a UK 11-digit number, or add a country code")
        digits = "44" + digits[1:]
    if digits.startswith("0") or not 10 <= len(digits) <= 15:
        raise InputError(f"phone {raw!r}: give a full number with its country code (10-15 digits)")
    return digits


def mask_phone(phone: str) -> str:
    digits = phone.lstrip("+")
    return digits[:4] + "•" * max(len(digits) - 7, 1) + digits[-3:]


def masked(value: Any) -> Any:
    """Mask every phone-looking string in an output structure."""
    if isinstance(value, str):
        return mask_phone(value) if PHONE_LIKE_RE.match(value) else value
    if isinstance(value, dict):
        return {k: masked(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [masked(v) for v in value]
    return value


def check_rest_ref(raw: str) -> str:
    ref = (raw or "").strip().upper()
    if not REST_REF_RE.match(ref):
        raise InputError(f"rest_ref {raw!r} is not a restaurant reference (2-10 letters or digits)")
    return ref


def check_by(raw: str) -> str:
    if not raw or not BY_RE.match(raw):
        raise InputError("--by must be operator:<name>, for example operator:lohith")
    return raw


def london_today() -> dt.date:
    return dt.datetime.now(LONDON).date()


def check_date(raw: str, today: dt.date) -> dt.date:
    try:
        day = dt.date.fromisoformat(raw)
    except ValueError as exc:
        raise InputError(f"date {raw!r} is not YYYY-MM-DD") from exc
    if not today <= day <= today + dt.timedelta(days=DATE_WINDOW_DAYS):
        raise InputError(f"date {raw} must be between {today} and {today + dt.timedelta(days=DATE_WINDOW_DAYS)} (Europe/London)")
    return day


def minutes_of(hhmm: str) -> int:
    hours, mins = hhmm.split(":")
    return int(hours) * 60 + int(mins)


def early_close(intervals: list, cut_at: str) -> list:
    """Same cut as rest_admin_hours_close_date: keep earlier windows, cut the one containing the time, drop later ones."""
    cut = minutes_of(cut_at)
    out = []
    for start, end in intervals:
        if minutes_of(start) < cut:
            out.append([start, cut_at if minutes_of(end) > cut else end])
    return out


def own_minutes(value: Any) -> int | None:
    """The restaurant's own pickup minutes from restaurant_acceptance_state (null or '' = inherits the global default)."""
    if value in (None, ""):
        return None
    return int(value)


def parse_minutes(raw: str | None, current: int | None) -> int | None:
    if raw is None:
        return current
    if raw == "default":
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise InputError(f"minutes {raw!r}: give a whole number or 'default'") from exc


def load_json_arg(text: str | None, path: str | None) -> Any:
    try:
        if path:
            return json.loads(Path(path).read_text())
        return json.loads(text or "")
    except (OSError, ValueError) as exc:
        raise InputError(f"could not read JSON: {exc}") from exc


def handoff_message(name: str, rest_name: str, bot_username: str | None, phone: str, mode: str) -> dict:
    link = f"https://t.me/{bot_username}?start=admin" if bot_username else None
    lines = [
        f"Hi {name}, you're now an admin for {rest_name} on Ordelo.",
        f"1. Open {link or '<bot link>'} in Telegram and press Start.",
        f"2. Tap \"Share my phone number\". Use the Telegram account on the number ending {phone[-3:]}.",
        "3. Send /manage any time for a one-time link to your restaurant dashboard (it expires in 30 minutes).",
        "4. Send /demo for a short practice order, so you know how Accept, Decline and pickup times work.",
        "New-order alerts will come to Telegram once you're linked (instead of WhatsApp).",
    ]
    out = {"link": link, "message": "\n".join(lines)}
    if mode == "test":
        out["note"] = ("The restaurant is in test mode: they can link and use /manage now (the bot says it is in test "
                       "mode); order alerts start when it goes live. Add them as a tester to get test order cards.")
    return out


# --------------------------------------------------------------------------------------------- database access


def _load_bootstrap():
    scripts = Path(__file__).resolve().parents[2] / "database-operations" / "scripts"
    if str(scripts) not in sys.path:
        sys.path[:0] = [str(scripts)]
    import _bootstrap  # type: ignore

    _bootstrap.ensure_repo_on_path()
    return _bootstrap


class Db:
    """Read-only selects and RPC calls. No table write methods exist here on purpose."""

    def __init__(self, bootstrap=None):
        self._bootstrap = bootstrap
        self.paths: list[dict] = []

    def _execute(self, build):
        if self._bootstrap is None:
            self._bootstrap = _load_bootstrap()
        return self._bootstrap.execute_with_fallback(build, service=True)

    def rpc(self, name: str, args: dict) -> Any:
        return self._execute(lambda c: c.rpc(name, args).execute()).data

    def select(self, table: str, columns: str, **equals: Any) -> list[dict]:
        def build(client):
            query = client.table(table).select(columns)
            for column, value in equals.items():
                query = query.is_(column, "null") if value is None else query.eq(column, value)
            return query.execute()

        return self._execute(build).data or []

    def call(self, name: str, args: dict) -> Any:
        """Admin functions via ordelo.admin_roster; the bootstrap only if that module cannot be loaded."""
        wrapper = WRAPPERS.get(name)
        if wrapper is None:
            self.paths.append({"rpc": name, "path": "bootstrap"})
            return self.rpc(name, args)
        try:
            import ordelo.admin_roster as admin_roster  # noqa: PLC0415

            fn = getattr(admin_roster, wrapper[0])
        except Exception as exc:  # setup failure only; nothing has been sent yet
            self.paths.append({"rpc": name, "path": "bootstrap", "why": f"admin_roster unavailable: {exc}"})
            return self.rpc(name, args)
        self.paths.append({"rpc": name, "path": "admin_roster", "wrapper": wrapper[0]})
        result = asyncio.run(fn(*wrapper[1](args)))
        return dataclasses.asdict(result) if dataclasses.is_dataclass(result) else result


# --------------------------------------------------------------------------------------------- shared reads


class Run:
    def __init__(self, db: Db, args: argparse.Namespace, out=None):
        self.db = db
        self.args = args
        self.out = out or sys.stdout
        self.notes: list[str] = []
        self.status = 0

    def emit(self, step: str, **data: Any) -> None:
        record = {"step": step, **data}
        if not getattr(self.args, "reveal", False):
            record = masked(record)
        self.out.write(json.dumps(record, default=str, ensure_ascii=False) + "\n")

    def note(self, text: str) -> None:
        self.notes.append(text)

    def restaurant(self, ref: str, extra: str = "") -> dict:
        columns = "rest_ref,rest_name,mode,city,regular_city,auto_accept" + (f",{extra}" if extra else "")
        rows = self.db.select("restaurant_master", columns, rest_ref=ref)
        if len(rows) != 1:
            raise InputError(f"rest_ref {ref} matches {len(rows)} restaurants; it must match exactly one")
        row = rows[0]
        if row.get("mode") == "test":
            self.note(f"{ref} is in test mode: regular admins can link to Telegram and open the dashboard (/manage) "
                      "now; order cards go to its testers until it goes live. Hours and city edits from this tool change "
                      "only the temporary test values (a regular admin's dashboard hours edit changes the real hours).")
        return row

    def members(self, ref: str) -> dict:
        return self.db.call("admin_memberships", {"p_rest_ref": ref})

    def other_restaurants(self, phone: str, ref: str) -> list[str]:
        rows = self.db.select("admin_roster", "rest_ref", phone=phone)
        return sorted({r["rest_ref"] for r in rows if r["rest_ref"] != ref})

    def person(self, phone: str) -> dict | None:
        rows = self.db.select("restaurant_admin", "phone,name,tuid,channels", phone=phone)
        return rows[0] if rows else None

    def tester_restaurants(self, phone: str) -> list[str]:
        from postgrest.exceptions import APIError

        try:
            rows = self.db.select("restaurant_tester_membership", "rest_ref", phone=phone, removed_at=None)
        except APIError as exc:
            if exc.code not in {"42P01", "PGRST205"}:
                raise
            # Before the per-restaurant rollout, the tester flag applies to every restaurant.
            global_tester = self.db.select("restaurant_admin", "phone", phone=phone, is_tester=True)
            rows = self.db.select("restaurant_master", "rest_ref") if global_tester else []
        return sorted({row["rest_ref"] for row in rows})

    def write(self, name: str, args: dict) -> Any:
        if self.args.dry_run:
            self.emit("planned", rpc=name, args=args, notes=self.notes)
            return None
        result = self.db.call(name, args)
        self.emit("called", rpc=name, args=args, result=result, path=self.db.paths[-1:] or None)
        ok = result is True or result is False or (isinstance(result, dict) and result.get("result") == "ok")
        if not ok:
            self.status = 3
        return result

    def finish(self, **data: Any) -> int:
        self.emit("report", notes=self.notes, **data)
        return self.status


def member_rows(members: dict) -> list[dict]:
    return [{k: m.get(k) for k in ("phone", "name", "linked", "channels")} for m in (members or {}).get("members", [])]


def member_phones(members: dict) -> list[str]:
    return [m["phone"] for m in (members or {}).get("members", [])]


def was_member(members: dict, phone: str) -> bool:
    return phone in member_phones(members) or any(h.get("phone") == phone for h in (members or {}).get("history", []))


# --------------------------------------------------------------------------------------------- commands


def cmd_show(run: Run) -> int:
    ref = check_rest_ref(run.args.rest_ref)
    row = run.restaurant(ref, "regular_hours_json,service_hours_json")
    state = run.db.rpc("restaurant_acceptance_state", {"p_rest_ref": ref})
    return run.finish(restaurant=row, acceptance=state, memberships=run.members(ref),
                      roster=run.db.call("admin_roster_status", {"p_rest_ref": ref}))


def _bot_username(db: Db) -> str | None:
    rows = db.select("ordelo_config", "config_value", config_key=BOT_KEY)
    return (rows[0].get("config_value") or None) if rows else None


def cmd_admin_add(run: Run) -> int:
    a = run.args
    ref, by, phone = check_rest_ref(a.rest_ref), check_by(a.by), normalise_phone(a.phone)
    name = (a.name or "").strip()
    if not name:
        raise InputError("--name is required")
    row = run.restaurant(ref)
    before = run.members(ref)
    others = run.other_restaurants(phone, ref)
    if others:
        run.note(f"This number is already an admin of {', '.join(others)}.")
    person = run.person(phone)
    if person and person.get("name") and person["name"] != name:
        others_txt = f" It is also shown for {', '.join(others)}." if others else ""
        run.note(f"Name changes from {person['name']!r} to {name!r} (the name is per person).{others_txt}")
    if person and person.get("tuid"):
        run.note("This number is already linked to Telegram; /manage works once the roster includes it.")
    tester_refs = run.tester_restaurants(phone)
    if tester_refs:
        run.note(f"This number is a tester of {', '.join(tester_refs)}.")
    if run.db.rpc("is_overwatch", {"p_phone": phone}):
        run.note("This number is in overwatch_list.")
    run.emit("preflight", restaurant=row, members=member_phones(before), phone=phone, name=name)
    if phone in member_phones(before):
        run.note("Already an active admin of this restaurant; nothing to add.")
    else:
        run.write("admin_membership_add", {"p_rest_ref": ref, "p_phone": phone, "p_name": name, "p_by": by,
                                           "p_position": a.position})
    if a.dry_run:
        return run.finish(handoff=handoff_message(name, row["rest_name"], None, phone, row["mode"]))
    after = run.members(ref)
    roster = run.db.select("restaurant_master", "admins", rest_ref=ref)[0].get("admins") or []
    return run.finish(members=member_phones(after), on_roster_in_force=phone in roster,
                      handoff=handoff_message(name, row["rest_name"], _bot_username(run.db), phone, row["mode"]))


def _leftovers(run: Run, phone: str, ref: str) -> dict:
    person = run.person(phone) or {}
    return {"other_restaurants": run.other_restaurants(phone, ref), "is_tester": bool(run.tester_restaurants(phone)),
            "overwatch": bool(run.db.rpc("is_overwatch", {"p_phone": phone})), "telegram_linked": bool(person.get("tuid"))}


def cmd_admin_remove(run: Run) -> int:
    a = run.args
    ref, by, phone = check_rest_ref(a.rest_ref), check_by(a.by), normalise_phone(a.phone)
    row = run.restaurant(ref)
    before = run.members(ref)
    run.emit("preflight", restaurant=row, members=member_phones(before), phone=phone)
    run.write("admin_membership_remove", {"p_rest_ref": ref, "p_phone": phone, "p_by": by})
    if a.dry_run:
        return run.finish()
    left = _leftovers(run, phone, ref)
    if left["telegram_linked"] and not (left["other_restaurants"] or left["is_tester"] or left["overwatch"]):
        run.note("Still linked to Telegram with no remaining access; admin-unlink is available if wanted.")
    run.note("Portal sessions end on the next click; WhatsApp caches can hold the old list for up to an hour.")
    return run.finish(members=member_phones(run.members(ref)), leftovers=left)


def _person_preflight(run: Run, unlink: bool = False) -> tuple[str, str, str]:
    a = run.args
    ref, by, phone = check_rest_ref(a.rest_ref), check_by(a.by), normalise_phone(a.phone)
    row = run.restaurant(ref)
    members = run.members(ref)
    if not (was_member(members, phone) if unlink else phone in member_phones(members)):
        raise InputError(f"this number is not {'a current or past' if unlink else 'an active'} admin of {ref}")
    others = run.other_restaurants(phone, ref)
    if others:
        run.note(f"This change is per person, so it also applies to {', '.join(others)}.")
    run.emit("preflight", restaurant=row, phone=phone, person=run.person(phone))
    return ref, by, phone


def cmd_admin_name(run: Run) -> int:
    _, by, phone = _person_preflight(run)
    run.write("admin_set_name", {"p_phone": phone, "p_name": run.args.name.strip(), "p_by": by})
    return run.finish(person=None if run.args.dry_run else run.person(phone))


def cmd_admin_channels(run: Run) -> int:
    _, by, phone = _person_preflight(run)
    channels = [c.strip() for c in run.args.channels.split(",") if c.strip()]
    run.write("admin_set_channels", {"p_phone": phone, "p_channels": channels, "p_by": by})
    return run.finish(person=None if run.args.dry_run else run.person(phone))


def cmd_admin_unlink(run: Run) -> int:
    ref, by, phone = _person_preflight(run, unlink=True)
    run.write("admin_unlink_telegram", {"p_phone": phone, "p_by": by})
    return run.finish(leftovers=None if run.args.dry_run else _leftovers(run, phone, ref))


def cmd_admin_tester(run: Run) -> int:
    """Change one restaurant's tester roster through its audited RPC."""
    a = run.args
    ref, by, phone, want = check_rest_ref(a.rest_ref), check_by(a.by), normalise_phone(a.phone), a.set == "on"
    row = run.restaurant(ref)
    current = run.db.call("admin_testers", {"p_rest_ref": ref})
    active = [entry["phone"] for entry in current.get("testers", [])]
    run.emit("preflight", restaurant=row, phone=phone, testers=active, set_tester=want)
    if (phone in active) == want:
        run.note(f"Already {'a tester' if want else 'not a tester'} of {ref}; nothing to change.")
        return run.finish(testers=current)
    if not want and len(active) == 1 and row['mode'] == 'test':
        run.note("This is the last tester in test mode; removal will return last_tester.")
    if want:
        run.write("admin_tester_add", {"p_rest_ref": ref, "p_phone": phone, "p_name": a.name, "p_by": by})
    else:
        run.write("admin_tester_remove", {"p_rest_ref": ref, "p_phone": phone, "p_by": by})
    return run.finish(testers=None if a.dry_run else run.db.call("admin_testers", {"p_rest_ref": ref}))


def cmd_admin_reorder(run: Run) -> int:
    a = run.args
    ref, by = check_rest_ref(a.rest_ref), check_by(a.by)
    phones = [normalise_phone(p) for p in a.phones.split(",") if p.strip()]
    run.emit("preflight", restaurant=run.restaurant(ref), members=member_phones(run.members(ref)), new_order=phones)
    run.write("admin_membership_reorder", {"p_rest_ref": ref, "p_phones": phones, "p_by": by})
    return run.finish(members=None if a.dry_run else member_phones(run.members(ref)))


def cmd_link_status(run: Run) -> int:
    ref = check_rest_ref(run.args.rest_ref)
    row = run.restaurant(ref)
    roster = run.db.call("admin_roster_status", {"p_rest_ref": ref}) or []
    # In test the roster in force is the testers; regular members can still link, so show their link state too.
    members = member_rows(run.members(ref)) if row["mode"] == "test" else None
    if run.args.phone:
        phone = normalise_phone(run.args.phone)
        roster = [r for r in roster if r.get("phone") == phone]
        members = None if members is None else [m for m in members if m.get("phone") == phone]
        if not roster and not members:
            run.note("Not on the roster in force and not a regular member of this restaurant.")
    extra = {} if members is None else {"regular_members": members}
    return run.finish(mode=row["mode"], roster=roster, **extra)


def _setting(run: Run, ref: str, by: str, setting: str, key: str | None, value: Any) -> Any:
    return run.write("restaurant_setting_change", {"p_rest_ref": ref, "p_setting": setting, "p_key": key, "p_new": value,
                                                   "p_by": by, "p_via": "operator", "p_session": None})


def cmd_city(run: Run) -> int:
    a = run.args
    ref, by = check_rest_ref(a.rest_ref), check_by(a.by)
    city = (a.city or "").strip()
    if not city:
        raise InputError("--city must not be empty")
    row = run.restaurant(ref)
    riders = sum(1 for r in run.db.select("rider_master", "town", status="active")
                 if (r.get("town") or "").lower() == city.lower())
    if riders == 0:
        run.note(f"No active riders have town {city!r}; dispatch for {ref} would find no rider until some do.")
    run.note("The storefront town comes from utils_common/web_ordering/common.py RESTAURANTS, not this value.")
    run.emit("preflight", restaurant=row, active_riders_in_town=riders)
    _setting(run, ref, by, "city", None, city)
    after = None if a.dry_run else run.db.select("restaurant_master", "city,regular_city", rest_ref=ref)[0]
    return run.finish(after=after)


def _valid_day(run: Run, intervals: Any, label: str) -> None:
    if not isinstance(intervals, list) or not run.db.rpc("service_hours_valid_day", {"p_intervals": intervals}):
        raise InputError(f"{label}: hours must be a list of up to 6 [\"HH:MM\",\"HH:MM\"] windows, start < end <= 48:00, no overlap")


def _hours_before(run: Run, ref: str) -> tuple[dict, dict]:
    row = run.restaurant(ref, "regular_hours_json,service_hours_json")
    hours = row["service_hours_json"] if row["mode"] == "test" else row["regular_hours_json"]
    return row, hours or {}


def cmd_hours_day(run: Run) -> int:
    a = run.args
    ref, by = check_rest_ref(a.rest_ref), check_by(a.by)
    if a.day not in DAYS:
        raise InputError(f"--day must be one of {', '.join(DAYS)}")
    intervals = load_json_arg(a.intervals, None)
    _valid_day(run, intervals, a.day)
    row, hours = _hours_before(run, ref)
    run.emit("preflight", rest_ref=ref, mode=row["mode"], day=a.day, before=hours.get(a.day), after=intervals)
    _setting(run, ref, by, "hours_weekly", a.day, intervals)
    return run.finish()


def cmd_hours_week(run: Run) -> int:
    a = run.args
    ref, by = check_rest_ref(a.rest_ref), check_by(a.by)
    week = load_json_arg(a.json, a.json_file)
    if not isinstance(week, dict) or set(week) != set(DAYS):
        raise InputError(f"the week must have exactly the keys {', '.join(DAYS)}")
    for day in DAYS:
        _valid_day(run, week[day], day)
    row, hours = _hours_before(run, ref)
    run.emit("preflight", rest_ref=ref, mode=row["mode"], before={d: hours.get(d) for d in DAYS}, after=week,
             kept_dates=sorted((hours.get("dates") or {}).keys()))
    _setting(run, ref, by, "hours_weekly", None, week)
    return run.finish()


def _date_write(run: Run, ref: str, by: str, day: dt.date, value: list | None, hours: dict, row: dict) -> int:
    run.emit("preflight", rest_ref=ref, mode=row["mode"], date=day.isoformat(),
             before=(hours.get("dates") or {}).get(day.isoformat()), after=value)
    run.note("Old restaurant-agents builds cannot read date overrides (docs/to-do.md); WhatsApp-agent restaurants "
             "need the newer build deployed.")
    _setting(run, ref, by, "hours_date", day.isoformat(), value)
    return run.finish()


def cmd_date_close(run: Run) -> int:
    a = run.args
    ref, by = check_rest_ref(a.rest_ref), check_by(a.by)
    day = check_date(a.date, london_today())
    row, hours = _hours_before(run, ref)
    if a.from_time is None:
        value = ALL_DAY_CLOSED
    else:
        if not TIME_RE.match(a.from_time):
            raise InputError("--from must be HH:MM")
        base = run.db.rpc("service_hours_day", {"p_hours": hours, "p_date": day.isoformat(), "p_use_dates": True}) or []
        value = early_close(base, a.from_time) or ALL_DAY_CLOSED
        _valid_day(run, value, day.isoformat())
    return _date_write(run, ref, by, day, value, hours, row)


def cmd_date_special(run: Run) -> int:
    a = run.args
    ref, by = check_rest_ref(a.rest_ref), check_by(a.by)
    day = check_date(a.date, london_today())
    intervals = load_json_arg(a.intervals, None)
    value = intervals if intervals else ALL_DAY_CLOSED
    _valid_day(run, value, day.isoformat())
    row, hours = _hours_before(run, ref)
    return _date_write(run, ref, by, day, value, hours, row)


def cmd_date_clear(run: Run) -> int:
    a = run.args
    ref, by = check_rest_ref(a.rest_ref), check_by(a.by)
    day = check_date(a.date, london_today())
    row, hours = _hours_before(run, ref)
    return _date_write(run, ref, by, day, None, hours, row)


def _acceptance_args(a: argparse.Namespace, state: dict) -> tuple[bool, int | None, int | None]:
    auto = state.get("auto_accept") is True if a.auto_accept is None else a.auto_accept == "on"
    delivery = parse_minutes(a.delivery_min, own_minutes((state.get("delivery") or {}).get("own")))
    collection = parse_minutes(a.collection_min, own_minutes((state.get("collection") or {}).get("own")))
    return auto, delivery, collection


def cmd_acceptance(run: Run) -> int:
    a = run.args
    ref, by = check_rest_ref(a.rest_ref), check_by(a.by)
    run.restaurant(ref)
    for attempt in (1, 2):
        state = run.db.rpc("restaurant_acceptance_state", {"p_rest_ref": ref})
        if not isinstance(state, dict) or state.get("result") != "ok":
            run.emit("preflight", state=state)
            run.status = 3
            return run.finish()
        auto, delivery, collection = _acceptance_args(a, state)
        run.emit("preflight", attempt=attempt, before=state,
                 after={"auto_accept": auto, "delivery_minutes": delivery, "collection_minutes": collection})
        result = run.write("restaurant_acceptance_apply", {
            "p_rest_ref": ref, "p_auto_accept": auto, "p_delivery_minutes": delivery,
            "p_collection_minutes": collection, "p_version": state["version"], "p_by": by, "p_via": "operator",
            "p_session": None})
        if not (isinstance(result, dict) and result.get("result") == "stale"):
            break
        run.status = 0  # one re-read after a stale version
    return run.finish()


# --------------------------------------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Change one restaurant's settings through the audited database functions.")
    sub = p.add_subparsers(dest="command", required=True)

    def command(name: str, fn, *, rest_ref=True, write=True, help_text=""):
        sp = sub.add_parser(name, help=help_text)
        if rest_ref:
            sp.add_argument("--rest-ref", required=True)
        if write:
            sp.add_argument("--by", required=True, help="operator:<name of the person asking>")
            sp.add_argument("--dry-run", action="store_true", help="preflight and print the planned call only")
        sp.add_argument("--reveal", action="store_true", help="print phone numbers unmasked (local debugging)")
        sp.set_defaults(fn=fn)
        if not write:
            sp.set_defaults(dry_run=False)
        return sp

    command("show", cmd_show, write=False, help_text="read-only snapshot of a restaurant")
    sp = command("admin-add", cmd_admin_add, help_text="add a regular admin")
    sp.add_argument("--phone", required=True)
    sp.add_argument("--name", required=True)
    sp.add_argument("--position", type=int, default=None)
    command("admin-remove", cmd_admin_remove, help_text="soft-remove a regular admin").add_argument("--phone", required=True)
    sp = command("admin-name", cmd_admin_name, help_text="rename an admin (per person)")
    sp.add_argument("--phone", required=True)
    sp.add_argument("--name", required=True)
    sp = command("admin-channels", cmd_admin_channels, help_text="set alert channels (per person)")
    sp.add_argument("--phone", required=True)
    sp.add_argument("--channels", required=True, help="telegram, whatsapp or telegram,whatsapp")
    command("admin-unlink", cmd_admin_unlink, help_text="clear an admin's Telegram link (per person)").add_argument(
        "--phone", required=True)
    sp = command("admin-tester", cmd_admin_tester, help_text="add or remove a tester for one restaurant")
    sp.add_argument("--phone", required=True)
    sp.add_argument("--name", default=None)
    sp.add_argument("--set", choices=("on", "off"), required=True)
    command("admin-reorder", cmd_admin_reorder, help_text="set the admin order").add_argument(
        "--phones", required=True, help="comma-separated, every active admin once")
    command("link-status", cmd_link_status, write=False, help_text="roster in force and Telegram link state").add_argument(
        "--phone", default=None)
    command("city", cmd_city, help_text="change the city").add_argument("--city", required=True)
    sp = command("hours-day", cmd_hours_day, help_text="set one weekday's regular hours")
    sp.add_argument("--day", required=True)
    sp.add_argument("--intervals", required=True, help='JSON, e.g. [["12:00","22:00"]]; [] = closed that day')
    sp = command("hours-week", cmd_hours_week, help_text="replace the whole regular week (dates are kept)")
    group = sp.add_mutually_exclusive_group(required=True)
    group.add_argument("--json")
    group.add_argument("--json-file")
    sp = command("date-close", cmd_date_close, help_text="close one date, all day or from a time")
    sp.add_argument("--date", required=True)
    sp.add_argument("--from", dest="from_time", default=None, help="HH:MM early close; omit for all day")
    sp = command("date-special", cmd_date_special, help_text="special hours for one date")
    sp.add_argument("--date", required=True)
    sp.add_argument("--intervals", required=True)
    command("date-clear", cmd_date_clear, help_text="remove one date's override").add_argument("--date", required=True)
    sp = command("acceptance", cmd_acceptance, help_text="auto-accept and default pickup minutes")
    sp.add_argument("--auto-accept", choices=("on", "off"), default=None)
    sp.add_argument("--delivery-min", default=None, help="1-180 or 'default'")
    sp.add_argument("--collection-min", default=None, help="1-180 or 'default'")
    return p


def main(argv: list[str] | None = None, db: Db | None = None, out=None) -> int:
    args = build_parser().parse_args(argv)
    run = Run(db or Db(), args, out)
    try:
        return args.fn(run)
    except InputError as exc:
        run.emit("bad_input", error=str(exc), notes=run.notes)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
