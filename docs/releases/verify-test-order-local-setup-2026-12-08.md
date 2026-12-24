# Ordelo WhatsApp thread resolution and retention verification

8 December 2026. Ran against live Supabase with the OrdeloAgent, restaurant storefront and Ordelo WhatsApp peer running locally behind the existing test routes. The Telegram kitchen and rider taps ran through the deployed webhook handlers and the shared database. [Implementation plan](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/ordelo-wa-conversation/thread-resolution-and-retention.md)

## Rollout

Applied the destination allocator, order claims, checkout entry and stale-thread job in one transaction at 00:32 UTC. The first apply rolled back successfully. The committed apply and the final rolled-back re-apply matched across the function definitions, grants, legacy columns and cron registrations checked. Twelve expected signatures were present. The affected entry and invitation signatures still accept the legacy argument. The migration leaves the legacy columns for a later cleanup. [Operations](../ordelo-wa-operations.md) · [Cleanup](../to-do.md#ordelo-whatsapp-peer-ordelo_wa-fences-added-6-dec-2026)

The full scratch drift comparison requires PostGIS and pgvector, which the local test cluster did not have. The rolled-back re-apply covered the live objects in the migration.

## Tests

- Isolated OrdeloAgent database and selected contract tests. 890 passed, one skipped. The two `test_restaurant_notices_script_sql` stage-0 failures and `test_master_pymodels::test_restaurant_master_get_admins_fetches_live_column` also failed on clean HEAD.
- OrdeloAgent progress, checkout and database documentation tests. 655 passed, two skipped.
- restaurant-agents full suite with disposable Postgres. 584 passed. `test_bnat_identity_is_app_owned` also failed on clean HEAD. Peer Ruff checks passed.
- The isolated checks cover all four claim kinds after closure, routing by subscription destination, unchanged marketing prompt and activity time on outbound allocation, checkpoint retention and the 24-hour boundary. Peer tests cover a silent cap close, the notice condition and send failure, duplicate versions, and retention clearing after delivery, collection and cancellation.

## Live evidence

- **Inactivity notice.** The customer asked for the Strikers menu at 00:32. The peer issued the menu link. With the idle setting at three minutes, the shared cron hook returned 202 at 00:36. Thread suffix `c39a16` closed, and the notice appeared in WhatsApp Web.
- **Payment after closing the chat.** The original menu link still linked checkout. The test order `STRK-QTBP-20` contained two TEST3100 items. Simulated authorisation at 00:38 opened thread suffix `d4a72e33` and sent the payment card without a greeting. Version 1 was due and accepted. The checkpoint had the order seed, `welcomed=true` and `retain_thread=true`.
- **Status and terminal transition.** The Telegram kitchen accepted the order. The rider accepted, picked it up and completed it through Telegram. WhatsApp Web showed the payment, preparing, assignment, on-the-way and delivered cards. After customer status questions in the same thread, the peer answered that the order was on its way. Dispatch and delivery became `completed` at 00:42:42 UTC. Version 5 was due and accepted at 00:43:00 UTC, and “Your order was delivered” was visible in WhatsApp Web. The checkpoint recorded `delivered` and `retain_thread=false`. The intervening questions added customer messages, so that thread cannot serve as the silent-close check.

Collection completion has no Telegram action. Telegram can mark a collection order ready. The live run used the delivery terminal transition and covered the collection retention transition in isolated tests. The owner’s order `STRK-RDXU-35` was left alone. Its only subscription was already stopped, so it could not demonstrate retention.


- **Silent close and private-details retry.** After the customer conversation closed, the completed test order's full page requested a WhatsApp proof code at 00:47. The claim created thread suffix `f42c1b01` with no customer messages and `retain_thread=false`. The cron hook accepted it for closure. By 00:52:12 the database showed it inactive and WhatsApp Web showed no notice or consent card after the proof message. At 00:52:45 a repeat request created thread suffix `acffa493`. The live checkpoint retained exactly one introductory system message, no customer messages or profile name, and the delivered milestone. The code was left unused.

The first details check exposed a verification error. A read-only session setting from the evidence script leaked into pooled connections, interrupting a peer checkpoint write and a stale-thread run. I removed session-level settings from the evidence scripts, reset the three affected pooled connections found in the checks, and reran the details request. The post-reset cron tick closed the order-only thread, and the retry persisted the complete checkpoint. Private-detail sends now checkpoint their inputs synchronously before invoking the send node. The peer pane showed no matching failures after the reset.

At 00:46:29 the read-only ORDELO_WA selector snapshot counted two eligible threads, zero retained threads, and zero missing checkpoints. The test order's live checkpoint showed the retention flag before delivery and its clearance afterward. The configured idle-skip rule for a retained thread was exercised on isolated Postgres. The customer turns during the live delivery refreshed the idle clock.

## Cleanup

The timeout was restored to 10 minutes and verified at 00:53 UTC. The shared stale-thread cron remains active every minute. The test order's order-updates-only stop was confirmed in WhatsApp. Delivery is complete with zero inflight rows and zero unstopped subscriptions for the test order. Routing and webhooks stayed in place. The local services used their existing reload behaviour. The test run used the two-item checkout guard. The prior basket quantity was not recorded independently.

## Additional scenarios at the default idle timeout

The follow-up used the same live database and test routes with the timeout at 10 minutes. The previous test chat, suffix `acffa493`, was active with retention cleared at 01:03:23 and closed by 01:05:27. The inactivity notice appeared in WhatsApp Web.

The direct Strikers storefront order `STRK-HRFF-21` contained two TEST3100 items and used simulated payment. The checkout had no chat-link checkbox. The tracking page offered **Get updates on WhatsApp**. Before opening it, the order had zero subscriptions and zero invitations. Opening the link created one invitation and still left zero subscriptions. After Send in the designated WhatsApp chat, the database showed one live subscription, and WhatsApp answered with the current collection estimate. The order remained a regular web sale without an Ordelo sales credit row.

The kitchen accepted the order through the deployed Telegram handler and marked it ready for collection. WhatsApp Web displayed the ready update, and version 1 was due and accepted. The peer received the order-event wake. Outbound progress left the chat's last activity at 01:05:24, the invitation Send time.

Added regression cases cover retention while either of two linked orders remains open, stale selection using the latest root checkpoint despite legacy flags and child checkpoints, and idle closure with either an unused link or a live claimed checkout. The focused results were 421 passed for OrdeloAgent, 92 passed for the peer with isolated Postgres, and 39 passed across six frontend test files. Frontend tests needed Node 26's experimental Web Storage disabled so jsdom could supply storage.

At 07:27:58 UTC, the ready-for-collection order still had an active WhatsApp thread after 6 hours 22 minutes without inbound activity. At least one stale-thread cron run succeeded after the 10-minute cutoff. The live selector classified the thread as retained and ineligible for termination, with a root checkpoint present.

The order-updates-only stop was confirmed in WhatsApp. Final database checks showed the collection ready, zero inflight rider rows, zero active subscriptions for the test order, and the checkpoint retention flag cleared. The system timeout remained at 10 minutes.
