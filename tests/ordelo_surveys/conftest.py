"""Fixtures for the survey package tests: FakeSurveyDb (in-memory mimic of the t_survey_* RPCs) and shared Telegram fakes."""

from __future__ import annotations

import pytest

# Shared Telegram test fakes stay in tests/channels/telegram/conftest.py; re-exported so these tests can request them.
from tests.channels.telegram.conftest import (  # noqa: F401  (fixtures)
    FakeResp, callback_update, inbox_db, message_update, recording_bot, rider_db,
)


class FakeSurveyDb:
    """In-memory mimic of the 11 t_survey_* SQL functions (ordelo_datamodels/telegram/t_surveys.sql): same results and rules.

    riders: rider_id -> (tuid, tcid) or None for a rider who is not linked to Telegram. Change this fake with the SQL.
    """

    def __init__(self):
        self.surveys: dict[int, dict] = {}
        self.riders: dict[str, tuple[int, int] | None] = {}
        self.names: dict[str, str] = {}
        self.rpc_names: list[str] = []
        self.demo_slugs: set[str] = set()  # slugs that are guided demos: the survey RPCs answer wrong_kind
        self.closed_by_time: set[int] = set()  # survey ids whose closes_at has passed
        self.fail = False
        self._next_id = 1

    def add_rider(self, rider_id, tuid=None, name=None, linked=True):
        self.riders[rider_id] = (tuid, tuid) if linked and tuid is not None else None
        if name:
            self.names[rider_id] = name

    # -- helpers
    def _survey_by_slug(self, slug):
        return next((s for s in self.surveys.values() if s["slug"] == slug), None)

    def _is_closed(self, s):
        return s["closed_at"] is not None or s["id"] in self.closed_by_time

    def recipient_of(self, survey_id, ref):
        return self.surveys[survey_id]["recipients"].get(ref)

    # -- RPCs
    def _upsert(self, a):
        import re

        from ordelo_surveys.definition import validate_definition

        if a["p_bot_key"] not in ("rider", "rest_admin") or a["p_audience"] != "rider":
            return {"result": "unsupported_audience"}
        if a["p_slug"] in self.demo_slugs:
            return {"result": "wrong_kind", "survey_id": 99}
        if not isinstance(a["p_slug"], str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,63}", a["p_slug"]):
            return {"result": "invalid_definition", "error": "slug must match ^[a-z0-9][a-z0-9-]{2,63}$"}
        errs = validate_definition(a["p_definition"])
        if errs:
            return {"result": "invalid_definition", "error": errs[0]}
        s = self._survey_by_slug(a["p_slug"])
        if s is None:
            sid = self._next_id
            self._next_id += 1
            self.surveys[sid] = dict(id=sid, slug=a["p_slug"], bot_key=a["p_bot_key"], audience=a["p_audience"],
                                     definition=a["p_definition"], closes_at=a["p_closes_at"], closed_at=None, recipients={})
            return {"result": "created", "survey_id": sid}
        if s["bot_key"] != a["p_bot_key"]:
            return {"result": "definition_locked", "survey_id": s["id"]}
        same_def = s["definition"] == a["p_definition"]
        if not same_def and any(r["send_state"] != "pending" for r in s["recipients"].values()):
            s["closes_at"] = a["p_closes_at"]
            return {"result": "definition_locked", "survey_id": s["id"]}
        changed = (not same_def) or s["closes_at"] != a["p_closes_at"]
        s.update(definition=a["p_definition"], closes_at=a["p_closes_at"])
        return {"result": "updated" if changed else "unchanged", "survey_id": s["id"]}

    def _add(self, a):
        s = self.surveys.get(a["p_survey_id"])
        if s is None:
            return {"result": "unknown_survey"}
        if s["slug"] in self.demo_slugs:
            return {"result": "wrong_kind"}
        if self._is_closed(s):
            return {"result": "closed", "added": [], "existing": [], "not_linked": [], "unknown": [], "duplicate_tuid": []}
        out = dict(result="ok", added=[], existing=[], not_linked=[], unknown=[], duplicate_tuid=[])
        for ref in sorted(set(a["p_recipient_refs"] or [])):  # SQL: SELECT DISTINCT ... ORDER BY
            if ref not in self.riders:
                out["unknown"].append(ref)
            elif self.riders[ref] is None:
                out["not_linked"].append(ref)
            elif any(r["tuid"] == self.riders[ref][0] and r["recipient_ref"] != ref for r in s["recipients"].values()):
                out["duplicate_tuid"].append(ref)
            elif ref in s["recipients"]:
                out["existing"].append(ref)
            else:
                tuid, tcid = self.riders[ref]
                s["recipients"][ref] = dict(recipient_ref=ref, tuid=tuid, tcid=tcid, send_state="pending", send_error=None,
                                            message_ids={}, answers={}, first_responded_at=None, reminder_count=0)
                out["added"].append(ref)
        return out

    def _recips(self, s, pred):
        return [dict(recipient_ref=r["recipient_ref"], tuid=r["tuid"], tcid=r["tcid"], **extra)
                for r in sorted(s["recipients"].values(), key=lambda r: r["recipient_ref"]) if (extra := pred(s, r)) is not None]

    def _pending(self, a):
        s = self.surveys.get(a["p_survey_id"])
        if s is None:
            return {"result": "unknown_survey"}
        if s["slug"] in self.demo_slugs:
            return {"result": "wrong_kind"}
        if self._is_closed(s):
            return {"result": "closed", "survey_id": s["id"]}
        rows = self._recips(s, lambda s, r: {} if r["send_state"] == "pending" else None)
        return {"result": "ok", "survey_id": s["id"], "definition": s["definition"], "recipients": rows}

    def _mark(self, a, state, error=None, reminded=False):
        s = self.surveys.get(a["p_survey_id"])
        r = s and s["recipients"].get(a["p_recipient_ref"])
        if r is None:
            return {"result": "unknown_recipient"}
        if not reminded and r["send_state"] != "pending":
            return {"result": "not_pending"}
        r["message_ids"].update(a["p_message_ids"] or {})
        if reminded:
            r["reminder_count"] += 1
        else:
            r.update(send_state=state, send_error=(error or None) and error[:500])
        return {"result": "ok"}

    def _retry(self, a):
        s = self.surveys.get(a["p_survey_id"])
        if s is None:
            return {"result": "unknown_survey"}
        failed = [r for r in s["recipients"].values() if r["send_state"] == "failed"]
        for r in failed:
            r.update(send_state="pending", send_error=None)
        return {"result": "ok", "reset": len(failed)}

    def _respond(self, a):
        s = self.surveys.get(a["p_survey_id"])
        if s is None or s["bot_key"] != a.get("p_bot_key", "rider"):
            return {"result": "unknown_survey"}
        r = next((x for x in s["recipients"].values() if x["tuid"] == a["p_tuid"]), None)
        if r is None:
            return {"result": "not_recipient"}
        qs = {m["id"]: m for m in s["definition"]["messages"] if m.get("options")}
        label_of = lambda q, k: next(o["label"] for o in qs[q]["options"] if o["key"] == k)  # noqa: E731
        qid, opt = a["p_qid"], a["p_opt"]
        if qid in r["answers"]:
            stored = r["answers"][qid]["opt"]
            return {"result": "already_answered", "qid": qid, "opt": stored, "label": label_of(qid, stored)}
        if self._is_closed(s):
            return {"result": "closed"}
        if qid not in qs:
            return {"result": "unknown_question", "qid": qid}
        if opt not in [o["key"] for o in qs[qid]["options"]]:
            return {"result": "unknown_option", "qid": qid, "opt": opt}
        r["answers"][qid] = {"opt": opt, "at": "now"}
        r["first_responded_at"] = r["first_responded_at"] or "now"
        return {"result": "recorded", "qid": qid, "opt": opt, "label": label_of(qid, opt)}

    def _remind(self, a):
        s = self.surveys.get(a["p_survey_id"])
        if s is None:
            return {"result": "unknown_survey"}
        if self._is_closed(s):
            return {"result": "closed"}
        qids = [m["id"] for m in s["definition"]["messages"] if m.get("options")]

        def pred(s, r):
            un = [q for q in qids if q not in r["answers"]]
            return {"unanswered": un} if r["send_state"] == "sent" and un else None

        return {"result": "ok", "definition": s["definition"], "recipients": self._recips(s, pred)}

    def _close(self, a):
        s = self.surveys.get(a["p_survey_id"])
        if s is None:
            return {"result": "unknown_survey"}
        if s["closed_at"] is not None:
            return {"result": "already_closed"}
        s["closed_at"] = "now"
        return {"result": "closed"}

    def _report(self, a):
        s = self._survey_by_slug(a["p_slug"])
        if s is None:
            return {"result": "unknown_survey"}
        rs = sorted(s["recipients"].values(), key=lambda r: r["recipient_ref"])
        counts = dict(
            recipients=len(rs),
            pending=sum(r["send_state"] == "pending" for r in rs),
            sent=sum(r["send_state"] == "sent" for r in rs),
            failed=sum(r["send_state"] == "failed" for r in rs),
            responded=sum(r["first_responded_at"] is not None for r in rs),
            no_response=sum(r["send_state"] == "sent" and r["first_responded_at"] is None for r in rs),
        )
        survey = dict(survey_id=s["id"], slug=s["slug"], bot_key=s["bot_key"], audience=s["audience"], closes_at=s["closes_at"],
                      closed_at=s["closed_at"], is_open=not self._is_closed(s), created_at="now", definition=s["definition"])
        rows = [dict(recipient_ref=r["recipient_ref"], name=self.names.get(r["recipient_ref"]), send_state=r["send_state"],
                     send_error=r["send_error"], sent_at=None, first_responded_at=r["first_responded_at"],
                     reminder_count=r["reminder_count"], answers=r["answers"], tcid=r["tcid"],
                     message_ids=dict(r["message_ids"])) for r in rs]
        return {"result": "ok", "survey": survey, "counts": counts, "recipients": rows}

    def rpc(self, name, args=None):
        self.rpc_names.append(name)
        if self.fail:
            raise RuntimeError("survey db down")
        fn = {
            "t_survey_upsert": self._upsert, "t_survey_add_recipients": self._add, "t_survey_pending": self._pending,
            "t_survey_mark_sent": lambda a: self._mark(a, "sent"),
            "t_survey_mark_failed": lambda a: self._mark(a, "failed", a["p_error"]),
            "t_survey_retry_failed": self._retry, "t_survey_respond": self._respond, "t_survey_remind_targets": self._remind,
            "t_survey_mark_reminded": lambda a: self._mark(a, None, reminded=True),
            "t_survey_close": self._close, "t_survey_report": self._report,
        }[name]
        data = fn(args or {})
        return type("Q", (), {"execute": lambda self_: FakeResp(data)})()


@pytest.fixture
def survey_db(monkeypatch):
    db = FakeSurveyDb()
    monkeypatch.setattr("ordelo_surveys.storage.client_ordelo_service", db)
    return db


class FakeRunDb:
    """In-memory mimic of the six t_survey_run_* SQL functions (ordelo_datamodels/telegram/t_surveys.sql): same results, same
    check orders. Change this fake with the SQL (the contract is mirrored in ordelo_surveys/demo/runs.py).

    riders: tuid -> dict(rider_id, name, tcid). admins: tuid -> dict(phone, name, tcid, on_roster) for the restaurant bot
    (t_demo_identity: a restaurant admin is linked AND on a roster; ref = phone digits, name = Telegram first name).
    now: the database clock (tick(minutes) moves it).

    Contract with the restaurant demo (plans/telegram-restaurant-demo-plan.md section 6): bot_key comes from p_definition->>'bot_key' ('rider' when missing; only 'rider' or
    'rest_admin', else invalid_definition; a survey row whose bot_key differs -> invalid_definition); start/active/answer return the
    generic keys ref/name for both bots and rider_id/rider_name only for bot 'rider'; report rows get ref/name (rider_id for riders
    only) and counts get people; a step is any ^[a-z0-9_]{1,12}$ except 'done' (else bad_step; only the answer RPC completes a run).
    """

    def __init__(self):
        import datetime as dt

        self.dt = dt
        self.now = dt.datetime(2026, 12, 9, 12, 0, tzinfo=dt.timezone.utc)
        self.surveys: dict[str, dict] = {}  # slug -> dict(survey_id, kind, definition)
        self.riders: dict[int, dict] = {}
        self.admins: dict[int, dict] = {}
        self.runs: dict[int, dict] = {}
        self.invited: dict[str, set[str]] = {}  # invite slug -> rider ids with send_state 'sent'
        self.rpc_names: list[str] = []
        self.rpc_args: list[tuple[str, dict]] = []
        self.fail = False
        self._next_run = 1
        self._next_survey = 1

    # -- test helpers
    def add_rider(self, rider_id, tuid, name="Sam", tcid="same", linked=True):
        self.riders[tuid] = dict(rider_id=rider_id, name=name, tcid=(tuid if tcid == "same" else tcid) if linked else None)

    def add_admin(self, phone, tuid, name="Ada", tcid="same", linked=True, on_roster=True):
        """A restaurant admin for the restaurant bot: linked = tuid + tcid set; on_roster = the phone is on a restaurant's list."""
        self.admins[tuid] = dict(phone=phone, name=name, tcid=(tuid if tcid == "same" else tcid) if linked else None,
                                 on_roster=on_roster)

    def set_kind(self, slug, kind, bot_key="rider"):
        if slug not in self.surveys:
            self.surveys[slug] = dict(survey_id=self._next_survey, kind=kind, definition={}, bot_key=bot_key)
            self._next_survey += 1
        self.surveys[slug]["kind"] = kind

    def tick(self, minutes):
        self.now += self.dt.timedelta(minutes=minutes)

    def runs_of(self, tuid):
        return [r for r in self.runs.values() if r["tuid"] == tuid]

    def active_of(self, tuid):
        return next((r for r in self.runs.values() if r["tuid"] == tuid and r["state"] == "active"), None)

    # -- helpers
    def _ttl(self, survey_id):
        s = next(s for s in self.surveys.values() if s["survey_id"] == survey_id)
        return self.dt.timedelta(minutes=int((s["definition"] or {}).get("run_ttl_minutes") or 30))

    def _expired(self, run):
        return run["state"] == "active" and run["expires_at"] <= self.now

    def _touch(self, run):
        run["updated_at"] = self.now
        run["expires_at"] = self.now + self._ttl(run["survey_id"])

    def _bot_of(self, survey_id):
        return next(s for s in self.surveys.values() if s["survey_id"] == survey_id).get("bot_key") or "rider"

    def _identity(self, bot_key, tuid):
        """t_demo_identity(bot_key, tuid): (ref, name, tcid) or None."""
        if bot_key == "rider":
            r = self.riders.get(tuid)
            return (r["rider_id"], r["name"], r["tcid"]) if r and r["tcid"] is not None else None
        if bot_key == "rest_admin":
            a = self.admins.get(tuid)
            return (a["phone"], a["name"], a["tcid"]) if a and a["tcid"] is not None and a["on_roster"] else None
        return None

    @staticmethod
    def _who(bot_key, ref, name):
        """The identity keys of a start/active/answer answer: ref/name always, rider_id/rider_name for the rider bot only."""
        return {"ref": ref, "name": name, **({"rider_id": ref, "rider_name": name} if bot_key == "rider" else {})}

    def _slug_of(self, survey_id):
        return next(k for k, s in self.surveys.items() if s["survey_id"] == survey_id)

    def _owned(self, a):
        """The shared prefix of advance/answer/abandon: unknown_run, not_owner."""
        run = self.runs.get(a["p_run_id"])
        if run is None:
            return None, {"result": "unknown_run"}
        if run["tuid"] != a["p_tuid"]:
            return run, {"result": "not_owner"}
        return run, None

    # -- RPCs
    def _start(self, a):
        import re

        d = a["p_definition"]
        slug = a["p_slug"]
        q = d.get("question") if isinstance(d, dict) else None
        if (not isinstance(d, dict) or d.get("kind") != "guided_demo" or not isinstance(d.get("steps"), list) or not d["steps"]
                or not isinstance(q, dict) or not isinstance(q.get("options"), list) or not q["options"]
                or not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,63}", slug)):
            return {"result": "invalid_definition", "error": "definition is not a valid guided demo"}
        if "run_ttl_minutes" in d:
            ttl = d["run_ttl_minutes"]
            if isinstance(ttl, bool) or not isinstance(ttl, int) or not 1 <= ttl <= 99999:
                return {"result": "invalid_definition", "error": "run_ttl_minutes must be a positive integer"}
        bot_key = d["bot_key"] if "bot_key" in d else "rider"  # only a MISSING key means rider; null or "" is invalid
        if bot_key not in ("rider", "rest_admin"):
            return {"result": "invalid_definition", "error": "bot_key must be rider or rest_admin"}
        s = self.surveys.get(slug)
        if s is not None and s["kind"] != "guided_demo":
            return {"result": "wrong_kind"}
        if s is not None and (s.get("bot_key") or "rider") != bot_key:
            return {"result": "invalid_definition", "error": "bot_key cannot change"}
        who = self._identity(bot_key, a["p_tuid"])  # the SQL checks the person BEFORE it upserts the survey
        if who is None:
            return {"result": "not_linked"}
        ref, name, tcid = who
        if s is None:
            s = self.surveys[slug] = dict(survey_id=self._next_survey, kind="guided_demo", definition=d, bot_key=bot_key)
            self._next_survey += 1
        s["definition"] = d  # never locked
        old = next((r for r in self.runs.values() if r["tuid"] == a["p_tuid"] and r["state"] == "active"
                    and r["survey_id"] == s["survey_id"]), None)  # only this demo's run: a rider run of the same person stays
        abandoned = None
        if old is not None:
            old.update(state="abandoned", abandon_reason="restarted")
            abandoned = old["run_id"]
        run_no = max([r["run_no"] for r in self.runs.values() if r["survey_id"] == s["survey_id"]
                      and r["recipient_ref"] == ref] or [0]) + 1
        rid = self._next_run
        self._next_run += 1
        self.runs[rid] = dict(run_id=rid, survey_id=s["survey_id"], recipient_ref=ref, tuid=a["p_tuid"],
                              tcid=tcid, run_no=run_no, definition_sha=a["p_definition_sha"], step="intro",
                              state="active", abandon_reason=None, message_ids={}, answers={}, started_at=self.now,
                              updated_at=self.now, expires_at=self.now + self._ttl(s["survey_id"]), completed_at=None)
        return {"result": "started", "run_id": rid, "run_no": run_no, "survey_id": s["survey_id"],
                **self._who(bot_key, ref, name), "tcid": tcid, "abandoned_run_id": abandoned}

    def _active(self, a):
        s = self.surveys.get(a["p_slug"])
        if s is None or s["kind"] != "guided_demo":
            return {"result": "none"}
        run = next((r for r in self.runs.values() if r["tuid"] == a["p_tuid"] and r["state"] == "active"
                    and r["survey_id"] == s["survey_id"]), None)
        if run is None:
            return {"result": "none"}
        if self._expired(run):
            run.update(state="abandoned", abandon_reason="expired")
            return {"result": "expired"}
        bot_key = self._bot_of(run["survey_id"])
        name = (self._identity(bot_key, run["tuid"]) or (None, None))[1]  # NULL once the person is no longer linked
        return {"result": "active", "run_id": run["run_id"], "run_no": run["run_no"], "step": run["step"],
                "message_ids": dict(run["message_ids"]), **self._who(bot_key, run["recipient_ref"], name), "tcid": run["tcid"],
                "definition_sha": run["definition_sha"]}

    def _advance(self, a):
        import re

        to = a["p_to_step"] or ""
        run = self.runs.get(a["p_run_id"])
        # As the SQL: any ^[a-z0-9_]{1,12}$ except 'done' (only the answer RPC completes a run), for every bot.
        legal = re.fullmatch(r"[a-z0-9_]{1,12}", to) is not None and to != "done"
        if not legal:
            return {"result": "bad_step"}
        run, err = self._owned(a)
        if err:
            return err
        if run["state"] != "active":
            return {"result": "not_active", "step": run["step"]}
        if self._expired(run):
            run.update(state="abandoned", abandon_reason="expired")
            return {"result": "expired", "step": run["step"]}
        if run["step"] != a["p_from_step"]:
            return {"result": "stale", "step": run["step"]}
        run["step"] = a["p_to_step"]
        run["message_ids"].update(a.get("p_message_ids") or {})
        self._touch(run)
        return {"result": "ok", "step": run["step"]}

    def _answer(self, a):
        run, err = self._owned(a)
        if err:
            return err
        s = next(s for s in self.surveys.values() if s["survey_id"] == run["survey_id"])
        q = s["definition"]["question"]
        label = lambda o: next((x["label"] for x in q["options"] if x["key"] == o), None)  # noqa: E731
        bot_key = self._bot_of(run["survey_id"])
        info = dict(qid=a["p_qid"], run_no=run["run_no"],
                    **self._who(bot_key, run["recipient_ref"], (self._identity(bot_key, run["tuid"]) or (None, None))[1]))
        if a["p_qid"] in run["answers"]:
            stored = run["answers"][a["p_qid"]]["opt"]
            return {"result": "already_answered", **info, "opt": stored, "label": label(stored)}
        if run["state"] != "active":
            return {"result": "not_active"}
        if self._expired(run):
            run.update(state="abandoned", abandon_reason="expired")
            return {"result": "expired"}
        if run["step"] != "question":
            return {"result": "stale", "step": run["step"]}
        if a["p_qid"] != q["id"]:
            return {"result": "unknown_question", "qid": a["p_qid"]}
        if label(a["p_opt"]) is None:
            return {"result": "unknown_option", "qid": a["p_qid"], "opt": a["p_opt"]}
        run["answers"][a["p_qid"]] = {"opt": a["p_opt"], "at": self.now.isoformat()}
        run.update(state="completed", completed_at=self.now, step="done")
        return {"result": "recorded", **info, "opt": a["p_opt"], "label": label(a["p_opt"])}

    def _abandon(self, a):
        run, err = self._owned(a)
        if err:
            return err
        if run["state"] != "active":
            return {"result": "not_active"}
        run.update(state="abandoned", abandon_reason=a["p_reason"])
        return {"result": "abandoned"}

    def _report(self, a):
        s = self.surveys.get(a["p_slug"])
        if s is None:
            return {"result": "unknown_survey"}
        if s["kind"] != "guided_demo":
            return {"result": "wrong_kind"}
        invited = self.invited.get(a.get("p_invite_slug") or "", set())
        q = s["definition"]["question"]["id"]
        by_rider: dict[str, list[dict]] = {}
        for r in self.runs.values():
            if r["survey_id"] == s["survey_id"]:
                by_rider.setdefault(r["recipient_ref"], []).append(r)
        bot_key = s.get("bot_key") or "rider"
        names = ({v["rider_id"]: v["name"] for v in self.riders.values()} if bot_key == "rider"
                 else {v["phone"]: v["name"] for v in self.admins.values()})
        rows = []
        for rid in sorted(set(by_rider) | invited):
            rs = sorted(by_rider.get(rid, []), key=lambda r: r["run_no"])
            done = [r for r in rs if r["state"] == "completed"]
            latest = done[-1] if done else None
            name = (self._identity(bot_key, rs[-1]["tuid"]) or (None, None))[1] if rs else names.get(rid)  # as t_demo_identity
            rows.append(dict(**({"rider_id": rid} if bot_key == "rider" else {}), ref=rid, name=name, runs=len(rs),
                             completed_runs=len(done),
                             latest_answer=latest["answers"][q]["opt"] if latest else None,
                             latest_answer_at=latest["answers"][q]["at"] if latest else None,
                             last_started_at=rs[-1]["started_at"].isoformat() if rs else None,
                             active=any(r["state"] == "active" and not self._expired(r) for r in rs), invited=rid in invited))
        all_runs = [r for rs in by_rider.values() for r in rs]
        counts = dict(riders=len(by_rider), people=len(by_rider), runs=len(all_runs),
                      completed_runs=sum(r["state"] == "completed" for r in all_runs),
                      in_progress=sum(r["state"] == "active" and not self._expired(r) for r in all_runs),
                      latest_yes=sum(x["latest_answer"] == "y" for x in rows), latest_no=sum(x["latest_answer"] == "n" for x in rows),
                      invited=len(invited), invited_not_run=len([i for i in invited if i not in by_rider]))
        return {"result": "ok", "survey": dict(survey_id=s["survey_id"], slug=a["p_slug"], kind=s["kind"], updated_at="now"),
                "counts": counts, "riders": rows}

    def rpc(self, name, args=None):
        self.rpc_names.append(name)
        self.rpc_args.append((name, dict(args or {})))
        if self.fail:
            raise RuntimeError("run db down")
        fn = {"t_survey_run_start": self._start, "t_survey_run_active": self._active, "t_survey_run_advance": self._advance,
              "t_survey_run_answer": self._answer, "t_survey_run_abandon": self._abandon,
              "t_survey_run_report": self._report}[name]
        data = fn(args or {})
        return type("Q", (), {"execute": lambda self_: FakeResp(data)})()


@pytest.fixture
def run_db(monkeypatch):
    db = FakeRunDb()
    monkeypatch.setattr("ordelo_surveys.demo.runs.client_ordelo_service", db)
    return db
