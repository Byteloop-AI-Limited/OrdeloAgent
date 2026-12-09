"""Send a Telegram survey to riders, remind, close or report on it.

    python scripts/send_survey.py FILE [--dry-run | --send | --remind | --report | --close | --retry-failed] [--only RIDER_ID ...]

--dry-run (default) validates the file and prints the plan; it writes nothing, contacts nobody and needs no config or AWS access.
--send registers the survey and its recipients, then sends every message to each pending recipient.
--only limits the run to the listed rider ids (a smoke test to yourself first). CAUTION: once ANY recipient was sent to
  (even an --only smoke test) the definition is locked; changing the file then needs a NEW slug.
--retry-failed puts failed riders back to pending; the next --send then resends ALL messages of the survey to them
  (riders may see the earlier messages twice).
closes_at (optional): ISO-8601 WITH a timezone offset, e.g. 2026-12-31T23:59:00+00:00 (or null).
Exit codes: 0 ok; 1 failure (send failed, a send reached Telegram but could not be recorded, database/bot error);
  2 invalid file or arguments; 3 --send finished but some riders were NOT registered (not linked to Telegram,
  unknown rider id, or sharing a Telegram user with another rider): they received nothing.
Definition file format: scripts/surveys/golive-readiness.json. Storage: channels/telegram/surveys.py.
"""

import argparse
import asyncio
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from channels.telegram.survey_definition import validate_definition  # dependency-free: --dry-run needs no config

CREATED_BY = "scripts/send_survey.py"


def _surveys():
    """The storage wrapper, imported lazily: it imports config (AWS secrets), which --dry-run must not need."""
    from channels.telegram import surveys

    return surveys


def _bot():
    from config.tgram_setting import rider_bot

    if rider_bot is None:
        raise RuntimeError("rider bot is not configured")
    return rider_bot


def load_file(path: str) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("survey file must be a JSON object")
    return data


def definition_of(data: dict) -> dict:
    d: dict = {"messages": data.get("messages")}
    if data.get("reminder_text") is not None:
        d["reminder_text"] = data["reminder_text"]
    return d


def check_file(data: dict) -> list[str]:
    errors = validate_definition(definition_of(data))
    closes = data.get("closes_at")
    if closes is not None:
        try:
            if not isinstance(closes, str) or datetime.fromisoformat(closes).tzinfo is None:
                raise ValueError
        except ValueError:
            errors.append("closes_at must be null or ISO-8601 with a timezone offset, e.g. 2026-12-31T23:59:00+00:00")
    if not isinstance(data.get("slug"), str) or not data["slug"]:
        errors.append("slug is required")
    if not isinstance(data.get("recipients", []), list):
        errors.append("recipients must be a list")
    return errors


_PLACEHOLDER_RE = re.compile(r"(?:<|&lt;)([A-Z][A-Z_]*)(?:>|&gt;)")


def unfilled_placeholders(data: dict) -> list[str]:
    """Template markers such as <DATE> (or &lt;DATE&gt;) still present in any text a rider would see."""
    texts = [m.get("text") or "" for m in data.get("messages") or []]
    texts += [o.get("label") or "" for m in data.get("messages") or [] for o in m.get("options") or []]
    texts.append(data.get("reminder_text") or "")
    return sorted({f"<{name}>" for t in texts for name in _PLACEHOLDER_RE.findall(t)})


def _recipients(data: dict, only: list[str] | None) -> list[str]:
    refs = list(dict.fromkeys(str(r) for r in data.get("recipients") or []))
    if only:
        missing = [o for o in only if o not in refs]
        if missing:
            raise ValueError(f"--only ids not in the file's recipients: {', '.join(missing)}")
        refs = [r for r in refs if r in only]
    return refs


def _plan(data: dict, refs: list[str]) -> None:
    print(f"DRY RUN (nothing written, nothing sent): survey {data['slug']} -> {data.get('bot_key')}/{data.get('audience')}")
    print(f"Each recipient gets {len(data['messages'])} messages in this order:")
    for m in data["messages"]:
        kind = "question " + " | ".join(f"{o['key']}={o['label']}" for o in m["options"]) if m.get("options") else "text"
        print(f"  [{m['id']}] {kind}: {m['text'][:70]!r}")
    print(f"Recipients ({len(refs)}): {', '.join(refs) or 'none'}")


def _print_summary(s) -> None:
    print(f"Sent: {s.sent}  Failed: {s.failed}  Unrecorded: {len(s.unrecorded)}")
    for ref, err in s.errors.items():
        print(f"  failed {ref}: {err}")
    if s.unrecorded:
        print("!!! DELIVERED BUT NOT RECORDED IN THE DATABASE (do NOT resend blindly; fix the records by hand):", file=sys.stderr)
        for ref, ids in s.unrecorded.items():
            print(f"!!!   rider {ref}: message_ids={json.dumps(ids)}", file=sys.stderr)


async def _close_bot(bot) -> None:
    try:
        await bot.session.close()
    except Exception:  # noqa: BLE001 - closing is housekeeping
        pass


async def _send(data: dict, refs: list[str]) -> int:
    from channels.telegram.survey_send import send_survey

    surveys = _surveys()
    definition = definition_of(data)
    up = await surveys.upsert_survey(
        data["slug"], data.get("bot_key", "rider"), data.get("audience", "rider"), definition, data.get("closes_at"), CREATED_BY
    )
    if up.result not in ("created", "updated", "unchanged"):
        extra = f": {up.error}" if up.error else ""
        print(f"Survey not saved ({up.result}){extra}", file=sys.stderr)
        if up.result == "definition_locked":
            print(
                "The survey definition cannot change: a recipient was already sent to (for example by an --only smoke test).\n"
                "Use a NEW slug in the file to send a changed survey, or restore the file to the definition that was sent.",
                file=sys.stderr,
            )
        return 1
    print(f"Survey {data['slug']} (id {up.survey_id}): {up.result}")
    reg = await surveys.add_recipients(up.survey_id, refs)
    if reg.result != "ok":
        print(f"Recipients not registered ({reg.result})", file=sys.stderr)
        return 1
    for label, group in (("added", reg.added), ("already registered", reg.existing),
                         ("not linked to Telegram", reg.not_linked), ("unknown rider id", reg.unknown),
                         ("same Telegram user as another rider (duplicate tuid)", reg.duplicate_tuid)):
        print(f"  {label}: {', '.join(group) or '-'}")
    skipped = [*reg.not_linked, *reg.unknown, *reg.duplicate_tuid]
    batch = await surveys.pending_recipients(up.survey_id)
    if batch.result != "ok":
        print(f"Cannot send ({batch.result})", file=sys.stderr)
        return 1
    todo = [r for r in batch.recipients if not refs or r.recipient_ref in refs]
    bot = _bot()
    try:
        summary = await send_survey(bot, up.survey_id, batch.definition, todo)
    finally:
        await _close_bot(bot)
    _print_summary(summary)
    if summary.failed or summary.unrecorded:
        return 1
    if skipped:
        print(
            f"!!! {len(skipped)} rider(s) were NOT registered and received NOTHING: {', '.join(skipped)}.\n"
            "!!! Link them to Telegram / fix their rider ids or rider_master, then run --send again. Exit code 3.",
            file=sys.stderr,
        )
        return 3
    return 0


async def _find(data: dict):
    rep = await _surveys().survey_report(data["slug"])
    if rep.result != "ok":
        print(f"Unknown survey {data['slug']}", file=sys.stderr)
        return None
    return rep


async def _remind(data: dict, refs: list[str] | None) -> int:
    from channels.telegram.survey_send import send_reminders

    surveys = _surveys()
    rep = await _find(data)
    if rep is None:
        return 1
    sid = rep.survey["survey_id"]
    batch = await surveys.remind_targets(sid)
    if batch.result != "ok":
        print(f"Cannot remind ({batch.result})", file=sys.stderr)
        return 1
    todo = [r for r in batch.recipients if not refs or r.recipient_ref in refs]
    counts = {r["recipient_ref"]: int(r.get("reminder_count") or 0) for r in rep.recipients}
    print(f"Reminding {len(todo)} recipients with unanswered questions")
    bot = _bot()
    try:
        summary = await send_reminders(bot, sid, batch.definition, todo, counts=counts)
    finally:
        await _close_bot(bot)
    _print_summary(summary)
    return 1 if summary.failed or summary.unrecorded else 0


async def _report(data: dict) -> int:
    rep = await _find(data)
    if rep is None:
        return 1
    s = rep.survey
    print(f"Survey {s['slug']} (id {s['survey_id']}) {'OPEN' if s.get('is_open') else 'CLOSED'}")
    print("Counts: " + ", ".join(f"{k}={v}" for k, v in rep.counts.items()))
    qids = [m["id"] for m in s.get("definition", {}).get("messages", []) if m.get("options")]
    print("rider | name | state | " + " | ".join(qids))
    for r in rep.recipients:
        answers = r.get("answers") or {}
        cells = [(answers.get(q) or {}).get("opt", "-") for q in qids]
        state = r["send_state"] + (f" ({r['send_error']})" if r.get("send_error") else "")
        print(f"{r['recipient_ref']} | {r.get('name') or '-'} | {state} | " + " | ".join(cells))
    return 0


async def _close(data: dict) -> int:
    rep = await _find(data)
    if rep is None:
        return 1
    print(f"Survey {data['slug']}: {await _surveys().close_survey(rep.survey['survey_id'])}")
    return 0


async def _retry(data: dict) -> int:
    rep = await _find(data)
    if rep is None:
        return 1
    print(f"Failed recipients put back to pending: {await _surveys().retry_failed(rep.survey['survey_id'])}. Run --send to resend ALL messages of the survey to them.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("file", help="survey definition JSON")
    mode = parser.add_mutually_exclusive_group()
    for name in ("dry-run", "send", "remind", "report", "close", "retry-failed"):
        mode.add_argument(f"--{name}", dest="mode", action="store_const", const=name)
    parser.add_argument("--only", nargs="+", metavar="RIDER_ID", help="restrict to these rider ids")
    args = parser.parse_args(argv)
    mode_name = args.mode or "dry-run"
    try:
        data = load_file(args.file)
        errors = check_file(data)
        if errors:
            print("Invalid survey file:", file=sys.stderr)
            for e in errors:
                print(f"  - {e}", file=sys.stderr)
            return 2
        refs = _recipients(data, args.only)
    except (OSError, ValueError) as exc:  # includes json errors
        print(f"Cannot use survey file: {exc}", file=sys.stderr)
        return 2
    placeholders = unfilled_placeholders(data)
    if mode_name == "dry-run":
        _plan(data, refs)
        if placeholders:
            print(f"WARNING: fill in {', '.join(placeholders)} before --send (sent messages cannot be recalled).")
        return 0
    if mode_name in ("send", "remind") and placeholders:
        print(f"Refusing to {mode_name}: the file still contains {', '.join(placeholders)}.", file=sys.stderr)
        return 2
    if mode_name == "send" and not refs:
        print("No recipients in the file (or after --only).", file=sys.stderr)
        return 2
    try:
        if mode_name == "send":
            return asyncio.run(_send(data, refs))
        if mode_name == "remind":
            return asyncio.run(_remind(data, refs if args.only else None))
        return asyncio.run({"report": _report, "close": _close, "retry-failed": _retry}[mode_name](data))
    except Exception:
        # A PostgREST or Telegram error can carry tokens or request data. Print no traceback or details.
        print(f"Survey {mode_name} failed. Check database and bot access and retry.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
