---
name: rider-survey
description: Run a Telegram survey for riders end to end with scripts/send_survey.py — send a rider survey, run a readiness check, make a go-live announcement to riders over Telegram (ByteloopRidersBot) with tap-to-answer buttons, produce a survey report, remind non-responders, close a survey, retry failed sends. Use whenever the owner asks to survey, poll, ping, announce to or check the readiness of riders on Telegram, or to see who replied.
---

# Rider survey

Send a **survey** (messages plus tap-to-answer questions) to riders on the rider bot, watch who answers, remind, close, report. Reference: [docs/telegram-surveys.md](../../../docs/telegram-surveys.md) (file format, tables, RPCs, results SQL, gotchas). Use only the flags that `scripts/send_survey.py` has: `--dry-run` (default), `--send`, `--remind`, `--report`, `--close`, `--retry-failed`, `--only RIDER_ID ...`.

**Messages cannot be recalled.** Real riders get real notifications. Follow the approval gate in step 4.

## 0. Shell setup

```bash
source .venv/bin/activate
export PYTHONPATH="$PWD"
envLoad
```

See [docs/local-testing-runbook.md](../../../docs/local-testing-runbook.md). Repeat in every new shell.

## 1. Preflight (read-only)

**(a) The survey tables and functions exist on the target database.** Use the [database-operations skill](../database-operations/SKILL.md) (read-only). Expect 2 tables and 11 functions:

```sql
SELECT (SELECT count(*) FROM information_schema.tables
        WHERE table_schema = 'public' AND table_name IN ('t_survey', 't_survey_recipient')) AS tables,
       (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public' AND p.proname LIKE 't\_survey\_%') AS functions;
```

If not 2 and 11, stop and tell the owner. The SQL is `ordelo_datamodels/telegram/t_surveys.sql`; do not apply it without the owner's approval.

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

Production is `rider-agent.ordelo.app`. Local test is `rider-agent-test.ordelo.app`. The server behind that host must run code that includes `channels/telegram/survey_router.py` and use the database that has the SQL. If it does not, buttons will spin. Do not change the webhook or restart servers unless the owner asks.

**(c) The recipients are linked to Telegram:**

```sql
SELECT rider_id, rider_name, town, status, tuid IS NOT NULL AS linked
FROM rider_master
WHERE rider_id IN ('447700900001', '447700900002')   -- the file's recipients
ORDER BY rider_id;
```

To list every linked rider instead: `... WHERE tuid IS NOT NULL`. A rider with no `tuid` or `tcid` gets nothing and the send exits 3. Tell the owner who is missing.

## 2. Write the survey file

Copy `scripts/surveys/golive-readiness.json` to a new file in `scripts/surveys/`. Use a **new slug for every survey** (`^[a-z0-9][a-z0-9-]{2,63}$`). Fill in the text, `recipients` (rider ids = phone numbers) and optional `closes_at` (ISO-8601 with offset, or `null`). Remove every placeholder such as `<DATE>` or `&lt;DATE&gt;`: `--send` and `--remind` refuse them (exit 2). Message text is Telegram HTML: write `&lt;`, `&gt;`, `&amp;` for literal `<`, `>`, `&`. Format rules: [file format](../../../docs/telegram-surveys.md#4-survey-file-format).

## 3. Dry run

```bash
python scripts/send_survey.py scripts/surveys/<file>.json --dry-run
```

It writes nothing and contacts nobody. **Show the owner the full output** (messages, options, recipient list). Exit 2 means the file is invalid; fix it.

## 4. Approval gate

**Never run `--send`, `--remind`, `--close` or `--retry-failed` against real riders unless the owner has approved that exact file and that exact recipient list in this conversation.** If the file or the list changes, ask again. A smoke test on the owner's own test riders (step 5) needs approval of the test file only.

## 5. Smoke test first

Use a **separate slug** and only the owner's test riders: `447448440754` (lohith), `447929843965` (lohithNwg). Either put them in a smoke file's `recipients`, or use `--only` on the real file's recipients. Do not smoke test the real slug: the first send locks its definition.

```bash
python scripts/send_survey.py scripts/surveys/<smoke-file>.json --send
```

Check the messages arrive and a tap records (step 7). Then send the real survey.

## 6. Send

```bash
python scripts/send_survey.py scripts/surveys/<file>.json --send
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
python scripts/send_survey.py scripts/surveys/<file>.json --report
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
python scripts/send_survey.py scripts/surveys/<file>.json --remind
python scripts/send_survey.py scripts/surveys/<file>.json --remind --only 447700900001
```

When done, close the survey. Later taps record nothing and show "This survey has closed". Then run a final report and share it with the owner.

```bash
python scripts/send_survey.py scripts/surveys/<file>.json --close
python scripts/send_survey.py scripts/surveys/<file>.json --report
```

## 9. Troubleshooting

| Symptom | Cause and action |
| --- | --- |
| `Survey not saved (definition_locked)` (exit 1) | Someone was already sent (a smoke test counts). The wording cannot change. Use a **new slug**, or restore the file to what was sent. |
| `DELIVERED BUT NOT RECORDED` on stderr, `Unrecorded` above 0 | Telegram delivered but the database write failed. **Do not resend.** Fix the `t_survey_recipient` row by hand using the printed `message_ids` ([gotchas](../../../docs/telegram-surveys.md#6-gotchas)). Ask the owner before any database write. |
| `failed <rider>: TelegramForbiddenError ... blocked` or `chat not found` | The rider blocked the bot or never started it. The rider must open the bot and `/start` again. Then `--retry-failed`, and `--send`. Warn the owner: `--send` after `--retry-failed` resends **all** messages of the survey to those riders. |
| `failed <rider>: ... can't parse entities` | Unescaped `<`, `>` or `&` in the text. This needs a new slug and a fixed file (the definition is locked if anyone was sent). |
| `not linked to Telegram`, `unknown rider id`, `duplicate tuid` (exit 3) | See step 1(c). Link the rider or fix `rider_master`, then `--send` again. |
| Taps spin or nothing happens | The webhook points elsewhere, or the server lacks `survey_router.py` or the SQL. Re-check step 1(b). Look at `t_inbox` for the rider bot (see Results SQL): no row means the update never reached this server; `failed` means the handler raised, read the server log. |
| Toast `This button is no longer valid` | The survey, question or option is unknown to the database (for example a button from a deleted survey). Check the slug and survey id with `--report`. |
| Toast `This isn't for you` | The tapper's Telegram user is not a recipient of that survey. Expected for forwarded buttons. |
| `Unknown survey <slug>` | Nothing was ever saved under that slug. Run `--send` first. |
| `Cannot remind (closed)` | The survey is closed. Use a new survey. |

Never print or paste the bot token. If a command fails, report the message it printed; do not retry `--send` in a loop.
