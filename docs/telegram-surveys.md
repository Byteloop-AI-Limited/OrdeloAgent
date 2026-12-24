# Telegram surveys

Reference for sending a **survey** to riders through either Telegram bot and reading the answers. The agent runbook is the [rider-survey skill](../.claude/skills/rider-survey/SKILL.md). Terms are in the [glossary](../GLOSSARY.md): Survey, Readiness check, Survey recipient, Survey response. The wider Telegram layer is in [telegram-layer.md](telegram-layer.md).

The one-time 6 pm readiness survey uses `ByteloopRidersBot` for the message, the readiness replies and the demo. Edit `RIDER_IDS` in [send_golive_readiness.py](../scripts/send_golive_readiness.py) and check the wording in [golive-6pm-readiness.json](../ordelo_surveys/surveys/golive-6pm-readiness.json). Run `python scripts/send_golive_readiness.py` for the dry run. Use `--send` for the actual send and `--report` for readiness outcomes. The sender records Telegram send failures per rider.

The optional `demo_button` object has a `label` and the target `rider_demo`. It opens the rider bot's walkthrough and remains available after a readiness reply. Use the rider demo report with `--invite-slug golive-6pm-readiness` for starts and completions among invited riders.

## 1. What it is

A **survey** is a list of messages that operations sends once to a chosen list of riders. The campaign chooses the rider bot (`ByteloopRidersBot`) or the restaurant bot (`OrdeloRestaurantBot`). A message with `options` is a **question**. The rider answers by tapping one of its buttons. A **survey recipient** is one rider the survey was addressed to. A **survey response** is the rider's first tap on a question. It is final.

Main use: a **readiness check** before go-live. It finds out which riders receive bot messages and react to them. Whether a rider taps matters more than which button. The shipped example is [`ordelo_surveys/surveys/golive-readiness.json`](../ordelo_surveys/surveys/golive-readiness.json): an announcement plus "Did this message make a clear notification sound?".

What it is not:

- No branching. Questions are independent. Every message is sent at once.
- No WhatsApp. Telegram only.
- Survey recipients are riders. The database accepts `audience: rider` with either `bot_key: rider` or `bot_key: rest_admin`.
- Not a guided practice. The `/demo` practice delivery is a separate feature: see [section 10](#10-guided-demo-demo).
- Not a Telegram poll. Buttons are inline keyboard buttons.
- No free-text answers. A typed message is not a response.

## 2. How it works

```
python -m ordelo_surveys FILE --send
  -> t_survey_upsert            save the survey (definition locks once anyone is sent)
  -> t_survey_add_recipients    copy tuid / tcid from rider_master
  -> t_survey_pending           who still has to be sent
  -> Bot API sendMessage        every message, in order, per rider (ordelo_surveys/send.py)
  -> t_survey_mark_sent | t_survey_mark_failed

rider taps a button
  -> Telegram webhook of the campaign's bot (callback_query)
  -> ordelo_surveys.router.on_survey_tap          filter: SurveyTap, prefix sv1
  -> inbox.process_once                   at most once per update (t_inbox)
  -> t_survey_respond(survey, tuid, qid, opt, bot_key)
  -> answer the callback (toast), then edit the tapped message
```

Details:

- **Callback data** is `sv1:<survey_id>:<qid>:<opt>`, for example `sv1:1:q1:y`. Ids and option keys are at most 8 characters, so the data stays small.
- **The tapper is the Telegram user id** (`query.from_user.id`). `t_survey_respond` checks the receiving bot and that the user is a recipient of the survey. A forwarded button from another person records nothing.
- **First tap is final.** The tap row is locked (`FOR UPDATE`), so two taps cannot both record. Later taps return `already_answered` with the stored answer.
- **Outcomes the rider sees:**

| `t_survey_respond` result | Toast | Message edit |
| --- | --- | --- |
| `recorded` | `Thanks!` | Original text plus `✅ You chose: <label>`. Removes answer buttons and keeps the demo link. |
| `already_answered` | `Already recorded: <stored label>` | Removes answer buttons and keeps the demo link. |
| `closed` | `This survey has closed` | Removes answer buttons and keeps the demo link. |
| `not_recipient` | `This isn't for you` | None |
| `unknown_survey`, `unknown_question`, `unknown_option` | `This button is no longer valid` | None |
| database or code error | `Sorry, something went wrong. Please try again in a minute.` (alert) | None |

- **Stale copy.** A reminder sends a fresh copy of each unanswered question. The older copy keeps its buttons. A tap on either copy records the answer; a later tap on the other copy shows `Already recorded: <label>` and removes its buttons.
- **Closed.** A survey is closed when `closed_at` is set or `closes_at` has passed. A tap on a closed survey records nothing. A question that was already answered still reports the stored answer.
- **Edit failures** (message too old, deleted, not modified) are logged and never break the handler. The answer is already recorded.
- Both bot routers mount the survey router before the fallback. See [rider router](../channels/telegram/rider/router.py) and [restaurant router](../channels/telegram/rest_admin/router.py).

Code (package [`ordelo_surveys/`](../ordelo_surveys/)): [`storage.py`](../ordelo_surveys/storage.py) (RPC wrapper), [`definition.py`](../ordelo_surveys/definition.py) (rules, no config), [`send.py`](../ordelo_surveys/send.py) (sending), [`router.py`](../ordelo_surveys/router.py) (taps), [`ui.py`](../ordelo_surveys/ui.py) (`survey_kb`), [`cli.py`](../ordelo_surveys/cli.py) (operator CLI, `python -m ordelo_surveys`; `scripts/send_survey.py` is a shim). `SurveyTap` stays in [`callbacks.py`](../channels/telegram/callbacks.py): the inbox policy test discovers callback families there.

Sending limits: about 20 messages a second overall and at least 0.35 s between two messages to one chat. One `TelegramRetryAfter` is waited out and retried once. A second one fails that rider. A message is sent with HTML parse mode and link previews off. Question buttons are one per row. The rider's notification sound is not disabled.

## 3. Data model

SQL: [`ordelo_datamodels/telegram/t_surveys.sql`](../ordelo_datamodels/telegram/t_surveys.sql). Both tables have RLS on, `PUBLIC`, `anon` and `authenticated` revoked, and are used only through the service role. Rows are never purged; they are the audit trail.

### `t_survey`

| Column | Meaning |
| --- | --- |
| `survey_id` | Integer identity, primary key. Appears in callback data. |
| `slug` | Unique name, `^[a-z0-9][a-z0-9-]{2,63}$`. The file's `slug`. |
| `bot_key` | `rider` or `rest_admin`. Fixed once the slug is registered. |
| `audience` | `rider` or `restaurant_admin`. Only `rider` works. |
| `definition` | jsonb `{"messages": [...], "reminder_text": "..."}`. No slug, no recipients. |
| `closes_at` | Optional deadline (timestamptz). NULL = none. |
| `closed_at` | Set by `t_survey_close`. |
| `created_by` | Free text; the CLI writes `scripts/send_survey.py` (value kept stable across the move). |
| `created_at`, `updated_at` | Timestamps. |

### `t_survey_recipient`

Primary key `(survey_id, recipient_ref)`. Unique `(survey_id, tuid)`. Deleting a survey cascades.

| Column | Meaning |
| --- | --- |
| `recipient_ref` | `rider_master.rider_id` (the phone number). |
| `tuid` | Telegram user id. Authorises a tap. Copied from `rider_master` at registration. |
| `tcid` | Telegram chat id. Where messages go. Copied at registration. |
| `send_state` | `pending`, `sent` or `failed` (see below). |
| `send_error` | Short reason when `failed` (up to 500 characters). Cleared on `sent` and on retry. |
| `message_ids` | jsonb of Telegram message ids by key (see below). |
| `answers` | jsonb of answers by question id (see below). |
| `registered_at` | When the recipient was registered. |
| `sent_at` | When the send was recorded. |
| `first_responded_at` | First recorded tap on any question. NULL = no response. |
| `reminded_at`, `reminder_count` | Last reminder time and number of reminders. |

`send_state`:

- `pending`: registered, nothing sent yet (or put back by `--retry-failed`).
- `sent`: Telegram accepted every message. See the glossary entry "Message sent": this does not prove the rider saw it. Only a tap proves that.
- `failed`: Telegram refused a message (bot blocked, chat not found, bad request). `send_error` holds the reason. Message ids of the part that went out are kept in `message_ids`. Never retried automatically.

`message_ids` examples:

```json
{"m1": 101, "q1": 102}
{"m1": 101, "q1": 102, "r1": 150, "q1#1": 151}
```

Keys: the message id from the file (`m1`, `q1`) for the first send; `r<n>` for the n-th reminder text; `<qid>#<n>` for the n-th fresh copy of a question.

`answers` example (first tap only):

```json
{"q1": {"opt": "n", "at": "2026-12-09T14:02:11.482+00:00"}}
```

### The 11 RPCs

All return jsonb with a `result` string. All are service-role only. Python names are in `ordelo_surveys/storage.py`.

| RPC | Args | `result` values | Called by |
| --- | --- | --- | --- |
| `t_survey_upsert` | `p_slug, p_bot_key, p_audience, p_definition, p_closes_at, p_created_by` | `created`, `updated`, `unchanged`, `definition_locked`, `invalid_definition` (+ `error`), `unsupported_audience`; `survey_id` | `--send` |
| `t_survey_add_recipients` | `p_survey_id, p_recipient_refs` | `ok`, `unknown_survey`, `closed`; arrays `added`, `existing`, `not_linked`, `unknown`, `duplicate_tuid` | `--send` |
| `t_survey_pending` | `p_survey_id` | `ok`, `unknown_survey`, `closed`; `definition`, `recipients[{recipient_ref, tuid, tcid}]` | `--send` |
| `t_survey_mark_sent` | `p_survey_id, p_recipient_ref, p_message_ids` | `ok`, `unknown_recipient`, `not_pending` | sender |
| `t_survey_mark_failed` | `p_survey_id, p_recipient_ref, p_error, p_message_ids` | `ok`, `unknown_recipient`, `not_pending` | sender |
| `t_survey_retry_failed` | `p_survey_id` | `ok`, `unknown_survey`; `reset` (count) | `--retry-failed` |
| `t_survey_respond` | `p_survey_id, p_tuid, p_qid, p_opt, p_bot_key`. The rider overload supplies `rider`. | `recorded`, `already_answered`, `closed`, `not_recipient`, `unknown_survey`, `unknown_question`, `unknown_option`; `qid, opt, label` | Survey tap on either bot |
| `t_survey_remind_targets` | `p_survey_id` | `ok`, `unknown_survey`, `closed`; `definition`, `recipients[{..., unanswered[]}]` | `--remind` |
| `t_survey_mark_reminded` | `p_survey_id, p_recipient_ref, p_message_ids` | `ok`, `unknown_recipient` | sender |
| `t_survey_close` | `p_survey_id` | `closed`, `already_closed`, `unknown_survey` | `--close` |
| `t_survey_report` | `p_slug` | `ok`, `unknown_survey`; `survey`, `counts`, `recipients` | `--report`, `--remind`, `--close`, `--retry-failed` (to find the survey id) |

Notes on `t_survey_add_recipients`: `unknown` = no `rider_master` row. `not_linked` = `tuid` or `tcid` is NULL. `duplicate_tuid` = another recipient of this survey already holds that Telegram user; not registered. `existing` = already registered. It never updates an existing row.

`t_survey_respond` check order: `unknown_survey`, `not_recipient`, `already_answered` (even if now closed), `closed`, `unknown_question`, `unknown_option`, `recorded`.

`t_survey_report` counts: `recipients`, `pending`, `sent`, `failed`, `responded` (`first_responded_at` is set), `no_response` (sent and not responded). Each recipient row carries `name` (from `rider_master.rider_name`).

## 4. Survey file format

JSON file, normally in `ordelo_surveys/surveys/`. Copy [`golive-readiness.json`](../ordelo_surveys/surveys/golive-readiness.json).

| Field | Required | Rule |
| --- | --- | --- |
| `slug` | yes | Non-empty string. The database also requires `^[a-z0-9][a-z0-9-]{2,63}$`; `--dry-run` does not check it; a bad slug fails at `--send` with `Survey not saved (invalid_definition): slug must match ...` (exit 1). Use a new slug for every survey. |
| `bot_key` | no | Default `rider`. Set `rest_admin` for the restaurant bot. |
| `audience` | no | Default `rider`. Plain surveys require this value. |
| `closes_at` | no | `null`, or ISO-8601 **with a timezone offset**, for example `2026-12-31T23:59:00+00:00`. No offset is exit 2. |
| `messages` | yes | Non-empty list, sent in order. |
| `messages[].id` | yes | `^[a-z0-9]{1,8}$`, unique in the survey. |
| `messages[].text` | yes | Contains a non-whitespace character. Telegram HTML. |
| `messages[].options` | no | If present, the message is a question: 1 to 6 options, one button each. |
| `messages[].demo_button` | no | `{"label": "Try the demo now", "target": "rider_demo"}`. Adds a link to the rider practice delivery. |
| `options[].key` | yes | `^[a-z0-9]{1,8}$`, unique within the question. Stored in answers. |
| `options[].label` | yes | Button text; contains a non-whitespace character. |
| `reminder_text` | no | Absent or `null` = the default "Quick reminder: please tap one of the buttons." Otherwise text with a non-whitespace character. |
| `recipients` | for `--send` | List of `rider_master.rider_id` strings (phone numbers). Duplicates are ignored. |

**HTML parse mode.** Messages are sent with `parse_mode=HTML`. Telegram allows only a few tags (`<b>`, `<i>`, `<u>`, `<s>`, `<a href>`, `<code>`, `<pre>`). Write a literal `<` as `&lt;`, `>` as `&gt;` and `&` as `&amp;`. An unescaped `<` fails the send for every rider. Button labels are plain text and are not parsed.

**Placeholder guard.** Text such as `<DATE>` or `&lt;DATE&gt;` (an upper-case word in angle brackets, raw or escaped) in any message text, option label or `reminder_text` blocks `--send` and `--remind` with exit 2. `--dry-run` only prints a WARNING. The shipped file contains `&lt;DATE&gt;` on purpose: fill it in before sending.

**Locking.** The definition (`messages`, `reminder_text`) cannot change once any recipient is no longer `pending`. `closes_at` can still change.

Full example:

```json
{
  "slug": "golive-readiness-2026-12",
  "bot_key": "rider",
  "audience": "rider",
  "closes_at": "2026-12-20T23:59:00+00:00",
  "messages": [
    {
      "id": "m1",
      "text": "<b>We go live on Monday 14 December</b>\n\nFrom then on, job offers and job updates arrive in this chat. Please answer the quick question below so we know your phone is ready."
    },
    {
      "id": "q1",
      "text": "Did this message make a clear notification sound?",
      "options": [
        {"key": "y", "label": "🔔 Yes, I heard it"},
        {"key": "n", "label": "🔕 No / quiet"}
      ]
    }
  ],
  "reminder_text": "Quick reminder: please tap one of the buttons below so we know your phone is ready.",
  "recipients": ["447700900001", "447700900002"]
}
```

## 5. Script reference

Prepare the shell first ([local testing runbook](local-testing-runbook.md)):

```bash
source .venv/bin/activate
export PYTHONPATH="$PWD"
envLoad
```

```
python -m ordelo_surveys FILE [--dry-run | --send | --remind | --report | --close | --retry-failed] [--only RIDER_ID ...]
```

The modes are mutually exclusive. The default is `--dry-run`. The script prints no tokens and no tracebacks. A database or bot error prints `Survey <mode> failed. Check database and bot access and retry.` and exits 1.

| Mode | Reads | Writes / sends | Notes |
| --- | --- | --- | --- |
| `--dry-run` | The file only | Nothing. Needs no config, no AWS, no database. | Validates, prints the plan, warns about placeholders. Does not check whether riders are linked. |
| `--send` | `t_survey`, `rider_master` | Saves the survey, registers recipients, sends every message to each `pending` recipient, records the result. | Refuses on a placeholder or on no recipients (exit 2). Safe to re-run: `sent` recipients are not sent again. |
| `--remind` | Report, remind targets | Sends `reminder_text`, then a fresh copy of each unanswered question, to recipients that are `sent` with an unanswered question. Records `reminded_at`, `reminder_count`, `r<n>` and `<qid>#<n>` ids. | Reminds every such recipient of the survey, not only those in the file; `--only` narrows it. Refuses on a placeholder. A survey that is closed gives `Cannot remind (closed)`. A failed reminder changes nothing in the database and counts as failed. |
| `--report` | `t_survey_report` | Nothing. | Prints state, counts and a table. |
| `--close` | Report | Sets `closed_at`. | Prints `Survey <slug>: closed` (or `already_closed`). |
| `--retry-failed` | Report | Puts `failed` recipients back to `pending`. | Does not send. A following `--send` resends **all** messages to them. |

`--only RIDER_ID [RIDER_ID ...]` limits `--send` and `--remind` to those riders. Every id must be in the file's `recipients`, else exit 2. Use it for a smoke test.

Everything except `--send`, `--remind` and `--dry-run` needs only the slug from the file. The file must still validate.

Exit codes:

| Code | Meaning |
| --- | --- |
| 0 | OK. |
| 1 | A send failed, a send reached Telegram but could not be recorded (`unrecorded`), survey not saved (including `definition_locked`), recipients not registered, unknown survey, or a database or bot error. |
| 2 | Invalid file or arguments, unreadable file, `--only` id not in the file, unfilled placeholder on `--send` or `--remind`, or no recipients for `--send`. |
| 3 | `--send` finished and nothing failed, but some riders were not registered (not linked to Telegram, unknown rider id, or duplicate Telegram user). They received nothing. |

Sample `--dry-run` output (the shipped file):

```
DRY RUN (nothing written, nothing sent): survey golive-readiness-2026-12 -> rider/rider
Each recipient gets 2 messages in this order:
  [m1] text: '<b>We go live on &lt;DATE&gt;</b>\n\nFrom then on, job offers and job up'
  [q1] question y=🔔 Yes, I heard it | n=🔕 No / quiet: 'Did this message make a clear notification sound?'
Recipients (0): none
WARNING: fill in <DATE> before --send (sent messages cannot be recalled).
```

Sample `--send` output:

```
Survey smoke-survey-2026-12-09 (id 1): created
  added: 447448440754, 447929843965
  already registered: -
  not linked to Telegram: -
  unknown rider id: -
  same Telegram user as another rider (duplicate tuid): -
Sent: 2  Failed: 0  Unrecorded: 0
```

When a rider is skipped, stderr also gets `!!! N rider(s) were NOT registered and received NOTHING: ...` and the exit code is 3. A failed rider prints `  failed <rider_id>: <TelegramError: reason>`. An unrecorded rider prints to stderr:

```
!!! DELIVERED BUT NOT RECORDED IN THE DATABASE (do NOT resend blindly; fix the records by hand):
!!!   rider 447700900001: message_ids={"m1": 101, "q1": 102}
```

Sample `--report` output:

```
Survey smoke-survey-2026-12-09 (id 1) OPEN
Counts: recipients=2, pending=0, sent=2, failed=0, responded=2, no_response=0
rider | name | state | q1
447448440754 | lohith | sent | n
447929843965 | lohithNwg | sent | y
```

A `-` in a question column means no answer. A failed rider shows `failed (<reason>)` in the state column.

## 6. Gotchas

- **The definition locks once anyone is sent.** That includes an `--only` smoke test with the same slug. `--send` then stops with `definition_locked` (exit 1). Send a changed survey under a new slug. Smoke-test under its own slug.
- **`--retry-failed` then `--send` resends all messages** of the survey to those riders, not only the ones that failed. They may see earlier messages twice.
- **`unrecorded` means delivered but not recorded.** Telegram accepted the messages but the database write failed three times. The rider has the messages. Never resend blindly. Take `message_ids` from the stderr line (or the server log) and fix the `t_survey_recipient` row by hand (`send_state`, `sent_at`, `message_ids`).
- **Riders not linked to Telegram get nothing.** They show as `not linked to Telegram` and the run exits 3. Link them (invite flow) or fix `rider_master`, then run `--send` again. `unknown rider id` means no `rider_master` row. `duplicate tuid` means two rider ids share one Telegram user.
- **Taps are processed by whichever server the rider bot webhook points at.** The SQL and the code (`ordelo_surveys/router.py`) must be live on that server and that database. If not, buttons spin or do nothing. The sender can run from any machine that has the bot token and the database; the tap handler cannot.
- **No read receipts.** `sent` means Telegram accepted the message (glossary: "Message sent"). Only a tap proves the rider saw it. "No response" is not proof of "not seen".
- **Notification sound.** Messages are sent with Telegram's normal notification. The sound is not disabled, so a quiet phone is the rider's setting.
- **Messages cannot be recalled** by this tool. Check the plan before sending.
- **Reminders only reach `sent` riders with an unanswered question.** A failed or pending rider is never reminded.
- **Sending order.** Riders are sent one after another in `recipient_ref` order. A large list takes time at the rate limit.

## 7. Results SQL

Run as the service role through the [database-operations skill](../.claude/skills/database-operations/SKILL.md) (read-only). Replace the slug.

Who responded:

```sql
SELECT r.recipient_ref AS rider_id, m.rider_name, m.town, r.first_responded_at, r.answers
FROM t_survey_recipient r
JOIN t_survey s ON s.survey_id = r.survey_id
LEFT JOIN rider_master m ON m.rider_id = r.recipient_ref
WHERE s.slug = 'golive-readiness-2026-12' AND r.first_responded_at IS NOT NULL
ORDER BY r.first_responded_at;
```

Who did not (sent, no tap):

```sql
SELECT r.recipient_ref AS rider_id, m.rider_name, m.town, m.status, r.sent_at, r.reminder_count
FROM t_survey_recipient r
JOIN t_survey s ON s.survey_id = r.survey_id
LEFT JOIN rider_master m ON m.rider_id = r.recipient_ref
WHERE s.slug = 'golive-readiness-2026-12' AND r.send_state = 'sent' AND r.first_responded_at IS NULL
ORDER BY r.recipient_ref;
```

Failures with reason, and riders still pending:

```sql
SELECT r.recipient_ref AS rider_id, m.rider_name, r.send_state, r.send_error
FROM t_survey_recipient r
JOIN t_survey s ON s.survey_id = r.survey_id
LEFT JOIN rider_master m ON m.rider_id = r.recipient_ref
WHERE s.slug = 'golive-readiness-2026-12' AND r.send_state <> 'sent'
ORDER BY r.send_state, r.recipient_ref;
```

Per-option counts for each question:

```sql
SELECT a.key AS qid, a.value ->> 'opt' AS opt, count(*) AS riders
FROM t_survey_recipient r
JOIN t_survey s ON s.survey_id = r.survey_id
CROSS JOIN LATERAL jsonb_each(r.answers) AS a
WHERE s.slug = 'golive-readiness-2026-12'
GROUP BY 1, 2
ORDER BY 1, 2;
```

Overall counts:

```sql
SELECT count(*) AS recipients,
       count(*) FILTER (WHERE send_state = 'pending') AS pending,
       count(*) FILTER (WHERE send_state = 'sent') AS sent,
       count(*) FILTER (WHERE send_state = 'failed') AS failed,
       count(*) FILTER (WHERE first_responded_at IS NOT NULL) AS responded,
       count(*) FILTER (WHERE send_state = 'sent' AND first_responded_at IS NULL) AS no_response
FROM t_survey_recipient r JOIN t_survey s ON s.survey_id = r.survey_id
WHERE s.slug = 'golive-readiness-2026-12';
```

Did the rider bot receive the taps (webhook check):

```sql
SELECT update_id, kind, tuid, status, error, received_at
FROM t_inbox
WHERE bot_key = 'rider' AND kind = 'callback_query'
ORDER BY received_at DESC LIMIT 20;
```

`status` is `processing`, `done` or `failed`. A row stuck in `processing` means the handler died.

## 8. Verification record

On 9 December 2026 the SQL was applied to live and a smoke survey (slug `smoke-survey-2026-12-09`, id 1) was sent to the test riders `447448440754` (lohith) and `447929843965` (lohithNwg) through the local tunnel.

- `--send`: 2 sent.
- A tap recorded `n` for lohith.
- `--remind` went only to lohithNwg (`message_ids` `r1` and `q1#1`).
- The tap on the reminder copy recorded `y`.
- Both inbox updates ended `done`.

Not yet verified live: the stale-copy `Already recorded` toast, a closed survey, the `This isn't for you` toast. `drift_check` was not run (the local scratch Postgres lacks pgvector).

## 9. Testing

Offline tests, no database or Telegram needed:

```bash
source .venv/bin/activate
export PYTHONPATH="$PWD"
pytest -q tests/ordelo_surveys
```

SQL tests run against the isolated local Postgres. Set it up with the [ordelo-sql-test-db skill](../.claude/skills/ordelo-sql-test-db/SKILL.md), then:

```bash
pytest tests/sql/test_t_surveys_sql.py -q -p no:cacheprovider
```

Repository standard check (headers, cross-references, guide):

```bash
pytest -q tests/test_datamodels_standard.py
```

If you change the SQL header, run `python scripts/datamodels/build_guide.py`. After a change to live, run `python scripts/datamodels/drift_check.py`.

## Simulated offers (`kind: sim_offer`)

A simulated offer is an operator-driven rider-bot survey, distinct from `/demo` and from the retained WhatsApp simulation. Copy or use `ordelo_surveys/surveys/sim-offer-bnat.example.json`: its `sim_offer` holds the fake restaurant, dropoff, order number, distance, payout, pickup minutes, vehicle and timing. The CLI supplies the fixed `offer` question with `accept` / `decline`; the database stores an ordinary survey, not a new survey kind. `<ORDER_SUFFIX>` is replaced with `TEST` for dry run and a random four-character suffix on send. The actual run gets a fresh timestamped slug, printed with the order number.

`--dry-run --riders ID ...` reads eligibility from the database but writes and sends nothing. The rider must exist, have `tuid` and `tcid`, use the Telegram channel and have no active delivery thread (`active_for_rider(..., touch=False)`). Paused and off-shift riders are not excluded. Unknown, unlinked, non-Telegram and on-live-job riders are listed as skipped; registration can also reject duplicate Telegram identities. `--riders` overrides file recipients; callers can instead pass `main(rider_ids=...)`.

After owner approval, `--send --riders ID ...` creates and registers the run, sends cards, then keeps the CLI alive to drive each rider independently. The example schedules fresh reminder copies at 10, 20, 30, 45 and 60 seconds, deleting the previous copy where possible; unanswered cards become taken at 90 seconds. A decline becomes taken; an accept first shows accepted, then taken after the configured seven seconds. These timings are configurable in the file. The cards do not disclose the simulation. No dispatch, assignment, rider agent, real-offer cron or delivery row is involved. The CLI, not pg_cron or FastAPI, runs these reminders.

The rider callback `so1:<survey_id>:a|d` goes through the Telegram inbox and `storage.record_response` → `t_survey_respond`; first answer wins. It removes buttons, while the running CLI polls answers and edits the card. If interrupted, use `--resume --run <slug>` to reconstruct from stored messages and answers; overdue cards are closed immediately. `--close --run <slug>` finalises open cards as taken. `--report --run <slug>` shows each response, timing, reminder number, failures and skipped riders. Without `--run`, the CLI uses its local latest-run pointer; capture the printed slug for reliable reporting. `--remind`, `--retry-failed` and `--only` are not supported for simulated offers. Do not blindly resend after an `UNRECORDED` send; inspect the printed chat/message IDs and ask the owner before database changes.

| Database object / owner | Python caller and tests |
| --- | --- |
| Survey tables and `t_survey_respond`, `t_survey_report`, send/reminder/close RPCs in [`telegram/t_surveys.sql`](../ordelo_datamodels/telegram/t_surveys.sql) | [`storage.py`](../ordelo_surveys/storage.py); [`sim_offer/router.py`](../ordelo_surveys/sim_offer/router.py) and [`runner.py`](../ordelo_surveys/sim_offer/runner.py); `tests/ordelo_surveys/sim_offer/`, `tests/ordelo_surveys/test_storage.py`, `tests/sql/test_t_surveys_sql.py`. Report recipient rows include `tcid` and `message_ids` for resume. |
| `rider_offer_reminder_snapshot` in `dispatch/rider_offer_alert.sql` | [`offers.offer_header`](../ordelo/rider_messaging/offers.py) reads real offer headers; `tests/ordelo/test_offer_reminders.py`, `tests/ordelo/test_rider_messaging.py`. |

Operator approval and test-account procedure: [rider-survey skill](../.claude/skills/rider-survey/SKILL.md). Implementation and callback map: [Telegram layer](telegram-layer.md).

## 10. Guided demo (/demo)

### What it is

A **guided demo** is a practice session that a linked person starts by sending `/demo` to their bot. There are two.

- **Rider demo** (`@ByteloopRidersBot`): a practice delivery. The card content comes first, followed by a divider, italic `🧪 DEMO · Step n/5` help and a final instruction. The rider taps Accept, types the restaurant code and types the customer code. At the end the bot asks "Did you understand how a delivery works?" and records Yes or No.
- **Restaurant demo** (`@OrdeloRestaurantBot`): a practice order. The admin sees the new-order card, taps Accept, chooses a pickup time and follows the kitchen receipt to "picked up" and "delivered". At the end the bot asks "Was everything clear?" and records Yes or No.

Each attempt is a **demo run**. Reruns are unlimited and every run is kept. The report shows each person's latest answer and their run count. Private chats only. An unlinked user gets the usual "send /start first" reply. Any linked rider can run the rider demo, whatever their status. The restaurant demo is for linked admins who are on a restaurant's admin list; an overwatch-only account has no restaurant and is refused. Terms: [glossary](../GLOSSARY.md) ("Guided demo", "Demo run"). Plans: [rider](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/telegram-rider-demo-plan.md), [restaurant](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/telegram-restaurant-demo-plan.md). Decision: [ADR 0021](adr/0021-guided-demos-share-one-engine-with-a-thin-adapter-per-bot.md).

A demo is not a survey. It never goes through `--send`. Riders are invited by a normal one-message survey (`ordelo_surveys/surveys/rider-demo-invite.json`) that tells them to send `/demo`. There is no invite for the restaurant demo: admins find `/demo` in the bot's menu and in the hint sent after they link.

### Engine and adapters

One engine runs the Demo run lifecycle. Each bot adds a thin adapter. Source: `ordelo_surveys/demo/`.

| Module | Owns |
| --- | --- |
| `engine.py` | `/demo`, the `DemoTap` (`dm1`) handler, compare-and-set before send, `record`, Replay, the recap question and its answer, the ops alert, `process_once`, loading the JSON once. `build_router(adapter)` returns the bot's Router. It has no step graph and no timers. |
| `common.py` | Pure helpers shared by both validators and renderers: `Bubble`, the text and question checks, the backdoor-number check, the callback-size check. It imports no aiogram and no config. |
| `registry.py` | Maps the file's `bot_key` to the adapter package (`rider`, `rest_admin`). Used by the CLI. |
| `runs.py` | The one wrapper over the run RPCs, for both bots. |
| `rider/` (`definition.py`, `render.py`, `router.py`) | The rider's validator, bubbles, and `RiderAdapter` (typed codes and the 5-second auto-advance). |
| `restaurant/` (`definition.py`, `render.py`, `builders.py`, `guard.py`, `router.py`) | The restaurant's validator, bubbles, real card and receipt models, the live-order guard, and `RestaurantAdapter`. |

An adapter supplies the definition (`definition_path`, `validate`), the identity (`gate`), the live-work guard (`live_refusal`), the bubbles (`intro`, `option_reply`, and its own sends in `on_tap`), optional typed input (`typed`) and the wording (`wording`, `ops_alert`). `on_tap` returns a `Popup` (answer only) or a `Move` (a named step change). The engine does the database compare-and-set, then runs the move's sends. The restaurant adapter has no typed input. It also runs its guard at the start of `on_tap`, because `live_refusal` does not receive the Telegram user id.

The SQL reads `bot_key` from the demo JSON, so a new demo needs no new RPC: see [Data model](#data-model).

### Storyboard (rider demo)

Dummy order `DEMO-0001`, "Demo Restaurant", drop-off "DEMO CUSTOMER", 2 miles, £10.43, car. The pickup time is 20 minutes after the run starts (UK time) and is the same in every bubble of one run. The rider's own name comes from `rider_master`.

| Step | What the rider sees | How it moves on |
| --- | --- | --- |
| 0 Intro | Welcome text and `[▶️ Start demo]`. | Tap Start. |
| 1 Offer | Banner, then the real offer card (built by the real `job_offer`) with a "reminder 1 of 7" line, `[✅ Accept] [❌ Decline]`. | Accept edits the card to "👍 Accepted". Decline only shows a pop-up. |
| 2 Job | The real job card (state `assigned`), then a reply to it: "⏱️ Heads up!" with the pickup time. | Automatic after `wait_s` (5 s). The card buttons (pickup, dropoff, contact customer, cancel) only show pop-ups. |
| 3 Pickup | A reply to the card: the pickup reminder ("in about 5 min"; the banner says a real one comes about 5 minutes before and the demo sends it early). | The rider types **23**. 👍 on their message, an "accepted" reply, and the card is edited to Picked up. A wrong number gets "❌ Wrong restaurant confirmation code…". |
| 4 Drop-off | A drop-off prompt. | The rider types **47**. 👍, an "accepted" reply, and the card is edited to Delivered. A wrong number gets "❌ Wrong customer confirmation code…". |
| 5 Check | Recap and the question `[✅ Yes, I understand] [❓ No, I don't]`. | The answer completes the run. Yes: "You're ready ✅". No: "Tap Replay demo… or contact the Byteloop team", a `[🔁 Replay demo]` button and an ops alert. |

Run `python -m ordelo_surveys ordelo_surveys/surveys/rider-demo-v1.json --dry-run` to see every bubble rendered (21 bubbles and pop-ups, rider name "Alex").

### Demo file format (rider)

File: `ordelo_surveys/surveys/rider-demo-v1.json`. It ships in the image, so a wording change needs a deploy. The bot reads and validates it once per process and stores its sha256 with every run, so each answer is tied to the wording the rider saw.

| Key | Meaning |
| --- | --- |
| `slug`, `kind`, `bot_key`, `audience` | `kind` must be `guided_demo`. `bot_key` and `audience` must both be `rider`. Slug rule as for surveys. |
| `run_ttl_minutes` | Minutes a run lives after its last step. Whole number, 1-1440, default 30. |
| `dummy` | Order data and the two codes: `order_number`, `rest_name`, `rest_address`, `customer_name`, `customer_address`, `distance`, `rider_payout`, `vehicle_type`, `pickup_in_minutes`, `reminder_minutes` (both 1-180), `restaurant_code`, `customer_code`. All required. |
| `steps` | Exactly `intro`, `offer`, `card`, `pickup`, `dropoff`, in that order. Each has a `banner`, an `action` and the keys its step needs (`text` and `buttons`, `show`, `taps`, `then`, `advance`, `on_success`, `on_wrong`). The offer and job cards are drawn by the real builders from `dummy`; the JSON holds the banners and fixed texts. |
| `question` | `id` (`^[a-z0-9]{1,8}$`), `banner`, `text`, `action` and 2–6 `options` with `key`, `label`, `reply`, `banner`, `action` and optionally `replay_button` and `alert_ops` (true or false). |

Each step has one fixed advance kind: intro `{"tap": "start"}`, offer `{"tap": "accept", "edit_to": "accepted"}`, card `{"wait_s": 0-60}`, pickup `{"type_code": "restaurant_code"}`, dropoff `{"type_code": "customer_code"}`. For pickup and drop-off, the `action` names the code and ends with the instruction to type and send it. The renderer adds 👉. The wrong-code reply repeats the same action. It must name the step's code placeholder. The owner asked for this on 9 Dec 2026 because the code was easy to miss inside the italic banner.

Validation (`ordelo_surveys/demo/rider/definition.py`, run by `--dry-run`, by the router at load time and by a test on every shipped file):

- The demo codes are exactly 2 digits and differ. They are **23** (restaurant) and **47** (customer).
- **77 and 44 are rejected.** They are the real backdoor codes. They may not be a demo code and may not appear anywhere in the file as a standalone number.
- Every banner starts with `<i>🧪 DEMO · Step n/5 · `. Telegram HTML tags must be balanced and allowed.
- Placeholders are limited to the `dummy` keys plus `rider_name`, `pickup_time` and `minutes`. No unfilled `<PLACEHOLDER>`.
- Option keys match `^[a-z0-9]{1,8}$`, are unique, and may not be `start`, `accept`, `decline`, `pk`, `dr`, `cc`, `cx` or `replay`.
- A `DemoTap` button (`dm1:<run>:<step>:<action>`) must fit in 64 bytes.

### Restaurant demo

#### Storyboard

Dummy order `DEMO-0001` for "Demo Restaurant": delivery, 2x Margherita Pizza, £19.00, customer address "1 Demo Street, AB1 2CD", rider "Sam (demo rider)", restaurant code 23. The cards come from the real order-card and kitchen-receipt models, so they look and work like the real ones. Cards show the practice order first, then a divider, italic demo help and the next action. This layout also applies to the HTML receipt fallback. Every button is a `dm1` demo button; none is a real `ord:` button. The demo writes nothing to `t_sent_messages` and never calls the real card or receipt handlers.

| Step | What the admin sees | How it moves on |
| --- | --- | --- |
| 0 `intro` | "Practice order" text and `[▶️ Start demo]`. | Tap Start. |
| 1 `order` | Banner, then the new-order card with `[✅ Accept] [❌ Decline]`. | Accept. Decline only shows a pop-up and the card stays. |
| 2 `pickup` | The card edited to "You accepted - choose a pickup time" with the real pickup buttons (+5, +15 and +25 minutes). | Tap one time. |
| 3 `finding` | The card edited to the hold view: "Don't start cooking yet - we're finding a rider", with `[Next ▶]`. | Tap Next to pretend a rider accepted. |
| 4 `receipt` | The kitchen receipt, sent as a reply to the card (rich message first, HTML if Telegram refuses it). The banner says to share the 2 digit code when the delivery rider arrives at the pickup time. | Tap Next. The status badge only shows a pop-up. |
| 5 `pickedup` | The receipt edited to "Picked up". | Tap Next. The Delivered notice is sent as a reply to the receipt, the receipt is edited to done and the recap question is sent, all in that one tap. |
| question | "Was everything clear?" `[👍 Yes, all clear] [🤔 Not quite yet]`. | The answer completes the run. Yes: "you're all set". Not quite yet: a `[🔁 Replay]` button and an ops alert. |

Run `python -m ordelo_surveys ordelo_surveys/surveys/restaurant-demo-v1.json --dry-run` to see every bubble rendered, in rich and HTML form, with the admin name "Alex". The demo has no timer: every step moves on a tap. The Accept and pickup-time taps show the real card's toasts ("Accepted — pick a time", "Pickup 9:49 AM"-style).

#### Demo file format

File: `ordelo_surveys/surveys/restaurant-demo-v1.json`. It ships in the image, is read once per process and its sha256 is stored with every run, as for the rider demo.

| Key | Meaning |
| --- | --- |
| `slug`, `kind`, `bot_key`, `audience` | `kind` is `guided_demo`, `bot_key` is `rest_admin`, `audience` is `restaurant_admin`. |
| `run_ttl_minutes` | As for the rider demo (1-1440, default 30). |
| `dummy` | `order_number` (starts `DEMO-`), `rest_name`, `order_type` (`delivery`), `items` (`qty`, `name`, `line_total`), `total`, `customer_address`, `rider_name`, `restaurant_code`. All required. |
| `labels` | `next` and `replay`: the button texts. |
| `steps` | Exactly `intro`, `order`, `pickup`, `finding`, `receipt`, `pickedup`, in that order. Each has a `banner`, an `action` and the fields its step needs. `order` has `taps.decline`, `receipt` has `taps.st`, and `pickedup` has `then` (the Delivered notice). |
| `question` | As for the rider demo: `id`, `banner`, `text`, `action` and 2–6 `options`. |

Validation (`ordelo_surveys/demo/restaurant/definition.py`, run by `--dry-run`, by the router at load time and by a test on every shipped file):

- Steps are button taps only: no `wait_s` and no `type_code`. Each step's `advance` and `show` must be the fixed values the adapter renders.
- Banners start `<i>🧪 DEMO · Step n/5 · ` with the right n (the question banner starts `<i>🧪 DEMO · All done`), end `</i>` and use only `<i>` and `<b>`.
- Every pop-up text is at most 200 characters (Telegram's limit for a callback answer).
- The receipt banner says "When the delivery rider arrives at the pickup time, share the 2 digit code".
- `dummy.restaurant_code` is exactly 2 digits and is not **77** or **44**. Those real backdoor codes may not appear anywhere in the file as a standalone number.
- **No real-looking data:** no string may hold a phone-like number (7 or more digits, spaces or hyphens allowed between them, or a `+44` or `07` prefix) or the text `ord:`.
- Placeholders are limited to the `dummy` keys plus `admin_name` and `pickup_time`.
- Option keys match the rider rules and may not be a reserved action (`start`, `accept`, `decline`, `p5`, `p15`, `p25`, `next`, `st`, `replay`) or a pickup action (`p` and digits). A `DemoTap` button must fit in 64 bytes.

#### Live-order guard

The restaurant demo shows a lookalike Accept and Decline card in the same chat as real order cards. A real order waiting for a decision must come first, so the demo never competes with it.

- The rule is the SQL function `t_admin_awaiting_order(p_tuid)`. It counts delivery and takeaway orders of every restaurant whose admin list holds the admin's phone, created in the last 60 minutes, that the real card calls "awaiting" (`t_order_card_status(...) = 'awaiting'`). It returns `awaiting` (with a count), `none` or `not_linked`. It is read-only.
- The adapter calls it through `ordelo_surveys/demo/restaurant/guard.py` (`awaiting_order`) at `/demo` and again at every tap. At `/demo`, `awaiting` refuses to start. At a tap, `awaiting` abandons the run with reason `live_order` and shows an alert pop-up. `not_linked` at a tap abandons the run with reason `unlinked`.
- The guard fails closed. An error, or any other answer, raises. The engine then says "Sorry, something went wrong" and nothing moves. The same tap works once the guard answers again.
- The 60-minute window is an open question in the plan (section 12).

#### Wording

The plan's text is in the JSON. The adapter's own texts are in `ordelo_surveys/demo/restaurant/router.py`:

| Where | Text |
| --- | --- |
| Not linked | "Please link your phone first: send /start." |
| Ops-only, or on no restaurant's list | "The practice order is for restaurant admins." |
| `/demo` with a real order waiting | "You have a real order waiting for Accept or Decline. Please deal with it first, then send /demo." |
| A tap with a real order waiting (alert; the run ends) | "A real order is waiting for Accept or Decline, so this practice has ended. Deal with it first, then send /demo." |
| Ops alert on "Not quite yet" | "Restaurant admin {name} ({masked phone}) answered 'Not quite yet' on the practice order (run {n}). Please message them." |

After an admin links, the bot adds "Send /demo for a quick practice order." (`DEMO_HINT` in `channels/telegram/rest_admin/router.py`). It does so only for a new link or a relink, not for `already_linked`, an overwatch-only link or a refusal. The command is `demo` ("Practice order") in `channels/telegram/rest_admin/commands.py`, placed after `manage`. It is in the default and admin-and-ops menus, not in the ops-only menu, and it is in `/help`. The wording is draft until the owner approves the `--dry-run` output.

### How it behaves

The engine rules apply to both demos. The typed-code and live-job points are the rider demo's; the restaurant demo's equivalent is the live-order guard above.

- **/demo.** Private chat only. Not linked: the "send /start first" reply. A live job: refused ("You're on a live job right now. Finish it first…"). Otherwise `t_survey_run_start` abandons any active run (reason `restarted`), opens run N and sends the intro.
- **Typed codes.** A handler placed before the real job handler claims a typed number of 1-4 digits only while the rider has an active run at step card, pickup or dropoff and has no live job. At step card the restaurant code is also accepted, so a lost auto-advance does not strand the run. If the database check fails, the message falls through to the real handler.
- **A live job always wins.** A rider can accept a real offer during a demo. Every typed number, every Start or Accept tap, and the auto-advance re-check for a live job. If there is one, the run is abandoned (reason `live_job`): a tap gets the "live job" pop-up and sends no dummy card, and a typed message is not claimed, so the real agent sees it.
- **Expiry.** A run expires `run_ttl_minutes` after its last step. Expiry is lazy: the next database call that finds an overdue active run abandons it (reason `expired`). There is no cron. A tap on an expired run says "This demo has ended. Send /demo to start again." A typed number just falls through.
- **Restart.** `/demo` during an active run abandons it and starts a new one. Buttons of the old run say "This demo has ended."
- **Replay.** The Replay button (No answer only) removes itself and starts a new run, but only when the person has no active run, one Replay at a time per person and bot. Two quick taps make one new run and one intro.
- **Double taps and redelivery.** Each step change is a compare-and-set in the database, made before the next bubble is sent. A repeat gets `stale` and a quiet answer. Every handler also runs through the inbox, so a redelivered update runs once. Every button tap is answered, even when the database fails (the pop-up says to try again). If a bubble cannot be sent after the step moved, the run is abandoned (reason `send_failed`) and the rider is told to send /demo again.
- **No answer.** The answer is stored, and a one-line notice goes to the ops alert (WhatsApp plain text: the name has control characters and `* _ ~` and backticks removed) with the name, the masked phone and the run number. Yes sends no alert.
- **First answer is final** for a run. A second tap says "Already recorded".

### Data model

`ordelo_datamodels/telegram/t_surveys.sql` (same file as the survey tables), plus `ordelo_datamodels/restaurant_admin/t_admin_awaiting_order.sql` for the restaurant guard. Python wrapper: `ordelo_surveys/demo/runs.py`. The demo is also a `t_survey` row.

> **Status of the restaurant-demo SQL: applied to live on 10 Dec 2026** (`t_demo_identity`, the changed bodies of the run functions and `t_admin_awaiting_order`; service role only). The rider demo's tables and functions were applied on 9 Dec 2026.

- **`t_survey.kind`**: `survey` (default) or `guided_demo`. The survey RPCs (`upsert`, `add_recipients`, `pending`, `remind_targets`) return `wrong_kind` for a demo slug. The run RPCs return `wrong_kind` for a survey slug. `t_survey_report` includes `kind`.
- **Which bot a demo serves.** `t_survey_run_start` reads `bot_key` from the demo JSON (`rider` when the key is absent, otherwise `rider` or `rest_admin`; anything else is `invalid_definition`). The audience follows the bot (`rider` or `restaurant_admin`). A saved demo cannot change its `bot_key` (`invalid_definition`, "bot_key cannot change"). Plain surveys keep `audience: rider` on both bots.
- **`t_demo_identity(p_bot_key, p_tuid)`** returns `(ref, name, tcid)`, or no row. It is the one place that decides who a Telegram user is for a demo. `rider`: a `rider_master` row with that `tuid` and a `tcid` (ref is the rider id, name the rider name). `rest_admin`: a `restaurant_admin` row with that `tuid` and a `tcid`, whose phone is on an `admin_roster` row (ref is the phone digits, name is `t_first_name` and may be NULL). An unknown bot, an unlinked person or an overwatch-only account gets no row, and `t_survey_run_start` turns that into `not_linked`. `service_role` only.
- **`t_survey_run`**: one row per run. `run_id`, `survey_id`, `recipient_ref` (rider id, or the admin's phone digits), `tuid`, `tcid`, `run_no` (1, 2, 3… per person), `definition_sha`, `step`, `state` (`active`, `completed`, `abandoned`), `abandon_reason` (`restarted`, `expired`, `live_job`, `live_order`, `send_failed`, and the free-text reasons an adapter passes, for example `unlinked`), `message_ids` (jsonb; also holds the epoch-second values `pickup_ts` for the rider demo, and `ordered_ts` and `pickup_ts` for the restaurant demo, which are not message ids), `answers` (jsonb, `{"q1": {"opt": "y", "at": ...}}`), `started_at`, `updated_at`, `expires_at`, `completed_at`. One active run per person and demo (partial unique index). RLS on, service role only. Rows are never purged.
- **Steps.** Rider: `intro`, `offer`, `card`, `pickup`, `dropoff`, `question`, `done`. Restaurant: `intro`, `order`, `pickup`, `finding`, `receipt`, `pickedup`, `question`, `done`. `t_survey_run_advance` no longer keeps a closed list: it accepts any step matching `^[a-z0-9_]{1,12}$` except `done`, and each adapter owns its step names. `done` is still `bad_step`, because only `t_survey_run_answer` completes a run.
- **Additive keys.** The run RPCs now return `ref` and `name` for both bots. For the rider bot they still return `rider_id` and `rider_name` too, so the rider code and tests did not change. The report's `counts` gains `people` and keeps `riders`, the same number, for both bots. The report's list of rows keeps the key `riders` for both bots, with `ref` and `name` in each row; `rider_id` is present for the rider bot only. The report's invite branch is rider-only. A report `name` comes from `t_demo_identity`, so a person whose link was removed since the run shows a NULL name.
- **No definition lock for demos.** `t_survey_run_start` always saves the latest JSON and never returns `definition_locked`. Change the slug only when the meaning changes, for example a new question.
- **A person who is both a rider and an admin** has two independent runs: the two demos are different surveys.

| RPC | Result values |
| --- | --- |
| `t_demo_identity(p_bot_key, p_tuid)` | One row `(ref, name, tcid)` or no row. |
| `t_survey_run_start(p_slug, p_definition, p_definition_sha, p_tuid, p_created_by)` | `started` (with `run_id`, `run_no`, `ref`, `name`, `tcid`, `abandoned_run_id`, plus `rider_id` and `rider_name` for the rider bot), `not_linked`, `invalid_definition`, `wrong_kind` |
| `t_survey_run_active(p_slug, p_tuid)` | `active`, `none`, `expired` |
| `t_survey_run_advance(p_run_id, p_tuid, p_from_step, p_to_step, p_message_ids)` | `ok`, `bad_step` (`p_to_step` does not match `^[a-z0-9_]{1,12}$`, or is `done`; the Python wrapper raises), `unknown_run`, `not_owner`, `not_active`, `expired`, `stale` |
| `t_survey_run_answer(p_run_id, p_tuid, p_qid, p_opt)` | `recorded`, `already_answered`, `unknown_run`, `not_owner`, `not_active`, `expired`, `stale`, `unknown_question`, `unknown_option` |
| `t_survey_run_abandon(p_run_id, p_tuid, p_reason)` | `abandoned`, `unknown_run`, `not_owner`, `not_active` |
| `t_survey_run_report(p_slug, p_invite_slug)` | `ok`, `unknown_survey`, `wrong_kind` |
| `t_admin_awaiting_order(p_tuid)` | `awaiting` (with `count`), `none`, `not_linked` |

All are service-role only and authorise by `tuid`. Every successful start or advance moves `expires_at` forward. `advance` with the same from and to step only records message ids.

### Database object, code and tests (demos)

| Database object | Code | Tests |
| --- | --- | --- |
| `t_demo_identity`, and the `bot_key`, `ref` / `name`, `counts.people` and step-rule changes of `t_survey_run_start` / `_active` / `_advance` / `_answer` / `_report` (`telegram/t_surveys.sql`; applied to live 10 Dec 2026) | `ordelo_surveys/demo/runs.py` | `tests/sql/test_t_survey_runs_sql.py` (the admin cases), `tests/ordelo_surveys/demo/restaurant/test_runs_contract.py` and `tests/ordelo_surveys/conftest.py` (`FakeRunDb` mirrors the RPCs) |
| `t_survey_run_start` / `_active` / `_advance` / `_answer` / `_abandon` / `_report` for the rider bot (applied to live 2026-12-09) | `ordelo_surveys/demo/runs.py`, `ordelo_surveys/demo/engine.py`, `ordelo_surveys/demo/rider/router.py` | `tests/sql/test_t_survey_runs_sql.py`, `tests/ordelo_surveys/demo/` |
| `t_admin_awaiting_order` (`restaurant_admin/t_admin_awaiting_order.sql`; applied to live 10 Dec 2026) | `ordelo_surveys/demo/restaurant/guard.py` (`awaiting_order`), called by `ordelo_surveys/demo/restaurant/router.py` | `tests/sql/test_t_admin_awaiting_order_sql.py`, `tests/ordelo_surveys/demo/restaurant/test_guard.py` |
| `bad_step` (`t_survey_run_advance`) | `runs.advance` raises on it | `tests/sql/test_t_survey_runs_sql.py` (`test_advance_bad_step_is_refused_before_anything_changes`, `test_admin_advance_bad_step_changes_nothing`) |
| `abandon_reason` `live_order` (`t_survey_run_abandon`; free text, no SQL change) | `RestaurantAdapter.on_tap` | `tests/sql/test_t_survey_runs_sql.py` (`test_admin_abandon_with_live_order_reason`), `tests/ordelo_surveys/demo/restaurant/test_router.py` |

### CLI for the demo file

```bash
python -m ordelo_surveys ordelo_surveys/surveys/rider-demo-v1.json --dry-run
python -m ordelo_surveys ordelo_surveys/surveys/rider-demo-v1.json --report
python -m ordelo_surveys ordelo_surveys/surveys/rider-demo-v1.json --report --invite-slug rider-demo-invite-2026-12
python -m ordelo_surveys ordelo_surveys/surveys/restaurant-demo-v1.json --dry-run
python -m ordelo_surveys ordelo_surveys/surveys/restaurant-demo-v1.json --report
```

The file's `bot_key` picks the adapter through `ordelo_surveys/demo/registry.py`. An unknown `bot_key` exits 2 ("bot_key must be one of: rider, rest_admin").

- `--dry-run` (the default) validates the file and prints every bubble and pop-up with its buttons. It writes nothing and needs no config. An invalid file prints the errors and exits 2.
- `--report` reads the database. It prints the survey line, the counts and one row per person: the first column (`rider` or `admin`), name, runs, completed, latest answer, latest answer time, last started, active, invited. The rider counts are `riders`, `runs`, `completed_runs`, `in_progress`, `latest_yes`, `latest_no`, `invited` and `invited_not_run`; `riders` counts riders with at least one run. Every report also has `people`, equal to `riders`. The restaurant report's invite counts are always 0. **The restaurant report prints each admin's phone masked** (`…0101`) and never whole. The latest answer comes from the rider's most recent completed run. For the rider demo, `--invite-slug` names the invite survey, so riders who were sent the invite but never ran the demo appear with 0 runs. An in-progress run past its expiry is not counted as active.
- `--invite-slug` with the restaurant file is **refused** (exit 2): "--invite-slug is not available for restaurant-demo-v1: there is no invite for it. Admins start it themselves with /demo."
- `--send`, `--remind`, `--close` and `--retry-failed` **refuse** a demo file: exit 2. The rider file says "Riders start it themselves with /demo". The restaurant file says "Refusing to send: restaurant-demo-v1 is a guided demo. Admins start it themselves with /demo. Use --dry-run or --report." `--only` has no effect on a demo.
- The restaurant `--dry-run` loads the real card and receipt models through an offline import shim, so it needs no secrets. If the models cannot load, it exits 2 and says to prepare the shell as in the [local testing runbook](local-testing-runbook.md).
- A demo slug used with a survey file makes the survey modes stop with `wrong_kind` (exit 1), and the other way round.

### Results SQL for demo runs

Read-only, through the [database-operations skill](../.claude/skills/database-operations/SKILL.md). The demo slug is `rider-demo-v1`; the invite slug is `rider-demo-invite-2026-12`.

Latest answer per rider (latest completed run):

```sql
SELECT DISTINCT ON (r.recipient_ref)
       r.recipient_ref AS rider_id, m.rider_name, r.run_no, r.answers -> 'q1' ->> 'opt' AS answer, r.completed_at
FROM t_survey_run r
JOIN t_survey s ON s.survey_id = r.survey_id
LEFT JOIN rider_master m ON m.rider_id = r.recipient_ref
WHERE s.slug = 'rider-demo-v1' AND r.state = 'completed'
ORDER BY r.recipient_ref, r.completed_at DESC, r.run_id DESC;
```

Riders whose latest answer is No:

```sql
SELECT l.rider_id, l.rider_name, l.run_no, l.completed_at
FROM (
  SELECT DISTINCT ON (r.recipient_ref)
         r.recipient_ref AS rider_id, m.rider_name, r.run_no, r.completed_at, r.answers -> 'q1' ->> 'opt' AS answer
  FROM t_survey_run r
  JOIN t_survey s ON s.survey_id = r.survey_id
  LEFT JOIN rider_master m ON m.rider_id = r.recipient_ref
  WHERE s.slug = 'rider-demo-v1' AND r.state = 'completed'
  ORDER BY r.recipient_ref, r.completed_at DESC, r.run_id DESC
) l
WHERE l.answer = 'n'
ORDER BY l.completed_at;
```

Invited but not run:

```sql
SELECT ir.recipient_ref AS rider_id, m.rider_name, ir.sent_at
FROM t_survey_recipient ir
JOIN t_survey i ON i.survey_id = ir.survey_id
LEFT JOIN rider_master m ON m.rider_id = ir.recipient_ref
WHERE i.slug = 'rider-demo-invite-2026-12' AND ir.send_state = 'sent'
  AND NOT EXISTS (
    SELECT 1 FROM t_survey_run r JOIN t_survey s ON s.survey_id = r.survey_id
    WHERE s.slug = 'rider-demo-v1' AND r.recipient_ref = ir.recipient_ref)
ORDER BY ir.recipient_ref;
```

Runs per rider:

```sql
SELECT r.recipient_ref AS rider_id, m.rider_name,
       count(*) AS runs,
       count(*) FILTER (WHERE r.state = 'completed') AS completed,
       count(*) FILTER (WHERE r.state = 'abandoned') AS abandoned,
       max(r.started_at) AS last_started
FROM t_survey_run r
JOIN t_survey s ON s.survey_id = r.survey_id
LEFT JOIN rider_master m ON m.rider_id = r.recipient_ref
WHERE s.slug = 'rider-demo-v1'
GROUP BY r.recipient_ref, m.rider_name
ORDER BY r.recipient_ref;
```

### Gotchas

- **Apply the SQL before deploying the code.** Without `t_survey_run` and its RPCs, `/demo` answers "Sorry, something went wrong" and logs the error. For the restaurant demo this also means `t_demo_identity`, the changed run functions and `t_admin_awaiting_order`. These are **not yet applied to live**. Apply `telegram/t_surveys.sql` and `restaurant_admin/t_admin_awaiting_order.sql` (owner approval), then run `scripts/datamodels/drift_check.py`.
- **The bot menu is separate.** `/demo` works when typed, but it only shows in the Telegram `/` menu after the owner re-runs `notebooks/telegram/tgram_setup_bot.py`. A rider with a live job gets a menu without `/demo`. On the restaurant bot `/demo` follows `/manage`, and the ops-only menu does not have it.
- **Taps and typed codes are handled by whichever server the rider webhook points at.** That server needs the code and the database that has the SQL.
- **Dummy data only.** The demos never touch `delivery_*` tables, real orders or the rider agent. The restaurant demo only reads real orders, through the guard. Its only side effect is the ops alert on No.
- **A real order can arrive during the restaurant demo.** The guard is a courtesy, not a lock. The next tap notices it and ends the run (`live_order`). Every demo bubble carries a banner and `dm1` buttons, so it cannot be mistaken for the real card.
- **The card pop-ups and 5-second wait are not real behaviour.** The wait is a background task. If the server restarts during it, the run stays at step card and the restaurant code is still accepted.
- **`/demo` is not a survey send.** Do not put the demo slug in a survey file, and do not expect `--send` to start it.
- **Wording changes need a deploy**, not a database change. The latest JSON is saved at the next `/demo`.
- **Do not type real codes in a demo, or demo codes in a real job.** During a live job the demo steps aside and the real agent takes the message.

### Testing

```bash
source .venv/bin/activate
export PYTHONPATH="$PWD"
pytest -q tests/ordelo_surveys                      # engine, registry, both demos: definition, render, drift, runs wrapper, router, CLI
pytest -q tests/channels/telegram/test_rest_admin_demo_wiring.py   # menu, link hint, router mount
pytest -q tests/test_datamodels_standard.py
python -m ordelo_surveys ordelo_surveys/surveys/rider-demo-v1.json --dry-run
python -m ordelo_surveys ordelo_surveys/surveys/restaurant-demo-v1.json --dry-run
```

SQL tests (isolated local Postgres, see the [ordelo-sql-test-db skill](../.claude/skills/ordelo-sql-test-db/SKILL.md)):

```bash
pytest tests/sql/test_t_surveys_sql.py tests/sql/test_t_survey_runs_sql.py tests/sql/test_t_admin_awaiting_order_sql.py -q -p no:cacheprovider
```

A drift test compares the "Heads up" and pickup-reminder texts in the rider JSON with the source templates. It fails when the real wording changes: update the JSON then. The restaurant demo has the same kind of test (`tests/ordelo_surveys/demo/restaurant/test_drift.py`) for the Delivered notice, and a test that no bubble holds an `ord:` callback.

### Go-live checklist

1. Run the offline tests above and read the `--dry-run` output. The owner approves the wording.
2. ~~Apply `ordelo_datamodels/telegram/t_surveys.sql` to live (**owner approval**).~~ Done 9 Dec 2026 (3 tables, 17 functions, RLS on, anon cannot execute). Check that `t_survey_run` and the six `t_survey_run_*` functions exist. Run `python scripts/datamodels/drift_check.py` when it can run.
3. Deploy the code to the server the rider webhook points at.
4. Publish the bot menu with `notebooks/telegram/tgram_setup_bot.py` (**owner**), so `/demo` shows in the `/` menu.
5. Smoke test `/demo` on the two test riders (`447448440754` lohith, `447929843965` lohithNwg) through Telegram Web: the [rider-survey skill](../.claude/skills/rider-survey/SKILL.md) has the steps.
6. Send the invite `ordelo_surveys/surveys/rider-demo-invite.json` with the survey CLI (`--dry-run`, then `--send` after the owner approves the recipients). Fill `recipients` first; the shipped file has none.
7. Read the report: `--report --invite-slug rider-demo-invite-2026-12`. Follow up with riders who answered No or were invited but never ran it.

### Restaurant demo go-live checklist

1. Run the offline tests above and read the restaurant `--dry-run` output. The owner approves the wording.
2. Apply `ordelo_datamodels/telegram/t_surveys.sql` and `ordelo_datamodels/restaurant_admin/t_admin_awaiting_order.sql` to live (**owner approval**; `restaurant_admin/admin_roster.sql` and `telegram/t_order_alerts.sql` must already be on live, as the file headers say). Check the objects with the [rider-survey skill](../.claude/skills/rider-survey/SKILL.md) preflight, then run `python scripts/datamodels/drift_check.py` when it can run.
3. Deploy the code to the server the restaurant webhook points at.
4. Publish the bot menu with `notebooks/telegram/tgram_setup_bot.py` (**owner**, `BOT_KEY` set to `rest_admin`), so `/demo` shows in the `/` menu.
5. Smoke test `/demo` as a test admin through Telegram Web (the skill has the steps).
6. Read `python -m ordelo_surveys ordelo_surveys/surveys/restaurant-demo-v1.json --report`.

### Restaurant demo verification record (10 Dec 2026, local test host)

The SQL was applied to live with the owner's approval. The local server (`rider-agent-test.ordelo.app`) ran the branch code, and both bot webhooks pointed at it. Everything was driven in the owner's Telegram Web tab for admin 447448440754 (linked to CHKS, CRDO, CRMS, ELAS and STRK):

| Row | Result |
| --- | --- |
| Happy path | `/demo` → Start (button removed) → order card (banner, no reminder suffix) → Decline (alert pop-up, card kept) → Accept (card edited, pickup buttons from the real `PICKUP_MINUTES`) → 11:28 AM → "Don't start cooking yet" + Next → rich kitchen receipt as a reply (Preparing badge, Progress, "Restaurant code: 23", must-say sentence, no Ready/+10/+20) → badge pop-up → Next → "Picked up by the rider" → Next → "✅ Delivered — DEMO-0001" as a reply + recap. Run 9 `completed`. |
| Not quite yet, ops alert and Replay | Run 9 answered `n`: kind reply + 🔁 Replay; the ops alert went through the WhatsApp logger with no error. Replay started run 10, which ended `y`. |
| A real order awaiting a decision | STRK-CANJ-22 (TEST3100 takeaway) placed during run 11: the guard said `awaiting`; the demo Accept tap ended run 11 (`abandoned`, `live_order`) with the alert pop-up; `/demo` was refused ("You have a real order waiting…"). STRK's timeout then auto-declined the order; the guard said `none` and `/demo` started run 12. |
| Real order card in the same chat | The real card's own Accept/Decline stayed on screen and untouched; no `t_sent_messages` row exists for `DEMO-0001`. |
| Report | `--report`: people=1, runs=4, completed_runs=2, latest y; the phone printed as `…0754`. |
| Rider regression (engine extraction) | lohithNwg: offer → Accept → job card → reminder (auto) → 12 (wrong) → 23 → 47 → No (reply + Replay) → Replay while a run was active started no second run → `/demo` restarted (run 14 `abandoned`, `restarted`). Run 13 `completed`, `n`. The rider live-job guard was not re-run live (unit tests cover it; it passed live on 9 Dec before the extraction). |
| Not run live | Ops-only refusal (no test overwatch-only account; unit tests only). |

### Rider demo verification record (9 Dec 2026, local test host)

The SQL was applied to live with the owner's approval. The local server (`rider-agent-test.ordelo.app`) ran the branch code, and the rider webhook pointed at it. Everything was driven in the owner's Telegram Web tab for lohithNwg (447929843965):

| Row | Result |
| --- | --- |
| L1 happy path | `/demo` → Start → Decline pop-up → Accept (offer edited to "👍 Accepted") → job card + heads-up → pickup reminder after 5 s → typed 12 ("Wrong restaurant code") → 23 (👍, reply, card "📦 Picked up") → 47 (card "✅ Delivered") → Yes. Run 1 `completed`, `q1 = y`; every `t_inbox` row `done`. |
| L2 No + Replay | Run 4 answered No: reply + 🔁 Replay. Replay removed its button and started run 5, which ended Yes. The ops alert was sent to WhatsApp, but the agent did not read it (the alert chat was not open). |
| L3 restart | `/demo` during run 2 abandoned it (`restarted`). An old Accept tap was handled (`t_inbox` `done`). |
| L4 live job | TEST3100 order STRK-PJVP-21 (the owner accepted it in the kitchen). lohithNwg accepted the real offer: `rider_shift.inflight_order` went from `None` to `STRK-PJVP-21`, and `/demo` was refused ("You're on a live job right now…"). |
| L4b real code during a demo | Demo run 7 was waiting at pickup. Typing the real 2-digit restaurant code reached the real agent ("…code accepted… picked up", dispatch `pickedup`), and run 7 became `abandoned` (`live_job`) with no demo reply. The delivery was finished with the real customer code: order `completed`, no live job left. |
| L5 digits without a code step | Typing 23 while the run was at `intro` fell through to "No active job…". |
| L6 invite | A smoke copy of `rider-demo-invite.json` (slug `smoke-demo-invite-2026-12-09`) was sent to both test riders; tapping `/demo` in it started a run. |
| L7 report | `--report --invite-slug smoke-demo-invite-2026-12-09`: lohithNwg 7 runs, latest `y`; lohith invited, not run. |

Fixed during the run: Start now removes the intro's Start button (`test_start_takes_the_start_button_off_the_intro`). Also fixed during the run: Start and Accept taps now re-check for a live job (`test_a_live_job_blocks_demo_start_and_accept_taps`). The test helper `chrome_order.py` reads the storefront's new "1 in basket" quantity label. The owner confirmed the No ops alert reached WhatsApp. Every row used account 2 (lohithNwg).

