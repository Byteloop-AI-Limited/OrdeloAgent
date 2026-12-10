# Telegram rider `/demo`: guided practice delivery (plan)

Status: **built; SQL applied to live 2026-12-09; live loop L0-L7 incl. L4b passed on the local test host; wording approved by the owner**. Branch: `feature/rider-survey`. Date: 2026-12-09.

## 1. Goal

A linked rider sends `/demo` (also in the bot's command menu) to @ByteloopRidersBot. The bot walks them through a
**practice delivery** with dummy messages that look exactly like the real ones. The rider practises the real actions:
tap Accept, then type the restaurant code, then type the customer code. At the end the bot asks
**"Did you understand how a delivery works?"** and records ✅ Yes / ❓ No. Riders are invited by a normal survey
("Try a 2-minute practice delivery: send /demo").

## 2. Decisions (grilled 2026-12-09)

| # | Decision | Choice |
|---|---|---|
| 1 | Interaction | **Guided practice.** The rider taps the dummy Accept and types the codes; each action reveals the next step. |
| 2 | Reruns | **Unlimited, keep all.** Every run is stored; the report shows each rider's latest answer and their run count. `/demo` is a bot-menu command. |
| 3 | Codes | **Typed, guarded.** Demo codes are **23** (restaurant) and **47** (customer). **77 and 44 are real backdoor codes and must never appear in the demo** (the validator rejects them). `/demo` is refused during a live job. A wrong code gets a demo "wrong code" reply. |
| 4 | Who | **Any linked rider** (has a `tuid`), any status. Unlinked users get the usual `NOT_LINKED` "send /start first". |
| 5 | JSON | **Hybrid steps JSON.** Steps, explanations, triggers and fixed texts are in JSON. The offer card and job card are drawn by the real pure builders (`job_offer`, `job_card_view`) from the JSON's dummy data. |
| 6 | Storage | **New `t_survey_run` table**: one row per run, holding step, message ids, answer and expiry. The demo is registered in `t_survey` (kind `guided_demo`). One active run per rider. |
| 7 | Definition source | **JSON file shipped in the image.** The bot reads the file; a wording change needs a deploy. Each run row stores the definition's sha256, so every answer is tied to the exact wording seen. |
| 8 | Location | **New top-level package `ordelo_surveys/`.** The existing survey modules move into it first, in their own commit. The core touches it in three places only: the router mount, `/demo` in `commands.py`, and the SQL in `ordelo_datamodels/telegram/t_surveys.sql`. |
| 9 | "No" answer | The answer is stored and the rider gets a **🔁 Replay demo** button plus "or contact the Byteloop team". A one-line notice goes to the **ops alert** (`alert_ops`, phone masked with `mask()`). "Yes" gets a short "You're ready ✅". |
| 10 | Format | **Fewer messages.** Each dummy bubble starts with an italic banner `🧪 DEMO · Step n/5 · …` and 1-2 lines of explanation, then a divider, then the real-looking card. Every dummy is therefore visibly marked as a demo. |
| 11 | Invite | **Text invite** via the existing `send_survey.py`, a survey with no question. The demo report shows who was invited but hasn't run the demo. |

Smaller rules, decided here:
- `/demo` while a run is active abandons the old run and starts a new one. Buttons from the old run answer "This demo has ended. Send /demo to start again."
- A run expires 30 minutes after its last step (`run_ttl_minutes` in the JSON). Expiry is lazy, so there is no cron.
- `/demo` is listed in `RIDER_COMMANDS` but excluded from `INFLIGHT_COMMANDS`.
- **A real job always wins.** A rider can accept a real offer while a demo run is active. Every typed message, and every
  auto-advance, therefore re-checks `rider_shift.inflight_order(rider_id)` first. If there is a live job, the demo run is
  `abandoned` (with the reason `live_job`), the demo does not claim the message, and the message passes through to `jobs.on_text`,
  so the real agent sees the real code.
- Private chats only.

## 3. Storyboard (rider's view)

Dummy order: `DEMO-0001`, "Demo Restaurant, 1 Demo Street, Demo Town DM1 1AA", drop-off "DEMO CUSTOMER, 2 Sample Road,
Demo Town DM1 2BB", 2 miles, £5.85, car. The pickup time is now + 20 min (UK time). The rider's own name comes from `rider_links.profile`.

| Step | Bubble(s) | Advance |
|---|---|---|
| 0 Intro | "🧪 *Practice delivery.* Nothing here is real: no restaurant or customer, and nothing you tap affects real jobs. About 2 minutes." `[▶️ Start demo]` | Tap Start. |
| 1 Offer | Banner "Step 1/5 · Job offer", with a line on what to check and on reminders, then the **offer card** (`job_offer` + `reminder_notice(1, 7)`) `[✅ Accept] [❌ Decline]` | Accept edits the card to `👍 Accepted · DEMO-0001` (the real `CLOSED_TEXT["accepted"]` format). Decline gives a pop-up: "In a real offer Decline passes the job on. For the demo, tap Accept." |
| 2 Details | Banner "Step 2/5 · Your job" over the **job card** (`job_card_view(..., "assigned")`). Then the **"⏱️ Heads up!"** reply to the card, with banner "Don't set off yet: go to the restaurant only at the pickup time." | Automatic after `wait_s` (5 s, background task). Card buttons give pop-ups explaining Pickup/Dropoff pins, Contact Customer, and Cancel (before pickup only). |
| 3 Pickup | The **pickup reminder** reply to the card ("⏰ {name}, pickup for order DEMO-0001 is in about 1 min …"), with banner "Step 3/5 · Pickup: at the restaurant ask staff for the 2-digit restaurant code and send it here. For this demo, type **23**." | The rider types 23. Right: 👍 reaction on their message, "The restaurant confirmation code 23 is accepted. You have successfully picked up the food and are now on the way to the customer…", and the card is edited to `📦 Picked up` (`job_card_view(..., "picked_up")`). Wrong: "❌ Wrong restaurant confirmation code. For this demo it's 23, please try again." |
| 4 Drop-off | "Step 4/5 · Delivery: at the door ask the customer for their 2-digit code. For this demo, type **47**." | The rider types 47. 👍, "The customer confirmation code 47 is accepted. The delivery is now completed. Thank you for your work!…", and the card is edited to `✅ Delivered`. |
| 5 Check | "Step 5/5 · Recap: Accept → wait for pickup time → restaurant code → customer code." **"Did you understand how a delivery works?"** `[✅ Yes, I understand] [❓ No, I don't]` | The answer is recorded and the run completed. Yes gives "You're ready ✅". No gives the Replay button, "contact the Byteloop team", and the ops alert. |

## 4. Demo JSON (draft; `ordelo_surveys/surveys/rider-demo-v1.json`)

```json
{
  "slug": "rider-demo-v1",
  "kind": "guided_demo",
  "bot_key": "rider",
  "audience": "rider",
  "run_ttl_minutes": 30,
  "dummy": {
    "order_number": "DEMO-0001", "rest_name": "Demo Restaurant", "rest_address": "1 Demo Street, Demo Town DM1 1AA",
    "customer_name": "DEMO CUSTOMER", "customer_address": "2 Sample Road, Demo Town DM1 2BB",
    "distance": 2, "rider_payout": "5.85", "vehicle_type": "car", "pickup_in_minutes": 20,
    "restaurant_code": "23", "customer_code": "47"
  },
  "steps": [
    {"id": "intro", "text": "🧪 <b>Practice delivery</b> …", "buttons": [{"key": "start", "label": "▶️ Start demo"}],
     "advance": {"tap": "start"}},
    {"id": "offer", "banner": "<i>🧪 DEMO · Step 1/5 · Job offer</i>\nCheck pickup, drop-off, pay and vehicle, then tap Accept. …",
     "show": {"card": "offer", "notice": [1, 7]},
     "advance": {"tap": "accept", "edit_to": "accepted"},
     "taps": {"decline": "In a real offer, Decline passes the job to another rider. For the demo, tap Accept."}},
    {"id": "card", "banner": "<i>🧪 DEMO · Step 2/5 · Your job</i>\n…",
     "show": {"card": "job_card", "state": "assigned"},
     "taps": {"pk": "In a real job this sends the restaurant's map pin.", "dr": "…", "cc": "…", "cx": "…"},
     "then": [{"text": "⏱️ <b>Heads up!</b> The restaurant will have your order ready at <b>{pickup_time}</b>. …",
               "banner": "<i>Don't set off yet: go to the restaurant only at the pickup time.</i>", "reply_to": "card"}],
     "advance": {"wait_s": 5}},
    {"id": "pickup", "banner": "<i>🧪 DEMO · Step 3/5 · Pickup</i>\n… For this demo, type <b>{restaurant_code}</b>.",
     "show": {"text": "⏰ {rider_name}, pickup for order <b>{order_number}</b> is in about 1 min ({pickup_time}). Please head over now.",
              "reply_to": "card"},
     "advance": {"type_code": "restaurant_code"},
     "on_success": {"react": "👍", "text": "The restaurant confirmation code {restaurant_code} is accepted. …",
                    "edit_card": "picked_up"},
     "on_wrong": "❌ Wrong <b>restaurant</b> confirmation code. For this demo it's {restaurant_code}, please try again."},
    {"id": "dropoff", "banner": "<i>🧪 DEMO · Step 4/5 · Delivery</i>\n… For this demo, type <b>{customer_code}</b>.",
     "advance": {"type_code": "customer_code"},
     "on_success": {"react": "👍", "text": "The customer confirmation code {customer_code} is accepted. …",
                    "edit_card": "delivered"},
     "on_wrong": "❌ Wrong <b>customer</b> confirmation code. For this demo it's {customer_code}, please try again."}
  ],
  "question": {"id": "q1", "text": "<i>🧪 Step 5/5 · Recap</i> …\n\n<b>Did you understand how a delivery works?</b>",
               "options": [{"key": "y", "label": "✅ Yes, I understand", "reply": "You're ready ✅ …"},
                           {"key": "n", "label": "❓ No, I don't", "reply": "No problem. Tap Replay to go through it again, or contact the Byteloop team.",
                            "replay_button": "🔁 Replay demo", "alert_ops": true}]}
}
```

Validation (pure Python, `ordelo_surveys/demo/definition.py`, run by `--dry-run` and by a test on every shipped JSON):
- `kind == "guided_demo"`; step ids unique and matching `^[a-z0-9_]{1,12}$`; known `card`, `state` and `advance` kinds.
- Placeholders are limited to the `dummy` keys plus `rider_name` and `pickup_time`.
- Codes are 2 digits and differ from each other, and **neither is 77 nor 44**.
- `DemoTap` callback data must fit in 64 bytes.
- Every `<…>` placeholder (the existing `unfilled_placeholders`) is filled.

**Drift guard: option A chosen (owner, 2026-12-09).** No core change: keep the "Heads up" and pickup-reminder texts
in the JSON, and add a drift test that compares them with the source templates. The test fails when the real wording changes.
(Rejected option B, a small core extraction: move the "Heads up" f-string (`ordelo/agent_app_handlers.py:457`) and the
pickup-reminder f-string (`ordelo/agents/rider_agent.py:366`) into pure functions in `ordelo/rider_messaging/`. Real
code and demo then call the same function, and the JSON refers to them by name (`{"card": "heads_up"}`,
`{"card": "pickup_reminder"}`) instead of copying text.) The code-accepted replies are LLM-written, so they stay as JSON text.

## 5. Database (`ordelo_datamodels/telegram/t_surveys.sql`, same file, 13-section header updated)

- `t_survey.kind text NOT NULL DEFAULT 'survey' CHECK (kind IN ('survey','guided_demo'))` (`ADD COLUMN IF NOT EXISTS`).
  - The existing survey RPCs refuse a `guided_demo` slug.
  - The demo RPCs refuse a `survey` slug.
- `t_survey_run`:
  - Columns: `run_id bigint identity PK`, `survey_id FK`, `recipient_ref` (rider_id), `tuid`, `tcid`, `run_no int` (per rider), `definition_sha text`.
  - `step text`, `state text CHECK (active|completed|abandoned)`, `message_ids jsonb`, `answers jsonb`.
  - `started_at`, `updated_at`, `expires_at`, `completed_at`.
  - Partial unique index: one `active` run per `(survey_id, tuid)`.
  - RLS on; service_role only.
- **No definition lock for demos.** The JSON ships in the image, so a deploy that changes the wording under the same slug must not
  break `/demo`. `t_survey_run_start` always stores the latest definition in `t_survey.definition` and never returns
  `definition_locked`. Each run records the `definition_sha` it saw. Bump the slug only for a change of meaning, for example a new question.
- RPCs, each returning jsonb with `result`. All authorise by `tuid`. Step changes are compare-and-set on `step`, so double taps and redeliveries are safe.
  - `t_survey_run_start(p_slug, p_definition, p_definition_sha, p_tuid, p_created_by)` → `started{run_id, run_no, rider_id, rider_name, tcid}` | `not_linked` | `invalid_definition` | `wrong_kind`. It upserts the `guided_demo` survey and abandons any active run.
  - `t_survey_run_active(p_tuid, p_slug)` → `active{run_id, step, message_ids, …}` | `none` | `expired`, used by the typed-code handler.
  - `t_survey_run_advance(p_run_id, p_tuid, p_from_step, p_to_step, p_message_ids)` → `ok` | `stale` | `expired` | `not_owner` | `not_active`.
  - `t_survey_run_answer(p_run_id, p_tuid, p_qid, p_opt)` → `recorded` | `already_answered` | `expired` | `not_owner` | `unknown_option` | `not_active`. It completes the run.
  - `t_survey_run_report(p_slug, p_invite_slug)` → counts plus, per rider: latest answer, runs, completed runs, last run time, invited/not run.
- Apply to live only with owner approval, before deploying. Then run `build_guide.py`, and `drift_check.py` if pgvector is available.

## 6. Code layout (`ordelo_surveys/`)

**Commit 1, move only.** No behaviour change, and all tests stay green.
- `channels/telegram/{surveys,survey_definition,survey_send,survey_router}.py` move to `ordelo_surveys/{storage,definition,send,router}.py`.
- `SurveyTap` and `survey_kb` move into the package (`ordelo_surveys/ui.py`), unless the inbox-policy test needs central registration.
- `scripts/send_survey.py` becomes `ordelo_surveys/cli.py` (`python -m ordelo_surveys`); `scripts/send_survey.py` is kept as a 3-line shim.
- `scripts/surveys/*.json` move to `ordelo_surveys/surveys/`, and the tests move to `tests/ordelo_surveys/`.
- `pyproject.toml` packages gain `ordelo_surveys`. Update the imports in `rider/router.py`.
- Update the docs, skill, `CLAUDE.md`/`AGENTS.md` paths, the SQL header cross-references, and `build_guide.py`.

**Commit 2, the demo.**
- `ordelo_surveys/demo/definition.py`: pure validation.
- `ordelo_surveys/demo/render.py`: pure. It builds each bubble (text plus `DemoTap` keyboard) from the JSON plus dummy data, using `job_offer`, `job_card_view` and `reminder_notice` (plus the two extracted functions only if option B is chosen).
- `ordelo_surveys/demo/runs.py`: RPC wrapper. It uses `asyncio.to_thread` and `client_ordelo_service`, with outcome dataclasses.
- `ordelo_surveys/demo/router.py`:
  - `Command("demo")`: private chat, `profile(tuid)` must be linked, and it is refused if `rider_shift.inflight_order(rider_id)`. It loads the JSON once per process and calls `run_start`.
  - `DemoTap(prefix="dm1", r=run_id, s=step, a=action)` handler.
  - Text handler `F.text.regexp(r"^\s*\d{1,4}\s*$")` that only claims the message when `run_active` says a code is awaited; otherwise it passes on to `jobs.on_text`.
  - If the auto-advance task is lost (restart or timeout) the run would be stuck at `card`. The code handler therefore also accepts
    the restaurant code while the step is `card`, and advances lazily.
  - Card edits (Picked up, Delivered) keep the demo banner on top.
  - `dm1` is added to the inbox callback-policy test (`test_callback_families_have_an_explicit_inbox_policy`).
  - All handlers go through `process_once`. The auto-advance runs as a background task (the webhook has a 25 s budget). `alert_ops` is called on No.
- Core touches:
  - `rider/router.py` mounts `build_demo_router()` before the jobs router.
  - `commands.py` adds `BotCommand("demo", "Practice delivery (2 min)")`, excluded from the inflight menu.
  - Only with option B: the two extracted f-string functions.
  - Publishing the menu means re-running `notebooks/telegram/tgram_setup_bot.py`, which the owner does or approves.
- `cli.py`:
  - `--dry-run` on a `guided_demo` file validates it and prints every bubble fully rendered.
  - `--report [--invite-slug …]` prints the run report.
  - `--send`, `--remind` and `--close` refuse `guided_demo` files.
- Invite: `ordelo_surveys/surveys/rider-demo-invite.json`, one text message, no question. It is sent with the existing CLI after approval.

**Docs.**
- `docs/telegram-surveys.md`: a new "Guided demo" section with the format, RPCs, report and gotchas.
- The rider-survey skill gains "send the demo invite / read the demo report".
- `GLOSSARY.md` gains *Guided demo* and *Demo run*.
- `docs/telegram-layer.md` and `.html` get table rows and a change-log entry.
- `commands.py` docstring.

## 7. Execution (Pi workers in Rex, Sonnet 5.5 medium, as conductor)

1. **m1-move:** commit-1 move with all tests green. I review it, and the owner commits.
2. In parallel, with disjoint files:
   - **s1-sql:** schema, RPCs and `tests/sql/test_t_survey_runs_sql.py` on the throwaway Postgres (port 5544).
   - **p1-demo:** definition, render, runs wrapper, router, CLI, the JSON (and the drift test, or the option B extractions), with tests built on a `FakeRunDb` that mirrors the RPC contract.
3. **r1-review:** read-only review against this plan and the repo's standards. **f1-fix** applies the findings.
4. **d1-docs:** docs, skill and glossary.
5. I verify everything myself, then run the live loop (section 8).

No worker commits, pushes, applies SQL to live, changes webhooks or messages real riders.

## 8. Verification loop

**Offline gate, which must pass before any live step**
- `pytest tests/ordelo_surveys tests/channels/telegram tests/sql tests/scripts tests/test_datamodels_standard.py`. The 4 known older failures are listed separately.
- `ruff check` on the changed files.
- `python -m ordelo_surveys ordelo_surveys/surveys/rider-demo-v1.json --dry-run` prints every bubble. **The owner reviews the wording here.**
- Unit coverage:
  - Each storyboard step renders, and the card matches the real `job_offer` / `job_card_view` output below the banner.
  - 77 and 44 are rejected.
  - Wrong code, Decline pop-up, stale button, expired run, rerun (abandon), `/demo` during a live job, unlinked user.
  - No → `alert_ops` called with a masked phone.
  - Redelivered update → no duplicate (process_once).
  - Every RPC `result` value is covered.

**Live local**, with the owner's RunServices running and tunnels up, the rider webhook on `rider-agent-test.ordelo.app`, and Chrome profile "10hith" using the existing Telegram Web tabs only (account 1 = lohith 447448440754, account 2 = lohithNwg 447929843965):

| # | Check | Evidence |
|---|---|---|
| L0 | Apply SQL (owner approval) and restart the local server. Check the objects and the webhook host. | Preflight SQL, the webhook host. |
| L1 | Account 2 happy path: `/demo`, Start, **Decline (pop-up)**, Accept, card + heads-up, automatic advance, type **12** (wrong), **23**, **47**, Yes. | `tg-read` of each bubble. The card edited to Picked up, then Delivered. A `t_survey_run` row `completed`, `answers.q1.opt = y`. `t_inbox` rows `done`. |
| L2 | Account 1: run to the end and answer **No**, then Replay, then a new run, then Yes. | The ops alert received. Report: latest = y, runs = 2. |
| L3 | Rerun midway: `/demo` during an active run, then tap an old button. | The old run is `abandoned`; the old button gives "This demo has ended". |
| L4 | Live-job guard: place a TEST3100 order (verify-test-order-local-setup), Accept it on account 2, then `/demo`. | Refused. **Do not type a code** during the live job. Finish or cancel the test order afterwards. |
| L4b | **Real job during a demo:** start `/demo` on account 2 and stop at step 3. Place and accept a TEST3100 offer, then type the **real** restaurant code. | The real agent accepts the code (the card shows Picked up), the demo run is `abandoned` (`live_job`), and no demo reply appears. Finish the test order. |
| L5 | Typed digits without a demo: type 23 with no run and no job. | It falls through to the normal "No active job…" reply. |
| L6 | Invite: send `rider-demo-invite` (a smoke slug) to both test riders, then tap `/demo` in it. | The invite arrives, and `/demo` from it starts a run. |
| L7 | `python -m ordelo_surveys …rider-demo-v1.json --report --invite-slug <smoke>` | Both riders are listed with their latest answer and run count. |

Fix anything that fails, repeat the offline gate, and re-run the failed live rows plus L1. Evidence is saved under the
session scratchpad. Close the smoke invite survey at the end.

**Exit criteria**
- The offline gate is green, and L0-L7 pass.
- The owner has approved the wording.
- The menu is published (owner).
- The SQL is applied on live before the code is deployed to prod.

## 9. Open items and risks

- The menu publish (`tgram_setup_bot.py`) and the prod deploy are owner actions.
- The text of the LLM-written "code accepted" replies is frozen in the JSON. Real wording may differ slightly over time.
- The throttle is per process. Mass `/demo` use at the same moment is unlikely; there is one active run per rider, and the rate is about 10 bubbles per run.
- Commit 1 changes paths that the rider-survey skill and the docs reference. Both are updated in the same commit.
