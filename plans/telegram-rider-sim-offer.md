# Simulated rider offers on Telegram (survey-backed, with reminders)

Plan only, nothing implemented. Agreed with the owner on 2026-12-17 through a `/grill-me` session. This replaces [telegram-rider-simulation-bnat.md](telegram-rider-simulation-bnat.md).

Research: Codex `gpt-6.1-terra` (2026-12-16) and Devin `gpt-5-6-terra-medium` (2026-12-17), both read-only. The conductor checked the main claims.

## 1. What the owner decided

| # | Decision |
| --- | --- |
| D1 | **Telegram only.** The simulated offer goes to riders on ByteloopRidersBot. It must look, and sound, exactly like a real offer. |
| D2 | **The sender CLI drives the reminders.** No new pg_cron job, route or table. `python -m ordelo_surveys <file> --send` sends every card at once, then keeps running for about 1.5 min to send reminders and closes. Survey answers in the database decide what happens next. This fits ADR 0019: nothing schedules inside FastAPI. |
| D3 | **Cadence.** Reminders go out at 10, 20, 30, 45 and 60 s, each as a fresh copy marked "⏰ Still open · reminder n of 5". The previous copy is deleted, as for real offers. If nobody taps, the card becomes **❌ Taken by another rider** at 90 s. Each rider runs independently: one rider's tap never stops another rider's reminders. The offsets live in the JSON: `reminder_offsets_secs`, `close_after_secs`. |
| D4 | **Tapping.** Either tap stops that rider's reminders.<br>• **Accept** shows "👍 Accepted · *order* / Waiting for confirmation…" first. About 7 s later (`accept_flip_secs`) it turns into "❌ Taken by another rider".<br>• **Decline** goes straight to "❌ Taken by another rider".<br>Both closed cards keep the header line. The real action is still recorded: `accept` or `decline`. |
| D5 | **Real offer cards too.** Every closed state keeps the line "*x* miles, £*y*, @*time*" under the status line: taken, expired, cancelled, declined, accepted, assigned and gone. The only exception is "gone" when the offer row has been deleted, which leaves nothing to show. |
| D6 | **Definition.** A survey-style JSON file in `ordelo_surveys/surveys/`. The fake order and the `recipients` list of rider_ids go in it. An AI agent supplies the rider_ids, either as `--riders …` or through `main(rider_ids=…)`. The CLI's `--dry-run`, `--send`, `--report` and `--close` all work for it. |
| D7 | **Who receives it.** The rider must be linked on Telegram (`tuid`, `tcid`) with `channel = 'telegram'`. Skip anyone who has an open delivery thread right now. Paused and off-shift riders still get it. Dry run and report both list the skipped riders. |
| D8 | **Never reveal.** No card or follow-up says it was a simulation. |
| D9 | **Keep the WhatsApp sim** (`fake_dispatch_bnat.py`, `handle_sim_order_response`). Fix only its broken test: 3 errors from renamed cells. |
| D10 | **Where the code goes.** The simulation lives in the surveys module (`ordelo_surveys/sim_offer/`). Implementation is done by subagents in Rex panes, with the conductor keeping context clean. Verification uses the local verification skills. **Ask the owner before verifying**, because it means switching services between live and prod. |

## 2. Facts that shape the design (checked)

- **Real reminders.** `job_rider_offer_alerts()` runs every 5 s through pg_cron, using `RIDER_OFFER_ALERT_OFFSETS_SECS` (`10,20,30,45,60,90,120`). It POSTs to `/rider-hooks/offer-alerts`. `ordelo/offer_reminders.py remind()` sends a fresh copy with `reminder_notice(n, of)`, swaps `delivery_dispatch.channel_msg_ref` and deletes the old copy. The whole mechanism depends on `delivery_dispatch`. A fake dispatch row would leak into assignment, the escalation to overwatch, and `close_open_offers`.
- **Who closes real cards.**
  - `dispatch_actions.close_open_offers()` (`ordelo/dispatch_actions.py:172`), called from `delivery_hooks.py:631-639` on assignment and timeout.
  - The tap handler (`channels/telegram/rider/jobs.py:100-131`).
  - The race path inside `remind()`.
  - All of them call `offer_closed(ref, order_number, reason)` (`ordelo/rider_messaging/telegram.py:165`, port `port.py:83-94`). That call has no header today.
- **Header data is already available.** `rider_offer_reminder_snapshot(dispatch_id)` returns `offer` = {distance, rider_payout, pickup_time, …} whenever the `delivery_summary` row exists, whatever the state (`ordelo_datamodels/dispatch/rider_offer_alert.sql:249-284`). `job_offer(offer).header` gives back the exact string the rider saw. **No SQL change is needed for D5.**
- **Surveys.**
  - `t_survey_recipient` already stores `tuid`/`tcid`, `message_ids`, `answers` (first tap is final, row-locked), `sent_at`, `first_responded_at` and `reminder_count`.
  - `t_survey_upsert` only checks `messages`, so a `sim_offer` block in the definition is accepted.
  - `t_survey_respond` checks that `qid` and `opt` exist in the definition's messages.
  - `t_survey_report` does **not** return `tcid` or `message_ids` (`t_surveys.sql:795-810`).
  - `main(argv, *, rider_ids=None)` already accepts rider ids from a caller (`ordelo_surveys/cli.py:360`).
- **Test riders.** The owner's two test accounts are `447448440754` (lohith) and `447929843965` (lohithNwg), both open in Telegram Web tabs (rider-survey skill).
- **Live-job check.** `rider_threads.active_for_rider(rider_id, touch=False)`. The default `touch=True` writes, so pass `False`.

## 3. Design

### 3.1 Storage: an ordinary survey with a `sim_offer` block (one small SQL change)

The survey stays `kind = 'survey'`, so `upsert`, `add_recipients`, `pending`, `mark_sent`, `mark_reminded`, `respond`, `close` and `report` all work unchanged. The definition:

```json
{
  "slug": "sim-offer-bnat-20261218-a",
  "bot_key": "rider",
  "audience": "rider",
  "kind": "sim_offer",
  "closes_at": null,
  "sim_offer": {
    "restaurant": {"name": "Burger Nation", "address": "261 High St. Orpington BR6 0NW"},
    "dropoff": {"name": "Tarik", "address": "The Small Hall, Charterhouse Rd, Orpington BR6 9ET"},
    "order_number": "BNAT-TKST-07",
    "distance_miles": "0.45",
    "payout": "7.25",
    "pickup_in_minutes": 25,
    "vehicle_type": "car",
    "reminder_offsets_secs": [10, 20, 30, 45, 60],
    "close_after_secs": 90,
    "accept_flip_secs": 7
  },
  "messages": [
    {"id": "offer", "text": "(rendered at send time)", "options": [
      {"key": "accept", "label": "Accept"}, {"key": "decline", "label": "Decline"}]}
  ],
  "recipients": []
}
```

- The file-level `"kind": "sim_offer"` is how the CLI picks the sim flow, the same way `is_demo` does. It is not stored as `t_survey.kind`.
- The CLI adds the `messages` entry itself if the file leaves it out, so that `t_survey_respond` accepts `offer/accept|decline`.
- The definition locks on the first send, as for every survey. That is right here: every rider sees the same offer.
- **Every `--send` is a new run, with no manual edits.** The agent only passes rider_ids, so `--send` on a sim file does three things:
  - It gives the run its own slug: `<file slug>-<YYYYMMDD-HHMM>`.
  - It fills the order suffix in `order_number` when the file holds the placeholder (`BNAT-<SUFFIX>-07`), using 4 random letters and digits.
  - It prints the slug it used. `--report`, `--close` and `--resume` take `--run <slug>`; with no slug they use the latest run of that file.

  So reusing a file never hits `definition_locked` or `closed`.
- **The one SQL change**, which only adds fields: add `tcid` and `message_ids` to each recipient object that `t_survey_report` returns. `--close` and `--resume` need them to find the last copy of each card after the CLI restarts.
  - Changes go in `ordelo_datamodels/telegram/t_surveys.sql`, both the header and the function.
  - Apply it before deploying, then run `scripts/datamodels/drift_check.py` and `build_guide.py`.
  - Update the `FakeSurveyDb` contract in the tests to match.

### 3.2 Card rendering (shared with real offers)

- Pull the HTML body out of `TelegramRiderMessenger.offer_job` into a pure function, `offer_html(offer: JobOffer, notice: str | None = None) -> str`. Reuse it in:
  - `offer_job`
  - `ordelo_surveys/demo/rider/render.py:111`, which currently copies those two lines
  - the simulation
- Add a pure `closed_html(reason, order_number, header: str | None) -> str`. It puts `header` on its own line straight after the first line of `CLOSED_TEXT[reason]`:

  ```
  ❌ Taken by another rider · <b>BNAT-TKST-07</b>
  0.45 miles, £7.25, @9:41 PM
  ```

  For "accepted", the "Waiting for confirmation…" line moves below the header.
- The simulation builds a fake `job_offer` row from the `sim_offer` block:
  - `pickup_time` is the send time plus `pickup_in_minutes`, as an aware datetime.
  - `customer_name`/`customer_address` come from `dropoff`.
  - `rest_name`/`rest_address` come from `restaurant`.

  Real offers and reminders draw from the same function, so the text and its formatting are identical.
- The simulation keyboard has the same labels and layout as `rider_offer_kb`, but the callback is `SimOfferTap`: `so1:<survey_id>:a|d`, about 12 bytes.

### 3.3 Runner: the CLI is the only writer of card text

The runner keeps one state per rider: `open(n)`, then `accepted(at)`, `taken` or `failed`. The loop runs every 1 s until every rider is in a final state:

1. **Send.** Send every eligible rider's card at once. Record `{"offer": id}` with `mark_sent`. `t0` is the time each rider's send succeeds.
   - Send cards and reminders **exactly as `offer_job` does**: `bot.send_message(tcid, body, reply_markup=kb)`, with bot defaults (HTML) and no `disable_notification`, so they make a sound like a real offer.
   - `_Sender` adds `disable_web_page_preview=True` and survey pacing, so don't use it. Keep only its `TelegramRetryAfter` handling, plus a short gap between chats.
2. **Each tick.** Read the answers. This needs a small read that returns `answers`, `tcid` and `message_ids` for the survey: `storage.survey_report(slug)` after the SQL change.
3. **No answer, and a reminder offset has passed.**
   - Send a fresh copy with `reminder_notice(n, 5)`, delete the previous copy, and call `mark_reminded({"offer#n": id})`.
   - If several offsets passed at once (for example after a stall), send only the latest, as `job_rider_offer_alerts` does.
4. **No answer by `close_after_secs`.** Edit the latest copy to `closed_html("taken", order, header)`.
5. **Answered `accept`.** Edit the latest copy to `closed_html("accepted", …)`. After `accept_flip_secs`, edit it to `"taken"`.
6. **Answered `decline`.** Edit the latest copy to `"taken"`.
7. **Every rider is final.** Close the survey (`close_survey`), so late taps get `closed`. Print the report.

More rules:

- **Edits.** A "message is not modified" error counts as success. A message the rider deleted is logged and the rider is marked final.
- **Repeat taps.** None are possible: the tap handler removes the buttons.
- **Ctrl-C or a crash.**
  - `--resume <file>` rebuilds each rider's state from `sent_at`, `answers`, `reminder_count` and `message_ids`, then carries on. Anyone already past `close_after_secs` is closed straight away.
  - `--close` edits every open card to "taken", then closes the survey.

### 3.4 Tap handler: record the tap, remove buttons, nothing else

`on_sim_offer_tap(query, callback_data: SimOfferTap, tgram_settings, event_update)` does the following:

1. Wrap the work in `process_once`, which dedupes webhook retries the same way survey taps do.
2. Call `storage.record_response(survey_id, from_user.id, "offer", "accept" | "decline")`.
3. React to the result:
   - `recorded`: `answer_quietly(query)`, then `edit_reply_markup(None)`.
   - `already_answered` or `closed`: remove the buttons quietly.
   - `not_recipient`: show an alert, "This offer isn't for you."
   - anything else: show an alert, "Sorry, something went wrong…"

The handler never touches `delivery_dispatch`, `rider_links`, `respond_to_offer` or the rider agent.

The runner sees the answer within about 1 s and changes the text (D4). If the runner isn't running, the card just stays without buttons. `--resume` or `--close` fixes it.

### 3.5 Eligibility (D7)

The runner's `eligible(rider_ids)` checks riders in this order. Skipped riders are never registered.

1. Reads `rider_master` (`rider_id, channel, tuid, tcid`) for the raw ids, using a read-only `client_ordelo` select inside `asyncio.to_thread`.
   - Unknown id → `unknown`.
   - No `tuid` or `tcid` → `not_linked`.
   - `channel` is not `telegram` → `not_telegram`.
2. Calls `rider_threads.active_for_rider(id, touch=False)` on the rest. An open thread → `on_live_job`.
3. Calls `add_recipients` on the remaining riders only. `add_recipients` still rejects `not_linked` and `duplicate_tuid`, as a second line of defence.

The result is the list of riders who will receive the card and the list who are skipped, each with a reason. The CLI prints both in `--dry-run` and `--send`. Skipped riders are not stored in the database.

## 4. Code map

### New: `ordelo_surveys/sim_offer/` (mirrors `ordelo_surveys/demo/`)

| File | Contents |
| --- | --- |
| `__init__.py` | Module docstring: the flow, the database objects used (t_survey RPCs only), its callers and docs. Exports `is_sim_offer(data)`. |
| `definition.py` | `validate_sim_offer(data) -> list[str]` checks the following:<br>• order number `^[A-Z]{2,5}-[A-Z0-9]{4}-\d{2}$`<br>• offsets ascending, 1–10 of them, each above 0<br>• `close_after_secs` greater than the last offset<br>• payout and distance are decimals<br>• `pickup_in_minutes` between 1 and 180<br>• names and addresses not blank<br>It also provides `with_offer_message(data) -> dict`, which adds the fixed `offer` question. |
| `render.py` | `offer_row(sim, sent_at) -> dict` builds the fake `job_offer` row.<br>`sim_job_offer(sim, sent_at) -> JobOffer`.<br>`card_html(sim, sent_at, notice=None)` uses `offer_html`.<br>`closed_card_html(sim, sent_at, reason)` uses `closed_html` and `JobOffer.header`.<br>`sim_offer_kb(survey_id)`. |
| `runner.py` | Seams: `Clock`, `SimStore` (a protocol over `ordelo_surveys.storage`) and `Bot`.<br>`RiderRun` dataclass: `ref`, `tcid`, `latest_msg_id`, `sent_at`, `reminders_sent`, `state`, `accepted_at`.<br>Functions: `eligible(refs) -> Eligibility`, `send_all(...)`, `tick(now)`, `run_until_final(...)`, `resume(slug)`, `finalise_open(slug)`.<br>Outcome strings for logs and tests: `sent`, `reminded`, `accepted`, `taken`, `failed`, `skipped:<reason>`. |
| `router.py` | `on_sim_offer_tap` and `build_sim_offer_router()`, which returns a new `Router(name="rider_sim_offer")` registered on `SimOfferTap.filter()`. |
| `report.py` | `format_report(report, sim)` prints one row per rider:<br>• result (accepted, declined, no response, skipped, failed)<br>• tapped at<br>• seconds to respond (`answers.offer.at - sent_at`)<br>• reminder number at tap time (the count of reminders sent before `at`, taken from `message_ids` keys and offsets)<br>• totals |
| `ordelo_surveys/surveys/sim-offer-bnat.example.json` | A template with `recipients: []` and an `<ORDER_SUFFIX>`-style placeholder. `unfilled_placeholders` blocks `--send` until it is filled in. |

### Changed

| File | Change |
| --- | --- |
| `ordelo_surveys/cli.py` | `main()` sends sim files to `_main_sim(args, data, mode)`, alongside the demo branch.<br>• Adds `--riders RIDER_ID …`, which replaces the file's `recipients` (D6), plus `--resume` and `--run SLUG`.<br>• `--send` works out the run slug and order suffix (§3.1) and prints them.<br>• `--remind` and `--retry-failed` refuse a sim file with exit 2.<br>• `--dry-run` prints the rendered card, the schedule, and the eligible and skipped riders. This needs a database read and still sends nothing.<br>• `--send` upserts, filters eligibility, registers riders, then runs `run_until_final`.<br>• `--report` and `--close` use the sim versions.<br>• The docstring is updated. |
| `ordelo_surveys/storage.py` | `Report` recipients now carry `tcid` and `message_ids` (needs the SQL change). Add `read_answers(slug)` as a thin alias over `survey_report`, used by the runner. |
| `ordelo_datamodels/telegram/t_surveys.sql` | `t_survey_report`: add `'tcid', r.tcid, 'message_ids', r.message_ids` to the recipient objects. Update the header (RETURNS, callers). Idempotent `CREATE OR REPLACE`. |
| `channels/telegram/callbacks.py` | `class SimOfferTap(CallbackData, prefix="so1")` with `survey_id: int` and `a: Literal["a", "d"]`. The docstring says it carries no authority, and that `t_survey_respond` checks the person tapping. |
| `channels/telegram/rider/router.py` | Import `build_sim_offer_router` and `router.include_router(build_sim_offer_router())` next to the survey router (`:339`). |
| `ordelo/rider_messaging/telegram.py` | Pure `offer_html()` and `closed_html()`.<br>`offer_job` uses `offer_html`.<br>`offer_closed(ref, order_number, reason, header: str \| None = None)` uses `closed_html`. |
| `ordelo/rider_messaging/port.py`, `whatsapp.py` | `offer_closed(..., header=None)`. WhatsApp ignores `header` (its missed-offer text stays as it is). |
| `ordelo/rider_messaging/offers.py` | `async offer_header(dispatch_id) -> str \| None` returns `job_offer(snapshot.offer).header`, or `None` when the offer is `None`. The snapshot comes from `rider_offer_reminder_snapshot` through `SupabaseOfferReminderStore`, so no new RPC is needed. It never raises: failures are logged and return `None`, so the card closes without a header. |
| `ordelo/dispatch_actions.py` | `close_open_offers()` passes `header=await offer_header(row["dispatch_id"])` to each `offer_closed`. |
| `ordelo/offer_reminders.py` | Race path: `offer_closed(..., header=job_offer(snap.offer).header)`. |
| `channels/telegram/rider/jobs.py` | `_handle_offer_tap` passes `header=await offer_header(dc.dispatch_id)`. The `dc is None` case stays one line. |
| `ordelo_surveys/demo/rider/render.py` | Uses `offer_html` and `closed_html`, so the demo's "accepted" or "taken" bubbles get the header too and stay identical to real cards. Check `tests/ordelo_surveys/demo/test_drift.py`. |
| `tests/watomation/test_fake_dispatch_bnat.py` | Fix the cell markers: `# %% Preview all recipients` and `# %% Send one marketing message per rider` (D9). |

### Tests (new or updated)

| File | Covers |
| --- | --- |
| `tests/ordelo_surveys/sim_offer/test_definition.py` | Every validation rule, the placeholder guard, and `with_offer_message`. |
| `tests/ordelo_surveys/sim_offer/test_render.py` | The card is byte-identical to `offer_html(job_offer(row))` for the same facts. Closed cards include the header. The keyboard packs to `so1`. |
| `tests/ordelo_surveys/sim_offer/test_runner.py` | Fake clock, store and bot:<br>• 5 reminders at the offsets, then "taken" at 90 s<br>• each rider independent (A accepts at reminder 2 while B keeps reminding)<br>• Accept: "accepted", then "taken" after the flip<br>• Decline: "taken"<br>• a stall skips to the latest reminder<br>• a deleted message makes the rider final<br>• "not modified" is treated as success<br>• `resume` rebuilds state<br>• `finalise_open` closes open cards<br>• the survey is closed at the end<br>• no `delivery_dispatch` or `offer_reminders` call |
| `tests/ordelo_surveys/sim_offer/test_router.py` | Dispatcher-level: `callback_update("so1:…")` gives `record_response(…, "offer", "accept")`, quietly removes buttons, and doesn't edit the text. Also covers `already_answered`, `closed` and `not_recipient`. `ro1` still routes to `on_offer_tap`. Seams that must never be called raise if called. |
| `tests/ordelo_surveys/sim_offer/test_cli.py` | `--riders` replaces the recipients. `--remind` is refused. `--dry-run` sends nothing. Skipped riders are listed. `main(rider_ids=…)` works. |
| `tests/ordelo_surveys/test_storage.py` and its fake | `Report` gains `tcid` and `message_ids`. |
| `tests/sql/test_t_surveys_sql.py` | `t_survey_report` returns `tcid` and `message_ids`. Run with the `ordelo-sql-test-db` skill. |
| `tests/ordelo/test_rider_messaging.py` (`:215-228`, `:384-404`) | `closed_html` for every reason, with and without the header. `offer_html` is unchanged from the old `offer_job` body. |
| `tests/channels/telegram/test_rider_jobs.py` (`:194-212`) | The tap edit includes the header. With no header available, the card is one line. |
| `tests/ordelo/test_dispatch_actions.py` (`:125+`) | `close_open_offers` passes the header for each dispatch. A header lookup failure still closes the card. |
| `tests/ordelo/test_offer_reminders.py` | The race path passes the header. |
| `tests/watomation/routers/test_delivery_hooks.py` (`:350-370`) | Only update the call shapes if they changed. |

### Docs and skills

| File | Change |
| --- | --- |
| `docs/telegram-surveys.md` | New section "Simulated offers (`kind: sim_offer`)": the file, commands, timings, the runner, `so1`, the report, and what is never touched. |
| `docs/telegram-layer.md` and `.html` | Add the `so1` row to the rider bot callbacks and file map. Closed cards now keep the header. Add a change-log entry. |
| `docs/alerts-and-notifications.md` | Real closed cards keep the header. Note that sim reminders are run by the CLI, not cron. |
| `docs/delivery_process.md` (`:330-334`) | Closed-card text now includes the header. |
| `.claude/skills/rider-survey/SKILL.md` | New workflow for agents (they only need the rider_ids):<br>1. `--dry-run --riders <ids>` on the example file, and show it to the owner.<br>2. `--send --riders <ids>`, run in the background or a Rex pane because it lasts about 1.5 min. Note the run slug it prints.<br>3. `--report --run <slug>`.<br>Smoke test only with `447448440754` and `447929843965`. Never smoke-test the real slug. |
| `plans/telegram-rider-simulation-bnat.md` | Add a "Superseded by telegram-rider-sim-offer.md" line at the top. |

## 5. How the work is split (conductor and subagents)

The conductor (this session) owns the interfaces below, the one SQL file, the review, and the integration. Workers run in Rex panes, following pi-rex and the memory "Subagents as Rex panes": Codex panes for big work, Claude panes if the Codex quota runs out. Each worker gets a written brief, a list of files only it may edit, and a report back. Every report is checked independently: diff review, tests and `ruff check .`.

The conductor fixes these interfaces first:

- `offer_html(offer, notice=None)`
- `closed_html(reason, order, header)`
- `offer_closed(..., header=None)`
- `offer_header(dispatch_id)`
- `SimOfferTap`
- the `Report` fields

| Order | Worker | Owns (exclusive) | Acceptance |
| --- | --- | --- | --- |
| 0 | conductor | `t_surveys.sql` (`t_survey_report` fields), `channels/telegram/callbacks.py` | SQL tests pass. `drift_check` shows only the expected change. |
| 1a | WP1 "closed header" | `ordelo/rider_messaging/*`, `ordelo/dispatch_actions.py`, `ordelo/offer_reminders.py`, `channels/telegram/rider/jobs.py`, `ordelo_surveys/demo/rider/render.py` and their tests | Every test listed for those files passes. Real cards show the header for every reason. |
| 1b | WP3 "small fixes" (parallel with 1a) | `tests/watomation/test_fake_dispatch_bnat.py` and `ordelo_surveys/storage.py` (+ fake, tests) | The 3 errors are gone. `Report` has the new fields. |
| 2 | WP2 "sim offer" (after 1a and 1b) | `ordelo_surveys/sim_offer/**`, `ordelo_surveys/cli.py`, `channels/telegram/rider/router.py`, the example JSON and their tests | Every sim test passes. No import of `dispatch_actions` or `offer_reminders` from `sim_offer`. |
| 3 | WP4 "docs and skill" | the docs and skill above | Cross-references go both ways, as CLAUDE.md requires. `build_guide.py` has been run. |
| 4 | independent reviewer (another model family) | read-only | Findings fixed by the conductor. |

Model choice is made at launch from the live catalogs and `model-routing.yaml`: non-routine implementation, at medium effort, recorded per attempt.

Gate before verification: `ruff check .`, `pytest tests/ordelo tests/ordelo_surveys tests/channels/telegram tests/watomation -q`, and the SQL tests through `ordelo-sql-test-db`.

## 6. Order of release

1. Apply the `t_survey_report` change to the shared database first. It only adds fields. The deployed `storage.survey_report` keeps recipients as plain dicts (`Report.recipients: tuple[dict, ...]`), so older code ignores them. Then run `drift_check`. **This needs the owner's go-ahead when the step is reached.**
2. Deploy the code to wherever **the rider bot webhook** points. If the deployed bot lacks the `so1` handler, taps just spin. Check with `notebooks/telegram/tgram_setup_bot.py` (`BOT_KEY = "rider"`) or `get_webhook_info()`.
3. Only then run the first real `--send`.

## 7. Verification (owner asked first: it switches routing)

Before any live step, the conductor **stops and asks the owner**. The local loop needs `telegram_rider`, and for part B the whole `local_loop`, switched to `test` with `python -m ordelo_env plan|apply --to test local_loop`. That moves live traffic for every restaurant onto the local code, so it must be restored afterwards with `--to prod local_loop`.

Skills used:

- [telegram-vertification-loop](../.claude/skills/telegram-vertification-loop/SKILL.md): dispatcher, webhook and database evidence
- [verify-test-order-local-setup](../.claude/skills/verify-test-order-local-setup/SKILL.md): TEST3100 orders and Telegram Web actions
- [agent-chrome](../.claude/skills/agent-chrome) / [rex-cli-verification](../.claude/skills/rex-cli-verification/SKILL.md): the existing `tg-tab` tabs, and compact log evidence

**A. Simulated offer (two test riders).**

1. Run `--dry-run --riders 447448440754 447929843965`. Both show as eligible, and the card renders.
2. Run `--send` with the same riders.
3. Rider 1 (lohith) taps **Accept** after reminder 2. Check:
   - "👍 Accepted…" with the header, then "❌ Taken by another rider · BNAT-…" with the header about 7 s later
   - no more copies for rider 1
4. Rider 2 (lohithNwg) does nothing. Check:
   - 5 reminder copies, with the old copy deleted each time
   - "❌ Taken by another rider" with the header at 90 s
5. Run `--report`. Rider 1: accepted, about 25–35 s, at reminder 2. Rider 2: no response. The survey is closed.
6. Do a read-only check that `delivery_dispatch`, `delivery_inflight` and `rider_master` are unchanged for both riders.
7. Repeat with Decline, using a new slug. Also test `--resume` by stopping the CLI with Ctrl-C after reminder 1.

**B. Header on real cards (TEST3100).**

1. Place one STRK TEST3100 order with simulated payment and accept it in the kitchen.
2. Let both test riders receive the offer, then one accepts.
3. Check:
   - the loser's card says "❌ Taken by another rider · STRK-…" with the miles, payout and time
   - the winner's card says "✅ The job is yours · …" with the header
4. Place a second order and let it time out, to see "⌛ Offer expired" with the header.
5. Restore everything: routing to `prod`, STRK back to `closed`, and the clean-up steps the skill lists. Write the results to `docs/releases/verify-sim-offer-<date>.md`.

## 8. Open items

1. **Skipped riders are not stored.** The plan runs the channel and live-job filters **before** `add_recipients`, so skipped riders are never registered. The CLI reports them, but the database doesn't. Confirm you don't also need them in the database report.
2. **Whether the sim's order number looks real.** It uses a real restaurant code, e.g. `BNAT-XXXX-07`. If a rider asks support about it, `order-details` will find no such order. Acceptable, as with the WhatsApp sim.
