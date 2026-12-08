# Telegram rider "Cancel job" on a live job card

**Date:** 2026-12-08
**Status:** Plan - not started
**Branch at planning time:** feature/ordelo-wa-chat-agent, commit 2ac5d87. Every path:line below was checked against that commit (audit: 197 line cites + 17 test names, 2 fixed). Another session is editing `watomation/fapp_ordelo_agent.py`, `docs/to-do.md` and `tests/sql/conftest.py` in the same checkout, so line numbers there can drift; the plan names the symbol as well.

**Goal.** The owner's words: on the Telegram rider bot (@ByteloopRidersBot), the rider's job message changes as events happen. A
"Cancel job" option stays on it until pickup, so the rider can come back and cancel. After a cancel the rider is asked for a reason.
The dispatch moves to other riders straight away, whether or not a reason is given. WhatsApp already lets a rider cancel by tapping
Decline again on the original offer, because WhatsApp cannot edit messages and the buttons stay. On Telegram the offer is edited to
"✅ The job is yours · <order>" with its buttons removed (D49), so today there is no button to cancel with.

Sources (scratchpad, not in the repo): decisions.md (owner, final), rulings.md (coordinator, binding), section-A/B/C, review-A/B/C,
report-A/B/B2/C. This file is the single reconciled plan. Where the sections disagreed, the rulings (R1-R22) decide.

> **Change 2026-12-08 after live test.** The reason buttons on the original card were out of sight (the card is scrolled far up). Owner decision: do not tell the rider the job has gone to other riders. After a confirmed cancel the card is redrawn to "🚫 You cancelled this job" with NO buttons, and ONE new last message (`RiderMessenger.ask_cancel_reason`) asks "Why did you cancel *ORDER*? Tap one:" with the reason buttons (WhatsApp: the list). A reason tap edits that message to "Thanks, noted: <label>" without buttons (Telegram); an expired tap strips them. `CANCELLED_TEXT` and the `reasons` parameter of `job_card_view` / `redraw` are removed. Where this plan says otherwise (D8, D6, §3.3 cancelled row, §4.3, §5.4), this note wins.

## 1. Decisions

| # | Decision | Decided by |
|---|---|---|
| D1 | Cancel lives on the JOB CARD (the delivery-instructions message, whose ref is graph state `reply_to_msg_id`). The edited offer "✅ The job is yours" stays a plain receipt, unchanged. | owner |
| D2 | The job card is redrawn IN PLACE on Telegram at each phase, keeping the delivery details: assigned, confirm, picked_up, cancelled, reason_given, delivered (table in §3.3). | owner |
| D3 | A Cancel tap is forced into the agent without the LLM. The confirm step happens INSIDE the card (keyboard swap). No restores the buttons. Yes runs `cancel_delivery_before_pickup` and the RPC `dispatch_cancel_before_pickup`, so the order goes back to other riders at once. Only a tap confirms (X5 kept). A typed "cancel" also confirms inside the card. | owner |
| D4 | The reason is chosen from fixed buttons, never free text. The list lives in `ordelo_config` key `RIDER_CANCEL_REASONS` (JSON object code → label). Callback data carries only the code. | owner |
| D5 | The agent thread CLOSES right after a successful cancel; there is no awaiting-reason step. A reason tap does not use the agent: a new server-only RPC `rider_cancel_reason_set` writes `delivery_dispatch.reason_for_decline`. There is no timer. | owner |
| D6 | WhatsApp gets the same reason step: an interactive list message with the same codes, and its thread also closes right after the cancel. The WhatsApp entry (Decline re-tap on the offer) and its separate confirm message stay. Other job-card phases are no-ops on WhatsApp. | owner |
| D7a | Race: `dispatch_cancel_before_pickup` checks the status inside its UPDATE. The pickup path (`verify_restaurant_confirmation_code`) is conditional on 'assigned'. The live SQL apply is an owner gate. | owner |
| D7b | Typed text while a confirm is pending: drop the pending token, restore the card's normal keyboard, and route the text to the agent as usual (a pickup code still works). | owner |
| D7c | A WhatsApp Decline re-tap forces the `request_cancel_confirmation` tool call, with no system_msg hint to the LLM. | owner |
| D7d | Overwatch alert (`channels/telegram/ops_alerts.alert_ops`) on every pre-pickup cancel, and a reason follow-up line when a reason is recorded. | owner |
| D8 | Texts: after a cancel see Change 2026-12-08 below (originally "Job cancelled, it has gone to other riders."; never "Delivery job completed ✅"); after a reason "Thanks, noted." | owner |
| D9 | Design: two new deep modules. The job card is a pure view behind one port method. Cancel reasons are an SQL RPC file plus one Python wrapper module. | owner |
| D10 | Deliverable: this file. | owner |
| Default | Reason list: vehicle "Vehicle problem", far "Too far / wrong area", personal "Personal emergency", restaurant "Restaurant delay", other "Something else". | owner (D4) |
| Default | `reason_for_decline` stores the LABEL the rider saw. The view shows the stored text as is, so legacy free-text reasons display the same way (R6). | coordinator default |
| Default | The cancel tool sends a REAL message (`say`) with the D8 text, so the phone buzzes. Card edits are silent (`ordelo/rider_messaging/telegram.py:13`) (R3). | coordinator default |
| Default | Telegram reason tap: toast "Thanks, noted." plus a silent card redraw to reason_given. WhatsApp: text "Thanks, noted." ALREADY_SET also redraws. The overwatch follow-up goes out on RECORDED only (R22). | coordinator default |
| R13 | `rider_thread_open` stamps 'not given (next job started)' only on dispatches whose thread it closes itself (`ordelo_datamodels/agent_threads/rider_threads.sql:158-185`: the close CTE :158-175, the stamp UPDATE with `thread_id = ANY (v_closed)` :176-185). With the thread closed at cancel, that stamp never fires. Ruling: do not change rider_threads.sql. NULL now means "not given". The RPC may still overwrite legacy 'not given%' values. | coordinator (open point O1) |
| R19 | D3 refinement: the separate confirm message (`messenger.confirm_cancel`) is used when the card ref is not a Telegram ref of this chat AND when the in-card edit fails (card deleted). | coordinator (owner may veto, O4) |
| R20 | Picked-up keyboard = Dropoff Location + Contact Customer (Pickup dropped). `notify_pickup_time_adjusted` also redraws the card. | coordinator (owner may veto, O5) |

## 2. Today

### 2a. The Telegram offer message, from first send to the end of the job (report-A)
Storage: `delivery_dispatch.channel_msg_ref text` holds a WhatsApp wamid or `tg:<tcid>:<message_id>`
(`ordelo_datamodels/dispatch/delivery_dispatch.sql:207`). `tg_ref` and `parse_tg_ref` live in `ordelo/rider_messaging/models.py:60-72`.

| # | Event / code | What happens to the offer message | Text / buttons after |
|---|---|---|---|
| 1 | INSERT delivery_dispatch → `/delivery-hooks/delivery-dispatch` → `wa_send_delivery_dispatch_request_to_rider` (`watomation/routers/delivery_hooks.py:447-501, 321-354`) | send through `offer_job`; `record_offer_ref` stores the ref only if empty (`ordelo/dispatch_actions.py:153-159`) | offer + ✅ Accept / ❌ Decline (`ro1:<id>:a\|d`, `channels/telegram/keyboards.py:73-79`) |
| 2 | Reminder: `/rider-hooks/offer-alerts` → `offer_reminders.remind` (`watomation/routers/rider_offer_alerts.py:46-60`; `ordelo/offer_reminders.py:107-135`) | send a new copy with "⏰ Still open · reminder n of N"; `rider_offer_reminder_sent` moves the ref under FOR UPDATE (`rider_offer_alert.sql:302-331`); delete the old copy; redraw if closed meanwhile | new copy, or closed text |
| 3 | Rider taps ro1 → `_handle_offer_tap` → `respond_to_offer` (`channels/telegram/rider/jobs.py:91-122`; `ordelo/dispatch_actions.py:82-150`) | edit the tapped message per `OFFER_EDIT` (`jobs.py:46-53`); `cancel_own_job` and `ignored` do not edit | closed text, no buttons |
| 4 | Assignment → `/delivery-inflight-graph-init` → `close_open_offers(order, "taken", winner_dispatch_id=...)` (`delivery_hooks.py:628-636`; `dispatch_actions.py:162-200`) | winner edited to "✅ The job is yours"; unanswered Telegram offers to "❌ Taken…" | winner: **no buttons** (the gap) |
| 5 | Accepted-but-lost → `/notify-missed-dispatches` (`delivery_hooks.py:504-517, 678-748`) | Telegram: edit to 'taken'; WhatsApp: the missed text | "❌ Taken…" |
| 6 | Order timed out → `/delivery-timedout` (`delivery_hooks.py:884-890`) | `close_open_offers(order, "expired", statuses=("unassigned","accepted"))` | "⌛ Offer expired" |

After step 4 nothing edits the offer again. The job card ("🌟 ORDER 🌟" with Pickup Location / Dropoff Location / Contact Customer,
`rj1:<id>:pk\|dr\|cc`) is sent once by `_send_delivery_instructions` (`ordelo/agent_app_handlers.py:405-459`, send at :448) and is never
edited. Its ref becomes `reply_to_msg_id` (`ordelo/agents/rider_agent.py:716-729`), the only writer of that field. Every later event
sends a NEW message: Ready, a pickup-time change, pickup alerts, pickup and delivery codes, close, and goodbye.

### 2b. WhatsApp cancel today, hop by hop (report-B §1)
1. The offer has Accept/Decline with the JSON payload `/dispatchResponse` (`ordelo/rider_messaging/whatsapp.py:123-146`). The buttons stay for good.
2. A tap goes to `dispatch_response` (`watomation/on_callback_wa_handler.py:117-137`), then `respond_to_offer`.
3. A decline of the rider's own assigned dispatch runs `run_rider_agent_w_custom_msg(system_msg="call tool request_cancel_confirmation …", human_msg="I need to cancel order X before pickup.")` (`dispatch_actions.py:101-106` and the "touch" path :112-130).
   **The LLM decides**; nothing forces the tool.
4. `request_cancel_confirmation` (`rider_agent.py:949-965`) calls `job_exit.verdict_for` (`ordelo/job_exit.py:19-26, 44-51`). For 'assigned'
   it calls `_ask_cancel_confirmation` (:941-946): an 8-hex token and a separate Yes/No message (`whatsapp.py:111-121`).
5. The tap goes to `rider_cancel_confirm` (`on_callback_wa_handler.py:174-183`, registered by the `IS_CANCEL_CONFIRM` `CallbackButtonHandler` in `watomation/fapp_ordelo_agent.py`, :247 at 2ac5d87) with `cancel_tap=True`.
   `agent_node` checks regex + token + flag (`rider_agent.py:1411-1422`). Yes synthesises `cancel_delivery_before_pickup`.
6. `cancel_delivery_before_pickup` (:968-1053) calls the RPC, then `sync_rider_menu`, sets `awaiting_cancel_reason=True`, and asks for a free-text reason (:1030-1046).
7. The rider's next text of any kind becomes `terminate_delivery_job(reason_for_decline=<text>)` (:1433-1447). It writes the reason with the sync
   client outside `to_thread` (:1321-1330), closes the thread (:1333), and says "Delivery job completed ✅" (:1335).

### 2c. Telegram today: typed cancel only (report-C §2)
- Text goes through `on_text` → `_queue_agent_text` → `run_rider_agent` (`jobs.py:236-272`). The prompt tells the LLM to call
  `request_cancel_confirmation` (`ordelo/agents/rider_agent_prompt.md:25,48`). The tool is bound at `rider_agent.py:1359-1381`.
- The confirm is a new message with rc1 buttons (`telegram.py:103-105`; `channels/telegram/keyboards.py:93-100`). A tap strips them (`jobs.py:182-186`).
- **Pending-token hijack.** While a token is pending, ANY typed text is forced back into `request_cancel_confirmation` (`rider_agent.py:1423-1425`).
- **There is no Telegram button.** The assigned offer has no buttons after step 4 (D49), and the job card has only pk/dr/cc (`channels/telegram/keyboards.py:82-90`).
  The deferral was deliberate in commit b958929 (plan "rider-agent-exit-guards", section 9: "A Cancel button on the job card (cancel
  stays a typed request)"). It is still open in `docs/to-do.md:108`.

### 2d. What nothing closes (report-B2)
- `job_close_thread()` has no pg_cron job and no Python caller. Its header at `ordelo_datamodels/agent_threads/job_close_thread.sql:19-23` overstates this.
- `jobTerminateStaleActiveThreadsNew` joins on `rest_ref = 'ORDELO'`. There is no such restaurant row, so it never selects rider threads.
- An abandoned free-text reason thread stays open until the rider's next text (which becomes the "reason") or the next assignment.
  ADR 0012 Amendment 1 (`docs/adr/0012-rider-threads-follow-dispatch-assignments.md:170-175`) claims a stale close that is not live.
- `dispatch_cancel_before_pickup` (`dispatch_cancel_before_pickup.sql:60-110`) checks the status and updates it in separate statements, so it races a pickup.
  It deletes every other dispatch row of the order (:90-92). It keeps the cancelling row 'declined', so that rider is never re-offered the order.

## 3. Target design

### 3.1 Two deep modules, one port method
**Job card module.**
- *Interface:* `rider_job_card.redraw(messenger, ref, dispatch_id, ...)`. Callers say which job and which message; they never say what to draw.
- *Depth:* behind that one call sit the DB reads, deriving the phase from the dispatch status, the confirm overlay, the reason list,
  the pure view, and the per-channel rendering and error handling.
- *Seam:* the `RiderMessenger` port method `update_job_card`, with three adapters (Telegram edits in place; WhatsApp sends the reason
  list or does nothing; the fake records).
- *Locality:* every card text and button is composed in `ordelo/rider_messaging/job_card.py` (pure). This is the same rule as
  `Receipt.view` in `channels/telegram/rest_admin/receipts/model.py:1-4`.
- *Leverage:* six agent tools, the restoreCard node, and the Telegram reason handler all use one call.

**Cancel reasons module.**
- *Interface:* `cancel_reasons.reasons()` and `cancel_reasons.record(dispatch_id, rider_id, code)`.
- *Depth:* the rules live in the SQL RPC: which codes exist, who may set a reason, overwrite rules, and a row lock.
- *Seam:* `CancelReasonStore`, a Protocol (production: Supabase RPCs over `client_ordelo_service`; tests: `FakeCancelReasonDb`).
- *Locality:* `ordelo_datamodels/dispatch/rider_cancel_reason.sql` is the one place that describes the feature in the database.
- *Leverage:* the Telegram rr1 handler, the WhatsApp list handler, and the job card's reason buttons share it.

**Why these seams (deletion test).**
- Delete `rider_job_card.redraw`: six call sites would each repeat "read dispatch, read summary, pick phase, build view, edit, handle
  'not modified'". Delete `job_card.py`: card text would spread over the agent tools, the handlers and two adapters, and the
  WhatsApp golden text could drift. Both modules earn their keep.
- Delete `cancel_reasons.py`: two channel handlers would each call two RPCs and map six results, and the D7d alert would be duplicated.
- One thing does not get a seam: the phase is NOT passed in by callers (apart from the confirm overlay). It is derived from
  `delivery_dispatch.status` at redraw time. So a late redraw always shows the true state, and a restore after a refused cancel lands
  on assigned or picked_up by itself.

**Where redraw text comes from: the DB, read again at each redraw.**
- A graph-state snapshot would not exist for the reason tap, which comes after the thread closed. It would also go stale after a
  pickup-time change.
- `query.message.html_text` exists only inside callbacks, and editing parsed HTML is fragile.
- The DB reads are the same two that `_send_delivery_instructions` already makes: `delivery_dispatch` (status, status_update_dtts, rider_payout,
  distance, reason_for_decline; the row is kept as 'declined' after a cancel, `dispatch_cancel_before_pickup.sql:78-84`) and
  `delivery_summary` (pickup_time, rest_name, rest_address). They run in `asyncio.to_thread`, about 5 redraws per job.

### 3.2 Sequence: Cancel tap to a recorded reason (Telegram)
```text
Rider            Telegram bot (jobs.py)          agent (rider_agent.py)                 DB / RPC                      Overwatch
  | tap 🚫 Cancel job (rj1:<d>:cx)                   |                                       |                              |
  |------------------>| _job_actor ok; answer;      |                                       |                              |
  |                   | spawn run(..., cancel_request=True)                                  |                              |
  |                   |---------------------------->| agent_node: forced request_cancel_confirmation (no LLM)              |
  |                   |                             | verdict_for(d) == ASK_CONFIRM -------->| status 'assigned'             |
  |                   |                             | token; redraw(confirm_token) -> card keyboard [Yes][No]              |
  | card: "Cancel this job? ..." [Yes, cancel job][No, keep it]                         |                              |
  | tap Yes (rc1:<d>:<token>:y)                     |                                       |                              |
  |------------------>| strip card keyboard; spawn run(..., cancel_tap=True)               |                              |
  |                   |---------------------------->| token ok -> cancel_delivery_before_pickup                            |
  |                   |                             | RPC dispatch_cancel_before_pickup ----->| UPDATE ... WHERE status='assigned'
  |                   |                             |                                       | order 'unassigned', re-dispatch
  |                   |                             | _close_own_thread ---------------------->| thread.is_active = false      |
  |                   |                             | sync_rider_menu; job_exit.report_cancel ------------------------------>| 🚫 line
  | "Job cancelled, it has gone to other riders." <-- say(CANCELLED_TEXT) (real message, buzzes)                     |
  | card: "🚫 You cancelled this job" + reason buttons <-- redraw(resend=True)                                       |
  | tap "Vehicle problem" (rr1:<d>:vehicle)          |                                       |                              |
  |------------------>| process_once; rider_id from tuid                                     |                              |
  |                   | cancel_reasons.record(d, rider_id, "vehicle") ---------------------->| rider_cancel_reason_set: lock row,
  |                   |                                                                     | checks, store label -> recorded
  |                   |                                       record() alert ------------------------------------------------>| 📝 reason line
  | toast "Thanks, noted."; card "🚫 You cancelled · Vehicle problem" <-- redraw(...) (silent edit)                  |
```

### 3.3 Phases (`JobCardPhase = Literal["assigned", "confirm", "picked_up", "cancelled", "reason_given", "delivered"]`)
| phase | from | status line (top) | rest of text | buttons (rows) |
|---|---|---|---|---|
| assigned | dispatch 'assigned' | none | today's body, byte-identical (`agent_app_handlers.py:434-447`) | [Pickup Location][Dropoff Location] / [Contact Customer] / [🚫 Cancel job] (Cancel only when `show_cancel`, §9 S4/S5) |
| confirm | 'assigned' + a pending token | "*Cancel this job? It will go to other riders.*" | today's body | [Yes, cancel job][No, keep it] (`models.py:31-32`; rc1, styles danger/success) |
| picked_up | dispatch 'pickedup' | "*📦 Picked up HH:MM*" (status_at, see R15) | details block, without the "after pickup" code line | [Dropoff Location][Contact Customer] (R20) |
| cancelled | 'declined' and no real reason | "*🚫 You cancelled this job*" then "Why? Tap one:" | details block | one row per reason (rr1), in config order |
| reason_given | 'declined' and a real reason | "*🚫 You cancelled · <stored reason text>*" | details block | none |
| delivered | dispatch 'completed' | "*✅ Delivered HH:MM*" (`now` passed by the customer-code tool) | details block | none |

- The "details block" is the pickup time, restaurant, earning and distance lines. The greeting and the two 🔑 code lines appear only in assigned and confirm.
- A "real reason" is a non-empty `reason_for_decline` that does not start with "not given". The stored label is shown as is (R6).
- WhatsApp: the assigned card is sent once, verbatim as today (max 3 reply buttons, so there is no Cancel). Only cancelled with `resend=True` sends
  something (the reason list, R9). Every other phase is a no-op.
- **R15.** `status_update_dtts` is `timestamp without time zone` (`delivery_dispatch.sql:200`) with mixed writers: aware UTC at `rider_agent.py:872`,
  CURRENT_TIMESTAMP in SQL, and naive local `datetime.now()` at `dispatch_actions.py:115,133`. The view treats it as naive UTC before
  `fmt_uk_time`. A BST test is required (12:30Z shows 13:30 in July).

## 4. Job card changes (section A, reconciled)

### 4.1 New: `ordelo/rider_messaging/job_card.py` (pure: no I/O, no aiogram, no pywa)
```python
JobCardPhase = Literal["assigned", "confirm", "picked_up", "cancelled", "reason_given", "delivered"]
JobCardAction = Literal["pk", "dr", "cc", "cx", "cy", "cn", "rr"]   # cy/cn = confirm yes/no, rr = reason

@dataclass(frozen=True)
class JobCardDetails:
    dispatch_id: int
    order_number: str
    dispatch_status: str            # delivery_dispatch.status
    status_at: datetime | None      # delivery_dispatch.status_update_dtts, naive UTC (R15); the PICKUP stamp
                                    # (rider_agent.py:872); dispatch_complete_func does not set it
    pickup_time: Any                # delivery_summary.pickup_time (fmt_uk_time accepts it, as agent_app_handlers.py:432)
    rest_name: str
    rest_address: str
    rider_payout: Any
    distance: Any
    reason_for_decline: str | None = None
    rider_name: str | None = None   # only the agent knows it (state); greeting line only

@dataclass(frozen=True)
class JobCardButton:
    action: JobCardAction
    title: str
    value: str = ""                 # cy/cn: the 8-hex token; rr: the reason code

@dataclass(frozen=True)
class JobCardView:
    dispatch_id: int
    phase: JobCardPhase
    header: str                     # "🌟 <order> 🌟", unchanged
    text: str                       # WhatsApp-style body (*bold*), status line first when there is one
    rows: tuple[tuple[JobCardButton, ...], ...]

def phase_of(d: JobCardDetails) -> JobCardPhase
    # assigned -> assigned, pickedup -> picked_up, completed -> delivered,
    # declined + real reason -> reason_given, declined otherwise -> cancelled
def job_card_view(d: JobCardDetails, phase: JobCardPhase | None = None, *, token: str | None = None,
                  reasons: Sequence[CancelReason] = (), now: datetime | None = None,
                  show_cancel: bool = False) -> JobCardView
    # show_cancel defaults to False in S4 (Cancel hidden, R14) and to True from S5
```
`CancelReason` is imported from `ordelo/cancel_reasons.py` (§5.3). The golden rule: phase assigned produces today's `body_text` byte for byte.

### 4.2 New: `ordelo/rider_job_card.py` (I/O; the one redraw entry point, R3)
```python
async def load_details(dispatch_id: int, *, rider_name: str | None = None) -> JobCardDetails | None
    # 2 REST reads (delivery_dispatch, delivery_summary) in asyncio.to_thread
async def redraw(messenger: RiderMessenger, ref: MsgRef | None, dispatch_id: int, *, rider_name: str | None = None,
                 confirm_token: str | None = None, resend: bool = False, now: datetime | None = None) -> MsgRef | None
```
- Flow: `load_details`, then the phase: `"confirm"` if `confirm_token` is set and the status is 'assigned', else `phase_of`.
- For cancelled and reason_given it adds `await cancel_reasons.reasons()`, which never raises.
- Then `job_card_view`, then `messenger.update_job_card(ref, view, resend=resend)`.
- It never raises: it logs and returns None. A card must never block a pickup, a completion or a cancel.

### 4.3 Port and adapters (R1)
```python
async def job_card(self, view: JobCardView) -> MsgRef                      # CHANGED signature (was header, text, dispatch_id)
async def update_job_card(self, ref: MsgRef | None, view: JobCardView, *, resend: bool = False) -> MsgRef | None
    """Show this phase of the job card. Returns the ref of the message now showing it, or None when this channel cannot show
    it here (the caller decides the fallback)."""
```
| file:line (current) | today | change | test |
|---|---|---|---|
| `ordelo/rider_messaging/port.py:56-59` | `job_card(header, text, dispatch_id)` | take `view`; add `update_job_card` | protocol check in `tests/ordelo/test_rider_messaging.py` |
| `ordelo/rider_messaging/telegram.py:98-101` | send with `rider_job_card_kb(dispatch_id)` | `send_message("<b>"+header+"</b>\n"+wa_to_html(view.text), reply_markup=rider_job_card_markup(view))` | rename `test_tg_job_card_has_the_three_job_buttons` (:224) → `test_tg_job_card_has_job_buttons` (Cancel shown only with show_cancel) |
| `telegram.py` new, after :125 | n/a | `update_job_card`: ref must be `tg:<this tcid>:<id>`, else return None (as :115-118). Then `edit_message_text(text, reply_markup=markup)`. "message is not modified" → return ref. Other `TelegramBadRequest` (not found / can't be edited) or `TelegramForbiddenError` → if `resend`, `send_message` a fresh card and return its ref, else log and return None. `TelegramRetryAfter` → log, None (10 s session, no sleep inside a tool) | `test_tg_update_job_card_edits_in_place`, `..._not_modified_is_success`, `..._gone_returns_none`, `..._gone_with_resend_sends_new`, `..._foreign_ref_returns_none` |
| `ordelo/rider_messaging/whatsapp.py:87-109` | header, text, three `/riderLocationRequest` buttons | take `view`; send `view.header`/`view.text` with the SAME three buttons (rows ignored; max 3 reply buttons, so no Cancel; the WhatsApp entry stays Decline re-tap, D6) | `test_wa_job_card_matches_the_old_delivery_instructions` (:122) now builds the view; same bytes |
| `whatsapp.py` new | n/a | `update_job_card`: ONLY phase cancelled AND `resend=True` sends the reason list (§5.6); every other call returns None (R9) | `test_wa_update_job_card_sends_the_list_only_on_cancel_with_resend` |
| `ordelo/rider_messaging/fake.py:43-47` | records `job_card(header, text, dispatch_id)` | record `job_card(view=)` and `update_job_card(ref=, view=, resend=)`; return `ref` (or `fake:n` when resend). `fake.card_editable = False` makes it return None | used by rider-agent tests |
| `ordelo/rider_messaging/__init__.py:12-38` | exports | export `JobCardView`, `job_card_view`, `JobCardPhase` | n/a |
| `channels/telegram/rest_admin/order_cards/io.py:30-34` `_GONE_MARKERS`, `_not_modified` | private to order_cards | move to `channels/telegram/replies.py` as `is_not_modified(e)` and `is_gone(e)`; io.py imports them; telegram.py uses them | existing order_cards tests stay green |

### 4.4 Keyboards, callback data, constants
| file:line (current) | today | change | test |
|---|---|---|---|
| `channels/telegram/callbacks.py:78-84` `RiderJobAction(prefix="rj1")` d:int, a: Literal["pk","dr","cc"] | three actions | add `"cx"` (Cancel job); same family, so `_job_actor` authorisation is reused | `test_offer_and_job_card_callbacks_fit_64_bytes` (`tests/channels/telegram/test_rider_jobs.py:122`) extended |
| `callbacks.py:87-91` `RiderCancelConfirm(prefix="rc1")` d, t, a | separate message | unchanged; now also on the card (cy/cn) | same |
| `callbacks.py` new (R5) | n/a | `class RiderCancelReason(CallbackData, prefix="rr1"): d: int; c: str`. c = reason code only (D4), at most 16 chars (`^[a-z][a-z0-9_]{0,15}$`, the RPC is the authority). The docstring says it carries no authority | 64-byte check with a 16-char code |
| `channels/telegram/keyboards.py:82-90` `rider_job_card_kb(dispatch_id)` | 3 buttons | replace with `rider_job_card_markup(view: JobCardView) -> InlineKeyboardMarkup \| None`, the ONLY card keyboard builder (R5). One keyboard row per `view.rows` row: pk/dr/cc/cx → `RiderJobAction`; cy/cn → `RiderCancelConfirm(d, t=value, a="y"/"n")` with style danger/success as :97-98; rr → `RiderCancelReason(d, c=value)`. A button whose packed data exceeds 64 bytes is left out and logged (pattern of `rider_choice_kb` :61-68). No rows → None | `test_job_card_markup_per_phase` (new, test_rider_jobs.py); import change at test_rider_jobs.py:19 |
| `keyboards.py:93-100` `rider_cancel_confirm_kb` | separate confirm | kept for the D3/R19 fallback only | `test_cancel_confirmation_adapters` (`test_rider_messaging.py:386`) |
| `ordelo/rider_messaging/models.py:24-34` | `JOB_CARD_ACTIONS`, `CANCEL_*` | add `JOB_CARD_CANCEL_TITLE = "🚫 Cancel job"`, `CANCEL_CONFIRM_LINE = "Cancel this job? It will go to other riders."`, `CANCEL_REQUEST_TEXT = "I want to cancel this job."`, `CANCELLED_TEXT = "Job cancelled, it has gone to other riders."`, `REASON_THANKS = "Thanks, noted."` | n/a |

Sizes: `rj1:<id>:cx` and `rc1:<id>:<8hex>:y` are under 30 bytes. `rr1:<id>:<16-char code>` is under 35 bytes.

### 4.5 Cancel tap → forced agent path (D3), D7b, and the restoreCard node (R7: section A owns the flag and agent_node)
| file:line (current) | today | change | test |
|---|---|---|---|
| `channels/telegram/rider/jobs.py:155-167` `_handle_job_action` | spawns the agent with the `JOB_CARD_ACTIONS` words | for `a == "cx"`: same `_job_actor` + `answer_quietly`, then spawn `run_rider_agent_w_custom_msg(recipient=rider_id, thread_id=thread.thread_id, human_msg=CANCEL_REQUEST_TEXT, cancel_request=True)`. `process_once` (:129-132) unchanged | `test_cancel_job_tap_forces_a_cancel_request`, `test_cancel_job_redelivery_queues_one_turn`, `test_cancel_job_tap_on_another_riders_job_is_refused` |
| `ordelo/agents/agent_runner.py:195-251` `run_rider_agent(..., *, cancel_tap=False)`, `run_rider_agent_w_custom_msg(..., cancel_tap=False)` | :210 marks `{"cancel_tap": True}` | add `cancel_request: bool = False` to both; :210 builds `additional_kwargs` from both flags. Set only by trusted server code (the cx handler, and the WhatsApp Decline re-tap, §5.6) | `tests/ordelo/agents/test_agent_runner.py`: `test_run_rider_agent_marks_a_cancel_request` |
| `ordelo/agents/rider_agent.py:103-121` `AgentState` | no such field | add `card_note: str \| None`, transient (set by agent_node, cleared by restoreCard). Old checkpoints lack it; `state.get` returns None | below |
| `rider_agent.py:1411-1422` trusted tap | expired → AIMessage; no → "Okay, the job stays with you."; yes → synthesised `cancel_delivery_before_pickup` | expired → `Command(update={"card_note": EXPIRED_NOTE}, goto="restoreCard")`; no → `update={"cancel_confirm_token": None, "cancel_confirmed": False, "card_note": "Okay, the job stays with you."}, goto="restoreCard"`; yes unchanged | `test_agent_node_no_tap_restores_the_card`, `test_agent_node_expired_tap_restores_the_card` |
| `rider_agent.py` new branch before :1423 | n/a | `last.additional_kwargs.get("cancel_request") is True` → synthesise `request_cancel_confirmation(rider_words=str(last.content))` → toolNode (the shape of :1424) | `test_agent_node_cancel_request_forces_the_tool_without_llm`, `test_cancel_request_words_typed_by_rider_still_go_to_llm` |
| `rider_agent.py:1423-1425` (D7b) | pending token + any text → re-ask | pending token + an untrusted HumanMessage → `update={"cancel_confirm_token": None, "card_note": None}, goto="restoreCard"` | `test_typed_text_while_confirm_pending_drops_token_restores_card_and_reaches_llm` (replaces the hijack expectation in `test_cancel_confirmation_requires_trusted_tap` :642) |
| `rider_agent.py:1493-1498` graph | 3 nodes | `builder.add_node("restoreCard", restore_card_node)`; agent_node's return Literal gains "restoreCard" | `test_restore_card_is_a_node_not_an_llm_tool` |
| `rider_agent.py` new `async def restore_card_node(state: AgentState, runtime: Runtime[ContextSchema]) -> Command[Literal["riderAgent", END]]` | n/a | `shown = await rider_job_card.redraw(ctx.messenger, state.get("reply_to_msg_id"), state["dispatch_id"], rider_name=state.get("rider_name"))` (phase from the DB: assigned, or picked_up if a pickup raced in). If there is a note and `shown is None` (WhatsApp, no card): `await ctx.messenger.say(note, reply_to=...)`. Return `Command(update={"card_note": None}, goto=END if note else "riderAgent")`. With no note (D7b) it returns to agent_node: the token is gone and the last message is still the rider's text, so the LLM answers it and a pickup code still reaches `verify_restaurant_confirmation_code` | `test_restore_card_node_says_the_note_only_when_the_card_was_not_redrawn` |

**Why a node and not a tool.**
- A ToolNode-only tool would leave tool calls in the history that the LLM is not bound to, and every later ChatOpenAI call would carry them.
- A tool's AIMessage is also never sent: after toolNode the edge at :1498 returns to agent_node, which ENDs on an AIMessage (:1450).
- A node keeps the history clean and sends its own note. It is invisible to the LLM and to the prompt.

### 4.6 Agent tools that redraw the card (all through `rider_job_card.redraw`, best-effort)
| file:line (current) | today | change | test (`tests/ordelo/agents/test_rider_agent.py`) |
|---|---|---|---|
| `rider_agent.py:941-946` `_ask_cancel_confirmation(state, tool_call_id, ctx)` | new token, `confirm_cancel` message | `token = secrets.token_hex(4)`; `shown = await redraw(ctx.messenger, state.get("reply_to_msg_id"), dispatch_id, confirm_token=token)`; if `shown is None` → `ctx.messenger.confirm_cancel(...)` as today (D3 fallback; R19: also when the edit fails); the token is stored either way | `test_ask_cancel_confirmation_swaps_the_card_keyboard`, `test_ask_cancel_confirmation_falls_back_to_a_separate_message` |
| `rider_agent.py:949-965` `request_cancel_confirmation` | verdict → ask / refuse / text | unchanged; it inherits the in-card confirm and is also reached from the forced branch and from terminate (:1311-1312) | covered above |
| `rider_agent.py:968-1053` `cancel_delivery_before_pickup` | RPC, menu, free-text reason prompt | success order per R3 (§5.4); the last step is `await redraw(..., resend=True)` → cancelled with reason buttons (Telegram edit or resend; WhatsApp list). On EVERY other exit (REFUSE :985-989, UNKNOWN :990-991, not confirmed :992-993, RPC refusal :1015-1021, exception :1048-1053) also `await redraw(...)`: the rc1 handler stripped the card, and the DB phase puts it back to assigned or picked_up | `test_cancel_redraws_the_card_as_cancelled_with_resend`, `test_cancel_refused_by_a_pickup_race_redraws_picked_up` |
| `rider_agent.py:864-925` `verify_restaurant_confirmation_code` | 'pickedup' update, mark, event | after the guarded update succeeds (§5.2), and only then, `await redraw(...)` → picked_up (Cancel gone) | `test_restaurant_code_redraws_the_card_as_picked_up`; the wrong-code path does not redraw |
| `rider_agent.py:1207-1221` `verify_customer_confirmation_code` | complete RPC, menu, close thread | after `dispatch_complete_func` (:1212-1214), before `_close_own_thread`: `await redraw(..., now=datetime.now(timezone.utc))` → delivered | `test_customer_code_redraws_the_card_as_delivered_before_closing` |
| `rider_agent.py:215-260` `notify_pickup_time_adjusted` | `say` | also `await redraw(...)`, so the card shows the new pickup time (R20) | `test_pickup_time_change_redraws_the_card` |
| `rider_agent.py:1245-1287` `end_delivery` | stop-tracking link | no redraw | n/a |
| `rider_agent.py:1293-1348` `terminate_delivery_job` | verdict, close, "completed" text | no redraw; the ASK_CONFIRM path inherits the in-card confirm; §5.4 removes its reason argument | `test_terminate_assigned_sends_confirmation_without_closing` (:670) now asserts `update_job_card` instead of `confirm_cancel` |
| `ordelo/agent_app_handlers.py:405-459` `_send_delivery_instructions` | sync reads (:418-428), builds `body_text`, `job_card(header, body, d)` | `load_details` + `job_card_view(..., "assigned")` + `messenger.job_card(view)`. This also fixes the sync client reads inside an async def (CLAUDE.md rule) | golden test in `tests/ordelo/test_job_card.py` |

### 4.7 rc1 handler, stale cards
| file:line (current) | today | change | test |
|---|---|---|---|
| `jobs.py:175-190` `_handle_cancel_confirm` | strips the tapped message's buttons, spawns the agent | unchanged. It now strips the CARD, which blocks double taps. Every outcome redraws it: no/expired through restoreCard, yes through `cancel_delivery_before_pickup` (any exit). If the agent turn itself crashes, the card stays bare and `spawn` logs it (:67-71); the rider can still type | update `test_cancel_button_is_authorized_and_routed_through_dispatcher` (test_rider_jobs.py:320) |
| `jobs.py:135-152` `_job_actor` | stale or closed thread → EXPIRED toast | also `await _strip_quietly(query)` (new: `edit_reply_markup(None)` on the tapped message, errors logged), for EXPIRED only (rj1 incl. cx, rc1). NOT_YOURS and NOT_LINKED never edit | `test_cancel_job_tap_on_a_closed_job_strips_buttons_and_says_expired` |

- After the thread closes, the only buttons left on a card are rr1 reasons. The §5.5 handler checks them through the RPC and needs no thread.
- Concurrent redraws within one agent turn are serial. The phase is read at redraw time, so the last redraw shows the true state. Two
  overlapping agent turns on one thread is a known risk (`docs/to-do.md` "Two agent turns on one rider thread can overlap"); this change does not make it worse.

## 5. Cancel, reason and safety (section B, reconciled)

### 5.1 New SQL: `ordelo_datamodels/dispatch/rider_cancel_reason.sql`
This is a new capability file in `dispatch/` with the 13-section header from the agents.md "ordelo_datamodels SQL standard".

| Section | Content |
|---|---|
| LIVE CHECK | "not yet applied" |
| OBJECTS | fn `rider_cancel_reasons()`, fn `rider_cancel_reason_set(p_dispatch_id bigint, p_rider_id text, p_code text)`, config key `RIDER_CANCEL_REASONS` |
| REQUIRES | `core/ordelo_config.sql`, `dispatch/delivery_dispatch.sql`, `agent_threads/rider_threads.sql` |
| HOW TO RUN | whole file; safe to re-run |
| SIDE EFFECTS | writes `delivery_dispatch.reason_for_decline` / `status_update_dtts` only |
| HOW IT FITS | stage 6 "deliver": a cancel reason is optional and comes after `dispatch_cancel_before_pickup`; the thread is already closed |
| LIFECYCLE | NULL (= not given, R13) → a reason label; a real label is final; a legacy 'not given%' value may be overwritten |
| CALLED BY | `ordelo/cancel_reasons.py`: `reasons()` → `rider_cancel_reasons`; `record()` → `rider_cancel_reason_set` |
| PYTHON MODEL | `cancel_reasons.CancelReason`, `ReasonOutcome` |
| SECURITY | RLS n/a (no table). Both functions `REVOKE ALL ... FROM PUBLIC, anon, authenticated` and `GRANT EXECUTE ... TO service_role`; called with `client_ordelo_service` (CLAUDE.md rule 5) |
| TESTS | `tests/sql/test_rider_cancel_reason_sql.py`, `tests/ordelo/test_cancel_reasons.py` |
| GOTCHAS | key order comes from `json_each` (not jsonb, which sorts keys); max 10 rows (WhatsApp list limit); label at most 24 chars (WhatsApp row title) |
| SEE ALSO | `dispatch/dispatch_cancel_before_pickup.sql`, `agent_threads/rider_threads.sql` |

```sql
-- The reasons in display order from ordelo_config RIDER_CANCEL_REASONS (a JSON OBJECT code -> label), else the D4 default.
-- Invalid entries are skipped; an empty or invalid value falls back to the default.
CREATE OR REPLACE FUNCTION public.rider_cancel_reasons() RETURNS jsonb  -- [{"code":"vehicle","label":"Vehicle problem"}, ...]
  LANGUAGE plpgsql STABLE SET search_path = public
-- body: json_each(config_value::json) WITH ORDINALITY; keep code ~ '^[a-z][a-z0-9_]{0,15}$'
--       AND length(btrim(label)) BETWEEN 1 AND 24; LIMIT 10; bad JSON -> default list.

-- Record a rider's reason for a cancellation they made (D5).
-- Returns {"result", "dispatch_id", "order_number", "code", "label"}.
CREATE OR REPLACE FUNCTION public.rider_cancel_reason_set(p_dispatch_id bigint, p_rider_id text, p_code text) RETURNS jsonb
  LANGUAGE plpgsql SET search_path = public
-- 1. SELECT ... FROM delivery_dispatch WHERE dispatch_id = p_dispatch_id FOR UPDATE   -> none: 'not_found'
-- 2. rider_id <> p_rider_id                                                          -> 'not_yours'
-- 3. status <> 'declined' OR thread_id IS NULL                                       -> 'not_cancelled'
--    (thread_id is set only when the dispatch is assigned, by rider_thread_open; a plain offer decline has none)
-- 4. p_code not in rider_cancel_reasons()                                            -> 'unknown_code'
-- 5. reason_for_decline IS NOT NULL AND reason_for_decline NOT LIKE 'not given%'     -> 'already_set' (with the stored label)
-- 6. UPDATE reason_for_decline = <label>, status_update_dtts = CURRENT_TIMESTAMP     -> 'recorded'
```
- **Idempotent.** A repeated tap or a redelivered WhatsApp selection returns `already_set` and changes nothing. The first reason wins.
- **Seed** (operator SQL, commented in the same file; `config_key` is the PRIMARY KEY, `core/ordelo_config.sql:79`, R21):
  `INSERT INTO ordelo_config (config_key, config_value) VALUES ('RIDER_CANCEL_REASONS', '{"vehicle":"Vehicle problem","far":"Too far / wrong area","personal":"Personal emergency","restaurant":"Restaurant delay","other":"Something else"}') ON CONFLICT (config_key) DO NOTHING;`
  The default also lives in the function, so a missing key behaves exactly like the seed.
- **No rider_threads.sql change** (R13). A reason never given stays NULL.

### 5.2 D7a: race-safe cancel RPC and the pickup guard (R8)
| file:line (current) | today | change | test |
|---|---|---|---|
| `ordelo_datamodels/dispatch/dispatch_cancel_before_pickup.sql:60-84` | SELECT status, then a separate UPDATE (known: `docs/to-do.md:109`) | one `UPDATE delivery_dispatch SET status='declined', status_update_dtts=CURRENT_TIMESTAMP WHERE dispatch_id=p AND status='assigned' RETURNING order_number INTO v_order_number`. IF NOT FOUND, re-read the status only to word the refusal: `'dispatch not found'` or `'cannot cancel; dispatch status is ' \|\| v_status`. The rest (:86-107) is unchanged. The `'cancelled dispatch <id> for order <o>'` text contract is kept (`rider_agent.py:1015`) | `tests/sql/test_dispatch_cancel_before_pickup_sql.py`: assigned → cancelled; pickedup/completed → "cannot cancel"; two connections, an open pickup transaction makes the cancel wait and then refuse |
| same file, header :32-41 | "after the rider gives a reason"; SECURITY "executable by PUBLIC" | HOW IT FITS: "called by `cancel_delivery_before_pickup` after the rider taps Yes; the reason comes later (dispatch/rider_cancel_reason.sql)". LIFECYCLE: "status check inside the UPDATE (row lock)". TESTS gains the new file. **No REVOKE in this change** (R12): add a `docs/to-do.md` entry naming the TS caller doc `restaurant-frontend/.codex/skills/ordelo-db-ops-ts/SKILL.md:82` | build_guide test |
| `ordelo/agents/rider_agent.py:866-874` (pickup) | `wa_logger.info("picked up")`, then an unconditional sync `update({"status":"pickedup"})` | in `asyncio.to_thread`: `.update(...).eq("dispatch_id", d).eq("status", "assigned").execute()`. With 0 rows, re-read the status: 'pickedup' → idempotent "Already picked up" (reaction ok, no second pickup event, no second wa_logger line); anything else → ToolMessage "This job was cancelled and is no longer yours." (no reaction, no event). Log to wa_logger only after a row was updated. The sync summary read at :829-835 also moves into `to_thread` | `test_pickup_after_cancel_does_not_mark_pickedup`, `test_second_correct_restaurant_code_is_not_cancelled` |
| `tests/sql/conftest.py:59` `MIGRATION_FILES`, `tests/sql/minimal_schema.sql` | the cancel RPC is not loaded; no `delivery_detail` table; `tests/sql/test_restaurant_ready_adjust_notices_sql.py:73-77` hand-rolls a cancel | add `delivery_detail` (shape from `delivery/delivery_detail.sql`, plus `delivery_summary.redispatch_dtts` if missing); add `dispatch_cancel_before_pickup.sql` and `rider_cancel_reason.sql` after `rider_threads.sql` | the ordelo-sql-test-db skill runs them |

### 5.3 New Python wrapper: `ordelo/cancel_reasons.py` (R4)
```python
"""Rider cancel reasons (D4, D5). RPCs DEFINED in ordelo_datamodels/dispatch/rider_cancel_reason.sql:
    reasons() -> rider_cancel_reasons()      record() -> rider_cancel_reason_set(p_dispatch_id, p_rider_id, p_code)
Called by: channels/telegram/rider/jobs.py (rr1 taps), watomation/on_callback_wa_handler.py (list reply),
ordelo/rider_job_card.py (reason buttons). client_ordelo_service + asyncio.to_thread."""
RECORDED, ALREADY_SET, NOT_YOURS, NOT_CANCELLED, UNKNOWN_CODE, NOT_FOUND = (
    "recorded", "already_set", "not_yours", "not_cancelled", "unknown_code", "not_found")

@dataclass(frozen=True)
class CancelReason: code: str; label: str

@dataclass(frozen=True)
class ReasonOutcome:
    result: str; dispatch_id: int; order_number: str | None = None; code: str | None = None; label: str | None = None

class CancelReasonStore(Protocol):
    async def reasons(self) -> list[CancelReason]: ...
    async def record(self, dispatch_id: int, rider_id: str, code: str) -> ReasonOutcome: ...

class SupabaseCancelReasonStore: ...       # rpc via client_ordelo_service in asyncio.to_thread; raises on a shape without "result"
DEFAULT_REASONS: tuple[CancelReason, ...]  # the D4 list, used only if the RPC fails (the buttons must still draw)

async def reasons(store: CancelReasonStore | None = None) -> list[CancelReason]   # never raises; falls back to DEFAULT_REASONS
async def record(dispatch_id: int, rider_id: str, code: str, *, store: CancelReasonStore | None = None,
                 alert=None) -> ReasonOutcome
    # on RECORDED only: alert_ops(f"📝 Cancel reason · order {o} · dispatch {d} · {mask(rider_id)}: {label}")  (D7d, R22)
```
- **Fake:** `tests/ordelo/fake_cancel_reasons.py` `FakeCancelReasonDb` mimics both RPCs with the same six results and rules
  (the pattern of `FakeInviteDb`, `tests/channels/telegram/conftest.py:134`). `tests/ordelo/test_cancel_reasons.py` covers every result. Change the fake whenever the RPC changes.
- **Cross-references** (CLAUDE.md rule 4): the module docstring names the SQL file and maps each function to its RPC. The SQL header names the
  module. `docs/telegram-layer.md` section 6 gets one row per object (§6).

### 5.4 The cancel tool and the agent graph (D5, D7d, D8, R3, R10, R11)
| file:line (current) | today | change | test |
|---|---|---|---|
| `rider_agent.py:1023-1047` `cancel_delivery_before_pickup` success branch | `sync_rider_menu`; `awaiting_cancel_reason=True`; ToolMessage "Ok {rider_name}, No worries…Please tell me the reason" | after `reply.startswith("cancelled dispatch ")`, in this order, each step in its own try/except: **1** `await _close_own_thread(ctx)` (:156-167); **2** `sync_rider_menu` (unchanged); **3** `await job_exit.report_cancel(...)` (D7d); **4** `await ctx.messenger.say(CANCELLED_TEXT, reply_to=state.get("reply_to_msg_id"))` (a real message, D8); **5** `await rider_job_card.redraw(ctx.messenger, state.get("reply_to_msg_id"), dispatch_id, rider_name=..., resend=True)`. Return `Command(update={"cancel_confirmed": False, "cancel_confirm_token": None, "messages": [ToolMessage("Cancelled; order back with other riders; thread closed.", …), AIMessage("/dontRespond: cancelled")]})`. agent_node then ends at :1450-1451, with no LLM turn | rename `test_cancel_delivery_before_pickup_calls_rpc_and_sets_awaiting_reason` (`tests/ordelo/agents/test_rider_agent.py:369`) → `..._closes_thread_alerts_says_and_shows_reasons`; `test_cancel_rpc_refusal_does_not_claim_success` (:696) unchanged |
| `ordelo/job_exit.py` (next to `refuse_after_pickup` :58-69) | no pre-pickup alert | `async def report_cancel(*, order_number, dispatch_id, rider_name, rider_phone, alert=None) -> None`: "🚫 Rider cancelled BEFORE pickup · order {o} · {rider_name} ({mask(phone)}) · dispatch {d}. The order is back with other riders." Never raises | `tests/ordelo/test_job_exit.py`: masks the phone, never raises |
| `rider_agent.py:1427-1447` | two `awaiting_cancel_reason` branches | **deleted** | delete `test_agent_node_routes_awaiting_cancel_reason_tool_and_human_messages` (:560) |
| `rider_agent.py:1059-1117` `capture_reason_for_cancel_before_pickup`; list entry :1370; module docstring :28 | unreachable tool, sync client in async | **deleted in S5** (R11) | delete `test_capture_reason_for_cancel_before_pickup_updates_dispatch` (:386) and `tests/regressions/test_p7_rider_agent.py:78` `test_capture_reason_for_cancel_before_pickup_no_dispatch` |
| `rider_agent.py:1293-1348` `terminate_delivery_job` | `reason_for_decline` arg; sync write without `to_thread` (:1321-1330) | remove the `reason_for_decline` parameter and lines :1308, :1321-1330, :1339. The tool now only closes a completed or closable job; its text is unchanged and it is never reached after a cancel | rename `test_terminate_delivery_job_records_cancel_reason_and_closes_thread` (:456) → `..._closes_thread` |
| `rider_agent.py:112` `AgentState.awaiting_cancel_reason` | state field | **deleted** (old checkpoints below) | the checkpoint test below |
| `tests/regressions/test_p5_regressions.py:126-141` | asserts "Ok Bas" (:140) and `awaiting_cancel_reason is True` (:141) | rewrite: the D8 text carries no rider name; the thread is closed | `test_cancel_delivery_before_pickup_reads_rider_name_from_state_not_context` |
| `tests/ordelo/agents/test_rider_agent.py:20-28` docstring list, :710 | names deleted tests; :710 reads `awaiting_cancel_reason` | update the list; drop the :710 assert | n/a |
| `ordelo/agents/rider_agent_prompt.md:27` | "close only after a confirmed cancellation or completed delivery" | "`terminate_delivery_job`: close only after a completed delivery. A cancelled job is closed by the system." | n/a |
| `rider_agent_prompt.md:48` | step 5 | append: "After a cancellation the system closes the chat and asks the reason with buttons; never ask for a reason yourself." (:25 and :26 unchanged) | n/a |

**Old checkpoints with `awaiting_cancel_reason=True` at deploy (R10).**
- Such a thread exists only if a rider cancelled before the deploy and has not replied. Live had 0 open rider threads on 2026-12-08 15:12 UTC (report-B2).
- Remove the field and the branches. Add a unit test: compile `builder` with `MemorySaver`, seed a checkpoint containing `awaiting_cancel_reason`,
  and run one turn without errors. Only if it fails, keep the key declared as an unused tombstone for one release.
- **Gate:** a read-only pre-deploy query for open `ORDELO-dispatch-*` threads whose dispatch is 'declined'. For any hit, the owner approves
  `SELECT rider_thread_close('<thread_id>')` (operator SQL at `rider_threads.sql:347-348`). There is no compatibility branch.

### 5.5 Telegram reason tap (rr1)
| file | change | test |
|---|---|---|
| `channels/telegram/callbacks.py` | `RiderCancelReason` (§4.4) | 64-byte check |
| `channels/telegram/keyboards.py` | no separate builder: rr buttons come from `rider_job_card_markup(view)` (R5) | `test_job_card_markup_per_phase` |
| `channels/telegram/rider/jobs.py` new `on_cancel_reason(query, callback_data: RiderCancelReason, tgram_settings, event_update)` → `process_once(...)` (as :170-172) → `_handle_cancel_reason` | It does NOT use `_job_actor` (:135-152): the thread is closed by design (D5). `rider_id = await _rider_id(query.from_user.id)` (NOT_LINKED otherwise). `out = await cancel_reasons.record(callback_data.d, rider_id, callback_data.c)`. RECORDED → `answer_quietly(query, REASON_THANKS)` and `await rider_job_card.redraw(TelegramRiderMessenger(query.bot, chat), tg_ref(chat, query.message.message_id), callback_data.d)` → reason_given (R22). ALREADY_SET → "Already noted." + the same redraw. NOT_YOURS → NOT_YOURS alert. NOT_CANCELLED / NOT_FOUND → EXPIRED. UNKNOWN_CODE → "Please choose again." + the same redraw (cancelled, current list). Exception → TROUBLE. Register `router.callback_query.register(on_cancel_reason, RiderCancelReason.filter())` in `build_jobs_router` (:278-280) | `tests/channels/telegram/test_rider_jobs.py`: `test_reason_tap_records_once_and_redraws`, `test_reason_tap_by_another_rider_is_refused`, `test_reason_tap_unlinked`, `test_reason_tap_redelivery_runs_once`, `test_reason_tap_maps_every_outcome` (FakeCancelReasonDb) |

### 5.6 WhatsApp: the same reason step (D6) and the forced Decline (D7c)
| file:line (current) | today | change | test |
|---|---|---|---|
| `ordelo/rider_messaging/whatsapp.py` `update_job_card` (§4.3) | no list sender (the only `SectionList` use is `utils_common/wa_utils.py:69-83`, a sync AI helper) | for phase cancelled with `resend=True` only: `await self.wa.send_message(to=self.phone, text="Why did you cancel? (optional)", buttons=SectionList(button_title="Choose a reason", sections=[Section(title="Reasons", rows=[SectionRow(title=r.label, callback_data=CallbackButtonData(action="/riderCancelReason", dispatch_id=d, code=r.code).model_dump_json()) ...])]))`. `CallbackButtonData` allows extra fields (`utils_common/waba_utils/wa_senders.py:82-84`). Limits: rows ≤ 10, title ≤ 24, callback_data ≤ 200 chars (pywa 3.6.1 `pywa/types/callback.py:536`, in `.venv`), all enforced by the RPC. The D8 text was already sent by `say` (§5.4) | `test_wa_update_job_card_sends_the_list_only_on_cancel_with_resend`; the longest row JSON stays ≤ 200 chars |
| `watomation/on_callback_wa_handler.py` new, after :174-183 | no list-reply handler: `fapp_ordelo_agent.py` registers only Message/CallbackButton/Flow handlers, so a `CallbackSelection` goes unhandled | `IS_CANCEL_REASON = filters.contains("/riderCancelReason", ignore_case=False)` (pywa `filters.contains` also matches `CallbackSelection.data`). `async def rider_cancel_reason(wa, msg)`: `data = json.loads(msg.data)`; `out = await cancel_reasons.record(int(data["dispatch_id"]), msg.sender, str(data["code"]))`. RECORDED / ALREADY_SET → `wa.send_message(to=msg.sender, text=REASON_THANKS)` (a direct send is fine with no thread). NOT_YOURS / NOT_CANCELLED / NOT_FOUND → "This job is expired." UNKNOWN_CODE → "Thanks." with nothing stored. This differs from Telegram on purpose: WhatsApp cannot redraw, and re-sending the list needs `resend=True` (R9), so a plain acknowledgement is the honest minimum | `tests/watomation/test_on_callback_wa_handler.py`: the sender is the actor (not the payload); every outcome |
| `watomation/fapp_ordelo_agent.py` (the `IS_CANCEL_CONFIRM` registration, :247 at 2ac5d87) | n/a | import it; add `handlers.CallbackSelectionHandler(callback=rider_cancel_reason, filters=IS_CANCEL_REASON)` after :247 | registration test |
| `ordelo/dispatch_actions.py:101-106` and `:121-130` (D7c; R7: only the call sites) | `run_rider_agent_w_custom_msg(..., system_msg="call tool request_cancel_confirmation …", human_msg=…)` | `run_rider_agent_w_custom_msg(recipient=rider_id, dispatch_id=dispatch_id, human_msg=f"I need to cancel order {order_number} before pickup.", cancel_request=True)`, with no system_msg | `tests/ordelo/test_dispatch_actions.py:71` and `tests/regressions/test_p5_regressions.py:144` assert `cancel_request=True` and no system_msg |

## 6. Docs to change (same commit as the code they describe; CLAUDE.md "Cross-reference both ways")
Docs have no unit test, except the generated database guide (its test fails if `build_guide.py` was not rerun) and the harness script test.

| path:line (current) | today | change |
|---|---|---|
| `docs/adr/0011-telegram-operations-messaging-stays-in-ordeloagent.md` (after Amendment 5) | | Add **Amendment 6 - <date> (the rider job card is a live card)**: "The offer is unchanged: once assigned it reads '✅ The job is yours' with no buttons (D49). The job card (delivery instructions) is redrawn in place on Telegram at each phase (assigned, confirm, picked up, cancelled, reason given, delivered) by one port method, `update_job_card`. Text and buttons come from a pure view (`ordelo/rider_messaging/job_card.py`). Cancel lives on the job card; the Yes/No confirmation swaps the card's keyboard. WhatsApp cannot edit: only the reason list is sent there. The cancel reason is a fixed button (`ordelo_config.RIDER_CANCEL_REASONS`), written by the server-only RPC `rider_cancel_reason_set` without the agent. Decided 2026-12-08." |
| `docs/adr/0011...md:5` | "…Amendments 3 and 4" | append "and the live rider job card of Amendment 6" |
| `docs/adr/0011...md:539-543` (Amendment 4 protected handlers) | "…rider offer Accept/Decline, rider job-card buttons, and rider text…" | add "the job-card Cancel tap (`rj1:<d>:cx`), the cancel Yes/No (`rc1`) and the cancel-reason tap (`rr1`)" (R17) |
| `docs/adr/0012-rider-threads-follow-dispatch-assignments.md:5` | "a replacement assignment can close an open cancellation-aftercare thread." | "Since <date> a rider thread closes as soon as a pre-pickup cancel succeeds. There is no cancellation aftercare in the graph; the reason is a button handled outside the agent." |
| `docs/adr/0012...md:43-44` | "One thread covers one assigned dispatch, including … any outstanding cancellation-reason capture." | Keep it; add **Amendment 2 - <date>**: "A successful `dispatch_cancel_before_pickup` closes the thread at once. The reason is captured by `rider_cancel_reason_set`, so a reason tap needs no open thread and may arrive after the rider's next job started. A reason never given stays NULL (the 'not given (next job started)' stamp only applies to threads `rider_thread_open` closes itself)." |
| `docs/adr/0012...md:170-175` | "The scheduled stale close also closes a rider thread whose cancel reason is still missing" | Correct it in Amendment 2: "Not live: `job_close_thread()` has no pg_cron job and no Python caller, and `jobTerminateStaleActiveThreadsNew` cannot select `ORDELO-*` threads. After Amendment 2 no rider thread waits for a reason." |
| `docs/telegram-layer.md:86` (section 3, jobs.py row) | "job-card taps `rj1:<dispatch>:pk\|dr\|cc` → the rider agent with the same words a WhatsApp tap sends" | "…`rj1:<dispatch>:pk\|dr\|cc` → the rider agent; `rj1:<d>:cx` → forced `request_cancel_confirmation` (no LLM), the card swaps to Yes/No; `rc1:` Yes → `cancel_delivery_before_pickup`, No/expired → the restoreCard node; `rr1:<d>:<code>` → `cancel_reasons.record` (no agent, no thread)" |
| `docs/telegram-layer.md:88` (callbacks/keyboards row) | lists `RiderSignup`, `RiderOffer`, `RiderJobAction` only | add `RiderCancelConfirm` (`rc1:<d>:<token>:y\|n`, already missing today), `RiderCancelReason` (`rr1`), `rider_cancel_confirm_kb` and `rider_job_card_markup` |
| `docs/telegram-layer.md:89` (Rider messaging row) | "`RiderMessenger` interface (… `job_card`, `offer_job`, `offer_closed`)" | add `confirm_cancel` (missing today), `job_card(view)` and `update_job_card`; "Telegram edits the job card in place; WhatsApp sends only the reason list". New file-map rows (R17): `ordelo/rider_messaging/job_card.py`, `ordelo/rider_job_card.py`, `ordelo/cancel_reasons.py`, and `channels/telegram/replies.py` (`is_not_modified`, `is_gone`) |
| `docs/telegram-layer.md` section 6 (rows near :236-238) | no cancel rows | new rows: (1) RPC `rider_cancel_reasons()` / `rider_cancel_reason_set(...)` \| `dispatch/rider_cancel_reason.sql` \| `ordelo/cancel_reasons.py` `reasons()` / `record()` \| rr1 tap, WhatsApp list reply \| `tests/ordelo/test_cancel_reasons.py`, `tests/sql/test_rider_cancel_reason_sql.py`. (2) config `RIDER_CANCEL_REASONS` \| same file (seed) \| `reasons()` \| job card and WhatsApp list. (3) `dispatch_cancel_before_pickup` (changed: status check inside the UPDATE) \| `dispatch/dispatch_cancel_before_pickup.sql` \| `rider_agent.cancel_delivery_before_pickup` \| `tests/sql/test_dispatch_cancel_before_pickup_sql.py`. Amend the rider-thread row (:238) "completion tools and `close_threads` (close)" → "completion tools, a successful cancel, and `close_threads` (close)" |
| `docs/telegram-layer.md:342` (section 9, Rider bot) | | append "Job card is live (Amendment 6, <date>): <status: offline / isolated SQL / live>" |
| `docs/telegram-layer.md` change log (top, after :445) | | "- <date>. Rider job card redrawn in place (assigned / confirm / picked up / cancelled / reason given / delivered) with 🚫 Cancel job; reason by fixed buttons (`RIDER_CANCEL_REASONS`, `rider_cancel_reason_set`); thread closes at cancel; overwatch alert per cancel; WhatsApp reason list; `dispatch_cancel_before_pickup` checks the status inside its UPDATE. Files: …" |
| `docs/telegram-layer.html` (file map ~:281-282, section 9 ~:347-348, change-log array ~:425) | mirrors the rows above | the same edits in its JS data arrays, plus the section-6 rows |
| `CONTEXT.md:340-344` "### Job card" | "…and three buttons (Pickup Location, Dropoff Location, Contact Customer)" | "…and Pickup Location, Dropoff Location, Contact Customer and 🚫 Cancel job. On Telegram it is redrawn in place at each phase (confirm, picked up, cancelled, reason given, delivered); on WhatsApp it is sent once." |
| `CONTEXT.md:355` "Cancel confirmation" | "a rider must tap a channel button before cancellation" | add: "On Telegram the Yes/No buttons replace the job card's buttons; typed text while they show drops the confirmation and restores the card." New term **Cancel reason**: "One fixed code chosen by button after a pre-pickup cancel (`RIDER_CANCEL_REASONS`); the label is stored; never free text; optional; NULL until given." |
| `GLOSSARY.md:273-274`, `:276-277` (insert **Cancel reason** after the Pre-pickup cancellation entry at :267-268) | Job card "pickup details and job actions"; Rider thread "including any remaining cancellation discussion" | Job card: "…job actions, including Cancel before pickup; redrawn in place on Telegram". Rider thread: "it closes when the job completes or is cancelled". Add **Cancel reason** (as in CONTEXT) |
| `docs/delivery_process.md:450` (state table), :460, :476-477, :480, :491, :495-504, :882-886 | `awaiting_cancel_reason` row; tool 8 `capture_reason_for_cancel_before_pickup`; "3. Agent sets awaiting_cancel_reason …" | Remove the `awaiting_cancel_reason` row; add `card_note` (transient) and the restoreCard node (R17). Delete tool row 8 and renumber. Rewrite "Pre-Pickup Cancellation Flow": "1 Rider taps 🚫 Cancel job (Telegram) / Decline again (WhatsApp) or types cancel → `request_cancel_confirmation` (forced for taps). 2 Yes → `cancel_delivery_before_pickup` → RPC (status check inside the UPDATE). 3 Thread closed, overwatch alerted, 'Job cancelled, it has gone to other riders.', card shows reason buttons (WhatsApp: list). 4 Reason tap → `rider_cancel_reason_set` → 'Thanks, noted.' + overwatch follow-up. 5 Re-dispatch as today." :886 → "closes the rider thread at once; the reason is a later button tap" |
| `docs/dispatch_flow.md:215-226` | the free-text reason step | the same correction |
| `docs/delivery_process_explorer.html:440,513,518,522-526,537` | `awaiting_cancel_reason` nodes, terminate-with-reason shortcut | replace with: Yes → RPC → thread closed → cancelled card → reason tap → `rider_cancel_reason_set` (R17) |
| `docs/to-do.md:98-100` (inbox review) | "…duplicate offer-decline cancellation" | add "and duplicate cancel / reason taps (the reason RPC is idempotent)" |
| `docs/to-do.md:108` | "WhatsApp and Telegram job cards have no Cancel button…" | **Delete** (done on Telegram; WhatsApp keeps the Decline re-tap, D6) |
| `docs/to-do.md:109` | "Protect `dispatch_cancel_before_pickup` against a concurrent pickup…" | delete once S1 is applied live and S5 deployed; until then reword to "fixed in the file, live apply pending" |
| `docs/to-do.md` (new, R12) | | "REVOKE on `dispatch_cancel_before_pickup`: still executable by PUBLIC. Only Python caller is service-role (`rider_agent.py:1011`); the TS doc `restaurant-frontend/.codex/skills/ordelo-db-ops-ts/SKILL.md:82` shows `supabase.rpc("dispatch_cancel_before_pickup")`. Owner to decide; update that doc if revoked." |
| `docs/to-do.md` (new) | | "`job_close_thread()` is still unscheduled; no rider thread needs it after the cancel change (report-B2)." |
| `docs/to-do.md:69-70` | delete `initial_handle_of_rider_response` | close it in S8 |
| `agents.md:155-160`, :175-177, :240, :376 | ":160 … system message `call tool cancel_delivery_before_pickup`"; ":177 `capture_reason_for_cancel_before_pickup` writes `reason_for_decline` …"; ":240 `reason_for_decline` … explicit decline/cancel reasons"; ":376 Pre-pickup cancel + reason capture" | :155-160 → "`dispatch_actions.respond_to_offer` … a decline of the rider's own assigned dispatch forces `request_cancel_confirmation` (`cancel_request`)" (S8 removes the `initial_handle…` lines); :176-177 → "cancel … reopens dispatching and closes the thread; the reason is a button handled by `ordelo/cancel_reasons.py` (`rider_cancel_reason_set`)"; :240 → "the LABEL of the rider's chosen cancel reason, NULL if none was given"; :376 → "`cancel_delivery_before_pickup` + `ordelo/cancel_reasons.py`". Also name the restoreCard node and `card_note`. Edit `agents.md` only (the one tracked name; R17) |
| `docs/callback_handlers.md:19`, :46-48, :196 | ":46 falls through to cancel logic via `initial_handle_of_rider_response()`" | "→ `dispatch_actions.respond_to_offer` → forced `request_cancel_confirmation`"; add rows for `/riderCancelConfirm` (missing today) and `/riderCancelReason` (list reply) |
| `ordelo_datamodels/dispatch/dispatch_cancel_before_pickup.sql:5,32-41` | LIVE CHECK, HOW IT FITS "after the rider gives a reason", TESTS, SEE ALSO | LIVE CHECK "changed <date>, not yet applied"; the §5.2 header text; TESTS + the new tests/sql file; SEE ALSO + `dispatch/rider_cancel_reason.sql`. SECURITY unchanged (R12) |
| `ordelo_datamodels/agent_threads/job_close_thread.sql:19-26` | "Called from Python (delivery_hooks.py), not by pg_cron … whether or not a cancel reason was given" | "No pg_cron job and no Python caller (checked live 2026-12-08). If scheduled, close_threads() would close rider dispatch threads … Since <date> no rider thread waits for a cancel reason." CALLED BY → "none (`delivery_hooks.close_threads` is the route it would POST to)" |
| `ordelo_datamodels/agent_threads/rider_threads.sql:48,130` | 'not given (next job started)' | add "only for threads this function closes; since <date> a cancel closes its thread at once, so a reason never given stays NULL (`dispatch/rider_cancel_reason.sql`)" — header text only, no code change (R13) |
| `ordelo_datamodels/dispatch/delivery_dispatch.sql:70-72` CALLED BY | lists `capture_reason_for_cancel_before_pickup()` and `initial_handle_of_rider_response()` | drop capture in S5, initial_handle in S8; add `rider_cancel_reason_set()` |
| `ordelo_datamodels/test_support/test_rider_telegram_jobs.sql:109-114` (STAGE 8) | "On Telegram the accepted offer has no buttons left, so a rider cancels by asking the agent … the agent asks for a reason" | rewrite STAGE 8 (tap Cancel, Yes, then a reason button) and add 8b-8d (§8); change `tests/sql/test_rider_telegram_jobs_script_sql.py` in the same commit. `docs/live-order-test-harness.md:17` list gains "cancel and reason" |
| Generated files | | after any SQL header change: `python scripts/datamodels/build_guide.py` (rebuilds `ordelo-database-guide.md/.html` and `catalog.json`; never hand-edit). After the owner applies SQL live: `python scripts/datamodels/drift_check.py` (exit 0 = files match live) |

## 7. Rollout and gates
1. **SQL, owner gate (R14).** Apply in the Supabase SQL editor (whole files, idempotent), in this order:
   - `dispatch/dispatch_cancel_before_pickup.sql` (S1);
   - `dispatch/rider_cancel_reason.sql` (S3: RPCs, grants, seed).
   Both are backward compatible: old code calls the same cancel RPC and never calls the new ones.
   Use `SET LOCAL lock_timeout = '3s'` and avoid a running Supabase `pg_dump` (`docs/to-do.md:287`).
   Then run `drift_check.py` and update the LIVE CHECK lines (+ `build_guide.py`).
2. **Config check.** `SELECT config_value FROM ordelo_config WHERE config_key='RIDER_CANCEL_REASONS'` returns the five default codes.
   `reasons()` falls back to the default list if the row is missing. `record()` needs the RPC live, so **S5 never deploys before S1 and S3 are live and drift_check passes**.
3. **Pre-deploy query, gate (R10).** Read-only: open `ORDELO-dispatch-*` threads, and of those, any on a 'declined' dispatch (expect 0).
   For any hit, the owner approves `rider_thread_close`. Prefer a quiet window with 0 assigned Telegram jobs.
4. **Code deploy** (slices in order, §9). No webhook or URL change.
5. **Telegram menu: no republish.** Cancel is a button, not a command (`channels/telegram/rider/commands.py:15-25` unchanged).
6. **Jobs in flight at deploy.**
   - An assigned Telegram job whose card is already sent keeps its old pk/dr/cc keyboard until its first redraw (pickup code or a typed cancel). Until then the rider can cancel by typing. Old `rj1` taps keep working.
   - A pending token from the old separate confirm message: its rc1 tap still matches the token. Yes ends with the card redrawn as cancelled. No goes through restoreCard.
   - Threads opened before the ADR 0012 rollout (phase R2 there, thread ids 'ORDELO-<uuid>', no dispatch row) have a WhatsApp card ref or none. `update_job_card` returns None, and the separate confirm message is used.
7. **Live verification** (§8) on the local tunnel, then one TEST3100 run on production after deploy (scenarios A and B only).
8. **Rollback.** Revert the code. The SQL stays: the status check is harmless, and old code never uses the new RPCs or the config row.
   `card_note` is additive. Old code ignores a missing `awaiting_cancel_reason`.

## 8. Verification

### 8.1 Offline (pytest), per slice
New test files (R18):
- `tests/ordelo/test_job_card.py` (pure):
  - `test_assigned_text_is_byte_identical_to_todays_instructions` (golden)
  - `test_buttons_per_phase` (parametrised over the §3.3 table)
  - `test_cancel_hidden_unless_show_cancel`
  - `test_confirm_overlay_carries_the_token`
  - `test_picked_up_has_no_cancel_and_shows_the_pickup_time`
  - `test_status_at_is_naive_utc_shown_in_uk_time_in_bst` (R15)
  - `test_cancelled_lists_reasons_in_config_order`
  - `test_reason_given_shows_the_stored_text`
  - `test_not_given_stamp_counts_as_no_reason`
  - `test_delivered_uses_now_and_has_no_buttons`
  - `test_phase_of_each_dispatch_status`
  - `test_html_escaping_of_restaurant_and_address`
- `tests/ordelo/test_rider_job_card.py` (fake REST + `RecordingRiderMessenger`):
  - `test_redraw_loads_details_and_updates_the_card`
  - `test_redraw_unknown_dispatch_returns_none`
  - `test_redraw_never_raises`
  - `test_confirm_only_while_assigned`
- `tests/ordelo/test_cancel_reasons.py` with the fake `tests/ordelo/fake_cancel_reasons.py`: every result; `reasons()` falls back to the defaults; the alert fires on RECORDED only.

Changed tests (R16; each also named in the §4 and §5 tables):
- `tests/ordelo/test_rider_messaging.py`:
  - :122 the WhatsApp job-card golden switches to the view;
  - :224 rename;
  - new `update_job_card` tests;
  - :386 kept.
- `tests/channels/telegram/test_rider_jobs.py`:
  - :19 import;
  - :122 extended with cx and rr1 (16-char code);
  - :320 updated;
  - new cx / rr1 tests.
- `tests/ordelo/agents/test_rider_agent.py`:
  - docstring :20-28;
  - :369 rename;
  - :386 delete;
  - :456 rename;
  - :560 delete;
  - :642 hijack expectation replaced;
  - :670 asserts `update_job_card`;
  - :710 drop the `awaiting_cancel_reason` assert;
  - new tests per §4.5, §4.6, §5.2 and §5.4;
  - the MemorySaver seeded-checkpoint test (R10).
- `tests/ordelo/agents/test_agent_runner.py`: `cancel_request` marking.
- `tests/regressions/test_p5_regressions.py`:
  - :126-141 rewrite;
  - :144 asserts `cancel_request=True` and no system_msg.
- `tests/regressions/test_p7_rider_agent.py:78`: delete.
- `tests/ordelo/test_dispatch_actions.py:71`: `cancel_request=True`, no system_msg.
- `tests/watomation/test_on_callback_wa_handler.py`: the list-reply handler (pattern of :676).
- `tests/ordelo/test_job_exit.py`: `report_cancel`.

Run `ruff check .`, then `pytest tests/ordelo tests/channels tests/watomation tests/regressions`. WhatsApp regression focus:
`pytest tests -k "rider and (whatsapp or wa_ or callback)"`; nothing may change except the intended cases.

### 8.2 Isolated SQL (ordelo-sql-test-db skill)
- `tests/sql/test_dispatch_cancel_before_pickup_sql.py` (new):
  - assigned → 'cancelled dispatch …';
  - pickedup / completed → 'cannot cancel';
  - race on two connections: an open transaction holding the pickup UPDATE makes the cancel wait and then refuse; and the reverse,
    cancel first, after which the conditional pickup UPDATE matches 0 rows.
- `tests/sql/test_rider_cancel_reason_sql.py` (new):
  - every result;
  - overwrite of NULL and of a legacy 'not given (next job started)';
  - no overwrite of a real reason;
  - wrong rider; dispatch not declined; a plain offer decline with no thread_id; unknown code;
  - bad config JSON falls back to the defaults; key order kept; more than 10 rows truncated;
  - grants: anon and authenticated are denied.
- Still green: `tests/sql/test_rider_threads_sql.py:111-134`, and `tests/sql/test_rider_telegram_jobs_script_sql.py` with the new stages.

### 8.3 Live (local tunnel; skills verify-test-order-local-setup and telegram-vertification-loop)
**Preflight.**
- `db_evidence.py preflight`.
- The rider webhook must point at `rider-agent-test.ordelo.app`, or the Telegram taps are NOT verified (say so).
- `ORDELO_APP_URL` is the test host, and uvicorn on 3100 runs this checkout.
- STRK only, TEST3100 delivery orders only, overwatch riders only. Never leave a job unfinished.

**Evidence per scenario:**
- a Telegram screenshot of the card before and after;
- the local log line (`telegram[rider]` / agent);
- read-only rows: `SELECT dispatch_id, status, reason_for_decline, status_update_dtts FROM delivery_dispatch WHERE order_number=:o`,
  `delivery_summary.status, redispatch_dtts`, `thread.is_active` for `ORDELO-dispatch-<id>`, and the `t_inbox` rows for the taps.

| # | Scenario | Expect |
|---|---|---|
| A | Accept → card shows Pickup / Dropoff / Contact / 🚫 Cancel job. Tap Cancel → keyboard becomes Yes/No with "Cancel this job? It will go to other riders." Tap **No** | buttons restored; dispatch still 'assigned'; no new message; thread open |
| B | Tap Cancel → **Yes**, then a reason. At least 2 orders (vehicle, other); all 5 if time allows | the message "Job cancelled, it has gone to other riders."; dispatch 'declined'; summary 'unassigned' with a new `redispatch_dtts`; thread `is_active=false` at once; card "🚫 You cancelled this job" + 5 reason buttons; tap → toast "Thanks, noted.", card "🚫 You cancelled · <label>" with no buttons; `reason_for_decline` = the label; overwatch: one cancel line + one reason line (masked phones); the re-offer goes to other overwatch riders only |
| C | Type "I need to cancel this job" | the same in-card Yes/No (no separate message); Yes as in B |
| D | With Yes/No showing, type the restaurant code | card back to the normal keyboard; code verified; dispatch 'pickedup'; card "📦 Picked up HH:MM" |
| E | After pickup, type "cancel" | refusal text + one overwatch alert; dispatch stays 'pickedup'; the card has no Cancel; a stale Cancel tap → EXPIRED and its buttons stripped |
| F | Race: with Yes/No showing, send the restaurant code and tap Yes within about 1 s | exactly one of 'pickedup' or 'declined'; never both effects; the log shows the losing side refused; the card ends in the winner's phase |
| G | (R13) Cancel without a reason, accept a new TEST3100 order, then tap a reason on the old card | the old dispatch stays NULL until the tap, then the label is recorded over NULL; the new job's thread is unaffected. Note: if ANOTHER rider took the old order and also cancelled it before the tap, the old row was deleted, so the tap says expired (risk table) |
| H | WhatsApp rider: Decline again → separate confirm → Yes | "Job cancelled, it has gone to other riders." + the list with the same 5 reasons; pick one → "Thanks, noted.", row updated, thread closed at cancel |
| I | Delivered path: the customer code | card "✅ Delivered HH:MM", no buttons |
| J | Tap a reason twice quickly | one write, one overwatch follow-up; the second tap says "Already noted." |
| K | Second correct restaurant code after pickup | "Already picked up"; no second pickup event; never "cancelled" (R8) |

Record each as **offline / isolated database / live local**, with the order number, screenshots and row snapshot, in
`docs/releases/verify-rider-cancel-job-card-<date>.md` (the pattern of `docs/releases/verify-test-order-local-setup-2026-12-08.md`). Fake-order alternative:
`test_rider_telegram_jobs.sql` STAGE 0 and 0b, `test_restaurant_notices.sql` STAGE 0-2b, then the new STAGE 8 (A/B), 8b (C/D), 8c (E), 8d (G).

## 9. Slices (each green on its own: tests + ruff; its docs in the same commit)
| Slice | Contains | Gate |
|---|---|---|
| S1 SQL race | §5.2 cancel RPC (status check inside the UPDATE), its header, the `job_close_thread.sql` header correction, `minimal_schema.sql` `delivery_detail`, `MIGRATION_FILES`, `tests/sql/test_dispatch_cancel_before_pickup_sql.py`, the R12 to-do entry, `build_guide.py` | owner applies live; `drift_check.py` |
| S2 Pickup guard | §5.2 pickup guard in `verify_restaurant_confirmation_code` (`to_thread`, idempotent 'pickedup'), tests | none (works with or without S1 live) |
| S3 Reason RPC + wrapper (unused) | `rider_cancel_reason.sql` (RPCs, grants, seed, header), `MIGRATION_FILES`, `tests/sql/test_rider_cancel_reason_sql.py`, `ordelo/cancel_reasons.py` + fake + tests, telegram-layer.md section-6 rows (+ HTML), `build_guide.py` | owner applies live; `drift_check.py` |
| S4 Job card view + port (unused, safe) | `job_card.py` with `show_cancel=False` (Cancel hidden, R14); `rider_job_card.py`; port `job_card(view)` + `update_job_card`; Telegram/WhatsApp/fake adapters; `rider_job_card_markup`; `RiderCancelReason` class; `replies.is_not_modified/is_gone`; `_send_delivery_instructions` through the view; tests :122/:224/:19; docs: the `docs/telegram-layer.md:89` messenger row and the new file-map rows of §6 (+ HTML) | none (same text, same buttons as today) |
| S5 Cancel in the card, reason step, thread close (both channels) | §4.5 (`cancel_request`, cx handler, restoreCard, `card_note`, D7b), §4.6 redraws, §4.7, §5.4 (R3 order, deletions, terminate, prompt), §5.5 rr1 handler, §5.6 WhatsApp list + handler + D7c call sites, D7d alerts, `show_cancel=True`; docs: ADR 0011 Amendment 6 and the Amendment 4 list, ADR 0012 Amendment 2, CONTEXT, GLOSSARY, delivery_process.md, dispatch_flow.md, delivery_process_explorer.html, telegram-layer.md 3/9/change log + HTML, agents.md, callback_handlers.md, to-do :108 | **S1 and S3 live and drift_check passes; the §7.3 pre-deploy query returns 0 (or the hits are closed)**. The reason step ships for both channels together |
| S6 Live harness | `test_rider_telegram_jobs.sql` STAGE 8-8d + `tests/sql/test_rider_telegram_jobs_script_sql.py`; `docs/live-order-test-harness.md:17` | S5 merged |
| S7 Live verification | `docs/releases/verify-rider-cancel-job-card-<date>.md`; to-do :109 closed | §8.3 scenarios pass |
| S8 Cleanup | delete `agent_app_handlers.initial_handle_of_rider_response` (`ordelo/agent_app_handlers.py:232-300`, docstring :19) and its tests (`tests/ordelo/test_agent_app_handlers.py:87,113`); stale docs `docs/callback_handlers.md:46-48`, `docs/dispatch_flow.md:120-124`, `agents.md:92,155-157`, the `delivery_dispatch.sql:70` CALLED BY entry (+ `build_guide.py`); close to-do :69-70; drop the tombstone field if R10 needed one | one release after S5 |

## 10. Risks
| Risk | Likelihood | Mitigation |
|---|---|---|
| The card edit fails (ref missing, a WhatsApp ref on a Telegram dispatch after the factory fallback `factory.py:50-59`, the message deleted) and the rider has no Cancel | low-med | R19 fallback to the separate `confirm_cancel`; a typed cancel always works; cancelled uses `resend=True`; log + test |
| The rc1 handler strips the card and the agent turn crashes: a bare card | low | every tool exit redraws (§4.6); `spawn` logs; the rider can type |
| Two agent turns overlap and a late edit overwrites a redraw (`docs/to-do.md` "Two agent turns…") | med | the phase is read from the DB at redraw time; "not modified" counts as success; a per-thread lock stays a to-do |
| Silent edits: the rider misses "cancelled" | med | a real `say(CANCELLED_TEXT)` (R3); the reason toast; other phases are informational |
| Cancel/pickup race until S1 is live | low | S1 before S5 (gate); S2 conditional pickup; scenario F |
| A second correct restaurant code reads as "cancelled" | low | R8 re-read: 'pickedup' is idempotent; scenario K |
| Old `awaiting_cancel_reason` checkpoints | low (0 found 2026-12-08) | the pre-deploy gate query; the MemorySaver test; a tombstone only if needed |
| A reason is never given: NULL forever, and the 'not given' stamp no longer fires (R13) | certain | accepted: NULL = not given; owner open point O1 |
| A reason tap after the row is deleted (test reset; or a LATER rider's cancel of the same order, because `dispatch_cancel_before_pickup.sql:90-92` deletes every other dispatch row of the order) or the order is reassigned | low-med | the RPC returns `not_found` / `not_cancelled` → EXPIRED; no alert; the reason is lost (accepted: the order already moved on). Covered in scenario G notes |
| Overwatch noise (a line per cancel + a reason line) | med | one line each; none on duplicate or refused taps; revisit with the owner |
| `RIDER_CANCEL_REASONS` edited to bad JSON, a label over 24 chars, or a long code | low | the RPC validates and falls back; codes capped at 16; 64-byte and 200-char tests |
| A WhatsApp list is rejected (24 h window, format) | low | the rider just tapped, so the window is open; log; the reason stays NULL (allowed) |
| `status_update_dtts` mixed writers give a wrong "Picked up HH:MM" | med | naive UTC in the view (R15); BST test; the pickup writer is aware UTC |
| Live test touches real riders | low | STRK + TEST3100 + overwatch riders only |
| The Telegram webhook is still on production during the live run | med | preflight `getWebhookInfo`; if so, mark the Telegram scenarios unverified |
| Docs drift (HTML companion, generated guide) | med | §6 per slice; the build_guide test fails on a stale guide |

## 11. Open points for the owner
- **O1 (R13)** A reason never given now stays NULL forever; NULL means "not given". The alternative: extend `rider_thread_open` to stamp
  any of the rider's declined, thread-bound dispatches with no reason when the next job starts (a rider_threads.sql change + a SQL test).
- **O2 (R12)** REVOKE `dispatch_cancel_before_pickup` from PUBLIC/anon/authenticated? Not in this change; a to-do entry names the TS caller doc.
- **O3** When to delete `initial_handle_of_rider_response`: planned for S8 (one release after S5). Confirm the Telegram rider-bot phase R4 (offer taps through `dispatch_actions.respond_to_offer`, docs/telegram-layer.md) has run live; the to-do item says the function is superseded by it.
- **O4 (R19)** The separate confirm message is also used when the in-card edit fails (not only for a non-Telegram ref). Accept the wider fallback?
- **O5 (R20)** After pickup the card keeps Dropoff + Contact (Pickup dropped). Keep, or keep all three?
- **O6** After a cancel, the old offer message above the card still reads "✅ The job is yours". D1 keeps the offer unchanged, but the
  mismatch with "🚫 You cancelled this job" below it may confuse. Option: one `offer_closed(dc.msg_ref, order, "cancelled")` call in
  `cancel_delivery_before_pickup` after the RPC (the declined row keeps `channel_msg_ref`; `CLOSED_TEXT` in
  `ordelo/rider_messaging/telegram.py:35-43` needs a rider-worded entry such as "🚫 You cancelled · <order>", plus `OfferClosedReason`).
  Default in this plan: offer unchanged (D1).

## 12. Appendix: file index (by slice)
**S1**
- `ordelo_datamodels/dispatch/dispatch_cancel_before_pickup.sql` - status check inside the UPDATE; header.
- `ordelo_datamodels/agent_threads/job_close_thread.sql` - header correction only.
- `tests/sql/minimal_schema.sql` - add `delivery_detail` (+ `redispatch_dtts` if missing).
- `tests/sql/conftest.py` - `MIGRATION_FILES` gains the cancel RPC file.
- `tests/sql/test_dispatch_cancel_before_pickup_sql.py` - NEW.
- `docs/to-do.md` - R12 REVOKE entry.
- `ordelo_datamodels/ordelo-database-guide.md/.html`, `catalog.json` - regenerated.

**S2**
- `ordelo/agents/rider_agent.py` - pickup guard in `verify_restaurant_confirmation_code`.
- `tests/ordelo/agents/test_rider_agent.py` - the pickup guard tests.

**S3**
- `ordelo_datamodels/dispatch/rider_cancel_reason.sql` - NEW (RPCs, grants, seed).
- `tests/sql/conftest.py` - `MIGRATION_FILES` gains it.
- `tests/sql/test_rider_cancel_reason_sql.py` - NEW.
- `ordelo/cancel_reasons.py` - NEW wrapper.
- `tests/ordelo/fake_cancel_reasons.py` - NEW fake.
- `tests/ordelo/test_cancel_reasons.py` - NEW.
- `docs/telegram-layer.md` / `.html` - section-6 rows.
- Generated guide files - regenerated.

**S4**
- `ordelo/rider_messaging/job_card.py` - NEW pure view.
- `ordelo/rider_job_card.py` - NEW `load_details` / `redraw`.
- `ordelo/rider_messaging/port.py` - `job_card(view)`, `update_job_card`.
- `ordelo/rider_messaging/telegram.py` - `job_card(view)`, `update_job_card`.
- `ordelo/rider_messaging/whatsapp.py` - `job_card(view)`; `update_job_card` returns None (the list arrives in S5).
- `ordelo/rider_messaging/fake.py` - records both.
- `ordelo/rider_messaging/models.py` - new constants.
- `ordelo/rider_messaging/__init__.py` - exports.
- `channels/telegram/keyboards.py` - `rider_job_card_markup` replaces `rider_job_card_kb`.
- `channels/telegram/callbacks.py` - `cx` action; `RiderCancelReason`.
- `channels/telegram/replies.py` - `is_not_modified`, `is_gone`.
- `channels/telegram/rest_admin/order_cards/io.py` - imports them.
- `ordelo/agent_app_handlers.py` - `_send_delivery_instructions` through the view.
- `tests/ordelo/test_job_card.py`, `tests/ordelo/test_rider_job_card.py` - NEW.
- `tests/ordelo/test_rider_messaging.py`, `tests/channels/telegram/test_rider_jobs.py` - updated.

**S5**
- `ordelo/agents/rider_agent.py` - `card_note`, restoreCard, the forced branch, D7b, in-card confirm, the R3 cancel order, redraws, deletions (`awaiting_cancel_reason`, `capture_reason_for_cancel_before_pickup`, the terminate reason).
- `ordelo/agents/agent_runner.py` - `cancel_request`.
- `ordelo/agents/rider_agent_prompt.md` - :27, :48.
- `ordelo/job_exit.py` - `report_cancel`.
- `ordelo/dispatch_actions.py` - D7c call sites.
- `ordelo/rider_job_card.py` / `job_card.py` - `show_cancel=True`.
- `ordelo/rider_messaging/whatsapp.py` - the reason list.
- `channels/telegram/rider/jobs.py` - cx, `_strip_quietly`, `on_cancel_reason`.
- `watomation/on_callback_wa_handler.py` - `rider_cancel_reason`.
- `watomation/fapp_ordelo_agent.py` - `CallbackSelectionHandler`.
- Tests: `tests/ordelo/agents/test_rider_agent.py`, `test_agent_runner.py`, `tests/ordelo/test_dispatch_actions.py`, `tests/ordelo/test_job_exit.py`, `tests/regressions/test_p5_regressions.py`, `tests/regressions/test_p7_rider_agent.py`, `tests/watomation/test_on_callback_wa_handler.py`, `tests/channels/telegram/test_rider_jobs.py`.
- Docs: ADR 0011, ADR 0012, `docs/telegram-layer.md/.html`, `CONTEXT.md`, `GLOSSARY.md`, `docs/delivery_process.md`, `docs/dispatch_flow.md`, `docs/delivery_process_explorer.html`, `agents.md`, `docs/callback_handlers.md`, `docs/to-do.md`, `ordelo_datamodels/agent_threads/rider_threads.sql` (header text), `ordelo_datamodels/dispatch/delivery_dispatch.sql` (CALLED BY), generated guide.

**S6**
- `ordelo_datamodels/test_support/test_rider_telegram_jobs.sql` - STAGE 8-8d.
- `tests/sql/test_rider_telegram_jobs_script_sql.py` - updated.
- `docs/live-order-test-harness.md` - :17.

**S7**
- `docs/releases/verify-rider-cancel-job-card-<date>.md` - NEW.
- `docs/to-do.md` - close :109.

**S8**
- `ordelo/agent_app_handlers.py` - delete `initial_handle_of_rider_response`.
- `tests/ordelo/test_agent_app_handlers.py` - delete :87, :113.
- `docs/callback_handlers.md`, `docs/dispatch_flow.md`, `agents.md` - stale lines.
- `ordelo_datamodels/dispatch/delivery_dispatch.sql` - CALLED BY; generated guide.
- `docs/to-do.md` - close :69-70.
