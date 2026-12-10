# ADR 0021: Guided demos share one engine, with a thin adapter per bot

## Status

Proposed 10 Dec 2026 (owner decisions in the restaurant-demo grilling session). It becomes Accepted when the restaurant demo's live loop passes (see the "Restaurant demo verification record" in [`docs/telegram-surveys.md`](../telegram-surveys.md#restaurant-demo-verification-record)). The SQL for the restaurant demo is not yet applied to live.

## Context

The rider bot has a guided demo. A linked rider sends `/demo` and practises a delivery with dummy messages. It was built as one package, `ordelo_surveys/demo/`, around the rider's story: accept an offer, type two codes. The lifecycle code and the story sit in the same router.

The restaurant-admin bot now needs a demo of its own: a practice order. The admin accepts an order, chooses a pickup time and follows the kitchen receipt. The lifecycle is the same as the rider's:

- `/demo` starts a Demo run and abandons any active one.
- Every step change is a compare-and-set before the next bubble is sent.
- A tap is always answered, and a failed send abandons the run.
- A Replay button starts a new run, and the first answer to the recap question is final.
- An answer of "No" alerts ops, and a run expires after a time limit.

The stories differ. The rider types codes and waits for a timer. The restaurant demo has only button taps. It also needs a guard against a real order waiting for Accept or Decline, because the practice card sits in the same chat as real cards.

The storage is already shared: `t_survey_run` and the `t_survey_run_*` RPCs. They are rider-only in two places. They resolve the person through `rider_master`, and they accept only a fixed list of step names.

## Decision

1. **One engine owns the Demo run lifecycle.** `ordelo_surveys/demo/engine.py` holds `/demo`, the `DemoTap` (`dm1`) handler, compare-and-set before send, recording message ids, Replay, the recap question and its answer, the ops alert, `process_once` and loading the demo JSON once. [ADR 0011 Amendment 4](0011-telegram-operations-messaging-stays-in-ordeloagent.md#amendment-4---22-october-2026-selective-telegram-inbox) applies: every handler runs through `channels/telegram/inbox.py:process_once`, so an update runs at most once.
2. **The engine has no step graph and no timers.** An adapter names a transition (a `Move` from one step to another) and the engine runs it. The engine does not know the steps of any demo. A timer, such as the rider's 5-second wait, belongs to the adapter.
3. **Each bot supplies a thin adapter.** It provides the definition (path and validator), the identity and refusal at `/demo` (`gate`), the live-work refusal at a tap (`live_refusal`), the bubbles (`intro`, its own sends, `option_reply`), optional typed input and the wording (`wording`, `ops_alert`). The adapters are `ordelo_surveys/demo/rider/router.py` and `ordelo_surveys/demo/restaurant/router.py`. `ordelo_surveys/demo/registry.py` maps a `bot_key` to its package for the operator CLI.
4. **The demo JSON names its bot.** `bot_key` in the demo JSON is read in SQL by `t_survey_run_start`. It is `rider` when absent, otherwise `rider` or `rest_admin`. A saved demo cannot change its `bot_key`. No new run RPC is needed for a new bot.
5. **`t_demo_identity` is the SQL identity seam.** `t_demo_identity(p_bot_key, p_tuid)` returns `(ref, name, tcid)` for a linked rider, or for a linked admin who is on a restaurant's admin list, and no row for anyone else. The run RPCs call it. `t_survey_run_advance` accepts any step matching `^[a-z0-9_]{1,12}$` except `done`, because each adapter owns its step names and only `t_survey_run_answer` completes a run. The run RPCs add the generic keys `ref` and `name`. They keep `rider_id` and `rider_name` for the rider bot.
6. **A demo never competes with real work.** The rider adapter ends a run when the rider has a live job. The restaurant adapter asks `t_admin_awaiting_order` at `/demo` and at every tap, and fails closed. The demo never writes to `t_sent_messages` and never calls the real card or receipt handlers.

## Consequences

- A new demo is a definition, a validator, bubbles and an adapter. It does not repeat the lifecycle, and it needs no new SQL if it fits `t_survey_run`.
- A fix to the lifecycle (a race, a lost update, a missing answer to a tap) is made once and covers both demos.
- The engine stays small and testable. A test in `tests/ordelo_surveys/demo/test_engine.py` checks that it has no timers.
- The rider demo's behaviour does not change. Its dry-run output and tests stayed identical through the extraction.
- The SQL changes are additive and not yet applied to live. They must be applied before the code that calls them is deployed.
- An adapter that wants a feature the engine lacks must ask the engine for it. The restaurant demo needed the real card's toast, so `Move` gained an optional `toast`. It also needs the Telegram user id in `live_refusal`, which the engine does not pass yet. The restaurant adapter currently runs its guard at the start of `on_tap` instead, because `live_refusal` does not receive the user id.
- The restaurant demo reads real orders through the guard. The guard is a courtesy, not a lock: a real order can arrive between the check and the next bubble. The banner and `dm1` buttons on every demo bubble keep it apart from the real card.

## Considered and rejected

- **Copy the rider demo and adapt it.** It is fast, but two copies of the compare-and-set, Replay and failure handling would drift apart. A race fixed in one would stay in the other.
- **A declarative step graph in the engine.** The demo JSON would list steps, transitions, timers and typed input, and the engine would run them. The two stories differ in kind (typed codes and a timer against button taps and a guard). A graph that covers both would be a small language to build, test and document, for two demos. Plain adapter code is simpler.
