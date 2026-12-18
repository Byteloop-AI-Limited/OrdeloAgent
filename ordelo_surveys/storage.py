"""
Telegram survey storage access (t_survey, t_survey_recipient). Thin async wrapper over the SQL functions (RPCs).
    . The logic (who may answer, first tap wins, closing, locking) lives in the database, not here.
    . RPCs and tables are DEFINED in: ordelo_datamodels/telegram/t_surveys.sql
      (keep this list and that file's header in sync whenever either changes)
    . Python function -> RPC it calls:
        upsert_survey      -> t_survey_upsert(p_slug, p_bot_key, p_audience, p_definition, p_closes_at, p_created_by)
        add_recipients     -> t_survey_add_recipients(p_survey_id, p_recipient_refs)
        pending_recipients -> t_survey_pending(p_survey_id)
        mark_sent          -> t_survey_mark_sent(p_survey_id, p_recipient_ref, p_message_ids)
        mark_failed        -> t_survey_mark_failed(p_survey_id, p_recipient_ref, p_error, p_message_ids)
        retry_failed       -> t_survey_retry_failed(p_survey_id)
        record_response    -> t_survey_respond(p_survey_id, p_tuid, p_qid, p_opt[, p_bot_key])
        remind_targets     -> t_survey_remind_targets(p_survey_id)
        mark_reminded      -> t_survey_mark_reminded(p_survey_id, p_recipient_ref, p_message_ids)
        close_survey       -> t_survey_close(p_survey_id)
        survey_report, read_answers -> t_survey_report(p_slug)
    . wrong_kind: t_survey_upsert, t_survey_add_recipients and t_survey_pending return it for a slug that is a guided demo
      (kind 'guided_demo'); the demo has its own wrapper, ordelo_surveys/demo/runs.py. cli.py turns it into exit 1 with a message.
    . validate_definition is pure Python (no RPC), defined in definition.py and re-exported here: the same rules t_survey_upsert re-checks in SQL
    . Called by: ordelo_surveys/cli.py, ordelo_surveys/send.py, ordelo_surveys/router.py
    . Uses client_ordelo_service: the RPCs are service-role only (anon is denied)
    . Supabase REST is synchronous, so every call runs in asyncio.to_thread (CLAUDE.md rule)
  Classes/Functions:
    . UpsertOutcome, RegisterOutcome, Recipient, Batch, ResponseOutcome, Report
    . validate_definition
    . upsert_survey, add_recipients, pending_recipients, mark_sent, mark_failed, retry_failed
    . record_response, remind_targets, mark_reminded, close_survey, survey_report, read_answers

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . t_survey_add_recipients (function, ordelo_datamodels/telegram/t_surveys.sql): calls (name passed to a helper)
  . t_survey_close (function, ordelo_datamodels/telegram/t_surveys.sql): calls (name passed to a helper)
  . t_survey_mark_failed (function, ordelo_datamodels/telegram/t_surveys.sql): calls (name passed to a helper)
  . t_survey_mark_reminded (function, ordelo_datamodels/telegram/t_surveys.sql): calls (name passed to a helper)
  . t_survey_mark_sent (function, ordelo_datamodels/telegram/t_surveys.sql): calls (name passed to a helper)
  . t_survey_pending (function, ordelo_datamodels/telegram/t_surveys.sql): calls (name passed to a helper)
  . t_survey_remind_targets (function, ordelo_datamodels/telegram/t_surveys.sql): calls (name passed to a helper)
  . t_survey_report (function, ordelo_datamodels/telegram/t_surveys.sql): calls (name passed to a helper)
  . t_survey_respond (function, ordelo_datamodels/telegram/t_surveys.sql): calls (name passed to a helper)
  . t_survey_retry_failed (function, ordelo_datamodels/telegram/t_surveys.sql): calls (name passed to a helper)
  . t_survey_upsert (function, ordelo_datamodels/telegram/t_surveys.sql): calls (name passed to a helper)
(end of database objects)
"""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from config import client_ordelo_service

from .definition import MAX_OPTIONS, validate_definition  # noqa: F401  (re-exported)



@dataclass(frozen=True)
class UpsertOutcome:
    result: str  # created | updated | unchanged | definition_locked | invalid_definition | unsupported_audience | wrong_kind
    survey_id: int | None = None
    error: str | None = None


@dataclass(frozen=True)
class RegisterOutcome:
    result: str  # ok | unknown_survey | closed | wrong_kind (a guided demo slug)
    added: tuple[str, ...] = ()
    existing: tuple[str, ...] = ()
    not_linked: tuple[str, ...] = ()
    unknown: tuple[str, ...] = ()
    duplicate_tuid: tuple[str, ...] = ()  # tuid already held by another recipient of the survey: NOT registered


@dataclass(frozen=True)
class Recipient:
    recipient_ref: str
    tuid: int
    tcid: int
    unanswered: tuple[str, ...] = ()
    reminder_count: int = 0


@dataclass(frozen=True)
class Batch:
    result: str  # ok | unknown_survey | closed | wrong_kind (a guided demo slug)
    definition: dict = field(default_factory=dict)
    recipients: tuple[Recipient, ...] = ()


@dataclass(frozen=True)
class ResponseOutcome:
    # recorded | already_answered | closed | not_recipient | unknown_survey | unknown_question | unknown_option
    result: str
    qid: str | None = None
    opt: str | None = None
    label: str | None = None


@dataclass(frozen=True)
class Report:
    """Survey report; recipient dicts include tcid and message_ids for card recovery."""

    result: str  # ok | unknown_survey
    survey: dict = field(default_factory=dict)
    counts: dict = field(default_factory=dict)
    recipients: tuple[dict, ...] = ()


def _result(data: Any, rpc_name: str) -> dict:
    if not isinstance(data, dict) or "result" not in data:
        raise RuntimeError(f"unexpected {rpc_name} RPC response: {data!r}")
    return data


async def _rpc(name: str, args: dict) -> Any:
    resp = await asyncio.to_thread(lambda: client_ordelo_service.rpc(name, args).execute())
    return resp.data


async def _call(name: str, args: dict) -> dict:
    return _result(await _rpc(name, args), name)


def _recipient(r: dict) -> Recipient:
    return Recipient(
        r["recipient_ref"], int(r["tuid"]), int(r["tcid"]), tuple(r.get("unanswered") or ()), int(r.get("reminder_count") or 0)
    )


def _batch(data: dict) -> Batch:
    return Batch(data["result"], data.get("definition") or {}, tuple(_recipient(r) for r in data.get("recipients") or ()))


async def upsert_survey(
    slug: str, bot_key: str, audience: str, definition: dict, closes_at: datetime | str | None, created_by: str | None
) -> UpsertOutcome:
    data = await _call(
        "t_survey_upsert",
        {
            "p_slug": slug,
            "p_bot_key": bot_key,
            "p_audience": audience,
            "p_definition": definition,
            "p_closes_at": closes_at.isoformat() if isinstance(closes_at, datetime) else closes_at,
            "p_created_by": created_by,
        },
    )
    return UpsertOutcome(data["result"], data.get("survey_id"), data.get("error"))


async def add_recipients(survey_id: int, refs: list[str]) -> RegisterOutcome:
    data = await _call("t_survey_add_recipients", {"p_survey_id": survey_id, "p_recipient_refs": list(refs)})
    return RegisterOutcome(
        data["result"],
        tuple(data.get("added") or ()),
        tuple(data.get("existing") or ()),
        tuple(data.get("not_linked") or ()),
        tuple(data.get("unknown") or ()),
        tuple(data.get("duplicate_tuid") or ()),
    )


async def pending_recipients(survey_id: int) -> Batch:
    return _batch(await _call("t_survey_pending", {"p_survey_id": survey_id}))


async def remind_targets(survey_id: int) -> Batch:
    return _batch(await _call("t_survey_remind_targets", {"p_survey_id": survey_id}))


async def mark_sent(survey_id: int, recipient_ref: str, message_ids: dict[str, int]) -> str:
    data = await _call(
        "t_survey_mark_sent", {"p_survey_id": survey_id, "p_recipient_ref": recipient_ref, "p_message_ids": message_ids}
    )
    return data["result"]


async def mark_failed(survey_id: int, recipient_ref: str, error: str, message_ids: dict[str, int]) -> str:
    data = await _call(
        "t_survey_mark_failed",
        {"p_survey_id": survey_id, "p_recipient_ref": recipient_ref, "p_error": error, "p_message_ids": message_ids},
    )
    return data["result"]


async def mark_reminded(survey_id: int, recipient_ref: str, message_ids: dict[str, int]) -> str:
    data = await _call(
        "t_survey_mark_reminded", {"p_survey_id": survey_id, "p_recipient_ref": recipient_ref, "p_message_ids": message_ids}
    )
    return data["result"]


async def retry_failed(survey_id: int) -> int:
    """Failed recipients put back to pending; returns how many (0 for an unknown survey)."""
    data = await _call("t_survey_retry_failed", {"p_survey_id": survey_id})
    return int(data.get("reset") or 0)


async def close_survey(survey_id: int) -> str:
    return (await _call("t_survey_close", {"p_survey_id": survey_id}))["result"]


async def record_response(survey_id: int, tuid: int, qid: str, opt: str, *, bot_key: str = "rider") -> ResponseOutcome:
    args = {"p_survey_id": survey_id, "p_tuid": tuid, "p_qid": qid, "p_opt": opt}
    # The four-argument rider RPC is also available before the SQL rollout.
    if bot_key != "rider":
        args["p_bot_key"] = bot_key
    data = await _call("t_survey_respond", args)
    return ResponseOutcome(data["result"], data.get("qid"), data.get("opt"), data.get("label"))


async def survey_report(slug: str) -> Report:
    data = await _call("t_survey_report", {"p_slug": slug})
    return Report(data["result"], data.get("survey") or {}, data.get("counts") or {}, tuple(data.get("recipients") or ()))


async def read_answers(slug: str) -> Report:
    """Read the survey report, including answers and card references."""
    return await survey_report(slug)
