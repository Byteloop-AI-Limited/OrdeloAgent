# S4 release handover: Ordelo WhatsApp progress, local rehearsal to production

**Written 7 December 2026, for a fresh session.** Suggested session name: **`ordelo-wa S4 release cutover`**.

This session finishes [S4](all-phases.md#s4-integrated-release-and-inflight-recovery) for the release the owner narrowed on 7 December: a `?via=wa` shopping link, Ordelo Sales credit, and **progress-only** WhatsApp updates after a single Send from the order page ([decision](../../ordelo-whatsapp-aggregator/decisions.md#owner-decision--7-december-2026--progress-only-for-the-current-release)). Building new features is out of scope: no saved details (S1a), no chat location (S6), no rich answers, no finance changes (F1).

## 1. Read first

1. [implementation-handoff.md](implementation-handoff.md): the source map, the decisions, and what the two live runs proved.
2. [Release report, 7 December](../../../docs/releases/verify-test-order-local-setup-2026-12-07-ordelo-wa.md): evidence, assumptions and leftovers.
3. [verify-test-order-local-setup skill](../../../.claude/skills/verify-test-order-local-setup/SKILL.md), **section 7**, and its helpers `chrome_order.py --via-wa` and `wa_chat.py`.
4. The three SQL files: [credit](../../../ordelo_datamodels/ordering/ordelo_wa_order.sql), [progress](../../../ordelo_datamodels/notifications/ordelo_wa_progress.sql), [Sales](../../../ordelo_datamodels/admin_dashboard/ordelo_wa_sales.sql).
5. The peer's [DEPLOYMENT.md](../../../../restaurant-agents/apps/ordelo_agg/DEPLOYMENT.md).
6. `CLAUDE.md`, and `docs/to-do.md` (the orphan S1 objects).

## 2. State at handover

| Item | Value |
|---|---|
| OrdeloAgent | `feature/ordelo-wa-agg` @ `f8fc604`, pushed |
| restaurant-agents | `feature/ordelo-wa-agg` @ `1698b56`, pushed to origin on 7 December with the owner's approval (the `notebooks/update_callback_url.py` switch to `ordelo_agg`) |
| restaurant-frontend | `feature/ordelo-wa-agg` @ `0b368df`, pushed |
| Code review | Done by the owner. None of the three branches is merged to its default branch yet |
| Live SQL | The three files are applied and match disk. Nothing else changed |
| `ORDELO_WA_PROGRESS_MODE` | `off` (the row exists; never delete it) |
| Peer on Fly | App `ordelo-wa-agent` (`lhr`), deployed by the owner |
| Ordelo number's Meta webhook | Switched to Fly by the owner. **The owner will switch it back to the tunnel (`rest-agent-test.ordelo.app`, local peer on 3101) for local testing.** Never change it yourself |
| `ordelo_config` routing | `ORDELO_APP_URL` = `https://rider-agent-test.ordelo.app`, `RESTAURANT_MENU_APP_URL` = `https://restaurant-test.ordelo.app`, `ORDELO_WA_APP_URL` = `https://rest-agent-test.ordelo.app`, `ENABLE_SIMULATE_PAYMENT` = `true` |
| Telegram webhooks | Both still on the deployed `rider-agent.ordelo.app` |
| Deployed backend and frontend | Backend: AWS App Runner (`build_push_deploy_dimage.sh`). Frontend: Amplify (`amplify.yml`). Neither is confirmed to contain the feature branch. Check, don't assume |

While the Meta webhook points at Fly and `ORDELO_WA_APP_URL` points at the tunnel, inbound messages reach Fly but progress wake-ups reach the local peer. With the mode `off` this does nothing. **Before any run with the mode on `test`, both must point at the same peer.**

## 3. Guardrails

- **There is one database, and it is production Supabase.** Use the database-operations skill. Only additive SQL, and only after the owner approves it. No `DELETE`, `DROP` or `TRUNCATE` without explicit approval, and that includes the orphan S1 objects in `docs/to-do.md`.
- **The owner switches routing**: Meta webhook, Telegram webhooks, `ORDELO_APP_URL`, `RESTAURANT_MENU_APP_URL`, `ORDELO_WA_APP_URL`. You may prepare the SQL, show it, and verify the result afterwards.
- **Mode values:** `test` only for a rehearsal, then back to `off`, verified with `SELECT ordelo_wa_progress_enabled(<order>)`. Set `on` only after the owner says go-live (W7).
- **Live orders:** only STRK, only `TEST3100 × 2`, only **Simulate payment**. Never tap another rider's offer.
- **WhatsApp:** use only `wa_chat.py`, and only on the peer chat (shown as `Lohith Natwest`). ByteLoop Ai is read-only.
- **Evidence never contains** phone numbers, `ORDELO-INV` tokens or handover codes.
- **The owner's services and Chrome:** never stop or restart the owner's uvicorn (3100), `next dev` (3000) or peer (3101), and don't close their Chrome windows.
- **Commits:** commit only when asked. Before a commit or a push, check the branch.

## 4. Work items, in order

Each item ends with a written result. Steps marked **owner** need the owner. Prepare everything else and ask once.

### W1. Worker inventory and fencing (the S4 first item)

The plan asks for a list of every process that publishes, claims or sweeps notification work, so that old code can't claim, re-send or wrongly skip `ordelo_wa_delivery` rows.

1. Find every process that runs or calls `ordelo_wa_claim`, `ordelo_wa_stage_progress`, `ordelo_wa_finish`, the existing notification worker, the customer outbox, the `pg_cron` jobs (`cron.job`) and `/progress-wake`. Cover each deployed revision too: the App Runner backend, the Fly peer, any restaurant agents on Fly, the local services.
2. Confirm from the SQL grants and the code that only the peer's service role can claim, and that the existing notification workers can't read the `ordelo_wa_*` tables. Offline evidence already exists ("sweep route suite, both queues isolated" in `tests/watomation/routers/test_sweep_hooks.py`). Add a test only where a gap appears.
3. Confirm the deployed App Runner backend will either run `sweep[ordelo_wa_progress]` or not see the work at all. With the mode on `test` or `on`, an old backend image must not break anything.
4. **Result:** a matrix in `docs/ordelo-wa-operations.md` with these columns: process, revision, can read, can claim, behaviour when the mode is `off`.

### W2. Retention (needs an owner decision)

Nothing purges these rows today. The personal data is `ordelo_wa_subscription.destination` (the chat's phone number). `ordelo_wa_invitation` and `ordelo_wa_delivery` hold hashes, timestamps and outcomes.

1. **Owner decision.** Recommended starting point: clear `destination` 30 days after `stopped_at` or `expires_at`; delete invitations 7 days after they expire or are used; keep `ordelo_wa_delivery` for 90 days; keep `ordelo_wa_order`, the credit rows, with the order. Record the answer in [decisions.md](../../ordelo-whatsapp-aggregator/decisions.md).
2. Implement it as one RPC in `ordelo_wa_progress.sql`, revoked from `anon` and `authenticated`, plus a daily `pg_cron` job. Follow the 13-section header, keep the file idempotent, and cross-reference callers both ways. Test it in the isolated SQL database (ordelo-sql-test-db skill): due rows only, active subscriptions untouched, idempotent. Run `scripts/datamodels/build_guide.py`.
3. **Owner** approves the SQL. Apply it in one transaction, then compare against the live database with a rolled-back read. `drift_check.py` needs the `vector` extension locally, which may be missing. If it is, say so.

### W3. Disable controls and rollback runbook

Write `docs/ordelo-wa-operations.md`, linked from `CLAUDE.md`'s docs and the peer's DEPLOYMENT.md:

- **Stop sends.** Set the mode to `off`. Issuing invitations, redeeming them, reads and sends all stop. Order pages, kitchen, dispatch and payment carry on.
- **Peer rollback.** `fly releases -a ordelo-wa-agent`, then deploy the previous image. Alternatively, point the Meta webhook away.
- **Classify open work.** Unpaid, authorised and in-flight orders keep their pages and kitchen flow. Pending `ordelo_wa_delivery` rows stay in the queue; never bulk-reset them. Committed orders keep their Ordelo credit, and older reports must not count them back under the restaurant.
- **Known limits.** There is no WhatsApp template for messages after the 24-hour window, so a subscription stops sending once it expires. `accepted` means the provider's API accepted the message, not that the customer received it. Several transitions can arrive as one message after an outage.
- **Rehearse `off`.** Do this inside W5: with a subscription active, set the mode to `off`, change the order's status, and confirm no message is sent and no delivery row is created. Then restore `test`.

### W4. Release readiness of each deployed component

1. For the App Runner backend, the Amplify frontend and the Fly peer, record the commit each one runs. Use `/openapi.json` for the progress route, the WhatsApp button on a deployed order page, and `GET /identity` and `/healthz` on Fly.
2. **Owner:** choose the merge path (`feature/ordelo-wa-agg` into `dev`, then into the deploy branch) and the deploy order. The plan's order: SQL (already done), then the backend and its sweep, then the peer, then the frontend button, then the mode last.
3. Production values for go-live, prepared but not applied: `ORDELO_APP_URL` = `https://rider-agent.ordelo.app`, `RESTAURANT_MENU_APP_URL` = `https://restaurant.ordelo.app`, `ORDELO_WA_APP_URL` = the Fly app's https URL. The switch SQL is in [the runbook](../../../docs/local-testing-runbook.md) sections 5 and 7.

### W5. Local rehearsal on the committed code (after the owner switches the webhook back)

Run the skill's section 7 again on the committed branches, now that local is running the reviewed code:

1. **Preflight.** The Meta webhook and `ORDELO_WA_APP_URL` both point at the tunnel. Ports 3100, 3000 and 3101 run the committed HEADs. Set the mode to `test`.
2. **Collection, `--via-wa`.** Credit row, opening the link doesn't bind the order, `send-invite` binds it, Ready, a question about this order, a question about another order, STOP, and a replayed invitation.
3. **Delivery.** Rider assigned, a revised pickup time, on its way, delivered. Also test an explicit pickup time tapped inside the 15 s window (the skill explains the timing).
4. **New this time:**
   - the W3 `off` rehearsal
   - an outage: stop nothing; leave a transition pending, then check the delivery row and that one message follows the next sweep
   - a forwarded invitation redeemed from the same chat
   - an expired invitation (lower its `expires_at` only in the isolated database tests; live, just record the expiry)
5. **Owner:** sign in once with `/sysadmin` and open Reports and WhatsApp Sales for the run's London day. Compare them with the view rows.
6. Set the mode back to `off` and verify it. Write a new report, `docs/releases/verify-test-order-local-setup-<date>-ordelo-wa-s4.md`.

> **Superseded in part, 7 December 2026:** the owner removed every control gate, so W6 and W7 merge: deploying the frontend is going live for every restaurant's web customers. Deploy the backend and peer first, do the real-phone check on the test servers before the frontend deploy, and use the RPC revoke in `docs/ordelo-wa-operations.md` §3 as the stop.

### W6. Rehearsal on the deployed stack (before go-live)

After W4's deploys, with the mode on `test`:

1. **Owner** points the Meta webhook and `ORDELO_WA_APP_URL` at Fly.
2. Run one Collection and one Delivery as in W5.
3. Label which code handled each step:
   - the Fly peer, from the Fly logs (`fly logs -a ordelo-wa-agent`)
   - the backend that `ORDELO_APP_URL` names
   - the bot that each Telegram webhook names
4. Set the mode back to `off`.

### W7. Go-live (the owner says go)

1. The owner accepts the known limits in writing: the 24-hour window with no template, no test yet on a real iPhone or Android phone, and the W2 retention.
2. Set the mode to `on`. Watch the first real attributed orders: their credit rows, subscriptions, deliveries and Sales.
3. If anything is wrong, use W3's stop.

### W8. Records

Update [implementation-handoff.md](implementation-handoff.md) with the checkpoint, [decisions.md](../../ordelo-whatsapp-aggregator/decisions.md) with the owner's answers, `docs/to-do.md`, and the release reports. Before handing back, check the mode, the routing and that nothing from the run is left open.

## 5. Owner decisions to collect (ask once, together)

| Decision | Recommendation |
|---|---|
| Retention (W2) | The defaults in W2 |
| Merge path and deploy order (W4) | Merge to `dev`, then follow the plan's order: backend, peer, frontend, mode last |
| Outside-window template | Not for this release. Document the limit |
| Real-device iOS and Android check | The owner does one on their own phone during W6 |
| Orphan S1 objects (`docs/to-do.md`) | Separate approval. Not part of this release |

## 6. Prompt for the new session

> Continue the Ordelo WhatsApp aggregator release. Read `plans/ordelo-whatsapp-aggregator/s4-release-handoff.md` and the files in its section 1, then work through W1–W8 in order, following its guardrails. Collect the section 5 decisions from me in one question. I have switched the Meta webhook back to the local tunnel for W5.
