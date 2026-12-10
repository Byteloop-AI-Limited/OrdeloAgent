# Telegram surveys

Reference for sending a **survey** to riders on the rider bot and reading the answers. The agent runbook is the [rider-survey skill](../.claude/skills/rider-survey/SKILL.md). Terms are in the [glossary](../GLOSSARY.md): Survey, Readiness check, Survey recipient, Survey response. The wider Telegram layer is in [telegram-layer.md](telegram-layer.md).

## 1. What it is

A **survey** is a list of messages that operations sends once, all at the same time, to a chosen list of riders on the rider bot (`ByteloopRidersBot`). A message with `options` is a **question**. The rider answers by tapping one of its buttons. A **survey recipient** is one rider the survey was addressed to. A **survey response** is the rider's first tap on a question. It is final.

Main use: a **readiness check** before go-live. It finds out which riders receive bot messages and react to them. Whether a rider taps matters more than which button. The shipped example is [`ordelo_surveys/surveys/golive-readiness.json`](../ordelo_surveys/surveys/golive-readiness.json): an announcement plus "Did this message make a clear notification sound?".

What it is not:

- No branching. Questions are independent. Every message is sent at once.
- No WhatsApp. Telegram only.
- No restaurant admins yet. The columns (`bot_key`, `audience`) allow `rest_admin` / `restaurant_admin` later, but only `rider` / `rider` works. The SQL returns `unsupported_audience` for anything else, and `--send` stops before sending.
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
  -> Telegram webhook of the rider bot (callback_query)
  -> ordelo_surveys.router.on_survey_tap          filter: SurveyTap, prefix sv1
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

Code (package [`ordelo_surveys/`](../ordelo_surveys/)): [`storage.py`](../ordelo_surveys/storage.py) (RPC wrapper), [`definition.py`](../ordelo_surveys/definition.py) (rules, no config), [`send.py`](../ordelo_surveys/send.py) (sending), [`router.py`](../ordelo_surveys/router.py) (taps), [`ui.py`](../ordelo_surveys/ui.py) (`survey_kb`), [`cli.py`](../ordelo_surveys/cli.py) (operator CLI, `python -m ordelo_surveys`; `scripts/send_survey.py` is a shim). `SurveyTap` stays in [`callbacks.py`](../channels/telegram/callbacks.py): the inbox policy test discovers callback families there.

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
| `t_survey_respond` | `p_survey_id, p_tuid, p_qid, p_opt` | `recorded`, `already_answered`, `closed`, `not_recipient`, `unknown_survey`, `unknown_question`, `unknown_option`; `qid, opt, label` | rider bot tap |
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

## 10. Guided demo (/demo)

### What it is

A **guided demo** is a practice delivery on the rider bot. A linked rider sends `/demo` and the bot walks them through a dummy order. The messages look like the real ones, but each one starts with an italic `🧪 DEMO · Step n/5` banner. The rider practises the real actions: tap Accept, type the restaurant code, type the customer code. At the end the bot asks "Did you understand how a delivery works?" and records Yes or No.

Each attempt is a **demo run**. Reruns are unlimited and every run is kept. The report shows each rider's latest answer and their run count. Any linked rider (one with a Telegram user) can run it, whatever their status. An unlinked user gets the usual "send /start first" reply. Private chats only. Terms: [glossary](../GLOSSARY.md) ("Guided demo", "Demo run"). Plan: [plans/telegram-rider-demo-plan.md](../plans/telegram-rider-demo-plan.md).

The demo is not a survey. It never goes through `--send`. Riders are invited by a normal one-message survey (`ordelo_surveys/surveys/rider-demo-invite.json`) that tells them to send `/demo`.

### Storyboard

Dummy order `DEMO-0001`, "Demo Restaurant", drop-off "DEMO CUSTOMER", 2 miles, £5.85, car. The pickup time is 20 minutes after the run starts (UK time) and is the same in every bubble of one run. The rider's own name comes from `rider_master`.

| Step | What the rider sees | How it moves on |
| --- | --- | --- |
| 0 Intro | Welcome text and `[▶️ Start demo]`. | Tap Start. |
| 1 Offer | Banner, then the real offer card (built by the real `job_offer`) with a "reminder 1 of 7" line, `[✅ Accept] [❌ Decline]`. | Accept edits the card to "👍 Accepted". Decline only shows a pop-up. |
| 2 Job | The real job card (state `assigned`), then a reply to it: "⏱️ Heads up!" with the pickup time. | Automatic after `wait_s` (5 s). The card buttons (pickup, dropoff, contact customer, cancel) only show pop-ups. |
| 3 Pickup | A reply to the card: the pickup reminder ("in about 5 min"; the banner says a real one comes about 5 minutes before and the demo sends it early). | The rider types **23**. 👍 on their message, an "accepted" reply, and the card is edited to Picked up. A wrong number gets "❌ Wrong restaurant confirmation code…". |
| 4 Drop-off | A drop-off prompt. | The rider types **47**. 👍, an "accepted" reply, and the card is edited to Delivered. A wrong number gets "❌ Wrong customer confirmation code…". |
| 5 Check | Recap and the question `[✅ Yes, I understand] [❓ No, I don't]`. | The answer completes the run. Yes: "You're ready ✅". No: "Tap Replay demo… or contact the Byteloop team", a `[🔁 Replay demo]` button and an ops alert. |

Run `python -m ordelo_surveys ordelo_surveys/surveys/rider-demo-v1.json --dry-run` to see every bubble rendered (21 bubbles and pop-ups, rider name "Alex").

### Demo file format

File: `ordelo_surveys/surveys/rider-demo-v1.json`. It ships in the image, so a wording change needs a deploy. The bot reads and validates it once per process and stores its sha256 with every run, so each answer is tied to the wording the rider saw.

| Key | Meaning |
| --- | --- |
| `slug`, `kind`, `bot_key`, `audience` | `kind` must be `guided_demo`. `bot_key` and `audience` must both be `rider`. Slug rule as for surveys. |
| `run_ttl_minutes` | Minutes a run lives after its last step. Whole number, 1-1440, default 30. |
| `dummy` | Order data and the two codes: `order_number`, `rest_name`, `rest_address`, `customer_name`, `customer_address`, `distance`, `rider_payout`, `vehicle_type`, `pickup_in_minutes`, `reminder_minutes` (both 1-180), `restaurant_code`, `customer_code`. All required. |
| `steps` | Exactly `intro`, `offer`, `card`, `pickup`, `dropoff`, in that order. Each has a `banner` and the keys its step needs (`text` and `buttons`, `show`, `taps`, `then`, `advance`, `action`, `on_success`, `on_wrong`). The offer and job cards are drawn by the real builders from `dummy`; the JSON holds the banners and fixed texts. |
| `question` | `id` (`^[a-z0-9]{1,8}$`), `banner`, `text`, and 2-6 `options` with `key`, `label`, `reply` and optionally `replay_button` and `alert_ops` (true or false). |

Each step has one fixed advance kind: intro `{"tap": "start"}`, offer `{"tap": "accept", "edit_to": "accepted"}`, card `{"wait_s": 0-60}`, pickup `{"type_code": "restaurant_code"}`, dropoff `{"type_code": "customer_code"}`. The pickup and dropoff steps also need an `action`: the bold last line of the bubble telling the rider which code to type (for example `👉 <b>Restaurant code is {restaurant_code}.</b>\n<b>Type {restaurant_code} and send it.</b>`). It must name the step's code placeholder. The owner asked for this on 9 Dec 2026 because the code was easy to miss inside the italic banner.

Validation (`ordelo_surveys/demo/definition.py`, run by `--dry-run`, by the router at load time and by a test on every shipped file):

- The demo codes are exactly 2 digits and differ. They are **23** (restaurant) and **47** (customer).
- **77 and 44 are rejected.** They are the real backdoor codes. They may not be a demo code and may not appear anywhere in the file as a standalone number.
- Every banner starts with `<i>🧪 DEMO · Step n/5 · `. Telegram HTML tags must be balanced and allowed.
- Placeholders are limited to the `dummy` keys plus `rider_name`, `pickup_time` and `minutes`. No unfilled `<PLACEHOLDER>`.
- Option keys match `^[a-z0-9]{1,8}$`, are unique, and may not be `start`, `accept`, `decline`, `pk`, `dr`, `cc`, `cx` or `replay`.
- A `DemoTap` button (`dm1:<run>:<step>:<action>`) must fit in 64 bytes.

### How it behaves

- **/demo.** Private chat only. Not linked: the "send /start first" reply. A live job: refused ("You're on a live job right now. Finish it first…"). Otherwise `t_survey_run_start` abandons any active run (reason `restarted`), opens run N and sends the intro.
- **Typed codes.** A handler placed before the real job handler claims a typed number of 1-4 digits only while the rider has an active run at step card, pickup or dropoff and has no live job. At step card the restaurant code is also accepted, so a lost auto-advance does not strand the run. If the database check fails, the message falls through to the real handler.
- **A live job always wins.** A rider can accept a real offer during a demo. Every typed number, every Start or Accept tap, and the auto-advance re-check for a live job. If there is one, the run is abandoned (reason `live_job`): a tap gets the "live job" pop-up and sends no dummy card, and a typed message is not claimed, so the real agent sees it.
- **Expiry.** A run expires `run_ttl_minutes` after its last step. Expiry is lazy: the next database call that finds an overdue active run abandons it (reason `expired`). There is no cron. A tap on an expired run says "This demo has ended. Send /demo to start again." A typed number just falls through.
- **Restart.** `/demo` during an active run abandons it and starts a new one. Buttons of the old run say "This demo has ended."
- **Replay.** The Replay button (No answer only) removes itself and starts a new run, but only when the rider has no active run, one Replay at a time per rider. Two quick taps make one new run and one intro.
- **Double taps and redelivery.** Each step change is a compare-and-set in the database, made before the next bubble is sent. A repeat gets `stale` and a quiet answer. Every handler also runs through the inbox, so a redelivered update runs once. Every button tap is answered, even when the database fails (the pop-up says to try again). If a bubble cannot be sent after the step moved, the run is abandoned (reason `send_failed`) and the rider is told to send /demo again.
- **No answer.** The answer is stored, and a one-line notice goes to the ops alert (WhatsApp plain text: the name has control characters and `* _ ~` and backticks removed) with the rider name and masked phone and the run number. Yes sends no alert.
- **First answer is final** for a run. A second tap says "Already recorded".

### Data model

`ordelo_datamodels/telegram/t_surveys.sql` (same file as the survey tables). Python wrapper: `ordelo_surveys/demo/runs.py`. The demo is also a `t_survey` row.

- **`t_survey.kind`**: `survey` (default) or `guided_demo`. The survey RPCs (`upsert`, `add_recipients`, `pending`, `remind_targets`) return `wrong_kind` for a demo slug. The run RPCs return `wrong_kind` for a survey slug. `t_survey_report` includes `kind`.
- **`t_survey_run`**: one row per run. `run_id`, `survey_id`, `recipient_ref` (rider id), `tuid`, `tcid`, `run_no` (1, 2, 3… per rider), `definition_sha`, `step` (intro, offer, card, pickup, dropoff, question, done), `state` (`active`, `completed`, `abandoned`), `abandon_reason` (`restarted`, `expired`, `live_job`, `send_failed`), `message_ids` (jsonb; also holds `pickup_ts`, the demo pickup time as epoch seconds, which is not a message id), `answers` (jsonb, `{"q1": {"opt": "y", "at": ...}}`), `started_at`, `updated_at`, `expires_at`, `completed_at`. One active run per rider (partial unique index). RLS on, service role only. Rows are never purged.
- **No definition lock for demos.** `t_survey_run_start` always saves the latest JSON and never returns `definition_locked`. Change the slug only when the meaning changes, for example a new question.

| RPC | Result values |
| --- | --- |
| `t_survey_run_start(p_slug, p_definition, p_definition_sha, p_tuid, p_created_by)` | `started` (with `run_id`, `run_no`, `rider_name`, `tcid`, `abandoned_run_id`), `not_linked`, `invalid_definition`, `wrong_kind` |
| `t_survey_run_active(p_slug, p_tuid)` | `active`, `none`, `expired` |
| `t_survey_run_advance(p_run_id, p_tuid, p_from_step, p_to_step, p_message_ids)` | `ok`, `bad_step` (`p_to_step` is not intro, offer, card, pickup, dropoff or question; the Python wrapper raises), `unknown_run`, `not_owner`, `not_active`, `expired`, `stale` |
| `t_survey_run_answer(p_run_id, p_tuid, p_qid, p_opt)` | `recorded`, `already_answered`, `unknown_run`, `not_owner`, `not_active`, `expired`, `stale`, `unknown_question`, `unknown_option` |
| `t_survey_run_abandon(p_run_id, p_tuid, p_reason)` | `abandoned`, `unknown_run`, `not_owner`, `not_active` |
| `t_survey_run_report(p_slug, p_invite_slug)` | `ok`, `unknown_survey`, `wrong_kind` |

All are service-role only and authorise by `tuid`. Every successful start or advance moves `expires_at` forward. `advance` with the same from and to step only records message ids.

### CLI for the demo file

```bash
python -m ordelo_surveys ordelo_surveys/surveys/rider-demo-v1.json --dry-run
python -m ordelo_surveys ordelo_surveys/surveys/rider-demo-v1.json --report
python -m ordelo_surveys ordelo_surveys/surveys/rider-demo-v1.json --report --invite-slug rider-demo-invite-2026-12
```

- `--dry-run` (the default) validates the file and prints every bubble and pop-up with its buttons. It writes nothing and needs no config. An invalid file prints the errors and exits 2.
- `--report` reads the database. It prints the survey line, the counts (`riders`, `runs`, `completed_runs`, `in_progress`, `latest_yes`, `latest_no`, `invited`, `invited_not_run`) and one row per rider: rider, name, runs, completed, latest answer, latest answer time, last started, active, invited. `riders` counts riders with at least one run. The latest answer comes from the rider's most recent completed run. `--invite-slug` names the invite survey, so riders who were sent the invite but never ran the demo appear with 0 runs. An in-progress run past its expiry is not counted as active.
- `--send`, `--remind`, `--close` and `--retry-failed` **refuse** a demo file: exit 2 with "Riders start it themselves with /demo". `--only` has no effect on a demo.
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

- **Apply the SQL before deploying the code.** Without `t_survey_run` and its RPCs, `/demo` answers "Sorry, something went wrong" and logs the error.
- **The bot menu is separate.** `/demo` works when typed, but it only shows in the Telegram `/` menu after the owner re-runs `notebooks/telegram/tgram_setup_bot.py`. A rider with a live job gets a menu without `/demo`.
- **Taps and typed codes are handled by whichever server the rider webhook points at.** That server needs the code and the database that has the SQL.
- **Dummy data only.** The demo never touches `delivery_*` tables, real orders or the rider agent. Its only side effect is the ops alert on No.
- **The card pop-ups and 5-second wait are not real behaviour.** The wait is a background task. If the server restarts during it, the run stays at step card and the restaurant code is still accepted.
- **`/demo` is not a survey send.** Do not put the demo slug in a survey file, and do not expect `--send` to start it.
- **Wording changes need a deploy**, not a database change. The latest JSON is saved at the next `/demo`.
- **Do not type real codes in a demo, or demo codes in a real job.** During a live job the demo steps aside and the real agent takes the message.

### Testing

```bash
source .venv/bin/activate
export PYTHONPATH="$PWD"
pytest -q tests/ordelo_surveys                      # definition, render, drift, runs wrapper, router, CLI
pytest -q tests/test_datamodels_standard.py
python -m ordelo_surveys ordelo_surveys/surveys/rider-demo-v1.json --dry-run
```

SQL tests (isolated local Postgres, see the [ordelo-sql-test-db skill](../.claude/skills/ordelo-sql-test-db/SKILL.md)):

```bash
pytest tests/sql/test_t_surveys_sql.py tests/sql/test_t_survey_runs_sql.py -q -p no:cacheprovider
```

A drift test compares the "Heads up" and pickup-reminder texts in the JSON with the source templates. It fails when the real wording changes: update the JSON then.

### Go-live checklist

1. Run the offline tests above and read the `--dry-run` output. The owner approves the wording.
2. ~~Apply `ordelo_datamodels/telegram/t_surveys.sql` to live (**owner approval**).~~ Done 9 Dec 2026 (3 tables, 17 functions, RLS on, anon cannot execute). Check that `t_survey_run` and the six `t_survey_run_*` functions exist. Run `python scripts/datamodels/drift_check.py` when it can run.
3. Deploy the code to the server the rider webhook points at.
4. Publish the bot menu with `notebooks/telegram/tgram_setup_bot.py` (**owner**), so `/demo` shows in the `/` menu.
5. Smoke test `/demo` on the two test riders (`447448440754` lohith, `447929843965` lohithNwg) through Telegram Web: the [rider-survey skill](../.claude/skills/rider-survey/SKILL.md) has the steps.
6. Send the invite `ordelo_surveys/surveys/rider-demo-invite.json` with the survey CLI (`--dry-run`, then `--send` after the owner approves the recipients). Fill `recipients` first; the shipped file has none.
7. Read the report: `--report --invite-slug rider-demo-invite-2026-12`. Follow up with riders who answered No or were invited but never ran it.

### Demo verification record (9 Dec 2026, local test host)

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

