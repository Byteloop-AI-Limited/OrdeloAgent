---
name: rider-survey
description: Run a Telegram survey for riders end to end with python -m ordelo_surveys — send a rider survey, run a readiness check, make a go-live announcement to riders over Telegram (ByteloopRidersBot) with tap-to-answer buttons, produce a survey report, remind non-responders, close a survey, retry failed sends, invite riders to the /demo practice delivery (guided demo), report on demo results, and check or report on the restaurant admins' /demo practice order. Use whenever the owner asks to survey, poll, ping, announce to or check the readiness of riders on Telegram, or to see who replied.
---

# Rider survey

Send a **survey** (messages plus tap-to-answer questions) to riders on the rider bot, watch who answers, remind, close, report. Reference: [docs/telegram-surveys.md](../../../docs/telegram-surveys.md) (file format, tables, RPCs, results SQL, gotchas). Run it as `python -m ordelo_surveys` (the old `python scripts/send_survey.py` still works as a shim). Normal surveys use `--dry-run` (default), `--send`, `--remind`, `--report`, `--close`, `--retry-failed`, `--only RIDER_ID ...`, and `--invite-slug SLUG` (demo report only). Simulated offers have their own flags and workflow below.

**Messages cannot be recalled.** Real riders get real notifications. Follow the approval gate in step 4.

## 0. Shell setup

```bash
source .venv/bin/activate
export PYTHONPATH="$PWD"
envLoad
```

See [docs/local-testing-runbook.md](../../../docs/local-testing-runbook.md). Repeat in every new shell.

## 1. Preflight (read-only)

**(a) The survey tables and functions exist on the target database.** Use the [database-operations skill](../database-operations/SKILL.md) (read-only). Count function names because the response RPC has a rider compatibility overload:

```sql
SELECT (SELECT count(*) FROM information_schema.tables
        WHERE table_schema = 'public' AND table_name IN ('t_survey', 't_survey_recipient')) AS tables,
       (SELECT count(DISTINCT p.proname) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public' AND p.proname LIKE 't\_survey\_%') AS functions;
```

If not 2 and 17 (11 survey functions plus the six `t_survey_run_*` demo functions; all applied to live on 9 Dec 2026), stop and tell the owner. The restaurant demo adds `t_demo_identity` (in the same file; its name does not match `t_survey_%`, so the count stays 17) and `t_admin_awaiting_order` (its own file). Section 9 checks them. The SQL is `ordelo_datamodels/telegram/t_surveys.sql`; do not apply it without the owner's approval.

**(b) Where the rider bot webhook points.** Taps are handled by whichever server the webhook points at. Print only the host, never the token:

```bash
python - <<'PY'
import asyncio
from urllib.parse import urlparse
from config import rider_bot

async def main():
    try:
        info = await rider_bot.get_webhook_info()
        print("host:", urlparse(info.url).hostname, "| pending updates:", info.pending_update_count, "| last error:", info.last_error_message)
    finally:
        await rider_bot.session.close()

asyncio.run(main())
PY
```

Production is `rider-agent.ordelo.app`. Local test is `rider-agent-test.ordelo.app`. The server behind that host must run code that includes `ordelo_surveys/router.py` and use the database that has the SQL. If it does not, buttons will spin. Do not change the webhook or restart servers unless the owner asks.

**(c) The recipients are linked to Telegram:**

```sql
SELECT rider_id, rider_name, town, status, tuid IS NOT NULL AS linked
FROM rider_master
WHERE rider_id IN ('447700900001', '447700900002')   -- the file's recipients
ORDER BY rider_id;
```

To list every linked rider instead: `... WHERE tuid IS NOT NULL`. A rider with no `tuid` or `tcid` gets nothing and the send exits 3. Tell the owner who is missing.

## 2. Write the survey file

For the one-time 6 pm readiness campaign on the rider bot, see [the operator guide](../../../docs/telegram-surveys.md).

Copy `ordelo_surveys/surveys/golive-readiness.json` to a new file in `ordelo_surveys/surveys/`. Use a **new slug for every survey** (`^[a-z0-9][a-z0-9-]{2,63}$`). Fill in the text, `recipients` (rider ids = phone numbers) and optional `closes_at` (ISO-8601 with offset, or `null`). Remove every placeholder such as `<DATE>` or `&lt;DATE&gt;`: `--send` and `--remind` refuse them (exit 2). Message text is Telegram HTML: write `&lt;`, `&gt;`, `&amp;` for literal `<`, `>`, `&`. Format rules: [file format](../../../docs/telegram-surveys.md#4-survey-file-format).

## 3. Dry run

```bash
python -m ordelo_surveys ordelo_surveys/surveys/<file>.json --dry-run
```

It writes nothing and contacts nobody. **Show the owner the full output** (messages, options, recipient list). Exit 2 means the file is invalid; fix it.

## 4. Approval gate

**Never run `--send`, `--remind`, `--close` or `--retry-failed` against real riders unless the owner has approved that exact file and that exact recipient list in this conversation.** If the file or the list changes, ask again. A smoke test on the owner's own test riders (step 5) needs approval of the test file only.

## 5. Smoke test first

Use a **separate slug** and only the owner's test riders: `447448440754` (lohith), `447929843965` (lohithNwg). Either put them in a smoke file's `recipients`, or use `--only` on the real file's recipients. Do not smoke test the real slug: the first send locks its definition.

```bash
python -m ordelo_surveys ordelo_surveys/surveys/<smoke-file>.json --send
```

Check the messages arrive and a tap records (step 7). Then send the real survey.

## 6. Send

```bash
python -m ordelo_surveys ordelo_surveys/surveys/<file>.json --send
```

Safe to re-run: riders already `sent` get nothing again. Read the output and act on the exit code:

| Exit | Meaning | What to do |
| --- | --- | --- |
| 0 | All pending riders sent and recorded. | Go to step 7. |
| 1 | A send failed, a send was `unrecorded`, the survey was not saved (`definition_locked`, `invalid_definition`, `unsupported_audience`), or a database or bot error. | Read the lines printed. See step 9. Do not resend blindly. |
| 2 | Invalid file, bad `--only` id, placeholder left, or no recipients. Nothing was sent. | Fix the file or arguments. |
| 3 | The send finished, but some riders were not registered (not linked, unknown id, duplicate Telegram user) and got nothing. | Tell the owner who. After they are linked or fixed, run `--send` again. |

## 7. Monitor

```bash
python -m ordelo_surveys ordelo_surveys/surveys/<file>.json --report
```

It prints counts (`pending`, `sent`, `failed`, `responded`, `no_response`) and one row per rider with their answers. Ready-made SQL (who responded, who did not, failures, per-option counts, `t_inbox` taps): [Results SQL](../../../docs/telegram-surveys.md#7-results-sql).

Optional observation in Telegram Web, using the [verify-test-order-local-setup skill](../verify-test-order-local-setup/SKILL.md) helper. Reuse the owner's open tabs; never open a new Telegram tab.

```bash
SK=.claude/skills/verify-test-order-local-setup/scripts
co() { python3 $SK/chrome_order.py "$@"; }
WIN=$(co tg-tab ByteloopRidersBot --account 2 | awk '{print $NF}')   # lohithNwg; omit --account for the first account
co tg-read $WIN ByteloopRidersBot --tail 20
co click $WIN button "🔔 Yes, I heard it "     # smoke-test accounts only; note the trailing space
```

`tg-tab`, `tg-read` and `click` are that script's commands (`tg-tap` needs an order id and does not fit surveys). `click` presses the only button with that exact accessible name, and button names end with a trailing space. If it finds none or several, run `co dump $WIN --grep "Yes, I heard"` and adjust. **Never tap on a real rider's behalf.** Tap only on the owner's two test accounts.

## 8. Remind, close, final report

Remind riders who have not answered (owner approval first). It sends the reminder text and a fresh copy of each unanswered question to riders that are `sent` and have an unanswered question. Use `--only` to narrow it.

```bash
python -m ordelo_surveys ordelo_surveys/surveys/<file>.json --remind
python -m ordelo_surveys ordelo_surveys/surveys/<file>.json --remind --only 447700900001
```

When done, close the survey. Later taps record nothing and show "This survey has closed". Then run a final report and share it with the owner.

```bash
python -m ordelo_surveys ordelo_surveys/surveys/<file>.json --close
python -m ordelo_surveys ordelo_surveys/surveys/<file>.json --report
```

## 9. Guided demo (/demo)

A **guided demo** is a practice session that a linked person starts with `/demo`. It is not sent with `--send`. There are two: the rider demo (a practice delivery, `rider-demo-v1.json`) and the restaurant demo (a practice order for restaurant admins, `restaurant-demo-v1.json`). Riders are invited by a normal one-message survey. Admins have no invite and no invite tool: they start it themselves with `/demo`. Reference: [docs/telegram-surveys.md](../../../docs/telegram-surveys.md#10-guided-demo-demo).

**Preflight (read-only).** The demo objects must exist on the target database: table `t_survey_run` and six functions (`t_survey_run_start`, `_active`, `_advance`, `_answer`, `_abandon`, `_report`), plus the `t_survey.kind` column.

```sql
SELECT (SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 't_survey_run') AS run_table,
       (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public' AND p.proname LIKE 't\_survey\_run\_%') AS run_functions,
       (SELECT count(*) FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 't_survey' AND column_name = 'kind') AS kind_column;
```

Expect 1, 6 and 1. If not, stop and tell the owner. Do not apply the SQL without approval. Check the webhook host as in step 1(b).

**Restaurant demo preflight (read-only).** The restaurant demo also needs `t_demo_identity` and `t_admin_awaiting_order`. Their SQL (`telegram/t_surveys.sql` and `restaurant_admin/t_admin_awaiting_order.sql`) was applied to live on 10 Dec 2026. Expect 1 and 1:

```sql
SELECT (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public' AND p.proname = 't_demo_identity') AS demo_identity,
       (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public' AND p.proname = 't_admin_awaiting_order') AS awaiting_order;
```

If either is 0, stop and tell the owner. Do not apply the SQL without approval. The restaurant webhook (`rest-agent-test.ordelo.app` locally) must point at a server that runs the code.

**Check the file (no database).**

```bash
python -m ordelo_surveys ordelo_surveys/surveys/rider-demo-v1.json --dry-run
python -m ordelo_surveys ordelo_surveys/surveys/rider-demo-invite.json --dry-run
python -m ordelo_surveys ordelo_surveys/surveys/restaurant-demo-v1.json --dry-run
```

Show the owner the full restaurant output too. It prints every bubble in rich and HTML form and needs no secrets.

**Send the demo invite.** Use the normal flow (steps 2 to 6) with `ordelo_surveys/surveys/rider-demo-invite.json`. Copy it to a new file and slug if you need different recipients (the shipped file has none). Smoke test on the two test riders first, then get the owner's approval for the real recipients (step 4) before `--send`. Never `--send` a demo file (`rider-demo-v1.json` or `restaurant-demo-v1.json`): it exits 2. The restaurant demo has no invite file, and `--invite-slug` is refused for it.

**Report on demo results.** Read-only, needs the database:

```bash
python -m ordelo_surveys ordelo_surveys/surveys/rider-demo-v1.json --report --invite-slug rider-demo-invite-2026-12
```

It prints counts and one row per rider: runs, completed, latest answer (`y` or `n`), last started, active, invited. Riders with 0 runs and invited `yes` were invited but have not tried it. Extra queries are in the [results SQL](../../../docs/telegram-surveys.md#results-sql-for-demo-runs). Share the report with the owner.

The restaurant report needs the restaurant-demo SQL on the database. It has no invite slug, and it prints each admin's phone masked (`…0101`). Never print a whole admin phone number.

```bash
python -m ordelo_surveys ordelo_surveys/surveys/restaurant-demo-v1.json --report
```

**Smoke test `/demo` (test riders only).** Use the existing Telegram Web tabs as in step 5: account 1 is lohith `447448440754`, account 2 is lohithNwg `447929843965`. Never run it on a real rider's behalf. Do not type codes during a real job.

1. Send `/demo`, tap Start demo, tap Decline (pop-up only), tap Accept.
2. Wait 5 seconds for the pickup reminder. Type a wrong number (for example 12): expect the "Wrong restaurant confirmation code" reply.
3. Type 23, then 47: expect 👍, the card edited to Picked up, then Delivered, then the question.
4. Tap an answer. Check `--report` or the results SQL for the run.

**Smoke test the restaurant `/demo` (test admin only).** Use a test admin's existing Telegram Web tab on `@OrdeloRestaurantBot`. Never run it on a real admin's behalf. Check first that the admin has no real order waiting for Accept or Decline: the guard refuses `/demo` then, by design.

1. Send `/demo`, tap Start demo, tap Decline (pop-up only), tap Accept.
2. Tap one pickup time, then Next to get the kitchen receipt, then Next twice more (picked up, then delivered and the question).
3. Tap an answer. Check the restaurant `--report`.

## Simulated Telegram offers

Use this flow when asked to send a simulated offer; the agent needs only rider IDs. Read [the simulated-offer reference](../../../docs/telegram-surveys.md#simulated-offers-kind-sim_offer) and do the shell and webhook preflight above. The server handling the rider webhook must include the `so1` router, and the database must have the current `t_survey_report` returning `tcid` and `message_ids`; do not apply SQL or switch services without owner approval. A dry run reads the database.

1. Dry-run the example with the requested IDs and show the owner the full card, schedule, eligible and skipped riders:

   ```bash
   python -m ordelo_surveys ordelo_surveys/surveys/sim-offer-bnat.example.json --dry-run --riders <ID> ...
   ```

2. Smoke-test **only** `447448440754` and `447929843965`, using a separate test run, never a real slug. Obtain approval of the test file first. Before **any send to real riders**, ask the owner to approve the exact file and recipient list; ask again if either changes. Do not tap on real riders' behalf.
3. After approval, run the send in a background job or Rex pane: it stays alive about 90 seconds to send reminders and close cards. Capture its printed run slug and output. Do not stop it early or blindly rerun it: each send creates a fresh run and can notify riders again.

   ```bash
   python -m ordelo_surveys ordelo_surveys/surveys/sim-offer-bnat.example.json --send --riders <ID> ...
   python -m ordelo_surveys ordelo_surveys/surveys/sim-offer-bnat.example.json --report --run <RUN_SLUG>
   ```

If interrupted, `--resume --run <RUN_SLUG>` resumes its reminders/edits; `--close --run <RUN_SLUG>` finalises cards. Get owner approval before operating on real riders. Sim offers reject `--remind`, `--retry-failed`, and `--only`. Investigate `UNRECORDED` without resending; do not make database writes without approval. The CLI owns this schedule, not cron.

## 10. Troubleshooting

| Symptom | Cause and action |
| --- | --- |
| `Survey not saved (definition_locked)` (exit 1) | Someone was already sent (a smoke test counts). The wording cannot change. Use a **new slug**, or restore the file to what was sent. |
| `DELIVERED BUT NOT RECORDED` on stderr, `Unrecorded` above 0 | Telegram delivered but the database write failed. **Do not resend.** Fix the `t_survey_recipient` row by hand using the printed `message_ids` ([gotchas](../../../docs/telegram-surveys.md#6-gotchas)). Ask the owner before any database write. |
| `failed <rider>: TelegramForbiddenError ... blocked` or `chat not found` | The rider blocked the bot or never started it. The rider must open the bot and `/start` again. Then `--retry-failed`, and `--send`. Warn the owner: `--send` after `--retry-failed` resends **all** messages of the survey to those riders. |
| `failed <rider>: ... can't parse entities` | Unescaped `<`, `>` or `&` in the text. This needs a new slug and a fixed file (the definition is locked if anyone was sent). |
| `not linked to Telegram`, `unknown rider id`, `duplicate tuid` (exit 3) | See step 1(c). Link the rider or fix `rider_master`, then `--send` again. |
| Taps spin or nothing happens | The webhook points elsewhere, or the server lacks `ordelo_surveys/router.py` or the SQL. Re-check step 1(b). Look at `t_inbox` for the rider bot (see Results SQL): no row means the update never reached this server; `failed` means the handler raised, read the server log. |
| Toast `This button is no longer valid` | The survey, question or option is unknown to the database (for example a button from a deleted survey). Check the slug and survey id with `--report`. |
| `/demo` answers "You're on a live job right now…" | The rider has an inflight job. By design: finish the job, then send `/demo`. A demo already running is abandoned (reason `live_job`) when the rider has a live job and types a number. |
| A typed demo code is not claimed (the real agent answers, or "No active job") | The rider has no active run (expired after `run_ttl_minutes`, or restarted), or has a live job, or the run is not at step card, pickup or dropoff. Send `/demo` again. Check `t_survey_run` for the run state and `abandon_reason`. |
| Demo buttons say "This demo has ended. Send /demo to start again." | The run expired, was restarted by a newer `/demo`, or belongs to another rider. Send `/demo` for a new run. |
| `/demo` says "Sorry, something went wrong" | The SQL is missing or the demo file is invalid. Run the demo preflight and `--dry-run`, then read the server log. |
| `Demo report not available (wrong_kind)` or `Survey not saved (wrong_kind)` | A demo slug was used as a survey, or a survey slug as a demo. Use a different slug. |
| `Refusing to send: rider-demo-v1 is a guided demo` or `restaurant-demo-v1` (exit 2) | Expected. Use `--dry-run` or `--report`. |
| Restaurant `/demo` says "You have a real order waiting for Accept or Decline…" | The guard found a real order awaiting a decision in the last 60 minutes. By design: decide it, then send `/demo`. A run in progress ends at its next tap (reason `live_order`). |
| Restaurant `/demo` says "The practice order is for restaurant admins." | The account is overwatch-only or on no restaurant's admin list. |
| Restaurant `/demo` says "Sorry, something went wrong" | The restaurant-demo SQL is missing (see its preflight), or the guard failed (it fails closed). Read the server log. |
| `--invite-slug is not available for restaurant-demo-v1` (exit 2) | Expected: there is no invite for the restaurant demo. |
| Toast `This isn't for you` | The tapper's Telegram user is not a recipient of that survey. Expected for forwarded buttons. |
| `Unknown survey <slug>` | Nothing was ever saved under that slug. Run `--send` first. |
| `Cannot remind (closed)` | The survey is closed. Use a new survey. |

Never print or paste the bot token. If a command fails, report the message it printed; do not retry `--send` in a loop.
