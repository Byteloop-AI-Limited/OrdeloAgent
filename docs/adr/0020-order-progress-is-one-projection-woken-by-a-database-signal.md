# ADR 0020: Order progress is one projection, and the chat is woken by a database signal

## Status

Accepted. Proposed 8 Dec 2026 (owner decisions Q10b, Q13 to Q15). The change signal (P3) and the shared projection (P4) are on production: a read-only check on 23 Dec 2026 found all eight `order_progress_changed` triggers, and `ordelo_wa_progress_state` and `ordelo_wa_status` both call `order_progress`.

## Context

A web order's progress is shown in two places.

- **Order status page.** It pulls the progress when opened. Python `customer_order_view.derive()` builds it.
- **Ordelo chat.** It is pushed an update when the progress changes. SQL `ordelo_wa_progress_state` builds it, `ordelo_wa_stage_order_events` compares it with what was last sent, and a ticket wakes the peer.

The two projections read the same facts with different rules and disagree in nine places. Three of those are visible to the customer:

- The page shows a completed refund as "being refunded" forever.
- Only the chat has the "accepted" step.
- Neither can show "collected".

Waking the chat depends on Python paths remembering to call `customer_notifier.publish()`. Restaurant accept and pickup-time changes publish nothing, and an instance running older code may not wake the peer. Those updates wait for the minute sweep. On 8 Dec 2026 two of the four updates for STRK-BDUB-25 were delayed by 20 to 40 s for this reason.

## Decision

1. **One projection.** `order_progress(order_number, at)` is the only SQL function that derives order progress. It returns:
   - the page's `display_status` and payment, cancel-reason, pickup, confirmation, timeline and timing facts;
   - a `milestone` sub-object, the chat's comparison key, which is byte-identical to the former `ordelo_wa_progress_state` and does not depend on `at`.

   The page's Python becomes an adapter that adds only detail-level parts and redaction (ADR 0005, 0009, 0016, 0017). `ordelo_wa_progress_state` becomes an adapter over `milestone`.
2. **Columns first.** Current status columns decide progress. Customer events are evidence only where no column exists (capture, release).
3. **One vocabulary** for cancel reasons (`no_rider`, `not_answered`, `restaurant_declined`, `cancelled_by_restaurant`) and payment outcomes (`release_pending`, `refund_pending`, `released`, `refunded`) on the page and in the chat.
4. **One change signal, owned by the database.** Deferred constraint triggers on the order tables call `order_progress_changed()` at commit, once per changed row. Extra calls are harmless, because staging compares projections. The tables are `order_customer_event`, `food_order`, `delivery_summary`, `takeaway_summary`, `delivery_dispatch` and `web_payment_release`.
   - The function stages the chat ticket and posts the peer wake with `pg_net`, which sends only after commit and is discarded on rollback.
   - It sets `lock_timeout` to 200 ms and catches every error, so it never blocks or rolls back a kitchen, rider or payment write.
   - The pg_cron minute sweep stays, as recovery only.
   - Python `publish()` no longer wakes the peer.
5. **The page stays pull.** It needs no signal, because it reads `order_progress` when opened.
6. **Final progress is frozen per chat binding.** On first staging delivered, collected or cancelled, save the milestone. Subsequent reads retain its state and reason. For a cancellation only, payment may advance from release_pending to released, refund_pending to refunded, or released to refunded. A post-delivery refund has no evidence source today.

## Consequences

- No code path can forget to wake the chat, and it doesn't matter which instance made the write.
- The page reads fresh progress; a chat binding retains its final progress even if underlying test data is reset. The page's refund wording is fixed.
- This is the first use of pg_net in this database, so it is smoke-tested before it is relied on. Existing triggers keep the synchronous `http_post` until they are next edited (`docs/to-do.md`).
- This is consistent with ADR 0019: the trigger is an immediate reaction to a row change, not a retry schedule. pg_cron still owns recovery.
- The migration that introduces `order_progress` must leave every active binding's `milestone` byte-identical, or rewrite `staged_state` and `sent_state` in the same transaction. Otherwise live chats re-send their current status.

## Considered and rejected

- **Python publish only, with more call sites added.** Every new path must remember the call, and an older deployed instance still misses it.
- **Synchronous `http_post` from the trigger.** It blocks the writing transaction on HTTP and fires before commit.
- **Keeping two projections and only fixing the wake.** The nine disagreements would remain, and every future status change would need two edits.
