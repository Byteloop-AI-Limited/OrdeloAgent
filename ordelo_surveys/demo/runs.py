"""
Guided demo run storage (t_survey_run, plus the guided_demo row in t_survey). Thin async wrapper over the SQL functions (RPCs).
    . The logic (who owns a run, step compare-and-set, one active run per rider, lazy expiry, first answer wins) lives in the
      database, not here. The router only shows the result.
    . RPCs and tables are DEFINED in: ordelo_datamodels/telegram/t_surveys.sql
      (keep this list and that file's header in sync whenever either changes)
    . Python function -> RPC it calls:
        start_run   -> t_survey_run_start(p_slug, p_definition, p_definition_sha, p_tuid, p_created_by)
        active_run  -> t_survey_run_active(p_slug, p_tuid)
        advance     -> t_survey_run_advance(p_run_id, p_tuid, p_from_step, p_to_step, p_message_ids)
        answer      -> t_survey_run_answer(p_run_id, p_tuid, p_qid, p_opt)
        abandon     -> t_survey_run_abandon(p_run_id, p_tuid, p_reason)
        run_report  -> t_survey_run_report(p_slug, p_invite_slug)
    . Every function raises RuntimeError on an RPC answer with no (or an unknown) "result": a changed contract must be loud.
    . message_ids holds int values keyed by name (intro, offer, card, headsup, pickup, dropoff, question) and one non-message
      entry, pickup_ts (epoch seconds of the demo job's pickup time), so every bubble of one run shows the same time.
    . Called by: ordelo_surveys/demo/router.py, ordelo_surveys/cli.py (--report)
    . Uses client_ordelo_service: the RPCs are service-role only (anon is denied)
    . Supabase REST is synchronous, so every call runs in asyncio.to_thread (CLAUDE.md rule)
  Classes/Functions:
    . StartOutcome, ActiveRun, AdvanceOutcome, AnswerOutcome, AbandonOutcome, RunReport
    . start_run, active_run, advance, answer, abandon, run_report

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . t_survey_run_start (function, ordelo_datamodels/telegram/t_surveys.sql): calls (name passed to a helper)
  . t_survey_run_active (function, ordelo_datamodels/telegram/t_surveys.sql): calls (name passed to a helper)
  . t_survey_run_advance (function, ordelo_datamodels/telegram/t_surveys.sql): calls (name passed to a helper)
  . t_survey_run_answer (function, ordelo_datamodels/telegram/t_surveys.sql): calls (name passed to a helper)
  . t_survey_run_abandon (function, ordelo_datamodels/telegram/t_surveys.sql): calls (name passed to a helper)
  . t_survey_run_report (function, ordelo_datamodels/telegram/t_surveys.sql): calls (name passed to a helper)
(end of database objects)
"""

import asyncio
from dataclasses import dataclass, field
from typing import Any

from config import client_ordelo_service

START_RESULTS = frozenset({"started", "not_linked", "invalid_definition", "wrong_kind"})
ACTIVE_RESULTS = frozenset({"active", "none", "expired"})
ADVANCE_RESULTS = frozenset({"ok", "bad_step", "unknown_run", "not_owner", "not_active", "expired", "stale"})
ANSWER_RESULTS = frozenset({
    "recorded", "already_answered", "unknown_run", "not_owner", "not_active", "expired", "stale", "unknown_question",
    "unknown_option",
})
ABANDON_RESULTS = frozenset({"abandoned", "unknown_run", "not_owner", "not_active"})
REPORT_RESULTS = frozenset({"ok", "unknown_survey", "wrong_kind"})


@dataclass(frozen=True)
class StartOutcome:
    result: str  # started | not_linked | invalid_definition | wrong_kind
    run_id: int | None = None
    run_no: int | None = None
    survey_id: int | None = None
    rider_id: str | None = None
    rider_name: str | None = None
    tcid: int | None = None
    abandoned_run_id: int | None = None
    error: str | None = None


@dataclass(frozen=True)
class ActiveRun:
    result: str  # active | none | expired
    run_id: int | None = None
    run_no: int | None = None
    step: str | None = None
    message_ids: dict = field(default_factory=dict)
    rider_id: str | None = None
    rider_name: str | None = None
    tcid: int | None = None
    definition_sha: str | None = None


@dataclass(frozen=True)
class AdvanceOutcome:
    result: str  # ok | unknown_run | not_owner | not_active | expired | stale (bad_step raises, see advance)
    step: str | None = None


@dataclass(frozen=True)
class AnswerOutcome:
    # recorded | already_answered | unknown_run | not_owner | not_active | expired | stale | unknown_question | unknown_option
    result: str
    qid: str | None = None
    opt: str | None = None
    label: str | None = None
    run_no: int | None = None
    rider_id: str | None = None
    rider_name: str | None = None


@dataclass(frozen=True)
class AbandonOutcome:
    result: str  # abandoned | unknown_run | not_owner | not_active


@dataclass(frozen=True)
class RunReport:
    result: str  # ok | unknown_survey | wrong_kind
    survey: dict = field(default_factory=dict)
    counts: dict = field(default_factory=dict)
    riders: tuple[dict, ...] = ()


def _outcome(data: Any, rpc_name: str, allowed: frozenset[str]) -> dict:
    if not isinstance(data, dict) or data.get("result") not in allowed:
        raise RuntimeError(f"unexpected {rpc_name} RPC response: {data!r}")
    return data


async def _call(name: str, args: dict, allowed: frozenset[str]) -> dict:
    resp = await asyncio.to_thread(lambda: client_ordelo_service.rpc(name, args).execute())
    return _outcome(resp.data, name, allowed)


async def start_run(slug: str, definition: dict, sha: str, tuid: int, created_by: str | None) -> StartOutcome:
    d = await _call(
        "t_survey_run_start",
        {"p_slug": slug, "p_definition": definition, "p_definition_sha": sha, "p_tuid": tuid, "p_created_by": created_by},
        START_RESULTS,
    )
    return StartOutcome(d["result"], d.get("run_id"), d.get("run_no"), d.get("survey_id"), d.get("rider_id"),
                        d.get("rider_name"), d.get("tcid"), d.get("abandoned_run_id"), d.get("error"))


async def active_run(slug: str, tuid: int) -> ActiveRun:
    d = await _call("t_survey_run_active", {"p_slug": slug, "p_tuid": tuid}, ACTIVE_RESULTS)
    return ActiveRun(d["result"], d.get("run_id"), d.get("run_no"), d.get("step"), d.get("message_ids") or {},
                     d.get("rider_id"), d.get("rider_name"), d.get("tcid"), d.get("definition_sha"))


async def advance(run_id: int, tuid: int, from_step: str, to_step: str, message_ids: dict | None = None) -> AdvanceOutcome:
    """Compare-and-set the run's step. from_step == to_step only records message ids and touches the expiry.
    A to_step the database does not know (result bad_step) is a bug in the caller: it raises RuntimeError."""
    d = await _call(
        "t_survey_run_advance",
        {"p_run_id": run_id, "p_tuid": tuid, "p_from_step": from_step, "p_to_step": to_step,
         "p_message_ids": message_ids or {}},
        ADVANCE_RESULTS,
    )
    if d["result"] == "bad_step":
        raise RuntimeError(f"t_survey_run_advance refused the step {to_step!r} (bad_step)")
    return AdvanceOutcome(d["result"], d.get("step"))


async def answer(run_id: int, tuid: int, qid: str, opt: str) -> AnswerOutcome:
    d = await _call("t_survey_run_answer", {"p_run_id": run_id, "p_tuid": tuid, "p_qid": qid, "p_opt": opt}, ANSWER_RESULTS)
    return AnswerOutcome(d["result"], d.get("qid"), d.get("opt"), d.get("label"), d.get("run_no"), d.get("rider_id"),
                         d.get("rider_name"))


async def abandon(run_id: int, tuid: int, reason: str) -> AbandonOutcome:
    d = await _call("t_survey_run_abandon", {"p_run_id": run_id, "p_tuid": tuid, "p_reason": reason}, ABANDON_RESULTS)
    return AbandonOutcome(d["result"])


async def run_report(slug: str, invite_slug: str | None = None) -> RunReport:
    d = await _call("t_survey_run_report", {"p_slug": slug, "p_invite_slug": invite_slug}, REPORT_RESULTS)
    return RunReport(d["result"], d.get("survey") or {}, d.get("counts") or {}, tuple(d.get("riders") or ()))
