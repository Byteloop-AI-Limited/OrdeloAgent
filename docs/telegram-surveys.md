# Telegram surveys

Reference for sending a **survey** to riders on the rider bot and reading the answers. The agent runbook is the [rider-survey skill](../.claude/skills/rider-survey/SKILL.md). Terms are in the [glossary](../GLOSSARY.md): Survey, Readiness check, Survey recipient, Survey response. The wider Telegram layer is in [telegram-layer.md](telegram-layer.md).

## 1. What it is

A **survey** is a list of messages that operations sends once, all at the same time, to a chosen list of riders on the rider bot (`ByteloopRidersBot`). A message with `options` is a **question**. The rider answers by tapping one of its buttons. A **survey recipient** is one rider the survey was addressed to. A **survey response** is the rider's first tap on a question. It is final.

Main use: a **readiness check** before go-live. It finds out which riders receive bot messages and react to them. Whether a rider taps matters more than which button. The shipped example is [`scripts/surveys/golive-readiness.json`](../scripts/surveys/golive-readiness.json): an announcement plus "Did this message make a clear notification sound?".

What it is not:

- No branching. Questions are independent. Every message is sent at once.
- No WhatsApp. Telegram only.
- No restaurant admins yet. The columns (`bot_key`, `audience`) allow `rest_admin` / `restaurant_admin` later, but only `rider` / `rider` works. The SQL returns `unsupported_audience` for anything else, and `--send` stops before sending.
- Not a Telegram poll. Buttons are inline keyboard buttons.
- No free-text answers. A typed message is not a response.

## 2. How it works

```
scripts/send_survey.py FILE --send
  -> t_survey_upsert            save the survey (definition locks once anyone is sent)
  -> t_survey_add_recipients    copy tuid / tcid from rider_master
  -> t_survey_pending           who still has to be sent
  -> Bot API sendMessage        every message, in order, per rider (survey_send.py)
  -> t_survey_mark_sent | t_survey_mark_failed

rider taps a button
  -> Telegram webhook of the rider bot (callback_query)
  -> survey_router.on_survey_tap          filter: SurveyTap, prefix sv1
  -> inbox.process_once                   at most once per update (t_inbox)
  -> t_survey_respond(survey, tuid, qid, opt)
  -> answer the callback (toast), then edit the tapped message
```

Details:

- **Callback data** is `sv1:<survey_id>:<qid>:<opt>`, for example `sv1:1:q1:y`. Ids and option keys are at most 8 characters, so the data stays small.
- **The tapper is the Telegram user id** (`query.from_user.id`), never the button. The button carries no authority. `t_survey_respond` checks that the user is a recipient of that survey. A forwarded button from another person records nothing.
- **First tap is final.** The tap row is locked (`FOR UPDATE`), so two taps cannot both record. Later taps return `already_answered` with the stored answer.
- **Outcomes the rider sees:**

| `t_survey_respond` result | Toast | Message edit |
| --- | --- | --- |
| `recorded` | `Thanks!` | Original text plus `✅ You chose: <label>`, buttons removed |
| `already_answered` | `Already recorded: <stored label>` | Buttons removed |
| `closed` | `This survey has closed` | Buttons removed |
| `not_recipient` | `This isn't for you` | None |
| `unknown_survey`, `unknown_question`, `unknown_option` | `This button is no longer valid` | None |
| database or code error | `Sorry, something went wrong. Please try again in a minute.` (alert) | None |

- **Stale copy.** A reminder sends a fresh copy of each unanswered question. The older copy keeps its buttons. A tap on either copy records the answer; a later tap on the other copy shows `Already recorded: <label>` and removes its buttons.
- **Closed.** A survey is closed when `closed_at` is set or `closes_at` has passed. A tap on a closed survey records nothing. A question that was already answered still reports the stored answer.
- **Edit failures** (message too old, deleted, not modified) are logged and never break the handler. The answer is already recorded.
- The rider router mounts the survey router before the text fallback: [`channels/telegram/rider/router.py`](../channels/telegram/rider/router.py).

Code: [`surveys.py`](../channels/telegram/surveys.py) (wrapper), [`survey_definition.py`](../channels/telegram/survey_definition.py) (rules, no config), [`survey_send.py`](../channels/telegram/survey_send.py) (sending), [`survey_router.py`](../channels/telegram/survey_router.py) (taps), `SurveyTap` in [`callbacks.py`](../channels/telegram/callbacks.py), [`scripts/send_survey.py`](../scripts/send_survey.py).

Sending limits: about 20 messages a second overall and at least 0.35 s between two messages to one chat. One `TelegramRetryAfter` is waited out and retried once. A second one fails that rider. A message is sent with HTML parse mode and link previews off. Question buttons are one per row. The rider's notification sound is not disabled.

## 3. Data model

SQL: [`ordelo_datamodels/telegram/t_surveys.sql`](../ordelo_datamodels/telegram/t_surveys.sql). Both tables have RLS on, `PUBLIC`, `anon` and `authenticated` revoked, and are used only through the service role. Rows are never purged; they are the audit trail.

### `t_survey`

| Column | Meaning |
| --- | --- |
| `survey_id` | Integer identity, primary key. Appears in callback data. |
| `slug` | Unique name, `^[a-z0-9][a-z0-9-]{2,63}$`. The file's `slug`. |
| `bot_key` | `rider` or `rest_admin`. Only `rider` works. |
| `audience` | `rider` or `restaurant_admin`. Only `rider` works. |
| `definition` | jsonb `{"messages": [...], "reminder_text": "..."}`. No slug, no recipients. |
| `closes_at` | Optional deadline (timestamptz). NULL = none. |
| `closed_at` | Set by `t_survey_close`. |
| `created_by` | Free text; the script writes `scripts/send_survey.py`. |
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

All return jsonb with a `result` string. All are service-role only. Python names are in `channels/telegram/surveys.py`.

| RPC | Args | `result` values | Called by |
| --- | --- | --- | --- |
| `t_survey_upsert` | `p_slug, p_bot_key, p_audience, p_definition, p_closes_at, p_created_by` | `created`, `updated`, `unchanged`, `definition_locked`, `invalid_definition` (+ `error`), `unsupported_audience`; `survey_id` | `--send` |
| `t_survey_add_recipients` | `p_survey_id, p_recipient_refs` | `ok`, `unknown_survey`, `closed`; arrays `added`, `existing`, `not_linked`, `unknown`, `duplicate_tuid` | `--send` |
| `t_survey_pending` | `p_survey_id` | `ok`, `unknown_survey`, `closed`; `definition`, `recipients[{recipient_ref, tuid, tcid}]` | `--send` |
| `t_survey_mark_sent` | `p_survey_id, p_recipient_ref, p_message_ids` | `ok`, `unknown_recipient`, `not_pending` | sender |
| `t_survey_mark_failed` | `p_survey_id, p_recipient_ref, p_error, p_message_ids` | `ok`, `unknown_recipient`, `not_pending` | sender |
| `t_survey_retry_failed` | `p_survey_id` | `ok`, `unknown_survey`; `reset` (count) | `--retry-failed` |
| `t_survey_respond` | `p_survey_id, p_tuid, p_qid, p_opt` | `recorded`, `already_answered`, `closed`, `not_recipient`, `unknown_survey`, `unknown_question`, `unknown_option`; `qid, opt, label` | rider bot tap |
| `t_survey_remind_targets` | `p_survey_id` | `ok`, `unknown_survey`, `closed`; `definition`, `recipients[{..., unanswered[]}]` | `--remind` |
| `t_survey_mark_reminded` | `p_survey_id, p_recipient_ref, p_message_ids` | `ok`, `unknown_recipient` | sender |
| `t_survey_close` | `p_survey_id` | `closed`, `already_closed`, `unknown_survey` | `--close` |
| `t_survey_report` | `p_slug` | `ok`, `unknown_survey`; `survey`, `counts`, `recipients` | `--report`, `--remind`, `--close`, `--retry-failed` (to find the survey id) |

Notes on `t_survey_add_recipients`: `unknown` = no `rider_master` row. `not_linked` = `tuid` or `tcid` is NULL. `duplicate_tuid` = another recipient of this survey already holds that Telegram user; not registered. `existing` = already registered. It never updates an existing row.

`t_survey_respond` check order: `unknown_survey`, `not_recipient`, `already_answered` (even if now closed), `closed`, `unknown_question`, `unknown_option`, `recorded`.

`t_survey_report` counts: `recipients`, `pending`, `sent`, `failed`, `responded` (`first_responded_at` is set), `no_response` (sent and not responded). Each recipient row carries `name` (from `rider_master.rider_name`).

## 4. Survey file format

JSON file, normally in `scripts/surveys/`. Copy [`golive-readiness.json`](../scripts/surveys/golive-readiness.json).

| Field | Required | Rule |
| --- | --- | --- |
| `slug` | yes | Non-empty string. The database also requires `^[a-z0-9][a-z0-9-]{2,63}$`; `--dry-run` does not check it; a bad slug fails at `--send` with `Survey not saved (invalid_definition): slug must match ...` (exit 1). Use a new slug for every survey. |
| `bot_key` | no | Default `rider`. Only `rider` works. |
| `audience` | no | Default `rider`. Only `rider` works. Any other value passes `--dry-run`, but `--send` stops with `Survey not saved (unsupported_audience)` (exit 1) before anything is sent. |
| `closes_at` | no | `null`, or ISO-8601 **with a timezone offset**, for example `2026-12-31T23:59:00+00:00`. No offset is exit 2. |
| `messages` | yes | Non-empty list, sent in order. |
| `messages[].id` | yes | `^[a-z0-9]{1,8}$`, unique in the survey. |
| `messages[].text` | yes | Contains a non-whitespace character. Telegram HTML. |
| `messages[].options` | no | If present, the message is a question: 1 to 6 options, one button each. |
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
python scripts/send_survey.py FILE [--dry-run | --send | --remind | --report | --close | --retry-failed] [--only RIDER_ID ...]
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
- **Taps are processed by whichever server the rider bot webhook points at.** The SQL and the code (`survey_router.py`) must be live on that server and that database. If not, buttons spin or do nothing. The sender can run from any machine that has the bot token and the database; the tap handler cannot.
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
pytest -q tests/scripts/test_send_survey.py tests/channels/telegram/test_surveys.py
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
