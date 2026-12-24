# OrdeloAgent to-do

Open items that are known but deliberately not fixed yet. Each entry says where it was found, why it matters and
what "done" looks like. Remove an entry when it is done and say so in the commit message.

## Carried over from finished plans (added 23 Dec 2026)

What was still open in plans that are otherwise done. The plans are in git history (`761bdf30`).

### Open to the public

- [ ] **URGENT: `GET /restaurant-details/<REST_REF>` needs no sign-in and returns admin phone numbers.** Confirmed on
  production on 23 Dec 2026 (`watomation/fapp_ordelo_agent.py`). Done when it needs a service key or a sys-admin session,
  or no longer returns `admins`. Check its callers first.
- [ ] **`POST /internal/cache/reset` and `/restaurant-base-url-cache/reset` need no sign-in** (same file). Anyone can make the
  app reload its configuration. Restaurant apps and the environment switch call them, so agree one key with those callers.

### Environment control

- [ ] **Delete `notebooks/prod_deployment_checker.py`.** It switches services without the audit. ADR 0023 calls it retired,
  but the file is still there.
- [ ] **`wren_agent` points at a test host that no longer runs.** Set its live value or remove the target.

### Web ordering launch checks

- [ ] **Keep private links out of logs.** `/o/<token>` opens an order. Mask it in the ingress, Amplify and backend access logs, then
  check that a real token does not appear in any of them.
- [ ] **Mobile accessibility.** Lighthouse score of 90 or more on the town, menu, checkout and order pages.
- [ ] **Monitoring.** Decide which web-order failures raise an alert and who gets it. `job_web_price_audit` runs, but no
  destination for its alerts was agreed.
- [ ] **Prove one web collection capture on a real payment**, from order to captured charge.
- [ ] **Require contact details at checkout.** `WEB_CONTACT_REQUIRED` is an environment setting that is off unless set, and
  while it is off an order without a name and phone is accepted (ADR 0025). Confirm the deployed storefront sends both, then set it.
- [ ] **Business and legal details** on the site: confirm the trading name, address and contact shown to customers.

### Ordelo WhatsApp chat: ideas agreed but not built

- [ ] **Overwatch takeover.** A support alert links to the conversation in the System dashboard. An authorised person reads it,
  takes over and replies from there, and Ordelo sends the reply into the chat. The assistant stays quiet until they hand back.
- [ ] **Customer asks the rider to call.** Ask "Yes, share my number" or "No, thanks" first. On yes, share the number with the
  assigned rider only, after rechecking the customer, order and rider. Never put it in the order notes, show it to the
  restaurant or keep it in the assistant's history. Silence means no. Never promise a call. Consent covers that rider only:
  ask again if the order moves to another rider.
- [ ] **Approximate arrival time.** After pickup, work it out from a fresh rider location. Say how old the location is, never
  promise a time, and say nothing if the location is stale or the lookup is slow. `utils_common/maps_service/address_resolver.py`
  is synchronous with no timeout, so it needs both fixed first.
- [ ] **Rider questions to the customer, and replies back**, through the existing agent threads.
- [ ] **Message a customer after 24 hours.** WhatsApp needs an approved template once the reply window closes; there is none, so
  updates stop. The customer must send a new invitation from the order page.
- [ ] **Reopen the same basket from a new menu link.** Each new `?via=wa` link starts an empty basket, so a customer who asks for
  the menu again loses their items. Carry the earlier basket key in the link.
- [ ] **Membership and restaurant settlement** are designed but not built:
  [plan](../plans/ordelo-wa-conversation/README.md).

## Customer receipt (22 Dec 2026)

How it works: [operations section 15](ordelo-wa-operations.md).

- [ ] **Release the printed receipt.** Built: the order page prints only the receipt, says "paid" only once the card is charged,
  and never prints the handover code. Done when the frontend is deployed and one real order has been printed from a phone.
- [ ] **Check the WhatsApp resend live.** The SQL is live since 22 Dec 2026 and the Fly app was released later that day (v17),
  after the receipt commits. Done when a linked customer asks for a receipt in the live chat and gets it.
- [ ] **Check the automatic receipt for very large orders.** It is always sent as a message with a button, which WhatsApp limits to
  1,024 characters. The new resend falls back to plain text above that; the automatic one (`progress.py`, `graph.py` redeem) does
  not. Not seen in practice.

## ELAS runs on the anon key (found 18 Dec 2026)

- [x] **Redeploy ELAS with the service key.** Done 19 Dec 2026 (owner): `elai` `87ea3b8` (both Supabase clients use
  `service_key`) was built, pushed and deployed to App Runner `elas-agg`. Checked by the owner the same morning: a WhatsApp
  "Hi" to Elai Salisbury at 10:16 greeted the customer by name, so the `customer_master` read works. Still to confirm from
  the service logs: no `permission denied` (42501) on the next ELAS order's `verify_if_payment_complete`. Minor: the
  `headers` property in `elai/config/pg_setting.py` still sends `Authorization: Bearer` with the anon key, so PostgREST
  runs those calls as anon; only `utils_common/db_utils/sbase_rest_ops.py` uses it, and only archived modules import that.
- [ ] **LATER (owner, 19 Dec 2026: do not change `customer_master` permissions yet): full revoke from `anon`.** Live today
  (stage 1 of the web customer contact change, `core/customer_master.sql`): RLS on, `authenticated` revoked, TRUNCATE,
  REFERENCES and TRIGGER revoked from `anon`, and policy `customer_master_anon_non_web` limiting `anon` to
  `cust_id !~ '^W'` rows, so web contact rows are hidden while WhatsApp rows stay readable and writable with the anon key.
  The owner wants to keep this until it is known what else still reads the table with the anon key. Before the change:
  list every anon-key client of `customer_master` (ELAS raw `headers` above, the paused `sfcs-agg`, any restaurant-frontend
  or script use, the SECURITY INVOKER `init_delivery` / `init_takeaway` / `insert_delivery_detail` called as anon) and check
  the PostgREST logs for anon requests on the table. Then: drop the policy, `REVOKE ALL ... FROM anon` in
  `core/customer_master.sql`, revoke anon EXECUTE on those three functions, apply with a migration file and re-check with
  `drift_check.py`. Note `t_housekeeping` is still unscheduled (see below): the reveal's `no_receipt` check relies on the
  30-day ledger purge being longer than the 24 h window, which holds whether or not the purge runs.

## ELAS delivery ELAS-BCFR-20: confirmation code not checked (found 20 Dec 2026)

The fixes were built on `feature/elas-move-delivery-support`. Decisions are in restaurant-agents ADRs 0036 to 0038. **Status 21 Dec 2026:** the SQL is applied to production (11:26 GMT; the Failed Delivery switch was removed later that day and applied the same way) and all four restaurant-agents apps run the branch on Fly (`elas-agent` v1, `sfcs-agent` v15, `bnat-agent` v16, `ordelo-wa-agent` v16). OrdeloAgent on port 3100 runs the branch from a laptop checkout; `restaurant.ordelo.app` still runs the old storefront. `ELAS_APP_URL` and the ELAS WhatsApp callback point at `elas-agent.fly.dev`. Live run report: `docs/releases/2026-12-21-elas-live-run-report.md`.

- [x] **The rider agent must check a confirmation code whenever the rider sends one.** Done and checked live 21 Dec 2026 (ELAS-VJTW-22: a bare restaurant code, then 77 and 44, reached the verify tool; the payment capture was recorded): a bare
  one- to three-digit reply reaches the verify tool in code (D15). Original finding: rider thread
  `ORDELO-dispatch-1691`: the rider sent `60`, the correct restaurant code, five times. The agent asked for the code
  again or told the rider to double-check it, without calling `verify_restaurant_confirmation_code`. It called the tool
  only after the rider wrote that the restaurant had confirmed the code. The model (`gpt-4.1-mini`) decides whether to
  call it: a replay with no tools executed called it 0 of 15 times on the real history. Pickup was recorded at 19:28
  for a 19:09 pickup time, and the customer then refused the food as cold.
  Done when: a two-digit reply on an unverified job reaches the verify tool without depending on the model (as the
  cancel taps already do in `agent_node`, `ordelo/agents/rider_agent.py`), for both the restaurant and customer codes,
  with a test that has pickup reminders in the history.

- [ ] **Check the payment capture state before releasing a payment.** The no-rider path now does. The restaurant decline
  paths (`_handle_restaurant_decline`, delivery and takeaway) and `web_ordering/lifecycle.release` still release without
  reading `payment_capture_state`, so an order that was already charged could be told its hold was released. Done when
  all three check it, as `handle_no_rider_found` does.
- [ ] **The payment service has no idempotency key and no status lookup.** A capture whose answer was lost stays
  `requested` and alerts Overwatch, and a person must look in Stripe. Done when the payment service offers either one.
- [ ] **`dispatch_complete_func` is executable by PUBLIC.** Its answer changed on the branch, its grants did not. Restrict
  it to `service_role` once every caller is confirmed to use that role.
- [ ] **Unknown callback on the SFCS WhatsApp account (found 21 Dec 2026).** `EmbeddedSignupApp` is a second subscribed app
  and its callback for this account is a host that is in none of our repositories. The owner must say whose it is; if
  nobody's, remove the subscription and review who has access to the WhatsApp account.
- [ ] **CHKS cannot enter test mode.** `chks_menu`'s id sequence (6) is behind the largest id (49), so the mode switch's menu step fails. My failed switches on 21 Dec 2026 moved the sequence; CHKS itself is `live`. Done when the sequence is set past the largest id (owner declined this on 21 Dec 2026). The false drift this once caused in `ordelo_env status` is fixed in code: drift now compares with the last committed switch, so a failed attempt is not drift (applies once the code is deployed).
- [ ] **Two `next dev` servers (ports 3000 and 3001) share one `.next` folder** and overwrite each other's chunks (404s, "Verifying session…"). Give one of them its own `distDir`, or run only one.
- [ ] **Old menu links stay valid.** Checkout opened from an earlier menu link works without a confirmed address (found 21 Dec 2026, S4). Done when the order page refuses a link whose address card was never confirmed or was replaced.
- [ ] **Delete the legacy ELAS app** (App Runner `elas-agg`). The 48-hour watch after the cutover to `elas-agent` has passed. Its `/details` returned 500 and it has no cache-reset route.
- [ ] **Old open chats in the legacy ELAS app were not closed.** Restaurant-agents ADR 0037 says the cutover closes them. Count them first; the owner must approve the exact count before any write.
- [ ] **`elas-agent` never idles.** `fly_config` lists only `bnat-agent` and `sfcs-agent` (checked 23 Dec 2026), so `fly_idle_suspend()` skips it. Done when a row is added, or the owner decides it should always run.
- [ ] **Abandoned non-final ELAS and CHKS orders:** 15 from Feb to Aug 2026 plus the unpaid test draft ELAS-VJTW-21. Decide whether to close them; nothing was deleted.
- [ ] **Drift check, 21 Dec 2026** (local run without pgvector; ACL differences are PG17 noise): none of the 31 functions changed by this release differs from live. Older drift remains: `job_rider_offer_alerts` body differs (live vs file; not touched by this release), `restaurant_admin.is_tester` (added by `migrations/restaurant_mode_p1.sql`, in no table file), cron `job_t_order_alerts` and `job_fly_idle_suspend` unscheduled in files, `job_pause_sweep` schedule (live `*/5`), and the 11:00 vs 12:00 enquiry jobs. The 16 live objects with no file are the orphan S1 `ordelo_wa_*` objects already listed under the WhatsApp section (owner decision needed before any drop).
- [ ] **Typed yes is judged by the model.** The address-confirmation guard is relaxed against plan line 76 on purpose (D6: "ok" is not a confirmation; a plain "yes" or "yes please" is). Revisit if a stray yes ever confirms an address.
- [ ] **Not yet verified live:** S6b after a no-rider cancellation (wait for `ELAS_DELIVERY_TIMEOUT_TIME`, 10 min), the fixed customer notice on an order that has a support case, and S11 (SFCS and BNAT smoke, skipped by the owner).
- Decided, no work planned here: refunds stay manual and are never promised (D11); codes 77 and 44 stay (D18).

## Public-key access found during the web-contact run (19 Dec 2026)

Read-only live check, 19 Dec 2026:
- **`reset_customer_first_interaction(text, boolean)` is executable by `anon` and `authenticated`.** It is a local-testing helper (`notebooks/local-testing-using-db-updates/reset_customer_first_interaction.sql`) that deletes a phone's chat, profile and draft state when called with `true`. The anon key is public (storefront), so anyone could wipe a customer's Ordelo WhatsApp state. Revoked from `PUBLIC, anon, authenticated` on 19 Dec as part of the web-contact stage-1 apply (service role and `postgres` keep it); the notebook file now carries the REVOKE.
- **`customer_master` gave `anon` and `authenticated` every table privilege, including TRUNCATE**, which RLS does not filter. Stage 1 (plan `plans/web-customer-contact/plan.md` §8.1) enables RLS with the anon fallback policy (`cust_id !~ '^W'`), revokes `authenticated`, and revokes TRUNCATE, REFERENCES and TRIGGER from `anon`. The full anon revoke waits for ELAS to move off the anon key (section above).
- `init_delivery`, `init_takeaway` and `insert_delivery_detail` are SECURITY INVOKER and executable by `anon`. Under the fallback policy an anon caller only sees non-web customer rows, which is all ELAS uses. Revoke their anon execute with the full revoke.

## Ordelo WhatsApp database follow-ups (14 Dec 2026)

- [ ] **Commit the live-applied SQL.** Live is ahead of the repository commit; re-applying the owner files from `de52c02` would revert the unpaid checkout and grace changes. Compare and commit the working definitions; see the [run report](releases/verify-test-order-local-setup-2026-12-14-ordelo-wa-unpaid-checkout.md).
- [ ] **Account for the checkout grace config row.** `ORDELO_WA_CHECKOUT_GRACE_MINUTES = '15'` was added to `ordelo_config` on 14 Dec, with other columns copied from the stale-minutes row. Record its lifecycle alongside the committed rollout.
- [ ] **Find an appropriate checkout name source.** The claim's `customer_name` fallback is normally null: checkout stores a synthetic W-key, not a typed customer name. Decide whether and where to collect a name before relying on this fallback.

## Restaurant menu link from the Ordelo WhatsApp chat (deferred, 15 Dec 2026)

The owner planned this and chose not to build it yet. The full plan is in
[`plans/ordelo-wa-conversation/restaurant-menu-link-plan.md`](../plans/ordelo-wa-conversation/restaurant-menu-link-plan.md). It covers the owner decisions D1-D9, a code map with every call site, the Codex workers and the agent-chrome checks.

- [ ] **Open menu goes straight to the named restaurant.** When a customer explicitly asks to order from one restaurant ("order from Chai Place"), the card should open `/town/<town>/<restaurant_slug>?via=wa&entry=…` instead of the town page. Today it always opens the town (`restaurant-agents` peer `links.py`, `storefront.py`, `graph.py` `ConversationActions.menu`). Done when the plan's release steps (section 8) are complete and ADR-0029 has its amendment.
- [ ] **Known storefront bug, also needed for the item above:** a `via=wa` link that lands directly on a restaurant page loses `entry`. This happens in restaurant-frontend `app/(web)/town/[town]/[rest]/page.tsx`, where the basket redirect and the old-slug and wrong-town redirects rebuild the URL without it. The order is then not linked to the chat. No chat link lands there today, so nothing is affected yet. Done when all three redirects keep `entry` and a test covers landing directly on the page (plan section 4.1).
- [ ] **Before starting:** commit the 15 Dec loose-name matching, agent instructions and storefront nicknames on `feature/wa-support` (plan section 0) if they are not committed by then. Check the plan's line numbers again too.

## Database findings (live check, 16 Oct 2026)

Found while organising `ordelo_datamodels/`. The owner chose to record these as follow-ups; the organisation work
documents them but does not change live behaviour. The full review of 16 Oct is in git history (`761bdf30`),
`plans/ordelo-database-gate1-review.md`.

- [ ] **URGENT: rotate the Fly tokens.** The `fly_config` lock-down is live (checked 23 Nov 2026: RLS on, anon and
  authenticated get 42501, `fly_idle_suspend()` and `job_fly_idle_suspend` at `*/15` active), but before that the anon key
  could read both tokens (`bnat-agent`, `sfcs-agent`; `updated_at` still July/August 2026). Done when both tokens are
  replaced (`fly tokens create deploy -a <app>`, update the row and `updated_at`, revoke the old token in Fly).

- [ ] **Schedule `job_payment_init_reconciler`.** `migrations/ordelo_agg_r1.sql` says to run it every 2 minutes, but
  `cron.job` has no such job (still so on 23 Dec 2026), so payment-init reconciliation is not running. The owner deferred
  it on 1 Oct 2026 ("not wanted yet"). Done when the job is scheduled, or the owner decides to drop it, and its SQL file says so.
- [ ] **Schedule `t_housekeeping`.** Telegram inbox and sent-message retention (`tgram_inbox_retention_days`,
  `tgram_ledger_retention_days`) never runs. Done when the job runs nightly and `telegram/t_housekeeping.sql` shows it.
- [ ] **Create the `t_invites` phone-normalise trigger.** The function `t_invites_normalize_phone()` is live but the
  trigger that calls it is not, so `t_invites.phone_number` is stored as typed. Done when the trigger exists live.
- [ ] **`job_restaurant_confirmation_timeout` is superseded by `process_restaurant_confirmation()` + `restaurant_confirmation_policy()`** (confirmation timeout action, ADR 0014). If the orphan is still on live after the rollout, drop it rather than reviving it.
- [ ] **Decide on `job_restaurant_confirmation_timeout`.** It is documented (`docs/delivery_process.md`, `.specify/design/`)
  but not scheduled; the 10-second `process_restaurant_confirmation` job appears to have replaced it. Done when it is
  either scheduled or moved to `_orphans/` and the docs say which job handles timeouts.
- [ ] **Fix or drop `match_documents()`.** It declares `id uuid` but `documents.id` is text, so calling it raises
  (byteloop_agent/documents.sql).
- [ ] **Apply or drop the unapplied indexes.** `idx_thread_active_rest_ref_last_access`
  (`migrations/add_stale_thread_dispatch_index.sql`) and the two `rider_location` indexes were never created live.
- [ ] **Lock down `job_process_owntracks()`.** It is `SECURITY DEFINER` and still executable by PUBLIC/anon/authenticated
  on live. (`fly_post()` was confirmed locked down on 23 Nov 2026 and its file now carries the active `REVOKE`.) Done when
  it is revoked from PUBLIC/anon/authenticated live and its file carries the active `REVOKE`.
- [ ] **Security review of row-level security.** RLS is off on most tables (`rider_master`, `restaurant_master`,
  `customer_master`, `delivery_*`, `takeaway_summary` …) while restaurant-frontend reads several of them with the
  publishable (anon) key. Only `t_*`, `web_*`, `wa_location_*` and `order_access_grant` have RLS.
- [ ] **Remove dead Python.** `ordelo/agent_app_handlers.py::process_dispatch_response_from_rider_sync` (only caller of the
  live `dispatch_accept_func`) is never called; several modules still query the legacy `foodorder` / `orderitem` tables,
  which have never received a row.
- [ ] **Decide on the orphan candidates** listed in `ordelo_datamodels/_orphans/` (live objects with no caller anywhere):
  keep, or drop with explicit approval.
- [ ] **Replace scattered `.table()` calls with one wrapper module per capability** (CLAUDE.md, database rule 3).
- [ ] **Rotate the Supabase database password.** A fragment appeared in local tool output during the live check (not
  sent anywhere).

## Rider bot findings (design session, 22 Oct 2026)

Found while planning the Telegram rider bot ([ADR 0011, Amendment 3](adr/0011-telegram-operations-messaging-stays-in-ordeloagent.md#amendment-3---22-october-2026-rider-bot-phases-r0-r6)).
Not fixed by that plan unless a phase says so.

- [ ] **`job_close_thread` header does not match live.** `agent_threads/job_close_thread.sql` says it is "called from Python,
  not by pg_cron"; the owner says the stale-thread close is a scheduled cron job. Read `cron.job` and make the file show
  the live schedule (`drift_check.py`).
- [ ] **`job_close_thread` can say goodbye to customers.** It selects idle threads of EVERY agent except `WEB` and its payload
  has no `agent`, so `delivery_hooks.close_threads` cannot skip anything: idle restaurant-agent customer threads
  (`ELAS-…`) get "Ending the conversation…" from Ordelo's WhatsApp number (their threads are not closed, because
  `make_threads_inactive` is scoped to the ORDELO agent). Phase R2 makes the rider path close only `ORDELO-dispatch-*`
  rows; done when the job itself filters by agent (or the owner records that it is intended).
- [x] **`fapp_ordelo_agent.py /threads` and `/debug-state-by-thread` query `from_number`,** a column the `thread` table no
  longer has (renamed to `recipient`). Fixed in R2 (both use `recipient`; debug reads never create or touch a thread).
- [ ] **Race-hardening of rider assignment** (ADR 0011 point 4): `dispatch_response` reads state and writes separately.
  Deferred by D48; Telegram does not make it worse.
- [ ] **Rename `wa_location*`** to channel-neutral names now that Telegram locations are built (R5: `receive_current_location`, with `receive_whatsapp_location` kept as an alias). Cosmetic; touches many files.
- [ ] **Retire the location wire-source mapping.** Telegram locations are stored as `telegram_current` but sent to restaurant-agents as `whatsapp_current` (`wire_source()` in `ordelo_datamodels/wa_location_pymodels.py`), because its callback validates exactly two values. Done when restaurant-agents accepts `telegram_current` and the mapping is removed.
- [ ] **Admin roster P2 and P3.** P1 is live (roster, contact-share link, `/channels`, sys-admin UI). P2 flips `WHATSAPP_FOLLOWS_CHANNELS` and makes `whatsapp_phones()` honour channels (linking stops WhatsApp). P3 deletes the TRANSITION invite fallbacks and retires `t_invites`. Plan: `plans/restaurant-admin-roster-onboarding-plan.md`.
- [ ] **Admin membership changes are not in the settings audit** (15 Dec 2026). `admin_membership_add/remove/reorder` and `admin_set_name` keep only `added_by` / `removed_by` on the membership row and write no `restaurant_settings_audit` row (`p_by` is "reserved" in the person functions). Tester RPCs separately retain `added_by` / `removed_by` in `restaurant_tester_membership`; this item remains open for regular memberships and person edits. The ordelo-restaurant-update skill accepts this for now and reports before/after itself. An audited operator wrapper would be a SQL change.
- [ ] **The last unpaused admin cannot pause alerts** (D52). The guard checks the roster in force: active memberships in `live` or `closed`, the restaurant's testers in `test` after rollout. `/off` is refused if no other rostered admin would remain unpaused. Manage regular memberships in the sys-admin page or via the membership RPCs; adding a regular member does not change the test roster.
- [ ] **Bring the pause sweep onto its planned schedule.** Live `job_pause_sweep` is active at `*/5 * * * *` (confirmed 23 Oct); `availability/job_pause_sweep.sql` targets `* * * * *`. Apply the whole job file when the owner wants one-minute messages, then verify `cron.job.schedule`, `command` and `active`. The five-minute schedule only delays reminder and back-on messages; `is_paused()` still changes availability on time.
- [ ] **Pause taps and the inbox review.** `rp1:` / `ap1:` taps use `process_once` (so a redelivered tap cannot restart a break after `/on`); include them in the inbox review below.
- [ ] **Delete `agent_app_handlers.initial_handle_of_rider_response`.** Superseded by `ordelo/dispatch_actions.respond_to_offer`
  (R4, shared by WhatsApp and Telegram); it has no production caller left. Delete with its tests after R4 has run live.
- [ ] **Two agent turns on one rider thread can overlap.** A Telegram text (run in the background), a job-card tap and a
  hook can reach the same thread at the same moment; LangGraph then interleaves state updates. WhatsApp has the same gap
  today. A per-thread lock (in-process `asyncio.Lock` keyed by thread id, or `pg_advisory_lock`) would serialise them.
- [ ] **`rider_master` holds Telegram ids with RLS off.** Part of the existing row-level-security review; `tuid`/`tcid` are
  now readable with the anon key.

## Rider alert findings (23 Oct 2026)

- [ ] **Overwatch rider alerts never reach Telegram.** Found on test order `STRK-TEST-231130`: the 🔴 "🚨 … collected but
  has not delivered — 38 min past the pickup time" message reached WhatsApp but not Telegram. It is the `ops` audience:
  `notify_ops_rider_alert` (`utils_common/waba_utils/wa_senders.py`) sends only through `WALogger.critical()` to the
  numbers in `ordelo_config.overwatch_list`, with no Telegram sink. The restaurant-admin alert (`rest_admins` audience,
  🛵 wording) goes to both channels through `restaurant_notifier.notify(RiderAlert(...))`, so the restaurant side is
  not the gap. Done when the owner decides whether overwatch should also be told on Telegram and, if yes, a Telegram
  sink sits beside `WALogger` (the rider bot's onboarding alert in `channels/telegram/rider/router.py` uses the same
  WhatsApp-only logger) and the ops alert calls it, with tests.
- [ ] **Restaurant admins get no "collected but not delivered" alert on either channel by default.**
  `rider_alert_to_rest_admins_delivery_intervals` defaults to blank (inactive), so only the overwatch message above
  fires for that phase. Done when the owner sets a value (for example `30`) live and checks the 🛵 message arrives on
  WhatsApp and Telegram (runbook step 8b in `dispatch/job_rider_pickup_alerts.sql`), or records that it stays off.
  Live `ordelo_config` values were not checked when this was logged.

## Telegram inbox review (due 15 November 2026)

- [ ] **Decide whether to retire the remaining Telegram inbox protection.** The 22 Oct change limits
  `t_inbox_claim` / `t_inbox_finish` to consequential handlers, but a new protected update still makes
  two HTTPS calls and database writes. Review duplicate-update logs and old `processing` / `failed`
  rows; verify that order, invite and signup RPCs tolerate repeated delivery; and prove a replacement
  dedupe key or equivalent guard prevents repeated rider agent turns (text and job-card taps) and
  duplicate offer-decline cancellation and duplicate cancel / reason taps (the reason RPC is idempotent). Done when the evidence and a keep-or-remove decision are
  recorded, with duplicate-delivery tests for every path before removing the RPCs or table.

- Rider offer alerts: correct the `job_create_dispatch.sql` header, which implies open offers block later batches.
- Add `rider_offer_alert` retention to `t_housekeeping()` when housekeeping is scheduled.
- `respond_to_offer()` writes `status_update_dtts` with the app server’s naive local clock; consider using database `now()`.


- Protect `dispatch_cancel_before_pickup` against a concurrent pickup with a database-level atomic transition. Fixed in `ordelo_datamodels/dispatch/dispatch_cancel_before_pickup.sql` (status check inside the UPDATE); applied live 2026-12-08 (drift_check clean for it). Delete this entry once it is applied live and the pickup guard is deployed.
- `job_close_thread()` is still unscheduled (no pg_cron job, no Python caller); no rider thread needs it after the cancel change, which closes the thread at the cancel itself (ADR 0012 Amendment 2).
- R12: `dispatch_cancel_before_pickup(p_dispatch_id)` is still executable by PUBLIC (any anon or authenticated caller can cancel any assigned job). It is not revoked in the cancel-card change because a TS caller documents it: `restaurant-frontend/.codex/skills/ordelo-db-ops-ts/SKILL.md:82` (`supabase.rpc("dispatch_cancel_before_pickup", ...)`). Owner decision: confirm no frontend or other caller uses it, then `REVOKE ALL ... FROM PUBLIC, anon, authenticated; GRANT EXECUTE ... TO service_role;` and update that skill doc and the SQL SECURITY header.

## Telegram portal links and restaurant dashboard (added 19 Nov 2026)

Built and verified on 19 Nov (offline, isolated SQL and live through the tunnel). The decisions and verification evidence are in [ADR 0017](adr/0017-portal-access-is-decided-per-request-in-sql.md) (portal links) and [ADR 0018](adr/0018-restaurant-dashboard-settings-are-audited-and-enforced-at-order-creation.md) (dashboard settings, closures, hidden items, reports). The live verification loop is the [verify-test-order-local-setup skill](../.claude/skills/verify-test-order-local-setup/SKILL.md). The SQL is applied live; the code is NOT deployed.

Failures that predate this work (seen 19 Nov; treat any other failure as new):
- `tests/ordelo_datamodels/test_master_pymodels.py::test_restaurant_master_get_admins_fetches_live_column`
- `tests/test_datamodels_standard.py::test_header_paths_exist[platform/fly_config.sql]`
- `tests/utils_common/order_management/test_restaurant_decision.py::test_describe[auto_decline-None-auto-declined]`
- `tests/sql/test_restaurant_notices_script_sql.py::test_stage0_*` (2)
- restaurant-agents ruff F821 in `notebooks/update_callback_url.py`

Rollback, if needed after deploy:
1. Stop advertising first: clear the overwatch chats' scoped menus and remove `/sysadmin` from the router. The default menu never had it.
2. Keep `REST_DASHBOARD_HOURS_EDITS` off.
3. If a closed date or hidden item is active, clear the data (Remove / Show) rather than reverting the guard.
4. The audit, milestone and hidden-item tables are additive; keep them.

- [ ] **Deploy order: restaurant-agents left.** Checked 23-24 Nov 2026: restaurant-frontend and OrdeloAgent (`27e6928`) are deployed and both default bot menus are republished (restaurant bot has `/manage`, rider bot has `/portal`). Still to do: commit and deploy restaurant-agents' date-aware `service_hours` (uncommitted on 23 Nov) to `sfcs-agent`, `bnat-agent` and the ELAS/CHKS service.
- [ ] **Closed dates gate.** `ordelo_config.REST_DASHBOARD_HOURS_EDITS` is `STRK,CRDO,CHAI,CRMS` since 23 Dec 2026 (owner). It opens closed dates in the System dashboard and hours editing in those restaurants' own dashboards. Checked the same day: the live `ordelo-wa-agent`, `elas-agent`, `sfcs-agent` and `bnat-agent` all contain the date-aware reader (`parse_dates`), so ELAS, CHKS, SFCS and BNAT are no longer blocked by it; adding them is the owner's decision.
- [ ] **Hidden items on WhatsApp.** The `MENU_API_URL` service (restaurant.byteloop.ai) is not in any connected repo; it does not filter hidden items. The order guard refuses them at order creation; filtering the WhatsApp menu needs the service's owner.
- [ ] **drift_check.py** could not run locally (scratch Postgres has no pgvector/PostGIS). A targeted read-only comparison of all 47 new or changed functions found no drift.

**Owner live testing, 19 Nov.** Passed: Telegram taps (`/manage`, the System dashboard button, `/sysadmin`, the scoped menu, rider `/portal` and `/my_jobs`), My alerts round trip, orders still created, access removal, Reports, menu hide, restaurant-admin updates in sys-admin, and config edits. Two tests are still pending:

- [ ] **Test closed dates (owner live test pending).** Use the STRK test restaurant only. Do not enable ELAS/CHKS, BNAT or SFCS until the new restaurant-agents is deployed: its old reader crashes on a `dates` key and would stop WhatsApp ordering.
  1. Turn editing on: `UPDATE ordelo_config SET config_value = 'STRK' WHERE config_key = 'REST_DASHBOARD_HOURS_EDITS';`
     - Expected: the STRK dashboard's Actions, "Closed dates and hours" card no longer shows "Editing hours … is not switched on" and its Save buttons are enabled.
  2. Close **today** from a time that has already passed: "Close early at…" with a past time, then Save date.
     - Expected: "Closing at HH:MM on <date>." The date is listed under the form.
     - Expected: `restaurant_master.service_hours_json -> 'dates' -> '<today>'` holds today's earlier intervals cut at that time.
     - Expected: sys-admin, Restaurants, STRK, "Recent changes" shows `Hours on date (<today>)` by your number via dashboard.
  3. Open the STRK storefront through the tunnel.
     - Expected: it shows closed, and the next opening skips today.
  4. Try a web checkout with a `TEST3100` basket (or use a checkout tab opened before step 2).
     - Expected: refused with `restaurant_closed`. No `food_order` row is created. In SQL, `create_food_order_with_items` raises `P0C01 order_refused: closed_date`.
     - Also check the message the customer sees: that copy is untested.
  5. Close a future date "Closed all day".
     - Expected: stored as `[["00:00","00:01"]]` and listed as "Closed all day".
     - Expected: the evening before that date stops at midnight (no overnight spill into it).
     - Expected: the day after uses the normal weekly hours.
  6. In sys-admin, Restaurants, STRK, save the weekly hours unchanged.
     - Expected: the `dates` overrides are still there afterwards.
  7. Remove both dates with "Remove", then undo one of the earlier changes from "Recent changes".
     - Expected: after Remove, `service_hours_json` has no `dates` key and the STRK weekly hours are exactly as before.
     - Expected: undoing a change that is no longer current says "changed since".
  - Note for WhatsApp testing (after restaurant-agents is deployed): an overwatch number bypasses venue hours in the restaurant agent (`accepts_new_order` / `is_open`, restaurant-agents `docs/caching_system.md`), but the database order guard has no overwatch bypass. An overwatch tester on a closed date can therefore reach checkout, and then order creation refuses it (`P0C01`). Test with an ordinary customer number to see the normal closed message.
  8. Turn editing off: `UPDATE ordelo_config SET config_value = '' WHERE config_key = 'REST_DASHBOARD_HOURS_EDITS';`
     - Expected: the card shows the "not switched on" note again, and a save answers `disabled` (HTTP 403).
- [ ] **Test WhatsApp `/login` and `/sysadmin` (owner live test pending).** These only exercise the new code when Meta's WhatsApp webhook for the Ordelo number points at the tunnel (`https://rider-agent-test.ordelo.app`), or after OrdeloAgent is deployed. Otherwise the old production code answers.
  1. From an admin number that admins several restaurants (…0754), send `/login`.
     - Expected: one message, "Here's your dashboard. Each link expires in 30 minutes and works once:", then one `Manage <restaurant>: <link>` line per restaurant (no separate CHKS line; ELAS covers it).
     - Expected: each link opens the right restaurant's dashboard, and a second open shows "Session expired".
     - Expected: `auth_sessions` gets one `rest_admin` row per restaurant with `principal_id` = the WhatsApp number.
  2. From a number on no restaurant's admin list, send `/login`.
     - Expected: "You are not a registered restaurant admin." and no `auth_sessions` row.
  3. From an overwatch number, send `/sysadmin`.
     - Expected: "Here's your sys-admin dashboard. Link expires in 30 minutes and works once:" with one `/sys-admin/activate/…` link that opens the system dashboard and works once.
     - Expected: one `sys_admin` row in `auth_sessions`.
  4. From an admin number that is not in overwatch, send `/sysadmin`.
     - Expected: "You are not authorized as sys-admin." and no row.
  5. WhatsApp link previews.
     - Expected: the preview WhatsApp fetches must not use the link up. It is still unused until you tap it (the page only activates on the browser's automatic POST).
- [ ] **pgFormatter breaks some SQL that `format_sql.py` does not catch.** On 19 Nov, formatting the new files changed the JSONB operator `#-` into `# -` (`restaurant_setting_write`) and broke the `%%` escapes inside a dollar-quoted `format()` string (`rest_admin_menu_list`). The guard compares code with whitespace removed, so it missed both; `tests/sql` caught them and the files were restored unformatted. Until `scripts/datamodels/format_sql.py` keeps operator tokens and dollar-quoted bodies intact, do not run it on `restaurant_admin/restaurant_settings.sql`, `restaurant_admin/restaurant_service_hours.sql` or `ordering/menu_item_visibility.sql`, and always run `pytest tests/sql` after formatting. These 11 files are deliberately unformatted: `admin_dashboard/auth_sessions.sql`, `admin_dashboard/rest_admin_reports.sql`, `availability/pauses.sql`, `core/restaurant_master.sql`, `ordering/create_food_order_with_items.sql`, `ordering/menu_item_visibility.sql`, `ordering/order_intake_guard.sql`, `restaurant_admin/admin_roster.sql`, `restaurant_admin/rest_admin_dashboard_alerts.sql`, `restaurant_admin/restaurant_service_hours.sql`, `restaurant_admin/restaurant_settings.sql`. Fifteen other files were already unformatted before this work.

## Menu tables (added 23 Nov 2026)

- [ ] **Fix the stale `bnat_menu` column defaults.** `bnat_menu` was created as a copy of `sfcs_menu`, so `branch_link`
  defaults to `https://sfc-salisbury.co.uk` and `branch_name` to `Salisbury` (and its table comment says "This is a
  duplicate of sfcs_menu"). Every live row sets both explicitly and the ordelo-menu-refresh inserts do too, so nothing is
  wrong today. Done when `ordelo_datamodels/core/menus.sql` and live use BNAT defaults (Orpington and the BNAT site link)
  or drop the defaults, applied with owner approval.

## Web storefront launch (24 Nov 2026)

- [ ] **Remove `webOrderingEnabled` and `{REST}_WEB_ORDERING_PAUSED` (code merged; the rows
  remain).** Mode `closed` is the only per-restaurant stop. New restaurants are inserted `closed`, then switched to
  `test` once the menu exists. Left: delete the three unused `ordelo_config` rows for CHAI, CRDO
  and ELAS (seen on 23 Dec 2026; the delete needs the owner's approval).

- [ ] **Prepare Strikers for real orders after the test period.** The owner is using STRK for testing.
  Keep its storefront, `dummy` rider town and `TEST3100` item available for that work. At commercial cutover,
  set `restaurant_master.city` to Orpington, agree trading hours and order cutoffs, take the test item off public sale,
  and verify an ordinary STRK delivery goes to Orpington riders.
- [ ] **Verify the payment service before promoting the storefronts.** A colleague is working on it. Confirm explicit
  CRMS, CRDO and STRK merchant routing and check BNAT's live route. Done when each merchant's authorization, correct
  payout, return links, receipt, delivery and collection capture, and decline/no-rider release are proven. Verify
  the corresponding Wren test flow where it is used for launch tests.
- [ ] **Agree and verify delivery pricing.** A colleague is working on the pricing service. Review the shared
  CRMS/CRDO/STRK profile and BNAT's separate profile with them. Done when intended areas, minimums, fees and rider
  payouts are verified with representative local and boundary quotes for each venue.
- [ ] **Confirm staff and rider readiness.** Name the staff covering each venue and the rider cover for each
  launch window. Verify the restaurant's alert, acceptance, pickup-time selection, kitchen receipt and escalation
  flows using the intended channels. Rehearse `python -m ordelo_env plan|apply --to closed <REF>` on one restaurant,
  then `--to live`, and confirm an order already in progress remains trackable. Keep confirmation of message delivery separate from successful transport calls.
- [ ] **Add a second order-alert admin at Strikers, and check Creams.** The owner knows Strikers has a single admin and
  expects that to change. On 25 Nov the live roster showed one Telegram recipient at STRK (plus one on WhatsApp) and one
  Telegram recipient at CRMS (none on WhatsApp). Under the two-minute auto-decline, an alert that person misses is a lost
  order. Done when each venue has at least two linked recipients and a test order reaches both.

## Found by the local test order run (25 Nov 2026)

Evidence is in the [25 November report](releases/verify-test-order-local-setup-2026-11-25.md).

- [x] **Retire the checkout session once its order is paid.** Fixed and verified locally on 25 Nov, not yet committed or
  deployed. `web_checkout.resume()` refuses a checkout with a paid order, so the storefront starts a new one; `create()`
  refuses to replay a paid order's key. Deploy OrdeloAgent first; the frontend change is only the message for a stale tab.
- [ ] **Decide whether declined and no-rider orders count in the restaurant dashboard totals.** `v_admin_orders_daily`
  sums gross and "your cut" over every order in `v_admin_orders`, including declined and timed-out ones (STRK on 25 Nov:
  `STRK-MZTY-22` and `STRK-UCBX-23` counted).
- [ ] **Reword the fallback card after an admin accepted.** When an admin taps Accept but picks no pickup time, the card
  says "Auto-accepted (no answer in time)" and the kitchen receipt says "Accepted automatically".

## Moving SQL hook calls to `app_hook_post()` (added 27 Nov 2026)

Decided in [the scheduling plan](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/telegram-rider-invite-alert-schedule.md). `platform/app_hook_post.sql` is the
one place that reads `ORDELO_APP_URL`, applies the fallback and timeout, and POSTs to an OrdeloAgent hook. Only the new
jobs from that plan use it at first. Move each function below the next time it is edited, not as one bulk change. Done
for a function when its inline `ORDELO_APP_URL` lookup, slash trim and `http_post` are replaced by `app_hook_post()`,
its `tests/sql` test still passes, and its header names the helper under `REQUIRES`.

- [ ] **Cron jobs.**
  - `dispatch/job_rider_offer_alerts.sql`: `job_rider_offer_alerts()` → `/rider-hooks/offer-alerts`
  - `dispatch/job_rider_pickup_alerts.sql`: `job_rider_pickup_alerts()` → `/delivery-hooks/rider-pickup-alerts`
    (six `ORDELO_APP_URL` references)
  - `telegram/t_order_alerts.sql`: `job_t_order_alerts()`
  - `restaurant_admin/restaurant_ready_adjust_notices.sql`: `job_t_receipt_refresh()` → `/telegram/rest-admin/order-alerts`
  - `availability/job_pause_sweep.sql`: `job_pause_sweep()` → `/pause-hooks/sweep`
  - `rider_location/job_null_or_outdated_location.sql`: `job_null_or_outdated_location()` → `/location-hooks/null-or-outdated-location`
  - `payment/job_payment_init_reconciler.sql`: `job_payment_init_reconciler()` → `/payment-hooks/init-reconciler`
    (also unscheduled, see above)
  - `agent_threads/job_close_thread.sql`: `job_close_thread()` → `/thread-hooks/close-threads`
  - `dispatch/enquire_shift_availability.sql`: `enquire_shift_availability()` → `/delivery-hooks/shift-availability-enquiry`
  - `restaurant_admin/enquire_admin_availability.sql`: `enquire_admin_availability()` → `/delivery-hooks/admin-availability-enquiry`
- [ ] **Trigger and workflow functions.**
  - `delivery/delivery_summary.sql`: `restaurant_updates_whook()`, `delivery_summary_timedout_whook()`, `rider_pickup_alert_reschedule()`
  - `dispatch/delivery_dispatch.sql`: `delivery_dispatch_whook_statement()` → `/delivery-hooks/delivery-dispatch`
  - `dispatch/delivery_inflight.sql`: `delivery_inflight_whook()` → `/delivery-hooks/delivery-inflight-graph-init`
  - `dispatch/notify_missed_dispatches.sql`: `notify_missed_dispatches()` → `/delivery-hooks/notify-missed-dispatches`
  - `rider_location/rider_location_event.sql`: `rider_location_event_update()` → `/location-hooks/notify-rider-location-event`
  - `takeaway/takeaway_summary.sql`: `takeaway_restaurant_updates_whook()`, `takeaway_pickup_time_whook()`
  - `restaurant_admin/restaurant_ready_adjust_notices.sql`: the ready / adjust-pickup notice functions
- [ ] **Out of scope for the helper.** `agent_threads/job_terminate_stale_active_threads.sql` posts to each
  restaurant's own `base_url`, not `ORDELO_APP_URL`. `platform/fly_post.sql` calls the Fly API. Leave `platform/ordelo_post.sql`
  as the operator helper. Functions in `_orphans/` are not migrated; decide on them under the orphan item above.

## Synchronous hook calls inside cron transactions (added 11 Dec 2026)

Found from ELAS-GKSH-28 (11 Dec 2026, 17:18:58-17:19:53 UTC): `process_delivery()` set the order to `timedout`, and
`delivery_summary_timedout_whook()` waited on `/delivery-hooks/delivery-timedout` with a synchronous `http_post` (5 s
curl timeout, no exception handler). The route did the payment cancel and all notices before answering, which took
longer than 5 s, so `http_post` raised. The whole `process_delivery` statement rolled back, the next 5 s tick did it again,
and the app finished every request: 11 failed runs + 1 success in `cron.job_run_details`, "No rider found" sent 12 times,
and no order in the system progressed for 55 s. Fixed in code: the route answers at once and the work runs once per
order behind `claim_delivery_hook()` (`delivery/delivery_hook_claim.sql`). Still open:

- [ ] **Audit the other hooks a cron transaction waits on.** These have no exception handler, so a slow answer rolls back
  the cron job and re-fires: `delivery_dispatch_whook_statement()` (insert by `job_create_dispatch()` → `/delivery-hooks/delivery-dispatch`),
  `delivery_inflight_whook()` (`job_assign_dispatch()` → `/delivery-hooks/delivery-inflight-graph-init`),
  `notify_missed_dispatches()`, `delivery_detail_update_whook()`, `sync_delivery_inflight()`. Done when each route is checked to
  answer before any slow call (and is idempotent) or the trigger is changed deliberately.
- [ ] **No-rider work can be lost if the app dies after answering.** The route now answers before doing the work, so
  the cron commits `timedout` at once; if the process restarts (deploy, Fly suspend) before the background task finishes,
  the kitchen is never told and the payment is never released. The synchronous trigger only retries when the app does not
  answer within 5 s at all. Done when `delivery_hook_claim` gets a completion marker (e.g. `completed_at`, set after the
  last step) and a sweep re-runs timed-out orders whose claim is missing or never completed. Moving the trigger to
  `app_hook_post()` / `pg_net` should wait for that sweep.
- [ ] **`delivery/delivery_summary.sql` GOTCHAS said every trigger swallows errors.** It was wrong for
  `delivery_summary_timedout_whook()` (corrected 11 Dec 2026). Check the same claim in the other headers.

## Customer notifier sweeps: move SQL-only steps out of Python (added 27 Nov 2026)

Phase 2 of [the scheduling plan](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/telegram-rider-invite-alert-schedule.md) uses **option B**. pg_cron
replaced the `lifespan` loop (`customer_notifier.run_sweeper`, now deleted), but the Python sweeps stay as they are and
`job_customer_outbox_sweep` / `job_web_lifecycle_sweep` wake the app **every minute, even with nothing due**. This is a temporary exception to the "POST only when
something is due" rule in `agents.md`. Each minute adds one HTTP request and one sweep.

- [ ] **A-lite: housekeeping to SQL.** Move WEB-thread expiry (`web_session_meta.expires_at`) and the
  `web_rate_limit` / `order_access_grant` (`status_only`) prunes from `web_ordering/lifecycle.sweep()` into the
  cron job. The job then POSTs only when `web_payment_release` has due rows (`completed_at IS NULL AND
  next_attempt_at <= now()`) or `notification_outbox` has unattempted due rows (`status='pending' AND attempts=0
  AND next_attempt_at <= now()`). The release claim, the cancel calls and outbox dispatch stay in Python.
- [ ] **A: outbox repair to SQL (optional, after A-lite).** Move subscription and outbox seeding and the
  "interrupted attempt → failed" update from `customer_notifier.sweep_pending()` into SQL. This must keep ADR 0006
  (no retry after an HTTP attempt). Needs `tests/sql` cases matching `tests/utils_common/test_customer_notifier.py`.
- Impact to re-check before either step: customer status callbacks (web tracking page and the restaurant-agents
  callback for WhatsApp orders), web payment release for restaurant-declined, no-rider and late-paid orders (the
  sweep is the only code that cancels the payment), checkout session expiry, storefront rate limits and
  tracking-page grants.

## Ordelo WhatsApp peer (ORDELO_WA) fences (added 6 Dec 2026)

- **Remove the legacy chat routing fields in a later migration.** Remove `ordelo_wa_entry.chat_thread_id`,
  `ordelo_wa_subscription.chat_thread_id` and `ordelo_wa_order_event.chat_thread_id` after checking deployed callers.
  Remove `p_chat_thread_id` from `ordelo_wa_entry_create` and `ordelo_wa_redeem_invitation` and drop each old signature
  in the same transaction so PostgREST resolves the named arguments. Review archived A6(a)/(b) and claimed-checkout
  wording when revising old plans. The stale job already documents `thread.retain_thread` as a legacy field. The
  current contract is in the [thread resolution and retention plan](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/ordelo-wa-conversation/thread-resolution-and-retention.md).

- ~~**Apply before the first ORDELO_WA thread exists.**~~ Done 7 Dec 2026 (~16:40 UTC, before the first peer thread at 17:07 UTC): both selectors applied live; cron still calls only `job_terminate_stale_active_threads_new` (the old shim stays inactive). `agent_threads/job_close_thread.sql` and the `_new` selector in `agent_threads/job_terminate_stale_active_threads.sql` now exclude agent `ORDELO_WA` and `ORDELO_WA-` thread ids. Neither change is applied to live. Until then the Python guard in `delivery_hooks.close_threads()` skips peer threads, and the stale selector's four-character `restaurant_master` join already drops them. Apply both, then run `python scripts/datamodels/drift_check.py`.
- ~~**Rider thread SQL has no agent predicate.**~~ Done 7 Dec 2026: `rider_thread_describe`/`_touch`/`_close` exclude the ORDELO_WA namespace (applied live; `tests/sql/test_rider_threads_sql.py`). `rider_thread_touch` / `rider_thread_describe` (`agent_threads/rider_threads.sql`) look threads up by exact id only. Peer ids never reach them today (only rider dispatch ids are passed), but add an explicit namespace check before any caller can pass an arbitrary id.
- **Orphan S1 objects on live (found 7 Dec 2026, left in place).** Live Supabase still has the removed S1 entry-path objects: tables `ordelo_wa_challenge`, `ordelo_wa_shopping_claim`, `ordelo_wa_shopping_scope`, `ordelo_wa_peer_command`, `ordelo_wa_peer_nonce`, and functions `ordelo_wa_issue_shopping_claim`, `ordelo_wa_mark_challenge_delivery`, `ordelo_wa_peer_complete`, `ordelo_wa_peer_consume_nonce`, `ordelo_wa_peer_reserve`, `ordelo_wa_scope_status`, `ordelo_wa_start_challenge`, `ordelo_wa_verify_challenge`. No current code or `ordelo_datamodels` file defines them, and RLS is on for every table. Owner decision needed before any drop. Prepare a reviewed cleanup script, and get explicit approval for that exact drop.

- **The claim fence is in code, not grants (found 7 Dec 2026, S4 W1).** `ordelo_wa_subscription`, `_delivery` and `_invitation` are revoked from `anon`, `authenticated` and `service_role`, so their tables are reachable only through the `ordelo_wa_*` RPCs. But `service_role` can execute `ordelo_wa_claim`, `_finish` and `_stage_progress` (after the ADR-0029 cutover: `ordelo_wa_order_event_claim`, `_order_event_finish` and `_stage_order_events`), and the backend's direct pool connects as `postgres`, which owns everything. So the OrdeloAgent backend, and the Fly restaurant agents that share the `sbase_ordelo_*` service key, could claim at the grant level. Only the code keeps them out: nothing outside `restaurant-agents/apps/ordelo_agg` calls `ordelo_wa_claim`. Option: a dedicated `ordelo_wa_peer` Postgres role with the claim and finish grants, for the peer's key only. Matrix: [ordelo-wa-operations.md](ordelo-wa-operations.md#1-worker-inventory-and-fencing).
- **Live DDL on these tables waits for Supabase backups (found 7 Dec 2026).** Two `supabase_admin` `pg_dump` sessions (30 and 90 minutes old) held share locks on every `ordelo_wa_*` table. A queued `ALTER TABLE` blocked the live `ordelo_wa_stage_progress` sweep until it was cancelled. Always apply with `SET LOCAL lock_timeout = '3s'` and retry once no `pg_dump` is running.
- ~~**Two ordelo_wa SQL headers don't follow the 13-section standard.**~~ Done 7 Dec 2026: `ordering/ordelo_wa_order.sql` and `admin_dashboard/ordelo_wa_sales.sql` now carry the standard header (comment-only change; `tests/test_datamodels_standard.py` passes).
- **Unused switch rows (7 Dec 2026).** `ordelo_config.ORDELO_WA_PROGRESS_MODE` and `ORDELO_WA_PROFILE_MODE` are no longer read (owner removed every gate). Deleting them needs explicit approval. Until then, never re-apply an old committed `ordelo_wa_progress.sql` (see [operations §3](ordelo-wa-operations.md#3-stop-sends)).
- **`wa_chat.py say` reliability (7 Dec 2026).** Headed typing into WhatsApp Web sometimes interleaves with other keystrokes; the helper checks the box too early and refuses. Make it clear the box, type, wait, and send only on an exact match (the S3 run did this by hand).
- ~~**S5 has no live run yet.**~~ Done 7 Dec 2026 (STRK-RPKP-29; see the S5/S1a release report).

- **Drop `ordelo_wa_entry.claimed_thread_id` (added 8 Dec 2026).** Every checkout now claims a shopping link through `ordelo_wa_entry_checkout` (ADR-0030 in restaurant-agents). The old column is still written on the first claim for compatibility. Drop it, and its UNIQUE constraint, once the claim table has been live for 24 hours and nothing reads the column (grep `claimed_thread_id`, including `job_terminate_stale_active_threads.sql`).
- **Clear `retain_thread` when an order event is dropped for an expired subscription (added 8 Dec 2026).** A late re-claim of a shopping link can lose its subscription (it expires 23 h 50 m after the link was created) before the order finishes. The chat then stays retained and blocks new links until the 24 h idle cap. Accepted risk in ADR-0030.
- **Warm the peer's own WhatsApp number at startup (added 8 Dec 2026).** `/entry-status` allows 0.5 s for the number; the first block after a peer restart came back without `whatsapp_url`, so the notice had no Back to WhatsApp button (later requests were fine). Fetch it once in the peer lifespan without failing startup. [Release report](releases/in-progress-block-and-saved-details-2026-12-08.md)

## Storefront customer privacy (ADR 0022, added 11 Dec 2026)

Ledger: [STATUS.md](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/storefront-privacy-alerts-live-orders/STATUS.md).

- [ ] **Deploy the rider notes before production routing.** Ordelo restaurants now see the kitchen note only (live since
  11 Dec 2026), and delivery instructions go to the rider job card (`ordelo/rider_messaging/job_card.py` `rider_note`).
  The deployed backend predates that card change, so on production routing no rider sees delivery instructions. Done when
  the backend is deployed before routing is restored.
- [ ] **Collection receipt still shows the restaurant code.** The owner chose "order number only" for collection handover,
  but Ordelo collection receipts still print `🔑 Restaurant code`. Done when Ordelo collection receipts (Telegram, WhatsApp,
  `/manage`) omit it and direct receipts are unchanged.
- [ ] **Phone digits inside order references.** Some order references and thread ids embed customer phone digits; they
  still reach restaurants. Done when restaurant surfaces use a neutral reference.
- [ ] **Free text is not scrubbed.** Kitchen notes and item modifications can contain a phone number or address. Done when
  the owner decides whether to filter them.
- [ ] **Messages already sent are not remediated.** Receipts sent before 11 Dec 2026 keep customer phone and address.

## Rebuild-from-files gaps (drift check, 12 Dec 2026)

Found while proving that the `ordelo_datamodels/` files rebuild everything live has (`scripts/datamodels/drift_check.py`,
12 Dec 2026, after the restaurant mode rollout). Every restaurant mode object matches live. `crdo_menu`
(now in `core/menus.sql`) and the header entries for `rest_admin_hours_check` and `restaurant_menu_table` were fixed in
the same change. The items below are older and unrelated; the owner decides whether live or the file is right.

- [ ] **`live-track` has no file.** A live table with no `ordelo_datamodels` file and no known reader. Decide: add its DDL
  to a file (to keep it) or prepare an approved drop.
- [ ] **`enquire_shift_availability` and `enquire_admin_availability` run at 12:00 UTC on live; their files say 11:00.**
  Probably a BST/GMT change. Fix one side so a rebuild schedules the same time.
- [ ] **Two live cron jobs are scheduled only by commented operator SQL.** `job_t_order_alerts`
  (`telegram/t_order_alerts.sql`) and `job_fly_idle_suspend` (`platform/fly_config.sql`) are active on live, but their
  `cron.schedule` lines are commented out, so a database rebuilt from the files would not run them. Run those lines by
  hand after a rebuild, or make them part of the files.
- [ ] **Local drift runs cannot check `documents`, `elaivec`, `match_documents` and `search_documents`** (the local
  cluster has no `vector` extension). Compare them on a scratch database that has pgvector.

## WhatsApp customer support run (wa-support phase 0, 12 Dec 2026)

Found while planning and reviewing the WhatsApp customer support release. Recorded,
not fixed live.

- [ ] **A stale WhatsApp offer Decline starts the cancel flow.** `ordelo/dispatch_actions.py` (the Decline branch, about
  lines 97-105) treats a Decline on an old offer as a cancellation of the current assignment. Done when a Decline on an
  offer that is no longer open only answers "this offer has closed".
- [ ] **A failed delivery payment capture leaves no record.** Implemented and live (`record_payment_capture`, applied 21 Dec 2026); the requested and succeeded records were seen on ELAS-VJTW-22, the failed path was not exercised. Tick it after a failed capture has been seen. `capture_delivery_payment`
  (`watomation/routers/delivery_hooks.py`, about lines 217-257) logs and returns: no `payment_event`, no status change, no
  alert. Local simulated orders stay "authorised" after pickup because of this (not because of the W-id gate), and a
  non-storefront order with a phone-number recipient would never show as captured. Done when a failed capture writes a
  `payment_event` and alerts Overwatch.
- [ ] **Restaurant phones are a hard-coded registry (column added, Python copies remain).** Since wa-support phase 2,
  `restaurant_master.public_phone` holds the public number (backfilled by `migrations/restaurant_public_phone.sql`; CHKS,
  ELAB, INDI and WREN have none).
  The WhatsApp chat reads it through `ordelo_wa_status`. `RESTAURANTS` in `utils_common/web_ordering/common.py` is
  keyed by order prefix, with a copy in restaurant-agents `apps/elas/.../identity.py`. Done when both repositories read
  the column and there is a check that the number is public, not an admin's.
- [ ] **The ORDELO_WA peer's inbound de-duplication is in memory only.** restaurant-agents
  `apps/ordelo_agg/src/ordelo_wa_agent/inbound.py` (about lines 21, 32-34) marks a message seen before the run, so Meta's
  retry after a crash or restart is ignored and the customer gets no reply. A durable fix needs a new table (owner
  decision: list it, do not add it in this release).
- [ ] **`ordelo_wa_support_purge()` is not scheduled.** Support cases (`notifications/ordelo_wa_support_case.sql`, wa-support
  phase 3) keep the verified chat number and the customer's summary until purged. Done when a pg_cron job runs the purge
  with the same retention as `ordelo_wa_subscription`.
- [ ] **Overwatch support alerts have no automatic retry.** If OrdeloAgent is down or every Telegram send fails, the case
  stays with `recipients_ok = 0` and is re-alerted only when the customer asks again (after 1 minute). Done when a
  scheduled sweep re-alerts unalerted open cases.
- [ ] **Rider-instruction updates are best effort after the chat confirms them** (`ordering/rider_instruction_update.sql`,
  wa-support phase 4). The chat says "updated for your rider" once the revision is saved; a lost pg_net POST, a
  `kitchen_changed` or `too_late` apply, or a failed rider-agent run is only logged, and the consumed ticket cannot be
  retried. Done when a sweep retries unapplied latest revisions or the customer hears the later outcome.
- [ ] **A 👍 Got it tap in the moment between the Heads up message arriving and `notified_at` being stamped is answered as stale**
  (`ordelo/rider_instructions.py` stamps after the agent run). Done when the stamp is taken with the send, or an
  in-progress notification is told apart from a stale revision.
- [ ] **Rider-instruction revisions have no purge.** `rider_instruction_update` keeps customer text with no scheduled
  cleanup. Agree a retention period and a cleanup rule that also accounts for notes copied to `food_order.notes`.
- [ ] **The rider-instruction cue lives in shared checkpoint state.** `instruction_revision` is seeded with
  `aupdate_state` before the run (like `pickup_alert_offset`), so a rider message arriving in between can take the
  forced instruction-update branch, and two close revisions can clear each other's cue. Done when the cue is
  invocation-local or runs are serialised per dispatch.
- [ ] **The rider acknowledgement reaches the customer at most once, not exactly once.** A crash between
  `rider_instruction_acknowledge` and `publish`, or a failed WhatsApp send of the fixed line, loses the message and a
  second tap answers `duplicate`. The line is quoted from the chat's single stored receipt, so with two linked orders it
  can arrive unquoted. Done when the event is recorded with the acknowledgement and the peer keeps per-order receipts.
- [ ] **Rider notes drop the characters `* _ ~` and backticks** (`utils_common/web_ordering/delivery_notes.py`, as
  `job_card.rider_note` already does), so "press * then 0123" loses the star. Done when notes keep literal text and
  each transport escapes it.
- [ ] **WhatsApp support: open points from the whole-branch review (12 Dec 2026), for owner review.** Each is in
  restaurant-agents `apps/ordelo_agg` unless named.
  - A support reply about order B can quote A's receipt when B has no stored receipt (decision 39).
  - With two linked open orders and no reference, an instruction or escalation silently targets the selected order;
    an order-specific concern with no selection can become an orderless case. Ask which order instead.
  - Fresh facts are marked authoritative while the prompt still says the pickup time comes only from `order_status`;
    the existing on-its-way wording says "will be with you shortly" with no arrival estimate; post-pickup payment
    wording can sound like capture is confirmed.
  - Escalation policy: "cancel my order" while assigned and preparing escalates at once (restaurant-first rule says
    otherwise); a redispatch is not exposed as `rider_changed`; every wrong or missing item report escalates instead
    of restaurant first.
  - `ordelo_wa_support_raise` answers `raised` even when its POST failed, and a repeat within a minute says support
    "already has it" while no recipient was reached.
  - `no_access` from the new tools does not show the Find order button.
  - A repeated save in the same inbound turn creates a second revision (no per-turn de-duplication).

## Day-one delivery findings (17 Dec 2026)

- [ ] **Universal verification backdoors remain:** the restaurant and customer bypass codes 77 and 44 are accepted for every order (D12). The owner decided on 21 Dec 2026 to keep them for now (ELAS plan, D18). Remove or replace them with an authorised recovery process.
- [ ] **Wrong confirmation attempts have no limit.** A two-digit code can be guessed in at most 100 attempts (D12); add rate limiting or lockout.
- [ ] **Customer event payload stores confirmation codes in plain text.** `order_customer_event` `rider_assigned` payloads (`webhook_type=rider-inflight`) contain both codes; remove or protect them.
- [ ] **`cleanup_delivery_order` is executable by PUBLIC.** Restrict execution to authorised roles.
- [ ] **Post-delivery refund has no evidence source.** Establish the evidence source needed for R1.3.
- [ ] **Checkout Edit overwrites a typed address with the saved one (found before the day-1 work).** Live run, 17 Dec 2026, scenario C4. `restaurant-frontend/components/ordelo/SavedDetails.tsx` calls `onFill(data.address)` from its mount effect. Each Edit returns to the details step, which mounts the component again, so the saved address (`ordelo_wa_profile`, building 27) replaces what the buyer typed. The next Continue then posts a different address and creates a new unpaid order (STRK-WUCC-24) instead of replaying the first. `SavedDetails.tsx` is unchanged from git HEAD, and HEAD already had the same Edit buttons. S6a was therefore verified live only with an unchanged address. Fill saved details once per checkout, not on every mount. See `docs/releases/verify-test-order-local-setup-2026-12-17-day1-bugs.md`.
- [ ] **Rider reply to a wrong code has no ❌.** The model rewords the tool result. The message still gets the 👎 reaction and never contains a code (R6). Decide whether the reply text must start with ❌.
- [x] **Whole `delivery_summary` row logged at INFO** (`ordelo/agent_app_handlers.py`, rider job card), which included both confirmation codes. Fixed 17 Dec 2026: the line now logs the order and dispatch only.

## Rider location in the Ordelo WhatsApp chat: accepted gaps (added 14 Dec 2026)

Owner-accepted when the feature shipped (operations: `docs/ordelo-wa-operations.md` section 14).

- A rider prompt that fails after the chat said "I've asked your rider" is not followed up. The request is marked `failed`, which frees the cooldown and does not count toward the 2-prompt cap; the customer's next ask prompts again.
- A lost pg_net POST to `/customer-support/rider-location` leaves the row pending with its prompt time, so asks coalesce for up to 5 minutes before the next one prompts again.
- An ambiguous pin send (the WhatsApp call raised) is finished as `route_error = 'send_failed'` and never repeated.
- For Telegram shares `observed_at` is the message time, not the GPS fix time, and the pin label uses it.
- The restaurant agents' `/wa-request-location` and its callback stay unsigned (ADR-0019); the chat path does not use or widen them.

