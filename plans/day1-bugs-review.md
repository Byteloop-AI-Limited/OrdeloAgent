# Day 1 bugs — adversarial design review

16 December 2026 · **Request changes before implementation**

Reviewed the [requirements](day1-bugs-requirements.md) and [plan](day1-bugs-plan.md) against OrdeloAgent (719d3e0), restaurant-agents (e5111d0) and restaurant-frontend (262473c). This is a static review. The incident data and live drift observations are the plan author's evidence. I did not query production, run orders, change the plan or implement the fixes.

**D4 resolved by the owner after review.** Bob must explicitly choose to share his delivery code with Alice’s chat. Otherwise the code stays on his order page. The [revised plan](day1-bugs-plan.md#L159) records the choice. The findings below describe the original proposal and remain implementation checks.

## Spec

### 1. Blocker — an opt-out can leave the chat subscribed (R4.9, S6)

A buyer leaves updates checked, selects Continue to review, goes back with Edit, unticks updates, changes nothing else and continues again. The [frontend](../../restaurant-frontend/components/ordelo/CheckoutFlow.tsx#L317) excludes that preference from the order key. [Edit](../../restaurant-frontend/components/ordelo/CheckoutFlow.tsx#L571) returns to the same form. The [backend fingerprint](../utils_common/web_ordering/web_checkout.py#L351) excludes it too. For an unchanged address snapshot, the [replay branch](../utils_common/web_ordering/web_checkout.py#L431) reuses the unpaid order. Only the [creation branch](../utils_common/web_ordering/web_checkout.py#L546) decides whether to subscribe. The original subscription survives. The original S6 would also send a code there. Test withdrawal of the new code choice through the same sequence.

**Change** — apply the buyer's current preference to the same unpaid order before payment, under the existing ownership and idempotency checks. Make withdrawal stop that checkout's own binding. A stale retry must never re-enable a withdrawal. Keep one order and one payment. Test checked → unchecked, the reverse, refresh and delayed replay. Assert the resulting subscription and a denied code claim after withdrawal.

### 2. Decision resolved — a shopping link cannot identify the buyer (R4.2, D4)

The original [R4.2](day1-bugs-requirements.md#L69) assumed a one-use link. [ADR-0030](../../restaurant-agents/docs/adr/0030-ordelo-one-order-in-progress-per-chat.md#L39) and the [claim SQL](../ordelo_datamodels/ordering/ordelo_wa_entry.sql#L158) allow many checkout threads per token for 24 hours. The one-open-order rule does not stop sequential reuse. Subscriptions expire 23 h 50 min from link creation, so a late checkout can also miss the assignment entirely.

Alice forwards the link to Bob. Bob pays. The original proposal would have sent Bob's code to Alice's chat by default. [Checkout](../../restaurant-frontend/components/ordelo/CheckoutFlow.tsx#L462) warns about updates without mentioning the code. [ADR-0031](../../restaurant-agents/docs/adr/0031-ordelo-claimed-link-proves-chat-for-saved-details.md) accepts a different disclosure, where the link holder sees the chat's saved address.

**Owner decision** — ordinary updates can continue without a delivery code. Sharing the code defaults to off and applies only to the chosen order and originating chat. Test two checkouts sharing one token, a forwarded link, withdrawal and expiry before assignment.

### 3. High — final orders can still reopen through reads and repairs (R1.1, R1.5–7, S1–S4)

S1 protects staging and claiming. [Direct status](../ordelo_datamodels/notifications/ordelo_wa_progress.sql#L474) still reads the raw milestone. [The peer](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py#L599) uses it for replies. [Details](../ordelo_datamodels/notifications/ordelo_wa_progress.sql#L945) and [private link](../ordelo_datamodels/notifications/ordelo_wa_progress.sql#L1124) claims can seed a new thread with raw progress. [The peer then reconstructs open flags](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/progress.py#L555) outside the proposed backstop.

**Change** — have one SQL function return the effective chat milestone using the existing projection and the binding's prior final facts. Use it for staging, claims, direct status and thread seeding. Keep the peer guard. Preserve a staged final through the four-second wait, including when a new event supersedes its ticket. Test deletion followed by a manual status request and a fresh thread.

Check **both** affected orders' subscription states and latest ticket history as well as active checkpoints. A v11 regression already stored as current will pass a guard that only examines the last value. [S4](day1-bugs-plan.md#L135) gives a result for only one chat. Repair only confirmed remnants. A separate script's [asyncio.Lock](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/runner.py#L102) cannot serialize with the deployed worker. Use the running worker or a conditional write that refuses a changed checkpoint. Preserve unrelated open orders.

Extend stop-before-reset to [takeaway](../ordelo_datamodels/test_support/test_reset_takeaway_order.sql#L39) and review [clear_dispatch](../ordelo_datamodels/test_support/clear_dispatch.sql#L35). Test cleanup of an **open** order too. Stopping SQL updates alone leaves the [checkpoint-based entry gate](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/runner.py#L130) unaware.

### 4. High — a real payment update can disappear (R1.2–3, S1)

Suppose the chat saw cancellation for no answer, with hold release pending. Removing the summary changes the apparent reason to restaurant declined just as the hold is released. S1 rejects the entire snapshot and discards the release. A same-reason change from released back to pending would pass.

[The projection](../ordelo_datamodels/notifications/order_progress.sql#L156) gives cancellation precedence over completion in some cases. It [emits milestone payment only on cancellation](../ordelo_datamodels/notifications/order_progress.sql#L206), and [the peer](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/progress.py#L139) only renders it there. A refund after delivery cannot be promised by adding a boolean guard. The [release job](../utils_common/web_ordering/lifecycle.py#L140) explicitly excludes post-capture refunds.

**Change** — freeze fulfilment and cancellation reason, accept verified forward payment outcomes independently, and render payment-only news without repeating the cancellation. Identify the evidence for a completed refund after delivery or collection. If unavailable, record the missing source as an R1.3 dependency. Test combined reason change and release, payment regression, and a refund after delivery. Preserve ADR 0020's comparison contract or explicitly plan the migration.

### 5. High — two paths compete to send the code (R4.4–7, S7)

[Details verification](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/progress.py#L513) can claim the code during the four-second wait. [Order events](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/progress.py#L465) can call the separate sender even when no update was due. Whoever claims first wins. The [claim](../ordelo_datamodels/notifications/ordelo_wa_progress.sql#L1152) accepts old tickets and then picks the latest dispatch. An A ticket can consume B's release if the rider changes between claims. A fast pickup can also replace assignment with on-the-way before the first claim.

**Change** — give the assignment message priority while pending. Check the expected dispatch against the live dispatch in the atomic claim before consuming it. Keep one deterministic send path that holds the code only in memory. Define two exceptions explicitly. If the first visible state is already on-the-way, include the code there. If an invited customer proves access after the assignment message, preserve a one-time late release or explicitly choose page-only fallback. Never replay the assignment to create a combined message retroactively.

Claim-before-send is appropriate under R4.7. A timeout or crash can lose the **whole combined update**. Persist order state independently, record an unconfirmed attempt accurately, and never fall through to another sender. Test both race orders, a stale dispatch, STOP, reassignment, claim failure and provider timeout.

### 6. Medium — button and duplicate rules use incomplete evidence (R2, R5, S3, S8)

- A payment and fast decline can settle into one final claim. The [receipt SQL](../ordelo_datamodels/notifications/ordelo_wa_receipt.sql#L54) explicitly allows this case. The [first receipt](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/progress.py#L391) attaches Track order when a URL exists. [URL generation](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/progress.py#L499) permits final states. Check the open flag before attaching the action. Keep normal reply logic. Specify whether [Check status and Find order](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py#L470) are intentional exceptions to R2.1.
- A previous milestone can be persisted with no send. A greeting, order prefix, fallback or changed pickup time can also alter the words. Compare the final outgoing ordinary text per order at the [sender](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/send.py#L57). Record it on a successful provider return. A code message always bypasses suppression and resets the comparison without storing its text or a hash of the code. Test an unsent first update, two identical accepted messages and a changed collection time.

## Standards and complexity

### 1. Simplify S6 — independent permissions can coexist

An entry subscription can later obtain page proof. Replacing entry with page loses that distinction. The [page grant foreign key](../ordelo_datamodels/notifications/ordelo_wa_progress.sql#L270) also cascades on deletion. A normal grant typically outlives the subscription, but early revocation should not erase the dispatch claim record.

Keep page proof and its required columns intact. Record checkout code permission and the last claimed dispatch on the existing subscription. Verify the exact order and checkout thread at creation using [the existing receipt join](../ordelo_datamodels/notifications/ordelo_wa_receipt.sql#L104). Keep invitation defaults off. For linked checkouts require current eligibility and explicit permission. For invitation-linked chats retain the existing live page-proof requirement. Preserve the existing claim marker for active page-proven subscriptions on upgrade. This removes the nullable page fields, proof upgrade, and changes to rich offer, rich verification and private-link issuance. Test a mismatched checkout and an invitation rebind to the same number.

### 2. Resolve R4.6 and the mixed-version rollout

[ADR-0029 decision 6](../../restaurant-agents/docs/adr/0029-ordelo-peer-conversation-follows-sfcs-agent-pattern.md#L50) superseded the older checkpoint rule. [The existing release path](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/progress.py#L549) writes the code to private checkpoint state. This is distinct from ordinary message history. The [rider agent](../ordelo/agents/rider_agent.py#L1243) also logs both codes and includes the expected value in a wrong-code tool result. If R4.6 applies across Ordelo, the plan fails it today. If scoped to the customer peer's outbound releases, state that scope and track the rider disclosure separately. Supersede the affected decisions explicitly.

Install compatible SQL first, with new entry releases unavailable to the old peer. Deploy backend preference handling, then the new peer. Expose the checkout choice only after verification. Disable it before rollback. Verify the routed Fly app at [deployment](day1-bugs-plan.md#L301). The original plan named ordelo-wa-agg and [the manifest](../../restaurant-agents/apps/ordelo_agg/fly.toml#L1) says ordelo-wa-agent.

### 3. Keep S5 small and test the real schema

The trigger is reasonable for first dispatch transitions. Use an actual status change and preserve the first timestamp. Select both times for the matching dispatch. Cancellation writes [declined](../ordelo_datamodels/dispatch/dispatch_cancel_before_pickup.sql#L66). The [renderer](../channels/telegram/rest_admin/receipts/model.py#L562) already consumes both fields. No new Python abstraction is justified.

Define delivery time precisely. [Completion follows two awaited notifications](../ordelo/agents/rider_agent.py#L1264). If code acceptance is the intended instant, capture it before those waits or persist completion first after checking downstream dependencies. Two valid times can display the same HH:MM. Use known instants in tests, including London summer time, redispatch and a legacy row.

Use a targeted upgrade on existing tables and review the live function bodies before applying it. Whole files also contain [access changes](../ordelo_datamodels/dispatch/delivery_dispatch.sql#L291) and a [cron schedule](../ordelo_datamodels/restaurant_admin/restaurant_ready_adjust_notices.sql#L1222). A drift report alone cannot separate unrelated edits inside the same function. Update [the SQL fixture](../tests/sql/minimal_schema.sql#L168) and [loader](../tests/sql/conftest.py#L194) with only the needed DDL, trigger and helpers. Keep the outbound webhook trigger excluded. Verify the migration against the previous schema, then recheck drift. Live cleanup deletes data and needs separate owner approval.

## Future customer accounts

Membership can coexist with these fixes. Keep the [per-order W key and address snapshot](../utils_common/web_ordering/web_checkout.py#L457) for fulfilment and [page grants](../utils_common/web_ordering/order_access.py#L79) for scoped guest access.

When membership ships, map verified provider identities to one internal Ordelo member ID. For OpenID Connect providers, use the issuer and subject together as described in [OpenID Connect Core §5.7](https://openid.net/specs/openid-connect-core-1_0.html#ClaimStability). Associate the authenticated buyer with the order server-side. Allow guest checkout. Require deliberate verification before attaching past orders or linking another provider. Keep saved addresses and WhatsApp permissions independent.

**Acceptance scenario** — Bob signs in with Google on Alice's link. Bob owns the order in his history. Alice gets only the messages Bob authorized. Neither account adopts the other's addresses. Stopping WhatsApp updates leaves Bob's order history intact. This rule is enough to guide today's design. Defer account tables and provider abstractions until membership work begins.
