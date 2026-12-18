"""Send a Telegram survey to riders, remind, close or report on it.

    python -m ordelo_surveys FILE [--dry-run | --send | --remind | --report | --close | --retry-failed] [--only RIDER_ID ...]

Simulated offer files ("kind": "sim_offer") support --dry-run, --send, --report, --close and --resume.
  --riders replaces file recipients; --run selects a run (otherwise the latest locally recorded run).
  Dry run checks eligibility in the database; send drives reminders until the run closes.
Guided demo files ("kind": "guided_demo", e.g. ordelo_surveys/surveys/rider-demo-v1.json): the file's "bot_key" picks the demo's
  adapter through ordelo_surveys/demo/registry.py (rider, rest_admin).
  --dry-run validates the file and prints every bubble fully rendered (name "Alex") with its button labels, rich messages as an
  outline; it needs no secrets (the restaurant file loads the real card and receipt models through an offline import shim);
  --report [--invite-slug SLUG] prints the run counts and one row per rider (SLUG = the invite survey, to list riders who were
  invited but never ran the demo); the restaurant report prints each admin's phone MASKED and has no invite slug (it is refused,
  exit 2); --send, --remind, --close and --retry-failed refuse (exit 2): riders and admins start a demo themselves with /demo.
Ordinary survey --dry-run (default) validates and prints the plan without config, writes or sends.
--send registers the survey and its recipients, then sends every message to each pending recipient.
--only limits the run to the listed rider ids (a smoke test to yourself first). CAUTION: once ANY recipient was sent to
  (even an --only smoke test) the definition is locked; changing the file then needs a NEW slug.
--retry-failed puts failed riders back to pending; the next --send then resends ALL messages of the survey to them
  (riders may see the earlier messages twice).
closes_at (optional): ISO-8601 WITH a timezone offset, e.g. 2026-12-31T23:59:00+00:00 (or null).
Exit codes: 0 ok; 1 failure (send failed, a send reached Telegram but could not be recorded, database/bot error);
  2 invalid file or arguments (or a mode a guided demo file does not support); 3 --send finished but some riders were NOT registered (not linked to Telegram,
  unknown rider id, or sharing a Telegram user with another rider): they received nothing.
Definition file format: ordelo_surveys/surveys/golive-readiness.json. Storage: ordelo_surveys/storage.py.
(scripts/send_survey.py is a thin shim that calls main(), so the old command still works.)
"""

import argparse
import asyncio
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from ordelo_surveys.definition import validate_definition  # dependency-free: --dry-run needs no config

CREATED_BY = "scripts/send_survey.py"  # unchanged: stored in t_survey.created_by, kept stable across the move


WRONG_KIND_HELP = (
    "This slug belongs to a guided demo (kind guided_demo), not a survey. A demo is never sent: riders start it with /demo.\n"
    "Use a different slug for a survey, or run the demo file with --report."
)


def _surveys():
    """The storage wrapper, imported lazily: it imports config (AWS secrets), which --dry-run must not need."""
    from ordelo_surveys import storage as surveys

    return surveys


def _bot(bot_key: str = "rider"):
    from config.tgram_setting import rest_admin_bot, rider_bot

    bot = {"rider": rider_bot, "rest_admin": rest_admin_bot}[bot_key]
    if bot is None:
        raise RuntimeError(f"{bot_key} bot is not configured")
    return bot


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


def is_demo(data: dict) -> bool:
    return data.get("kind") == "guided_demo"


def check_file(data: dict) -> list[str]:
    errors = validate_definition(definition_of(data))
    if data.get("bot_key", "rider") not in ("rider", "rest_admin") or data.get("audience", "rider") != "rider":
        errors.append("survey audience must be rider and bot_key must be rider or rest_admin")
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
    texts += [m["demo_button"]["label"] for m in data.get("messages") or [] if "demo_button" in m]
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
        print(f"  [{m['id']}] {kind}\n{m['text']}")
        if button := m.get("demo_button"):
            print(f"  Demo button: {button['label']} → {button['target']}")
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
    from ordelo_surveys.send import send_survey

    surveys = _surveys()
    definition = definition_of(data)
    up = await surveys.upsert_survey(
        data["slug"], data.get("bot_key", "rider"), data.get("audience", "rider"), definition, data.get("closes_at"), CREATED_BY
    )
    if up.result not in ("created", "updated", "unchanged"):
        extra = f": {up.error}" if up.error else ""
        print(f"Survey not saved ({up.result}){extra}", file=sys.stderr)
        if up.result == "wrong_kind":
            print(WRONG_KIND_HELP, file=sys.stderr)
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
        if reg.result == "wrong_kind":
            print(WRONG_KIND_HELP, file=sys.stderr)
        return 1
    for label, group in (("added", reg.added), ("already registered", reg.existing),
                         ("not linked to Telegram", reg.not_linked), ("unknown rider id", reg.unknown),
                         ("same Telegram user as another rider (duplicate tuid)", reg.duplicate_tuid)):
        print(f"  {label}: {', '.join(group) or '-'}")
    skipped = [*reg.not_linked, *reg.unknown, *reg.duplicate_tuid]
    batch = await surveys.pending_recipients(up.survey_id)
    if batch.result != "ok":
        print(f"Cannot send ({batch.result})", file=sys.stderr)
        if batch.result == "wrong_kind":
            print(WRONG_KIND_HELP, file=sys.stderr)
        return 1
    todo = [r for r in batch.recipients if not refs or r.recipient_ref in refs]
    bot = _bot(data.get("bot_key", "rider"))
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
    from ordelo_surveys.send import send_reminders

    surveys = _surveys()
    rep = await _find(data)
    if rep is None:
        return 1
    sid = rep.survey["survey_id"]
    batch = await surveys.remind_targets(sid)
    if batch.result != "ok":
        print(f"Cannot remind ({batch.result})", file=sys.stderr)
        if batch.result == "wrong_kind":
            print(WRONG_KIND_HELP, file=sys.stderr)
        return 1
    todo = [r for r in batch.recipients if not refs or r.recipient_ref in refs]
    counts = {r["recipient_ref"]: int(r.get("reminder_count") or 0) for r in rep.recipients}
    print(f"Reminding {len(todo)} recipients with unanswered questions")
    bot = _bot(rep.survey["bot_key"])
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
    questions = [m for m in s.get("definition", {}).get("messages", []) if m.get("options")]
    qids = [m["id"] for m in questions]
    for question in questions:
        qid = question["id"]
        counts = Counter(((r.get("answers") or {}).get(qid) or {}).get("opt") for r in rep.recipients)
        print(f"  {qid}: " + ", ".join(f"{o['label']}={counts[o['key']]}" for o in question["options"]))
    print("rider | name | state | " + " | ".join(qids))
    for r in rep.recipients:
        answers = r.get("answers") or {}
        cells = [(answers.get(q) or {}).get("opt", "-") for q in qids]
        state = r["send_state"] + (f" ({r['send_error']})" if r.get("send_error") else "")
        print(f"{r['recipient_ref']} | {r.get('name') or '-'} | {state} | " + " | ".join(cells))
    return 0


def _print_demo_dry_run(data: dict, parts) -> None:
    items = parts.render.storyboard(data)
    print(f"DRY RUN (nothing written, nothing sent): guided demo {data['slug']} -> {data.get('bot_key')}/{data.get('audience')}")
    print(parts.render.dry_run_header(data, len(items)))
    for i, it in enumerate(items, 1):
        print(f"\n===== {i}. {it.label} =====")
        print(it.text)
        if it.markup is not None:
            for row in it.markup.inline_keyboard:
                print("   " + " ".join(f"[{b.text}]" for b in row))


async def _demo_report(data: dict, invite_slug: str | None, parts) -> int:
    from ordelo_surveys.demo import runs

    rep = await runs.run_report(data["slug"], invite_slug)
    if rep.result != "ok":
        print(f"Demo report not available ({rep.result}){': ' + WRONG_KIND_HELP if rep.result == 'wrong_kind' else ''}", file=sys.stderr)
        return 1
    s = rep.survey
    print(f"Demo {s.get('slug')} (id {s.get('survey_id')}, {s.get('kind')}) updated {s.get('updated_at') or '-'}")
    hidden = getattr(parts.definition, "HIDDEN_COUNTS", ())  # e.g. the restaurant demo has no "riders"
    print("Counts: " + ", ".join(f"{k}={v}" for k, v in rep.counts.items() if k not in hidden))
    mask_ref = getattr(parts.definition, "MASK_REF", False)
    if mask_ref:
        from channels.telegram.ops_alerts import mask  # an admin's ref is a phone number: never print it whole
    print(f"{parts.definition.REF_LABEL} | name | runs | completed | latest answer | latest answer at | last started | active | invited")
    for r in rep.riders:
        print(" | ".join(str(x if x is not None else "-") for x in (
            mask(r.get("ref")) if mask_ref and r.get("ref") else r.get("ref"), r.get("name"), r.get("runs"), r.get("completed_runs"), r.get("latest_answer"),
            r.get("latest_answer_at"), r.get("last_started_at"), "yes" if r.get("active") else "no",
            "yes" if r.get("invited") else "no")))
    return 0


def _demo_parts(bot_key):
    """The adapter's pure modules (definition, render) for this bot, or None with a message printed (the caller exits 2)."""
    from types import SimpleNamespace

    from ordelo_surveys.demo import registry

    if bot_key not in registry.KNOWN:
        print("Invalid demo file:", file=sys.stderr)
        print(f"  - bot_key must be one of: {', '.join(registry.KNOWN)}", file=sys.stderr)
        return None
    if not registry.ready(bot_key):
        print(f"Guided demo for bot_key {bot_key!r} is not available yet.", file=sys.stderr)
        return None
    return SimpleNamespace(definition=registry.adapter_module(bot_key, "definition"), render=registry.adapter_module(bot_key, "render"))


def _main_demo(args, data: dict, mode_name: str) -> int:
    parts = _demo_parts(data.get("bot_key"))
    if parts is None:
        return 2
    errors = parts.definition.validate_demo(data)
    if errors:
        print("Invalid demo file:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 2
    if args.invite_slug and not getattr(parts.definition, "INVITE_SLUG_OK", True):
        print(f"--invite-slug is not available for {data['slug']}: there is no invite for it. {parts.definition.START_HINT}",
              file=sys.stderr)
        return 2
    if mode_name == "dry-run":
        try:
            _print_demo_dry_run(data, parts)
        except RuntimeError as exc:  # e.g. the restaurant demo cannot load the real card and receipt models (builders.ModelsUnavailable)
            print(f"Cannot render the demo: {exc}", file=sys.stderr)
            return 2
        return 0
    if mode_name != "report":
        usage = getattr(parts.definition, "USAGE_HINT", "Use --dry-run or --report [--invite-slug SLUG].")
        print(f"Refusing to {mode_name}: {data['slug']} is a guided demo. {parts.definition.START_HINT} {usage}", file=sys.stderr)
        return 2
    try:
        return asyncio.run(_demo_report(data, args.invite_slug, parts))
    except Exception:
        print("Demo report failed. Check database access and retry.", file=sys.stderr)
        return 1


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


def _sim_pointer(slug: str) -> Path:
    import hashlib
    import os
    root = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local' / 'state')) / 'ordelo-surveys'
    return root / (hashlib.sha256(slug.encode()).hexdigest() + '.run')


def _sim_run_slug(data, requested):
    if requested:
        if not requested.startswith(data['slug'] + '-'):
            raise ValueError('Run slug does not belong to this file')
        return requested
    try:
        slug = _sim_pointer(data['slug']).read_text().strip()
    except FileNotFoundError:
        raise ValueError('No local latest run; supply --run SLUG') from None
    if not slug.startswith(data['slug'] + '-'):
        raise ValueError('Invalid latest run pointer')
    return slug


def _main_sim(args, data, mode, rider_ids):
    import secrets
    import string
    from copy import deepcopy
    from datetime import timezone
    from ordelo_surveys.sim_offer import definition, render

    if mode in ('remind', 'retry-failed'):
        print(f'--{mode} is not supported for simulated offers.', file=sys.stderr)
        return 2
    if args.only:
        print('Use --riders instead of --only for simulated offers.', file=sys.stderr)
        return 2
    data = deepcopy(data)
    data['recipients'] = args.riders if args.riders is not None else (rider_ids if rider_ids is not None else data.get('recipients', []))
    if not isinstance(data.get('slug'), str) or not data['slug'] or not isinstance(data['recipients'], list):
        print('Invalid simulated offer slug or recipients.', file=sys.stderr)
        return 2
    if data.get('bot_key', 'rider') != 'rider' or data.get('audience', 'rider') != 'rider':
        print('Simulated offers require rider bot and audience.', file=sys.stderr)
        return 2
    sim = data.get('sim_offer')
    if isinstance(sim, dict) and isinstance(sim.get('order_number'), str):
        suffix = ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(4)) if mode == 'send' else 'TEST'
        sim['order_number'] = re.sub(r'<(?:ORDER_)?SUFFIX>', suffix, sim['order_number'])
    errors = definition.validate_sim_offer(data)
    if errors:
        print('Invalid simulated offer: ' + '; '.join(errors), file=sys.stderr)
        return 2
    data = definition.with_offer_message(data)
    if mode == 'send' and not data['recipients']:
        print('No recipients specified.', file=sys.stderr)
        return 2
    try:
        return asyncio.run(_sim_execute(args, data, mode, render, datetime.now(timezone.utc)))
    except (ValueError, OSError) as exc:
        print(f'Cannot use simulated offer: {exc}', file=sys.stderr)
        return 2
    except Exception:
        print(f'Simulated offer {mode} failed. Check database and bot access.', file=sys.stderr)
        return 1


async def _sim_execute(args, data, mode, render, now):
    from ordelo_surveys.sim_offer import runner
    from ordelo_surveys.sim_offer.report import format_report
    surveys = _surveys()
    if mode in ('dry-run', 'send'):
        eligibility = await runner.eligible(data['recipients'])
        print('Eligible: ' + (', '.join(eligibility.eligible) or '-'))
        for ref, reason in eligibility.skipped.items():
            print(f'{ref}: skipped:{reason}')
        print('Schedule: reminders at ' + ', '.join(map(str, data['sim_offer']['reminder_offsets_secs'])) +
              f" seconds; close at {data['sim_offer']['close_after_secs']} seconds")
        if mode == 'dry-run':
            print('DRY RUN (nothing written, nothing sent):\n' + render.card_html(data['sim_offer'], now))
            return 0
        from datetime import timedelta
        slug_base = data['slug']
        # Within a minute choose the next free minute, without overwriting a prior run.
        candidate = now.replace(second=0, microsecond=0)
        while True:
            slug = slug_base + '-' + candidate.strftime('%Y%m%d-%H%M')
            existing = await surveys.survey_report(slug)
            if existing.result == 'unknown_survey':
                break
            if existing.result != 'ok':
                raise RuntimeError('Cannot check run slug')
            candidate += timedelta(minutes=1)
        data['slug'] = slug
        print(f"Run: {slug}; order: {data['sim_offer']['order_number']}")
        definition = definition_of(data)
        definition['sim_offer'] = data['sim_offer']
        definition['sim_skipped'] = eligibility.skipped
        up = await surveys.upsert_survey(slug, 'rider', 'rider', definition, data.get('closes_at'), CREATED_BY)
        if up.result != 'created':
            raise RuntimeError('run slug was not created')
        pointer = _sim_pointer(slug_base)
        pointer.parent.mkdir(parents=True, exist_ok=True)
        pointer.write_text(slug, encoding='utf-8')
        reg = await surveys.add_recipients(up.survey_id, eligibility.eligible)
        if reg.result != 'ok':
            raise RuntimeError('registration failed')
        for reason in ('not_linked', 'unknown', 'duplicate_tuid'):
            for ref in getattr(reg, reason):
                print(f'{ref}: skipped:{reason}')
                eligibility.skipped[ref] = reason
        definition['sim_skipped'] = eligibility.skipped
        saved = await surveys.upsert_survey(slug, 'rider', 'rider', definition, data.get('closes_at'), CREATED_BY)
        if saved.result not in ('updated', 'unchanged'):
            raise RuntimeError('cannot save skipped riders')
        batch = await surveys.pending_recipients(up.survey_id)
        if batch.result != 'ok':
            raise RuntimeError('cannot read recipients')
        bot = _bot('rider')
        try:
            run = runner.Runner(slug, up.survey_id, data['sim_offer'], bot, surveys)
            await run.send_all(batch.recipients)
            await run.run_until_final()
            rep = await surveys.survey_report(slug)
            print(format_report(rep, data['sim_offer'], eligibility.skipped))
            return 1 if run.errors else (3 if eligibility.skipped or reg.not_linked or reg.unknown or reg.duplicate_tuid else 0)
        finally:
            await _close_bot(bot)
    slug = _sim_run_slug(data, args.run)
    rep = await surveys.survey_report(slug)
    if rep.result != 'ok':
        raise ValueError('Unknown run')
    stored = rep.survey.get('definition') or {}
    if 'sim_offer' not in stored:
        raise ValueError('Run is not a simulated offer')
    if mode == 'report':
        print(format_report(rep, stored['sim_offer'], stored.get('sim_skipped')))
        return 0
    bot = _bot('rider')
    try:
        run = await runner.resume(slug, bot, surveys)
        if mode == 'close':
            await run.finalise_open()
        else:
            await run.run_until_final()
        print(format_report(await surveys.survey_report(slug), stored['sim_offer'], stored.get('sim_skipped')))
        return 1 if run.errors else 0
    finally:
        await _close_bot(bot)


def main(argv: list[str] | None = None, *, rider_ids: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("file", help="survey definition JSON")
    mode = parser.add_mutually_exclusive_group()
    for name in ("dry-run", "send", "remind", "report", "close", "retry-failed", "resume"):
        mode.add_argument(f"--{name}", dest="mode", action="store_const", const=name)
    parser.add_argument("--only", nargs="+", metavar="RIDER_ID", help="restrict to these rider ids")
    parser.add_argument("--riders", nargs="+", metavar="RIDER_ID", help="replace simulated offer recipients")
    parser.add_argument("--run", metavar="SLUG", help="simulated offer run slug")
    parser.add_argument("--invite-slug", metavar="SLUG", help="guided demo --report: the invite survey, to list who was invited")
    args = parser.parse_args(argv)
    mode_name = args.mode or "dry-run"
    try:
        data = load_file(args.file)
        if is_demo(data):
            return _main_demo(args, data, mode_name)
        if data.get("kind") == "sim_offer":
            return _main_sim(args, data, mode_name, rider_ids)
        if args.riders or args.run or mode_name == "resume":
            print("--riders, --run and --resume are only for simulated offers.", file=sys.stderr)
            return 2
        if rider_ids is not None:
            data["recipients"] = rider_ids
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
