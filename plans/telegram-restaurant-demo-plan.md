# Telegram restaurant-admin `/demo`: guided practice order (plan)

Status: **built on the branch (engine extraction staged as commit 1; restaurant demo, SQL, wiring, docs in the working tree); SQL not yet applied to live; live loop pending.** Branch: new `feature/restaurant-demo`, cut from `feature/rider-survey` (the rider demo is committed and pushed there, not merged to `dev`, not in production). No commits until the owner asks. Date: 2026-12-10.

Related: [rider demo plan](telegram-rider-demo-plan.md) (the template), [docs/telegram-surveys.md](../docs/telegram-surveys.md) section 10, [GLOSSARY.md](../GLOSSARY.md) ("Guided demo", "Demo run"), [docs/telegram-layer.md](../docs/telegram-layer.md).

## 1. Goal, scope, non-goals

**Goal.** A linked restaurant admin sends `/demo` (also in the bot's command menu, described "Practice order") to @OrdeloRestaurantBot. The bot walks them through a **practice order** made of dummy messages that look exactly like the real ones: the new-order card, the pickup-time choice, the "looking for a rider" state, the kitchen receipt, "picked up" and "delivered". The admin practises the real taps: Accept, then one pickup time. At the end the bot asks **"Was everything clear?"** and records 👍 Yes / 🤔 Not quite yet.

**In scope**
- A restaurant guided demo, `ordelo_surveys/surveys/restaurant-demo-v1.json`, built on the same `t_survey_run` storage as the rider demo.
- First, a behaviour-preserving **engine extraction** from the rider demo (`ordelo_surveys/demo/engine.py`), so both bots share the run mechanics.
- SQL: one shared identity lookup, `bot_key` taken from the definition in the run RPCs, and one new read-only "awaiting decision" guard.
- Menu, `/help` and link-hint changes on the restaurant bot.

**Non-goals**
- No invite or send tool for admins. The owner tells existing admins through the usual channel.
- No typed input. The restaurant flow has none (the restaurant code is shown, the rider types it).
- No "Ready – notify rider", `+10` or `+20` buttons, and no reminder messages in the demo.
- No timers or auto-advance. Every step moves on a tap.
- No group chats, no ops-only (overwatch, no restaurant) accounts.
- No write to `t_sent_messages`, no call to `OrderCards.tap`, `Receipts.tap` or `restaurant_actions`, no rider agent, no `delivery_*` rows.
- No survey send to admins (`t_survey_upsert` stays rider-only).
- No per-restaurant demo: one demo per person, on a dummy restaurant.

## 2. Decisions (grilled 2026-12-10)

| # | Decision | Choice (owner's wording where quoted) |
|---|---|---|
| 1 | Interaction | **Guided practice.** The admin taps Accept, then taps one pickup time. Do **not** show "Ready – notify rider". Owner: "No need to show 'Notify Rider', its not mandatory. We will have to say the rider will arrive at the pickup time." |
| 2 | Reminders | **Explain only.** No reminder copy is sent. The order-card banner says reminders are sent (up to 7) if no decision is made. |
| 3 | Kitchen receipt | Keep the "📋 Preparing · pickup" badge and the "Progress" fold-out. No Ready, no +10, no +20. It must say: "When the delivery rider arrives at the pickup time, share the 2 digit code". |
| 4 | Ending | The admin taps a demo **"Next ▶"** button (no timers). Receipt (Next ▶) → receipt edited to "🛵 Picked up by the rider" (Next ▶) → "✅ Delivered — DEMO-0001" as a reply → recap question. |
| 5 | Before the receipt | Between "⏳ Don't start cooking yet — we're finding a rider" and the kitchen receipt: a demo "Next ▶" button on the card. The banner says the kitchen receipt comes when a rider accepts. |
| 6 | Live guard | `/demo` is refused, and an in-progress run ends at the next tap, while **any of the admin's restaurants has an order awaiting Accept/Decline**. Orders already accepted or cooking do not block. Needs one new read-only DB function. |
| 7 | Who | Linked restaurant admins only (`admin_links` profile `is_admin`), **private chat only**. Ops-only accounts are refused and do not get `/demo` in their menu. One demo per person (dummy restaurant), not per restaurant. |
| 8 | Dummy data | Order `DEMO-0001`, "Demo Restaurant", 2 × Margherita Pizza £19.00, delivery, ordered "now", restaurant code **23**, rider "Sam (demo rider)", customer "1 Demo Street, AB1 2CD". No real phone numbers. **77 and 44 are backdoor codes and stay banned anywhere in the file.** |
| 9 | Decline tap | Pop-up only; the card stays. Draft: "In a real order, Decline turns the order down and the customer is told. For this practice, tap Accept." Truthfulness check done: a real decline sets the order `declined` and `_handle_restaurant_decline` (`watomation/routers/delivery_hooks.py`) cancels the payment and tells the customer. The draft therefore adds "any payment is cancelled" (section 3). The owner approves the final words. |
| 10 | Ending wording | "Warm and plain" (owner: language must sound kind). Banner `🧪 DEMO · All done`. Text: "Thanks for trying the demo! 🙏\nWas everything clear?" Buttons: "👍 Yes, all clear" (`y`) and "🤔 Not quite yet" (`n`). Yes: "✅ Great, you're all set. Real orders work exactly like this. Send /demo any time to practise again." Not quite yet: "No problem at all, it's a lot to take in. Tap Replay to go through it again, and someone from our team will message you to help." plus a "🔁 Replay" button plus a WhatsApp ops alert naming the admin (masked phone). Unlimited reruns, every run stored; the report shows the latest answer and the run count. |
| 11 | Invite | No send tool. `/demo` in the admin menu (description "Practice order") and in `/help`. After a successful link (`linked` / `relinked`) the bot adds: "Send /demo for a quick practice order." Owner: it does not take 2 minutes; do not say "2 minutes". |
| 12 | SQL | One shared lookup `t_demo_identity(bot_key, tuid)` (`rider_master` for `rider`, `restaurant_admin` for `rest_admin`). Start/active/answer/report take `bot_key` from `p_definition->>'bot_key'`. No signature changes, no drops. Add generic `ref`/`name` return keys and keep `rider_id`/`rider_name`. Plus the read-only awaiting-decision guard. Applied to live only with owner approval. |
| 13 | Structure | Extract the engine first. **Commit 1:** shared run mechanics into `ordelo_surveys/demo/engine.py`; the rider demo becomes a thin adapter in `ordelo_surveys/demo/rider/`; rider tests unchanged and green; rider live re-check. **Commit 2:** the restaurant demo in `ordelo_surveys/demo/restaurant/` plus the JSON. The engine owns no step graph and no timers. |
| 14 | Branch | New `feature/restaurant-demo` off `feature/rider-survey`. No commits until the owner asks. |
| 15 | Subagents | The plan must say how to drive the build with the pi-rex skill (section 10). |
| 16 | Conventions kept | JSON ships in the image; the italic banner on top of each card ("Fewer messages" format); ops alert through `alert_ops` (WhatsApp plain text) with `mask()`; unlimited reruns. |

Smaller rules that follow from these decisions:
- `/demo` during an active run abandons the old run and starts a new one. Old buttons answer "This demo has ended. Send /demo to start again."
- A run expires `run_ttl_minutes` (30) after its last step. Expiry is lazy, so there is no cron.
- A real order **never** blocks by being accepted or cooking; only an order still awaiting Accept/Decline does (decision 6).
- The guard **fails closed**: if the database check fails, `/demo` and the tap say "Sorry, something went wrong. Please try again in a minute." and nothing moves.

## 3. Storyboard (admin's view)

Dummy order: `DEMO-0001`, "Demo Restaurant", delivery, `2x Margherita Pizza`, total £19.00 (line total £19.00, no fee), customer "1 Demo Street, AB1 2CD", restaurant code 23, rider "Sam (demo rider)". "Ordered" is the moment the admin taps Start (UK time), stored in the run as `ordered_ts`. The three pickup buttons use the real `PICKUP_MINUTES = (5, 15, 25)` from `order_cards/model.py`, so the times match a real card. The admin's first name comes from `restaurant_admin.t_first_name`.

Each bubble is: italic banner (1-2 lines of explanation), a divider (`render.DIVIDER` pattern), then the **real builder's body**. Banner wording below is draft.

| Step id (DB) | Bubble | Real builder | Keyboard (demo only) | Tap and result |
|---|---|---|---|---|
| `intro` | "🧪 <b>Practice order</b>\nNothing here is real: no customer, no rider, and nothing you tap affects real orders. Tap Start to see how a new order works." | JSON text | `[▶️ Start demo]` | Start → send the order card. |
| `order` | Banner `<i>🧪 DEMO · Step 1/5 · New order\nThis is how a new order arrives. If nobody decides, the same card is sent again as a reminder a few times (STRK: 6 reminders; default: 3). Tap Accept to carry on.</i>` over the card (`🔔 New order — accept or decline`, `<b>ORDER</b> · £19.00 · 🚚 Delivery`, `2x Margherita Pizza`, `Ordered h:mm AM`). | `Card(Facts(...)).view(Viewer(phone))` in `order_cards/model.py`, status `awaiting`, no reminder suffix. | `[✅ Accept] [❌ Decline]` (labels from the real keyboard). | **Accept** → toast "Accepted — pick a time" (the real `toast()` text), card **edited** to the accepted view. **Decline** → pop-up only: "In a real order, Decline turns the order down, the customer is told and any payment is cancelled. For this practice, tap Accept." The card stays. |
| `pickup` | Same message, edited. Banner `<i>🧪 DEMO · Step 2/5 · Pickup time\nChoose when the rider should collect the food. In a real order you pick the time the kitchen needs.</i>` over `✅ You accepted — choose a pickup time`. | `Card.apply(Accepted(Actor(name, phone)))`, `Viewer(phone)` with the **same** phone. | Three time buttons (`9:49 AM`, `9:59 AM`, `10:09 AM` style), actions `p5`, `p15`, `p25`. | Any time → card edited to the hold view. `pickup_ts` stored. |
| `finding` | Same message, edited. Banner `<i>🧪 DEMO · Step 3/5 · Looking for a rider\nDon't start cooking yet. The kitchen receipt arrives when a rider accepts. The rider will arrive at the pickup time. Tap Next to pretend a rider has accepted.</i>` over `✅ You accepted · pickup 9:49 AM`, `⏳ Don't start cooking yet — we're finding a rider.`, `Start when the kitchen receipt arrives.` | `Card.apply(Accepted).apply(PickupChosen(at, by))`; hold text from `utils_common/order_management/kitchen_instructions.hold("delivery")` (via `Card._hold`). | `[Next ▶]` (the real keyboard is `None` here, so this is the demo's own button). | Next → send the kitchen receipt as a **reply to the card**. |
| `receipt` | Banner `<i>🧪 DEMO · Step 4/5 · Kitchen receipt\nA rider has accepted. Start cooking now. When the delivery rider arrives at the pickup time, share the 2 digit code shown below.</i>` over the receipt: `🍳 Please start preparing now` / `Rider found · ready for pickup at 9:49 AM`, `🧾 KITCHEN RECEIPT · 🚚 Delivery`, `DEMO-0001`, `📋 Preparing · pickup 9:49 AM` badge, `Progress · step 2 of 5` fold-out, `🔑 Restaurant code: 23`, `🛵 Rider: Sam (demo rider)`, items, total, customer. | `Receipt("open@HH:MI", ReceiptFacts(...)).view(Viewer(phone))` in `receipts/model.py`; the **rich** form (`view.rich`) is sent. | `[Next ▶]` only. **Dropped:** `🍳 Ready – notify rider`, `+10`, `+20`. The status badge stays visible; its tap (`st`) answers a pop-up: "In a real order, tapping the status refreshes it." | Next → the **same receipt message is edited** to `picked_up`. |
| `pickedup` | Banner `<i>🧪 DEMO · Step 5/5 · Picked up\nThe rider gave you the code and collected the order. In a real order this changes by itself.</i>` over `🛵 Picked up by the rider`, `Progress` and folded `Order details`. | `Receipt("picked_up", facts).view(...)`. | `[Next ▶]` | Next → remove Next, send the **Delivered notice** as a reply to the receipt, edit the receipt to `done`, then send the question bubble. |
| (reply) | Banner `<i>🧪 DEMO · Step 5/5 · Delivered\nWhen the customer has their food you get this notice.</i>`, then `✅ Delivered — <b>DEMO-0001</b>`. | **No real builder.** `utils_common/notify/restaurant_notifier.py` builds it inline (`f"✅ Delivered — <b>{escape(...)}</b>"`). The demo holds a one-line pure copy, pinned by a drift test. | none | none |
| `question` | Banner `<i>🧪 DEMO · All done</i>`, then "Thanks for trying the demo! 🙏\nWas everything clear?" | JSON text | `[👍 Yes, all clear] [🤔 Not quite yet]` | `y` → reply "✅ Great, you're all set. Real orders work exactly like this. Send /demo any time to practise again." `n` → reply "No problem at all, it's a lot to take in. Tap Replay to go through it again, and someone from our team will message you to help." with `[🔁 Replay]`, plus the ops alert. The answer completes the run. |

Notes on the storyboard:
- **Pop-ups** (`answerCallbackQuery`): Decline (above), the receipt badge (`st`), and any dead button on a finished step ("This demo has ended. Send /demo to start again."). All demo buttons are `DemoTap` (`dm1:<run>:<step>:<action>`); none is an `OrderAction` (`ord`).
- **Receipt after Delivered.** The real flow refreshes the receipt to `done` ("✅ Delivered h:mm AM") after the notice. The plan does the same. The owner did not mention it, so it is listed as an open question (section 12).
- **Rider line.** `ReceiptFacts.rider_id` is the rider's phone in real life. The demo passes `rider_id=None`, so the line reads `🛵 Rider: Sam (demo rider)` with no number. The customer phone is `None` too. No phone number appears anywhere.
- **Banner on a rich message.** A rich message has no HTML. The banner is added as a rich paragraph (italic) plus a divider paragraph; the validator limits banner HTML to `<i>` and `<b>` so the conversion is exact.
- **Ending.** The recap bubble is sent in the same tap as the Delivered notice, so the admin never waits on a timer.

### Real-bubble reuse (drift defence)

The rider demo gets its drift defence from calling the real builders. The restaurant demo does the same for the card and the receipt. Only the Delivered notice and the three banner/explanation texts are copies. The drift test (`tests/ordelo_surveys/demo/restaurant/test_drift.py`) extracts the Delivered f-string from `restaurant_notifier.py` and compares it with the demo's copy, as `tests/ordelo_surveys/demo/test_drift.py` does for the rider texts.

## 4. Demo JSON (draft; `ordelo_surveys/surveys/restaurant-demo-v1.json`)

```json
{
  "slug": "restaurant-demo-v1",
  "kind": "guided_demo",
  "bot_key": "rest_admin",
  "audience": "restaurant_admin",
  "run_ttl_minutes": 30,
  "dummy": {
    "order_number": "DEMO-0001",
    "rest_name": "Demo Restaurant",
    "order_type": "delivery",
    "items": [{"qty": 2, "name": "Margherita Pizza", "line_total": "19.00"}],
    "total": "19.00",
    "customer_address": "1 Demo Street, AB1 2CD",
    "rider_name": "Sam (demo rider)",
    "restaurant_code": "23"
  },
  "labels": {"next": "Next ▶", "replay": "🔁 Replay"},
  "steps": [
    {"id": "intro",
     "text": "🧪 <b>Practice order</b>\nNothing here is real: no customer, no rider, and nothing you tap affects real orders. Tap Start to see how a new order works.",
     "buttons": [{"key": "start", "label": "▶️ Start demo"}],
     "advance": {"tap": "start"}},
    {"id": "order",
     "banner": "<i>🧪 DEMO · Step 1/5 · New order\nThis is how a new order arrives. If nobody decides, the same card is sent again as a reminder a few times. Tap Accept to carry on.</i>",
     "show": {"card": "order", "status": "awaiting"},
     "advance": {"tap": "accept"},
     "taps": {"decline": "In a real order, Decline turns the order down, the customer is told and any payment is cancelled. For this practice, tap Accept."}},
    {"id": "pickup",
     "banner": "<i>🧪 DEMO · Step 2/5 · Pickup time\nChoose when the rider should collect the food. In a real order you pick the time the kitchen needs.</i>",
     "show": {"card": "order", "status": "accepted"},
     "advance": {"tap": "pickup_time"}},
    {"id": "finding",
     "banner": "<i>🧪 DEMO · Step 3/5 · Looking for a rider\nDon't start cooking yet. The kitchen receipt arrives when a rider accepts. The rider will arrive at the pickup time. Tap Next to pretend a rider has accepted.</i>",
     "show": {"card": "order", "status": "pickup_set"},
     "advance": {"tap": "next"}},
    {"id": "receipt",
     "banner": "<i>🧪 DEMO · Step 4/5 · Kitchen receipt\nA rider has accepted. Start cooking now. When the delivery rider arrives at the pickup time, share the 2 digit code shown below.</i>",
     "show": {"receipt": "open"},
     "advance": {"tap": "next"},
     "taps": {"st": "In a real order, tapping the status refreshes it."}},
    {"id": "pickedup",
     "banner": "<i>🧪 DEMO · Step 5/5 · Picked up\nThe rider gave you the code and collected the order. In a real order this changes by itself.</i>",
     "show": {"receipt": "picked_up"},
     "advance": {"tap": "next"},
     "then": [{"notice": "delivered",
               "banner": "<i>🧪 DEMO · Step 5/5 · Delivered\nWhen the customer has their food you get this notice.</i>",
               "reply_to": "receipt"}]}
  ],
  "question": {
    "id": "q1",
    "banner": "<i>🧪 DEMO · All done</i>",
    "text": "Thanks for trying the demo! 🙏\nWas everything clear?",
    "options": [
      {"key": "y", "label": "👍 Yes, all clear",
       "reply": "✅ Great, you're all set. Real orders work exactly like this. Send /demo any time to practise again."},
      {"key": "n", "label": "🤔 Not quite yet",
       "reply": "No problem at all, it's a lot to take in. Tap Replay to go through it again, and someone from our team will message you to help.",
       "replay_button": "🔁 Replay", "alert_ops": true}
    ]
  }
}
```

Design notes:
- **Step ids** are at most 12 characters, so `dm1:<run>:<step>:<action>` stays far under 64 bytes (worst case `dm1:` + 19-digit run + `pickedup` + `pickup_time`-sized action is about 45 bytes; actions are at most 8 characters in the keyboards: `start`, `accept`, `decline`, `p5`, `p15`, `p25`, `next`, `st`, `replay`, `y`, `n`). The `advance.tap` value `pickup_time` is a JSON label for "any of the real pickup actions", not a callback action; the validator keeps the two apart.
- **Pickup minutes are not in the JSON.** They come from the real `PICKUP_MINUTES`, so the demo cannot drift from the real card.
- **Option keys** are `y` and `n`. `n` has `replay_button` and `alert_ops`, as in the rider file.
- **Database step vocabulary.** `t_survey_run_advance` today accepts only `intro, offer, card, pickup, dropoff, question` (`bad_step` otherwise). The restaurant steps (`order`, `finding`, `receipt`, `pickedup`) are not in that list. Section 6 relaxes it. This is a finding of this plan, not in the research reports.

### Validator rules (`ordelo_surveys/demo/restaurant/definition.py`, run by `--dry-run`, by the router at load time and by a test on every shipped file)

- `kind == "guided_demo"`, `bot_key == "rest_admin"`, `audience == "restaurant_admin"`, slug as for surveys, `run_ttl_minutes` a whole number 1-1440.
- Step ids are exactly `intro, order, pickup, finding, receipt, pickedup`, in that order; each matches `^[a-z0-9_]{1,12}$`.
- Fixed advance kinds: `intro` `{"tap": "start"}`; `order` `{"tap": "accept"}` with a `taps.decline` pop-up; `pickup` `{"tap": "pickup_time"}`; `finding`, `receipt`, `pickedup` `{"tap": "next"}`. No `wait_s`, no `type_code` (the engine owns no timers and the restaurant flow has no typed input).
- `dummy` keys all required: `order_number` (must start `DEMO-`, no `:`), `rest_name`, `order_type` (`delivery`), `items`, `total`, `customer_address`, `rider_name`, `restaurant_code` (exactly 2 digits).
- **77 and 44 are rejected** as the restaurant code, and as a standalone number anywhere in the file (the rider rule, `_NUMBER_RE`, reused).
- **No phone-like number**: any run of 7 or more digits in any string is an error. No string may contain `ord:` or a `+44`/`07` prefix.
- Every banner starts `<i>🧪 DEMO · Step n/5 · ` (n is 1-5) except the question banner `<i>🧪 DEMO · All done`. Telegram HTML must be balanced, and only `<i>` and `<b>` are allowed in banners.
- The `receipt` banner must contain the sentence "When the delivery rider arrives at the pickup time, share the 2 digit code" (decision 3).
- Placeholders are limited to the `dummy` keys plus `admin_name` and `pickup_time`. No unfilled `<PLACEHOLDER>`.
- `labels.next` and `labels.replay` required. Question: `id` matches `^[a-z0-9]{1,8}$`; 2-6 options; keys `^[a-z0-9]{1,8}$`, unique, and not `start`, `accept`, `decline`, `next`, `st`, `replay` or a `p<digits>` action; `replay_button` and `alert_ops` as for the rider file.
- Every pop-up text (`taps.*` and the refusal pop-ups) is at most 200 characters, Telegram's `answerCallbackQuery` limit.
- A `DemoTap` for every button the adapter can build must fit in 64 bytes (checked with the longest step id and a 19-digit run id).

The shared parts (text and HTML checks, the question check, the banner regex with a step-total parameter, the 64-byte bound, the 77/44 scan) move to `ordelo_surveys/demo/common.py` in commit 1. Each adapter keeps its own `validate_*`.

## 5. Architecture

### 5.1 Engine extraction (commit 1)

The rider demo is one 494-line router that mixes three things: run mechanics, the rider story and rider facts. A second bot would copy all three. The mechanics hold the most bug fixes (redelivery, stale taps, double replay, send failure, DB down), so they move once.

`ordelo_surveys/demo/engine.py` owns the **Demo run lifecycle**:
- the `/demo` command skeleton: private-chat check, identity, live-work refusal, `run_start`, send the intro, record ids;
- the `DemoTap` wrapper: tap always answered, `process_once`, stale tap is quiet, other refusals say "ended";
- **compare-and-set before send**: the step moves first, then the bubble is sent; a send failure abandons the run (`send_failed`) and tells the person;
- record (touch expiry, store message ids), replay (one at a time per person, button removed), the recap question, answer mapping, the "No" ops alert with `plain_name()`;
- loading and hashing the JSON once per process;
- one `build_router(adapter)` factory.

The engine owns **no step graph and no timers**. An adapter names transitions (`from_step`, `to_step`); the engine runs them.

Adapter interface (high level, not code):

| Part | Rider adapter | Restaurant adapter |
|---|---|---|
| Definition: file and validator | `rider-demo-v1.json`, `validate_demo` rider rules | `restaurant-demo-v1.json`, section 4 rules |
| Identity: who may run it, display name | `rider_links.profile` (linked) | `admin_links.profile` (`is_admin`); ops-only, not-on-roster and not-linked get their own refusals |
| Live-work guard | `rider_shift.inflight_order(rider_id)` (a live job) | the awaiting-decision RPC (section 6) |
| Bubble per step and transition | offer, job card, reminders, codes | card, receipt, notice (real builders) |
| Optional typed-input hook | yes (digits 1-4) | none |
| Wording | rider refusals, rider ops alert | admin refusals, admin ops alert |

If the engine tried to own a step machine it would leak: the rider demo has a timer and typed codes, the restaurant demo is button-only. So the interface stays at "transitions the adapter names".

**What stays rider-only:** the auto-advance timer (`_auto_advance`, `_sleep` seam), typed codes (`awaiting_code`, `_handle_code`, 👍 reaction), the live-job guard, the rider story and its drift test.

**Package layout**

```
ordelo_surveys/demo/
  __init__.py
  engine.py          # lifecycle mechanics, build_router(adapter), Adapter protocol
  common.py          # Bubble, DIVIDER, fill, banner/HTML/question/64-byte checks (pure)
  runs.py            # RPC wrapper, generic ref/name keys (stays at this path)
  registry.py        # bot_key -> adapter loader, used by the router and the CLI
  rider/             # definition.py, render.py, router.py (was demo/definition|render|router.py)
  restaurant/        # definition.py, builders.py, render.py, guard.py, router.py
ordelo_surveys/surveys/restaurant-demo-v1.json
```

`common.py` and `registry.py` are small additions to the owner's layout; they hold what both adapters share. `runs.py` and its test conftest patch (`ordelo_surveys.demo.runs.client_ordelo_service`) keep their path.

**Rider tests stay unchanged and green.** `tests/ordelo_surveys/demo/test_router.py` patches names on `ordelo_surveys.demo.router` (`alert_ops`, `_sleep`) and on `runs`. After the move the patch targets change. The rule for the worker: **assertions and scenarios do not change**; only import paths and `monkeypatch.setattr` targets may change, mechanically, and each such edit is listed in the report. **In commit 1 no rider test is moved, merged or rewritten**: every existing test file keeps running against the real rider adapter, because that is the only proof the extraction changed nothing. The fake-adapter engine tests (`tests/ordelo_surveys/demo/test_engine.py`, a two-step fake adapter) are **added** next to them. De-duplicating the mechanics tests is a later, separate change, if ever.

**Paths that break one directory deeper.** `DEMO_FILE` in `ordelo_surveys/demo/router.py` is `Path(__file__).resolve().parent.parent / "surveys" / ...`, and `tests/ordelo_surveys/demo/helpers.py` and `test_drift.py` use `parents[3]`. After the move to `rider/` these point at the wrong folder. Resolve the surveys folder once (for example a `SURVEYS_DIR` in `ordelo_surveys/demo/common.py`) and use it everywhere. P1 acceptance includes: `rg -n "demo/router.py|demo\.router|demo\.render|demo\.definition|parents\[3\]|parent\.parent"` over code, tests, docs, `CLAUDE.md`, `agents.md` and `.claude/skills/` finds no stale path (git history excepted).

### 5.2 Restaurant adapter

Files: `definition.py` (validator), `builders.py` (the one lazy-import point), `render.py` (bubbles), `guard.py` (RPC wrapper), `router.py` (adapter + `build_demo_router()`).

**Rendering through the real builders, with lazy imports.** `channels.telegram.rest_admin.order_cards.model` and `...receipts.model` import fine only after the package `__init__` has run, and that pulls in `store.py` and `restaurant_actions`, which import `config`, which needs AWS secrets. (Probe by the research worker: with `env -i` both imports die with a pydantic `secret_name` error. `utils_common.order_management.kitchen_instructions`, `channels.telegram.callbacks` and `utils_common.tz_utils` import fine.) So:
- `builders.py` imports `Card`, `Facts`, `Actor`, `Viewer`, `Accepted`, `PickupChosen`, `PICKUP_MINUTES`, `Receipt`, `ReceiptFacts`, `Line` **inside a function**, never at module top.
- The runtime router has config loaded, so the import works.
- Tests run under `tests/conftest.py`, which already injects a fake `aws_setting`, so they import the real models. This is how `test_order_card_model.py` and `test_receipt_model.py` work today.
- `--dry-run` from a bare shell: `builders.py` tries the import; on failure it retries once under a small `offline_config()` context that injects the same fake `aws_setting` the test conftest uses, only for the import. If that proves brittle, the fallback is to require the prepared shell from the [local testing runbook](../docs/local-testing-runbook.md) and say so in the CLI error. The worker decides after trying, and reports which.

**`OrderAction` → `DemoTap` translation.** `Card._keyboard` and the receipt's `_actions()` hard-code `OrderAction` (`ord:...`). A real `ord:` tap would reach `OrderCards.tap` / `Receipts.tap`, which call RPCs with the order number (`t_order_decide`, `t_order_ready`, ...) and, for `rdy`, message a real rider through the agent. So the demo never emits one.
- **Card (HTML):** keep the labels and layout of `view.keyboard.inline_keyboard`, replace each `OrderAction` with a `DemoTap` (the rider demo does the same for `rider_offer_kb`). Map `acc`→`accept`, `dec`→`decline`, `pk`+`m`→`p<m>`. For the `finding` step the real keyboard is `None`, so build `[Next ▶]` directly.
- **Receipt (rich):** the rich form embeds `OrderAction` buttons in two places: the status badge (`st`, while not terminal) and `_rich_actions()` (`rdy`, `adj`). The adapter walks `view.rich` blocks (including inside `InputRichBlockDetails`): drops every button whose data unpacks to an `OrderAction` other than `st`, rewrites `st` to `DemoTap(a="st")`, then prepends the banner paragraph and divider and appends a rich `[Next ▶]` button. **Disabled progress buttons stay** (no callback).
- **Receipt (HTML fallback):** `view.text` under the banner and divider, keyboard `[Next ▶]` only.
- **The safety test:** walk every `Bubble` of every step (text keyboards and rich blocks, recursively) and assert that no `callback_data` starts with `ord:` and every one starts with `dm1:`. It is the most important restaurant test.

**Sending the rich receipt.** Use `TelegramIO(bot).send(tcid, view, reply_to=card_message_id)` (`order_cards/io.py`). It tries `bot.send_rich_message` first and falls back to the HTML text, and it needs only a `Bot`, no database. It returns `None` on failure (it logs and swallows), so the adapter turns `None` into an exception and the engine's send-failed path runs. Edits use `TelegramIO.edit(copy, view)` with a small duck-typed `copy` (`.tcid`, `.message_id`); it also falls back to HTML. `view` is the demo's own `View(text, keyboard, terminal, rich)` after translation. Card bubbles are HTML-only and use `bot.send_message` / `edit_message_text`.

**Viewer and Actor phone consistency (gotcha).** "You accepted" and the pickup buttons need `decided_by.phone == viewer.phone` and `not viewer.shared` (`Card._is_decider`). If the demo builds `Actor(label, phone_a)` and `Viewer(phone_b)`, step 2 shows "Accepted by <label>" and **no time buttons**. The adapter takes the phone once from the run's `ref` (the roster phone) and uses it for both. A test asserts the time buttons exist and the phone never appears in any rendered text.

**Never write `t_sent_messages`.** Every edit, delete and close of a real card is driven by ledger rows (`t_order_cards_take`, `t_order_cards_stale`, `t_receipts_stale`, the order-alert and receipt-refresh cron jobs). A demo message with no ledger row can never be touched. If one were recorded, the next sweep would find no order `DEMO-0001`, call it `gone` and edit the message to "This order is no longer available." Demo message ids live in `t_survey_run.message_ids`, with `ordered_ts` and `pickup_ts` stored as non-message epoch integers beside them (the rider demo does the same with `pickup_ts`). Pause (`/off`) does not matter: the demo sends straight to the requester's chat, not through `t_alert_destinations`.

**Never call** `OrderCards.tap`, `Receipts.tap`, `restaurant_actions.*` or `CardStore`. A test patches them to raise and runs the whole demo.

**Mounting.** `channels/telegram/rest_admin/router.py` `build_router()` gets `router.include_router(build_demo_router())` after `build_orders_router()` and **before** the `last` fallback router. The fallback is a catch-all for any `F.text`, including commands, so a `/demo` registered after it never runs. The rider bot has the same rule (`channels/telegram/rider/router.py`, "BEFORE the jobs router"). `build_rest_admin_dispatcher` in `channels/telegram/bots.py` needs no change.

**Commands (`channels/telegram/rest_admin/commands.py`) gotcha.** `ADMIN_AND_OPS_COMMANDS = [*REST_ADMIN_COMMANDS[:3], SYSADMIN_COMMAND, *REST_ADMIN_COMMANDS[3:]]` slices by position. Insert `/demo` **after `manage`** (index 3) so the three-command slice stays `start, channels, manage` and `/sysadmin` stays fourth, then `demo, off, on, help, whoami`. `OPS_ONLY_COMMANDS` picks index 0 plus `help`/`whoami` **by name**, so ops-only chats do not get `/demo`. Tests that read these lists: `tests/channels/telegram/test_rest_admin_router.py`, `test_rest_admin_manage.py`, `test_rest_admin_pauses.py`. `menu.py` (`commands_for`, `help_text`) builds from the same lists and needs no logic change; check it. `HELP_TEXT` is generated from the list, so `/help` gains `/demo - Practice order`.

**Link hint.** After `linked` / `relinked` (`_link_contact` in `router.py`) the bot adds "Send /demo for a quick practice order." Not after `already_linked`, `/start` of an already-linked admin, or ops-only. Check `linked_text()` and the tests that assert the link replies.

**Inbox.** Every handler runs through `process_once`. `DemoTap` is already in the `protected` set of `test_callback_families_have_an_explicit_inbox_policy` (`tests/channels/telegram/test_inbox.py`), so there is no new `CallbackData` class and no test change. Update the `DemoTap` docstring in `channels/telegram/callbacks.py` (it names rider steps and actions). Adding a second class would fail that test, so do not.

**Ops alert.** On `n`, `alert_ops` (WhatsApp plain text) sends a line naming the admin: `plain_name(first name)`, `mask(phone)` and the run number, for example "Restaurant admin <name> (<masked phone>) answered 'Not quite yet' on the practice order (run 3). Please message them." The draft wording is the owner's to approve.

## 6. SQL (`ordelo_datamodels/telegram/t_surveys.sql` plus one new file)

All changes are additive and idempotent: `CREATE OR REPLACE`, no drops, no signature changes, no `BEGIN`/`COMMIT`. Apply to live only with owner approval, **before** the code that calls them is deployed. The rider path must behave exactly as today.

1. **`t_demo_identity(p_bot_key text, p_tuid bigint) RETURNS TABLE (ref text, name text, tcid bigint)`**, `STABLE`, `SET search_path = public`, service role only. Defined in `t_surveys.sql`, next to its callers.
   - `'rider'`: `rider_master` where `tuid = p_tuid` and `tcid IS NOT NULL`; `ref = rider_id`, `name = rider_name`.
   - `'rest_admin'`: `restaurant_admin` where `tuid = p_tuid` and `tcid IS NOT NULL` **and** the phone is on at least one restaurant's admin list (`EXISTS` in `admin_roster`, which reads `restaurant_master.admins`). `ref = phone` (digits), `name = t_first_name`. The record alone confers no authority; the roster does (admin_roster.sql D3). An ops-only phone has no roster row, so it gets no row, and start answers `not_linked`.
   - Any other `p_bot_key` returns no row.
2. **`t_survey_run_start`, `t_survey_run_active`, `t_survey_run_answer`, `t_survey_run_report`** read `rider_master` today. Replace those reads with `t_demo_identity`, taking the bot from `p_definition ->> 'bot_key'` (start) or from the stored `t_survey.bot_key` (active, answer, report). No signature changes, so no second overload and no drop.
   - `start`: `bot_key` must be `rider` or `rest_admin` (missing means `rider`, so old definitions keep working), otherwise `invalid_definition`. Audience is derived (`rider`→`rider`, `rest_admin`→`restaurant_admin`). An existing survey with a different `bot_key` returns `invalid_definition` ("bot_key cannot change"). The insert uses the derived values instead of the literal `'rider','rider'`.
   - Return keys: **add** `ref` and `name`; keep `rider_id` and `rider_name` **only for `bot_key = 'rider'`**. `recipient_ref` for a restaurant run is the admin phone digits.
   - `report`: add `ref` and `name` per row beside `rider_id` (rider only) and `counts.people` beside `counts.riders`. Names come from `t_demo_identity(bot, r.tuid)` through a lateral join, since each run row carries its `tuid`. The `invited` branch stays rider-only: it needs `t_survey_recipient`, which registers riders only.
3. **`t_survey_run_advance`**: the hard-coded step list (`intro, offer, card, pickup, dropoff, question`) becomes `p_to_step ~ '^[a-z0-9_]{1,12}$'`. `bad_step` still means a malformed step. The CHECK-less `step` column needs no change. Rider behaviour is unchanged. Update the header, the `t_survey_run` column comment and `docs/telegram-surveys.md` ("`bad_step`" row).
4. **Abandon reasons** are free text (`p_reason`), so the restaurant demo uses `live_order`, `restarted`, `expired`, `send_failed` with no SQL change. Update the column comment list.
5. **New guard** `t_admin_awaiting_order(p_tuid bigint) RETURNS jsonb`, read-only, `STABLE`, service role only, RLS-safe (it reads views and tables that already deny `anon`/`authenticated`). One file per workflow RPC: `ordelo_datamodels/restaurant_admin/t_admin_awaiting_order.sql`, with the full 13-section header.
   - **Definition of "awaiting Accept/Decline".** An order is awaiting when `public.t_order_card_status(s.restaurant_confirmation_status, s.pickup_time) = 'awaiting'`. That is the same function the card uses, so the guard and the card never disagree. Today it means `restaurant_confirmation_status = 'restaurant_unconfirmed'`, plus `'restaurant_timedout'` with no pickup time yet (the timeout handler sets one within seconds). `restaurant_accept`, `restaurant_pickuptime_adjusted`, `auto_accept` (with pickup), `restaurant_decline` and `auto_decline` are not awaiting.
   - **Whose orders.** The admin's restaurants are `admin_roster.rest_ref` for the admin's phone (`restaurant_admin.tuid = p_tuid` → `phone` → `admin_roster`). `admin_roster` is built from `restaurant_master.admins`, so a phone on several restaurants covers all of them.
   - **Which tables.** `delivery_summary` and `takeaway_summary` (both have `rest_ref`, `restaurant_confirmation_status`, `pickup_time`, `dtts`).
   - **Window.** Only orders with `dtts > now() - interval '60 minutes'`, so a forgotten old `restaurant_unconfirmed` row cannot block `/demo` for ever. (The alert job uses a 15-minute window for reminders; the guard is wider because a card with live buttons can outlive its reminders.) The number is an open question (section 12).
   - **Returns** `{result, count}`: `awaiting` (count ≥ 1) | `none` | `not_linked` (no `restaurant_admin` row for the tuid, or no tcid). No order numbers are returned.
   - The Python wrapper is `ordelo_surveys/demo/restaurant/guard.py`, `awaiting_order(tuid)`, one thin `asyncio.to_thread` call with `client_ordelo_service` and a small outcome dataclass.
6. **Header and cross-references (same change, both ways).** `t_surveys.sql` header: `REQUIRES` adds `restaurant_admin/admin_roster.sql`; `OBJECTS` lists `t_demo_identity`; `CALLED BY` / `PYTHON MODEL` name the engine and adapters; `GOTCHAS` replaces "Only audience 'rider' on bot_key 'rider' is implemented" for runs (surveys proper stay rider-only). New file: all 13 sections. The Python module docstrings get a `Database objects (...)` ... `(end of database objects)` section (`runs.py`, `guard.py`). The feature doc gets a database-object ↔ code ↔ tests row.
7. **Generated files and drift.** Run `python scripts/datamodels/format_sql.py`, `sqlfluff lint`, then `python scripts/datamodels/build_guide.py` (never edit the catalog or guide by hand; add the file to `ordelo_datamodels/guide_content.json` if the standard test asks). After the owner applies the SQL to live, run `python scripts/datamodels/drift_check.py` (needs `ORDELO_LIVE_DB_URI` read-only and `ORDELO_TEST_DB_URI`, a local scratch Postgres).
8. **SQL tests.**
   - `tests/sql/test_t_survey_runs_sql.py` (extended): an **admin fixture** twin of the rider one: a `restaurant_master` row with `admins`, a linked `restaurant_admin` row (fake Ofcom-drama phone), and an unlinked / ops-only phone. Cover every `result` for the admin path: `started`, `not_linked` (no row, no tcid, **not on the roster**), `invalid_definition` (bad `bot_key`, changed `bot_key`), `wrong_kind`; `active`, `none`, `expired`; the answer results; report names and `counts.people`. Prove the rider results and keys are unchanged. Prove a person who is both rider and admin has independent runs (different `survey_id`, so the one-active-run index does not collide). Prove advance accepts `order`, `finding`, `receipt`, `pickedup` and still refuses `Bad-Step` and a 13-character step.
   - New `tests/sql/test_t_admin_awaiting_order_sql.py`: `awaiting` for `restaurant_unconfirmed` on delivery and on takeaway; `none` for accepted, declined, auto-accepted-with-pickup, an order of another restaurant, and an order older than the window; a **multi-restaurant admin** (one phone on two restaurants, an awaiting order on the second only); `not_linked`; and that `anon` and `authenticated` cannot execute.
   - Isolated local Postgres per the [ordelo-sql-test-db skill](../.claude/skills/ordelo-sql-test-db/SKILL.md) (port 5544 as for the rider demo). `tests/sql/minimal_schema.sql` may need `restaurant_admin`, `admin_roster` and the summary columns; the SQL worker checks.
   - `tests/test_datamodels_standard.py` must stay green.

## 7. Python wrappers and CLI

**`ordelo_surveys/demo/runs.py` (generic keys).** `StartOutcome` and `ActiveRun` gain `ref` and `name`, read from the new keys. They fall back to `rider_id` / `rider_name`, so the wrapper works against both the old and the new SQL (useful while the owner has not yet applied the SQL). Result vocabularies are unchanged. `RunReport` rows expose `ref` and `name`. The rider adapter reads `ref`/`name`. The fake database in `tests/ordelo_surveys/conftest.py` mirrors the new contract: `t_demo_identity` for both bots, additive keys, relaxed step check.

**`ordelo_surveys/cli.py`.**
- The CLI picks the adapter from the file's `bot_key` through `registry.py`, validates with that adapter's validator, and prints that adapter's storyboard.
- `--dry-run` on the restaurant file validates and prints every bubble: HTML text, keyboard labels, the rich form summarised as block texts and buttons, and every pop-up. It writes nothing and sends nothing.
- `--report` prints name, runs, completed, latest answer, latest time, last started and active, with the **phone masked** by `mask()` and never printed in full. `--invite-slug` on a restaurant file is refused with a one-line message (no admin invite exists).
- `--send`, `--remind`, `--close` and `--retry-failed` refuse a demo file as today (exit 2), with wording taken from the adapter: "Admins start it themselves with /demo."
- A demo slug used with a survey file, and the other way round, still stops with `wrong_kind` (exit 1).

## 8. Tests

| Area | Tests |
|---|---|
| **Engine** (`tests/ordelo_surveys/demo/test_engine.py`) | The mechanics tests moved from the rider router tests, behaviour unchanged, now against a two-step fake adapter: redelivered `/demo` and tap run once; restart abandons the old run; stale compare-and-set is quiet; expired, foreign tap, DB down, advance refusals; every RPC raising still answers the callback; send failure abandons (`send_failed`); recap `y`/`n`, already answered, unknown option; replay (one at a time, after `/demo` no second run); `alert_ops` text and name sanitiser; `test_runs.py` (vocabulary, unknown result raises). |
| **Rider adapter** (`tests/ordelo_surveys/demo/rider/`) | The rider story tests, **assertions unchanged and green**: whole path, Decline and card pop-ups, wrong codes, lost or late auto-advance, live job at a typed code, digits fall through, group chat, not linked, mounting and menu, definition, real-builder equality, drift, CLI dry run. |
| **Restaurant definition** | Shipped file valid; bot and audience; exact step order; fixed advance kinds; no phone-like number; no 77 or 44 anywhere; `DEMO-` order number; banner pattern on every bubble; the must-say sentence on the receipt banner; callback sizes; each rule above fails with a clear error when broken. |
| **Restaurant render, equality with the real builders** | Order card text equals `Card(...).view(...)` text below the banner and divider; keyboard layout and labels equal the real ones with callbacks switched to `dm1`; the three time buttons equal the real `PICKUP_MINUTES` times; the hold text equals `kitchen_instructions.hold("delivery")`; the receipt shows the "📋 Preparing · pickup" badge, the Progress fold-out, "🔑 Restaurant code: 23", and the rider line without a phone; Ready, +10 and +20 are absent; the Delivered notice equals the pinned copy. **No demo button carries an `ord:` callback**, in HTML keyboards and in every rich block, recursively. The admin's phone never appears in any text. |
| **Restaurant router, through the real rest-admin dispatcher** | `build_rest_admin_dispatcher` with a fake `Bot` and `FakeRunDb`: happy path to Yes; Decline is a pop-up and the card stays; each pickup button advances and stores `pickup_ts`; "Next ▶" three times; the receipt is sent as rich with a fallback to HTML when rich is rejected; a patched `OrderCards.tap`, `Receipts.tap` and `restaurant_actions.*` that raise are never called; no `t_sent_messages` write; `n` answer sends the ops alert with a masked phone and the Replay button; unlinked, **ops-only** (refused, no run), not-on-roster, **group chat refused**; **multi-restaurant admin gets one run**; a real order card for the same admin in the same chat is untouched; redelivery, stale, expired, foreign tap, DB down come from the engine tests. |
| **Guard** | `/demo` refused when the guard says `awaiting`; an in-progress run ends at the next tap (run abandoned `live_order`, pop-up, no bubble); orders accepted/cooking do not block (guard says `none`); guard error fails closed. |
| **Inbox policy** | `test_callback_families_have_an_explicit_inbox_policy` unchanged and green; `test_read_only_fallback_and_unmatched_updates_have_no_inbox_calls` unchanged and green; `/demo` and `dm1` taps go through `process_once`; `tests/channels/telegram/test_bots.py` still builds the dispatcher. |
| **Wiring** | `/demo` is in the default menu and `ADMIN_AND_OPS_COMMANDS`, **not** in `OPS_ONLY_COMMANDS`; `/sysadmin` is still fourth; `/help` lists `/demo`; the link hint appears after `linked` and `relinked` only; `/demo` is not swallowed by the fallback. |
| **CLI** | Restaurant dry run prints every bubble and pop-up; report masks the phone; `--invite-slug` refused for the restaurant file; send/remind/close refused for both demos; `wrong_kind` both ways. |
| **SQL** | Section 6, item 8. |

The offline gate (all must pass before any live step): `pytest tests/ordelo_surveys tests/channels/telegram tests/sql tests/scripts tests/test_datamodels_standard.py` (the known older failures are listed separately), `ruff check` on changed files, `python scripts/datamodels/format_sql.py --check`, `sqlfluff lint`, and both `--dry-run` outputs read by the owner.

## 9. Verification loop (local test host)

Follow the [verify-test-order-local-setup skill](../.claude/skills/verify-test-order-local-setup/SKILL.md) and the [Telegram Vertification Loop skill](../.claude/skills/telegram-vertification-loop/SKILL.md). Evidence is saved under the session scratchpad.

**Constraints.** Act only on the owner's own test accounts: the linked STRK admin Telegram account (account 1, lohith, 447448440754, private chat with @OrdeloRestaurantBot) and the rider account for the regression (lohithNwg, 447929843965). Never tap on a real admin's or rider's behalf. Use Chrome profile "10hith" and reuse the existing Telegram Web tab. Never type in the WhatsApp "ByteLoop Ai" chat. Do not restart the owner's servers or change webhooks (the restaurant bot webhook is `https://rider-agent-test.ordelo.app/telegram/rest-admin/webhook`, served by the local 3100 process). No deletes without approval. SQL apply to live needs approval.

| # | Check | Evidence |
|---|---|---|
| L0 | **Preflight.** Servers and tunnels up; the rest-admin webhook points at the local host; the branch code is running (owner restarts, or confirms); owner approves and applies the SQL; check `t_demo_identity` and `t_admin_awaiting_order` exist, `anon` cannot execute; account 1 `/whoami` shows linked. Checked read-only on 2026-12-10: 447448440754 is a linked admin of **CHKS, CRDO, CRMS, ELAS and STRK**, so the guard looks at all five; a real order awaiting a decision at any of them (some take real orders) refuses `/demo`. Run `t_admin_awaiting_order` for account 1 first and pick a quiet moment. **Telegram tab:** last session `tg-tab` could not move the tab to @OrdeloRestaurantBot (the URL stayed on the riders bot); the fallback that worked is the owner bringing the right chat forward. | Preflight SQL output, the webhook host, `/whoami` text. |
| L1 | **Happy path.** Account 1: `/demo` → Start → order card → **Decline (pop-up, card stays)** → Accept → pick a time → Next → kitchen receipt (rich, badge, Progress, code 23, no Ready/+10/+20, the must-say sentence) → Next → "🛵 Picked up by the rider" → Next → "✅ Delivered — DEMO-0001" reply → recap → "👍 Yes, all clear". | `tg-read` of each bubble. A `t_survey_run` row `completed`, `answers.q1.opt = y`, `message_ids` set. `t_inbox` rows `done`. **No `t_sent_messages` row** for `DEMO-0001`. |
| L2 | **Not quite → Replay → Yes.** Run to the end, answer "🤔 Not quite yet": see the reply and the Replay button; the ops alert arrives on WhatsApp (open the alert chat to read it; the name is shown, the phone masked). Tap Replay: a new run starts, finish with Yes. | `--report`: latest = y, runs = 2, phone masked. Alert text captured. |
| L3 | **Decline pop-up** text matches the approved wording; the card keeps its buttons. (Done inside L1; repeat once at step `order` of a fresh run.) | `tg-read`, popup text. |
| L4 | **Guard.** Place a TEST3100 order for STRK (verify-test-order-local-setup) and **leave it awaiting a decision**. (a) `/demo` is refused with the guard text, no run row. (b) Clear the order, start `/demo`, stop at a step, place another TEST3100 order, tap the demo button: the run **ends** (`abandoned`, `live_order`) and no bubble follows. Then the owner accepts or declines the real order themselves; the agent does not tap it. An accepted order must **not** block `/demo`. | Refusal text, `t_survey_run` rows with the reason, the real order's final state. |
| L5 | **Ops-only refusal.** If a test overwatch-only account exists, `/demo` is refused and `/demo` is absent from its menu. If not, this row is covered by unit tests only, and the report says so. | Chat capture, or "unit only". |
| L6 | **Rider demo regression after the engine extraction.** Re-run the rider L1-L4b rows from the [rider plan](telegram-rider-demo-plan.md) on lohithNwg (happy path with typed 12, 23, 47; No → Replay; `/demo` restart; live-job guard; a real job during a demo). | The same evidence as the rider record in `docs/telegram-surveys.md` section 10. |
| L7 | **DB evidence and report.** `python -m ordelo_surveys ordelo_surveys/surveys/restaurant-demo-v1.json --report`; the read-only SQL for `t_survey_run` rows (latest answer, run count, abandon reasons). | Report output with masked phone; rows. |

Fix anything that fails, repeat the offline gate, then re-run the failed live rows plus L1 and L6. Exit criteria: the offline gate is green, L0-L4, L6 and L7 pass (L5 passes or is unit only), the owner has approved the wording, and the SQL is applied on live before the code reaches production.

## 10. Driving the subagents (pi-rex)

The supervisor is the main Claude thread. It runs the build with Pi workers in Rex, following the pi-rex skill (`/Users/basavaraj/.claude/plugins/cache/10hith-skills/pi-rex/c0d5f7adf022/skills/pi-rex/SKILL.md` and `references/workers.md`). It acts as conductor: it briefs, launches, monitors, reads, integrates and verifies. Workers write code and reports; they decide nothing about scope.

### 10.1 Setup

- **Rex binary:** `REX="/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex"`. The CLI may not be on `PATH`.
- **Session and anchor.** Use a **dedicated Rex session** (for example `restaurant-demo-build`), not whatever has focus. Inspect it with `"$REX" whoami --json` and the session listing; use `$REX_BLOCK` only after verifying it. Record the anchor block id. If the session is unclear, ask the owner. Never guess from focus.
- **Worker host checks.** `pi --help` and `pi --list-models` (search for the model). Confirm the exact id `anthropic/claude-sonnet-5-5` exists; do not silently substitute. Confirm the cwd `/Users/basavaraj/bloop/OrdeloAgent` is trusted. Never change auth, provider config or global defaults.
- **Branch.** Before P1, the supervisor creates `feature/restaurant-demo` off `feature/rider-survey` (with the owner's go-ahead). All workers share this one working tree and write **disjoint files** (10.3). Separate worktrees are not used.
- **Run directories.** One per attempt, in the session scratchpad (never the repo or bare /tmp): `<scratchpad>/rdemo/restaurant-build/<task_id>/run-<attempt>/` holds `stdout.txt`, `stderr.txt`, `exit`. Briefs live at `<scratchpad>/rdemo/restaurant-build/<task_id>/brief.md`; reports are written to `<scratchpad>/rdemo/restaurant-build/<task_id>/report.md`, where `<scratchpad>` is `/private/tmp/claude-501/-Users-basavaraj-bloop-OrdeloAgent/cbc354f3-672b-4254-97c5-8ae0b552c0dd/scratchpad`.
- **Task ids** start and end with an alphanumeric, for example `rd-p1-engine`.

### 10.2 Launching a worker

Finite print-mode workers are **always** launched through the wrapper `scripts/run_worker.sh`, never with a bare `> log` redirect. The wrapper writes `stdout.txt`, `stderr.txt` and an atomic `exit` file, and keeps the pane readable (RUNNING banner, elapsed line every 30 s, then DONE or FAILED with "safe to close this pane").

```sh
REX="/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex"
SK=/Users/basavaraj/.claude/plugins/cache/10hith-skills/pi-rex/c0d5f7adf022/skills/pi-rex
task_id=rd-p1-engine
run_dir=<scratchpad>/rdemo/restaurant-build/$task_id/run-1
brief=<scratchpad>/rdemo/restaurant-build/$task_id/brief.md

"$REX" split -b "$anchor" --split=right --focus=false --keep-open --json \
  --cwd /Users/basavaraj/bloop/OrdeloAgent --label "$task_id" -- \
  sh "$SK/scripts/run_worker.sh" "$task_id" "$run_dir" -- \
  pi --model anthropic/claude-sonnet-5-5 --thinking medium --tools +codemode \
     --session-id "$task_id" --print "@$brief" "Complete the assignment in the attached brief."
```

- Save the returned `.block_ids[0]` per worker, with task id, model, cwd, session id, report path and state, in a small tracking table kept by the supervisor.
- When many workers would overcrowd a tab, use `rex run` for a new tab instead of `rex split`.
- Launch all **independent** workers of a phase without `--wait` before waiting on any. Cap concurrency at **3**. Start a dependent phase only after its prerequisites are validated.
- **Wait on the `exit` file**, not on pane text: `until [ -f "$run_dir/exit" ]; do sleep 30; done` in a background loop. A missing `exit` means still running or interrupted, not success. A zero exit is not proof the task worked: read the report and the diff.
- **Inspect** with `"$REX" capture -b "$block" --trim --unwrap`; bounded `"$REX" wait --for 10m "$block"` for finite jobs. A wait timeout is not proof of exit or failure.
- Keep panes open for the owner to inspect. Interrupt only the supervisor's own runaway worker, by exact block id.
- Workers use codemode (`--tools +codemode`) to batch independent reads and filter large output. Pi `--print` writes its reply only at the end, so `stdout.txt` stays empty while it works.

### 10.3 Phases and workers

| Phase | Worker id | Objective | Files it OWNS (disjoint) | Inputs | Acceptance criteria | Report | Depends on |
|---|---|---|---|---|---|---|---|
| P0 research | `w1`, `w2`, `w3` | Restaurant bot inventory; architecture review; third report. **Done.** | none (read-only) | repo | reports exist | `rdemo/w1/report.md`, `w2/report.md`, `w3` report | none |
| P1 engine | `rd-p1-engine` | Behaviour-preserving extraction: `engine.py`, `common.py`, `registry.py`, `rider/` adapter, generic `runs.py` keys, `cli.py` adapter registry (rider only), fake-DB contract in `tests/ordelo_surveys/conftest.py`, an empty-Router stub `restaurant/__init__.py` + `restaurant/router.py` with `build_demo_router()`. **Add** fake-adapter engine tests in `test_engine.py`; move no rider test. Fix the `parent.parent` / `parents[3]` paths. | `ordelo_surveys/demo/**` (except `restaurant/` after hand-over), `ordelo_surveys/cli.py`, `tests/ordelo_surveys/demo/**`, `tests/ordelo_surveys/conftest.py`, the one import line in `channels/telegram/rider/router.py` | rider demo code and tests; section 5.1 | Rider assertions unchanged and no rider test moved; every patch-target edit listed; `pytest tests/ordelo_surveys` green; `ruff` clean; `--dry-run` of the rider file is byte-identical to the supervisor's saved capture (`<scratchpad>/rdemo/restaurant-build/rider-dryrun-before.txt`, taken before P1 starts); the stale-path `rg` of section 5.1 finds nothing; no behaviour change | `rd-p1-engine/report.md` | none |
| Gate | supervisor | Before P1: save the rider `--dry-run` output. After P1: read the whole diff, run the full gate, diff the rider dry-run against the capture, re-run rider live rows L1-L4b (section 9, L6). Keep the owner's uncommitted `notebooks/telegram/tgram_setup_bot.py` change out of commit 1 (no worker owns it). **Owner commits (commit 1).** | none | P1 report | green gate | supervisor notes | P1 |
| P2a SQL | `rd-p2a-sql` | Section 6: `t_demo_identity`, run RPC changes, step vocabulary, new guard file, headers, SQL tests, admin fixture. Run SQL formatter, sqlfluff, `build_guide.py`. **Does not apply to live.** | `ordelo_datamodels/telegram/t_surveys.sql`, `ordelo_datamodels/restaurant_admin/t_admin_awaiting_order.sql`, `ordelo_datamodels/{catalog.json,ordelo-database-guide.md,ordelo-database-guide.html,guide_content.json}` (generated), `tests/sql/test_t_survey_runs_sql.py`, `tests/sql/test_t_admin_awaiting_order_sql.py`, `tests/sql/minimal_schema.sql` | section 6; `tests/ordelo_surveys/conftest.py` contract (read-only) | SQL tests green on the scratch Postgres (every `result` value); `test_datamodels_standard.py` green; rider results and keys unchanged | `rd-p2a-sql/report.md` | P1 |
| P2b adapter | `rd-p2b-restaurant` | Section 4 and 5.2: JSON, validator, builders (lazy), render with `OrderAction`→`DemoTap` translation, guard wrapper, adapter and `build_demo_router()`, registry and CLI entries for `rest_admin`, restaurant tests. | `ordelo_surveys/demo/restaurant/**`, `ordelo_surveys/surveys/restaurant-demo-v1.json`, `ordelo_surveys/demo/registry.py`, `ordelo_surveys/cli.py` (after P1 hand-over), `tests/ordelo_surveys/demo/restaurant/**` | sections 3-5, 7; real `Card`/`Receipt` code | The "no `ord:` callback" test, render equality, router-through-dispatcher, guard, definition, drift and CLI tests green with `FakeRunDb` and a fake guard; dry-run prints every bubble | `rd-p2b-restaurant/report.md` | P1 |
| P2c wiring | `rd-p2c-wiring` | Mount the router before the fallback; `/demo` in `commands.py` after `manage`; check `menu.py`; `/help`; link hint after `linked`/`relinked`; `DemoTap` docstring; update list-reading tests; inbox tests unchanged. | `channels/telegram/rest_admin/{router,commands,menu}.py`, `channels/telegram/callbacks.py` (docstring only), `tests/channels/telegram/test_rest_admin_router.py`, `test_rest_admin_manage.py`, `test_rest_admin_pauses.py`, new `tests/channels/telegram/test_rest_admin_demo_wiring.py` | section 5.2 (mounting, commands, link hint); the P1 stub | Wiring tests green; `/sysadmin` still fourth; ops-only menu unchanged; `test_inbox.py` and `test_bots.py` green | `rd-p2c-wiring/report.md` | P1 (integration run waits for P2b's router) |
| P3 docs | `rd-p3-docs` | `GLOSSARY.md` (generalise "Guided demo", "Demo run"; keep the Avoid lists), `docs/telegram-surveys.md` section 10 (restaurant demo, engine, new RPCs, step vocabulary, CLI), `docs/telegram-layer.md` and `.html` (rows, change-log), a new ADR (next free number, after 0020: guided demos share one engine with per-bot adapters; points at ADR 0011 Amendment 4 for `process_once`), `.claude/skills/rider-survey/SKILL.md` (restaurant demo report), `AGENTS.md`/`CLAUDE.md` pointers, `commands.py` docstring text is P2c's | `GLOSSARY.md`, `docs/telegram-surveys.md`, `docs/telegram-layer.md`, `docs/telegram-layer.html`, `docs/adr/00NN-*.md`, `.claude/skills/rider-survey/SKILL.md`, `AGENTS.md`, `CLAUDE.md` | merged P1-P2 reports and diffs | Every doc claim matches the code; links resolve; no "2 minutes" for the restaurant demo | `rd-p3-docs/report.md` | P2a, P2b, P2c |
| P4 review | `rd-p4-standards`, `rd-p4-spec` | **Read-only, in parallel.** Standards review (AGENTS.md SQL standard, repo conventions, style) and spec review (this plan, the 16 decisions, the storyboard). Tools restricted to `read,grep,find,ls,codemode`. | none | full diff, this plan | A list of findings, each with file and line and a severity | `rd-p4-*/report.md` | P3 |
| P4 fix | supervisor, or `rd-p4-fix` | Apply accepted findings. A fix worker owns exactly the files named in its findings. | per finding | P4 reports | Gate green again | `rd-p4-fix/report.md` | P4 |
| P5 live | **supervisor, not workers** | Section 9. Needs owner approvals (SQL apply, servers) and the owner's browser. | none | gate green | L0-L7 | evidence under the scratchpad | P4 |

**P2 workers share one working tree, so a peer's half-written file can fail another's tests.** Each P2 worker's acceptance command covers only the paths it owns (P2a: `tests/sql/test_t_survey_runs_sql.py tests/sql/test_t_admin_awaiting_order_sql.py tests/test_datamodels_standard.py`; P2b: `tests/ordelo_surveys/demo/restaurant`; P2c: its wiring test files, with the P1 stub router). Only the supervisor runs the cross-cutting gate, after every P2 `exit` file exists.

Shared files have **one owner at a time**: `callbacks.py` (P2c, docstring only), `pyproject.toml` (nobody: no new package is needed, `ordelo_surveys` is already listed), `t_surveys.sql` (P2a), `ordelo_surveys/cli.py` (P1, then P2b), `tests/ordelo_surveys/conftest.py` (P1 only; P2b uses it and, if it needs a change, asks the supervisor). If two workers need the same file, the supervisor splits the work or sequences it.

### 10.4 Rules for workers

- **Never** commit, push, deploy, apply SQL to live, send a Telegram or WhatsApp message, call a live API, change a webhook or touch the owner's servers. SQL runs only on the local scratch Postgres.
- No recursive delegation. No secrets in prompts, CLI arguments, Rex environment metadata or logs.
- Edit only the files the brief says they own. Anything else goes in the report as a request.
- Use codemode for independent reads, searches and aggregation; sequence dependent operations.
- Python commands follow the [local testing runbook](../docs/local-testing-runbook.md): activate the venv, `export PYTHONPATH="$PWD"`.
- The report states: status (done / partial / blocked), conclusions, files with line references, changes, the exact test commands and results, and open blockers.

### 10.5 What the supervisor does

- Writes each brief (skeleton below), launches, tracks, waits on `exit`.
- **Reads every diff** before accepting a phase (`git diff` and `git status`, read-only), and reads each report. Does not trust a worker's "tests pass".
- **Runs the integration checks itself, and only after every worker of the phase has an `exit` file**: the full `pytest` set from section 8, `ruff check`, the SQL tests, the SQL formatter check and the datamodels standard test.
- Resolves conflicts, decides open questions with the owner, and keeps one consolidated status for the owner.
- Does P5 itself. Asks the owner before: creating the branch, applying SQL, restarting anything, tapping in Telegram.
- **Retry policy.** A missing `exit` file is not a failure: capture the pane, check the process and the run directory, and read partial output first. Never launch a second worker on the same task while the first may be active (check the block id). On a real failure, inspect `stderr.txt`, fix the brief, and re-run with the **same** task id and `--session-id` so work resumes, a new attempt number in `run_dir`. Never use `--continue` (it picks the most recent session in a directory with concurrent workers). Do not open the same live session twice.

### 10.6 Worker brief skeleton

```markdown
# <task_id>: <one-line objective>

## Context
You work in /Users/basavaraj/bloop/OrdeloAgent on branch feature/restaurant-demo. Read AGENTS.md, CLAUDE.md and
plans/telegram-restaurant-demo-plan.md (sections <n>, <n>) first. Prepare the shell as in docs/local-testing-runbook.md.

## Objective
<what to build or review, in two or three sentences>

## You OWN (edit only these)
- <file or glob>

## You must NOT
- touch any other file (put requests in the report); commit, push, deploy, apply SQL to live, send any message;
- delegate to another agent; put secrets in files or output.

## Inputs
- <reports, files, contracts to read>

## Acceptance criteria
1. <testable item>
2. <command and expected result>

## Method
Use codemode for independent reads and searches. Verify every file:line you cite by opening the file.

## Report
Write <scratchpad>/rdemo/restaurant-build/<task_id>/report.md: status (done/partial/blocked), conclusions, files with
line references, what changed, the exact test commands and results, remaining blockers. Plain British English, short sentences.
```

## 11. Rollout and go-live order

1. Offline gate green and both dry-runs read; the owner approves the wording (section 3 and 4).
2. **Apply the SQL to live (owner approval)**: `t_surveys.sql` first (adds `t_demo_identity`, replaces four functions and `t_survey_run_advance`), then `t_admin_awaiting_order.sql`. Check the objects exist and `anon` cannot execute. Run `python scripts/datamodels/drift_check.py` when it can run. The SQL goes first: the rider demo keeps working with the new SQL, but the restaurant code needs it, and without `t_admin_awaiting_order` the guard fails closed ("Sorry, something went wrong").
3. **Deploy the code** to the server the rest-admin webhook points at. The rider demo ships with it (engine extraction), so L6 must have passed.
4. **Republish the command menus (owner):** run `notebooks/telegram/tgram_setup_bot.py` with `BOT_KEY = "rest_admin"` (cell that calls `set_my_commands`), so `/demo` shows in the `/` menu.
5. **Per-chat menu rollout (owner):** admins who are also overwatch members have a per-chat override (`BotCommandScopeChat`, built from `ADMIN_AND_OPS_COMMANDS`). The rollout cell mentioned in `rest_admin/menu.py` re-syncs every linked chat, or each chat resyncs on `/start`, link, `/help`, `/whoami`, `/manage` or `/sysadmin`. `/demo` works when typed without any menu.
6. **Tell existing admins** through the owner's usual channel. There is no invite or send tool, by decision.
7. Read the report (`--report`) after a few days; follow up with admins whose latest answer is "Not quite yet" (the ops alert has already named them).

## 12. Risks, gotchas and open questions

**Risks and gotchas**
- **Engine extraction touches live-verified rider code.** The 746-line rider router test is the safety net; Telegram-visible ordering (👍 reaction, edit-then-send) is only partly asserted, so L6 is mandatory. Commit 1 stands alone and can be reverted alone.
- **`t_survey_run_advance` step list is rider-only** (section 4, section 6 item 3). Without the relaxation the restaurant demo fails with `bad_step` at its first tap after Accept.
- **Config import.** The real card and receipt models need config. Lazy imports in `builders.py`; tests rely on the global fake `aws_setting`; dry-run uses `offline_config()` or needs the prepared shell.
- **`OrderAction` leaks.** The rich receipt embeds `ord:` buttons (badge `st`, Ready, `adj`). The translation and the recursive "no `ord:`" test are the safety net. A leaked `st` tap would redraw a non-existent order as "no longer available"; a leaked `rdy` would message a real rider.
- **Never write `t_sent_messages`** (section 5.2).
- **Rich send swallows errors.** `TelegramIO.send` returns `None`; the adapter must turn that into a failure.
- **Viewer/Actor phone mismatch** hides the time buttons (section 5.2).
- **`commands.py` positional slice** can move `/sysadmin` (section 5.2).
- **Fallback ordering:** the demo router must be included before `last`.
- **Guard race.** A real order can arrive between the guard check and the next bubble. The banner on every bubble and distinct `dm1`/`ord` callbacks mitigate it. The guard is a courtesy, not a lock.
- **Guard window.** Too short lets a real undecided order through; too long lets a stale row block `/demo`. 60 minutes is a proposal.
- **Time buttons depend on "ordered at".** `PICKUP_MINUTES` offsets from `ordered_at`, so the run stores `ordered_ts` and every bubble shows the same times.
- **Phone is personal data.** `restaurant_admin.phone` is the `recipient_ref`. The CLI masks it; the ops alert uses `mask()`; no demo text contains it.
- **Delivered notice has no real builder.** One copied line, pinned by a drift test.
- **The menu is separate from the code.** `/demo` works when typed; the `/` menu needs the owner's republish.
- **Multi-restaurant admins** get one run on the dummy restaurant, never one of theirs.
- **Wording copies.** The banners and recap text are JSON; a wording change needs a deploy, not a database change.

**Open questions (genuinely open)**
1. **Guard window:** 60 minutes proposed. Confirm, or name another value.
2. **Receipt after Delivered:** the plan refreshes the receipt to `done` ("✅ Delivered h:mm AM") after the notice, as the real flow does. Keep it, or leave the receipt at "Picked up"?
3. **Decline pop-up:** the draft adds "and any payment is cancelled" to the owner's words, because a real decline cancels the payment. Approve the final sentence.
4. **Intro bubble:** the plan keeps an intro with `[▶️ Start demo]`, as the rider demo has. Drop it if the owner wants the order card straight away.
5. **Ops alert wording** (section 5.2) and the `live_order` refusal and pop-up texts are drafts.
6. **`--dry-run` without secrets:** `offline_config()` or a prepared shell. Decided by the P2b worker after a try, then confirmed by the owner.
7. **ADR:** the plan adds one (a hard-to-reverse structural choice with a real trade-off). Confirm the owner wants it.
8. **Receipt badge tap:** the badge stays tappable and answers "In a real order, tapping the status refreshes it." Alternative: make it inert.
9. **Guard failure:** if the guard check itself fails, the plan refuses (fails closed). Alternative: let the demo run.
10. **Two small shared modules** (`common.py`, `registry.py`) beyond the agreed layout.
