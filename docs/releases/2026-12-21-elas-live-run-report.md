# ELAS move and delivery support: live run, 21 Dec 2026

Branches `feature/elas-move-delivery-support` (OrdeloAgent, restaurant-agents, restaurant-frontend). Nothing was pushed or deployed: the Fly apps, the peer and `restaurant.ordelo.app` still run the old code. The SQL was applied to production (11:26 GMT, owner-approved) and is backward compatible.

ELAS ran from a worktree on port 3101 with its WABA callback pointed at the local tunnel; ELAS ran in test mode during the run. Afterwards `elas_agent` and `elas_waba` are back on `prod`, ELAS is `live`, the Failed Delivery switch was later removed (see below), and the legacy app answered a message. SFCS and BNAT were not touched.

| Scenario | Result |
|---|---|
| S1 address card (test host) | Pass; found and fixed a placeholder house number "999" |
| S2 "ok" is not a confirmation | Pass |
| S3 typed yes | Failed once, fixed; passes for "yes" and "yes please" |
| S4 old cards change nothing | Pass |
| S5 rider instructions | Pass |
| S6 support case, one alert | Pass |
| S6b refund in a new chat | Failed (restaurant gate and welcome came first); fixed, passes. After a no-rider cancellation: not run |
| S7 codes 77/44, capture | Pass |
| S8 cancel prompt | Pass, including the card restoring after unrelated text |
| S9 Failed Delivery | Recording, repeat, rider close, alerts and late-code answer passed on the order with a support case, but there the customer notice was marked sent and not delivered (bug, fixed). The fixed, agent-written notice reached the customer on the second order (no support case) |
| S10 brand selection, dine-in | Pass (Elai dine-in shows the reservation form; not submitted); CHKS order skipped by the owner |
| S11 SFCS/BNAT | Skipped by the owner |

## Open items
- SFCS WhatsApp account has a second subscribed app (`EmbeddedSignupApp`) whose callback is `https://notify-status24.co/...`, unknown in all repos. Needs the owner's answer.
- CHKS: mode is `live` but its recorded expected state reads `test` (drift true) after my failed switch, and `ordelo_env` reports "unchanged" when asked to fix it. The `chks_menu` id sequence is behind the max id (pre-existing; test mode for CHKS cannot work until fixed; the owner declined the fix).
- Ports 3000 and 3001 `next dev` share one `.next` folder and overwrite each other's chunks.
- Old menu links stay valid, so checkout works from an earlier link without a confirmed address (pre-existing).
- Legacy ELAS `/details` returns 500; the legacy app has no cache-reset route (mode switches report `reset_failed` for it).
- 15 abandoned non-final ELAS/CHKS orders from Feb to Aug, and the unpaid test draft ELAS-VJTW-21.
- The typed-yes guard is relaxed against plan line 76: the model judges a simple yes.
- Not run: S6b after a no-rider cancellation.

## State still changed (to roll back by hand)
- Served checkouts moved to `feature/elas-move-delivery-support`: OrdeloAgent from `release/elas-fly` (b70fe19c), restaurant-frontend from `dev` (a94247c). Ports 3100 and 3000 serve live traffic from them.
- The port-3000 frontend pane was restarted with `PORT=3000 npm run dev` (the original command was `npm run dev`).
- The test account's saved address is now Salisbury Library, Market Place, SP1 1BL; the earlier value was not recorded.
- ELAS still runs from the worktree on port 3101 in the `restaurant-agents` pane, idle (the callback is back on prod). Local Swagger ORDELO_WA lookups forwarded to 3101 would reach it.
- The new-thread seed message and the refund rule live in the shared `restaurant-agent-runtime` package, so SFCS and BNAT pick up the seed change on their next deploy; they were not exercised live.
- `tests/legacy_contract` fails at collection and in `test_single_restaurant_flow.py` on the parent commit too (pre-existing).
- CHKS `drift` is only a displayed comparison in `ordelo_env status`; nothing acts on it.

## Update: Failed Delivery has no switch
At the owner's request `delivery_record_failed` no longer reads `DELIVERY_FAILED_ENABLED`. The change was applied to production on 21 Dec 2026 (one transaction, grants still locked to the owner only). The old config row is unused and can be deleted by the owner. The deployed (old) Fly apps do not yet handle the `failed` status, so a record made before they are deployed is only handled by the local ELAS app. How it works: `docs/delivery_process.md`, Phase 6b.

## Update: deployed to Fly (21 Dec 2026)
- Fly app `elas-agent` created (org `personal`, `lhr`), secrets added by the owner, deployed from restaurant-agents `f98b249` (v1). SFCS (v15), BNAT (v16) and the peer (v16) redeployed from the same commit. Health and `/identity` checked on all four; no real order was run on SFCS or BNAT.
- `ELAS_APP_URL` and the Meta callback now point at `https://elas-agent.fly.dev`. ELAS restaurant mode is `test` (owner request) for the owner's production tests; CHKS is `live`.
- Rollback: `elas_agent` and `elas_waba` `prod` back to `https://elas-agg.ordelo.app` (edit `config/environments.yaml`, `python -m ordelo_env apply --to prod elas_agent elas_waba --force --yes`), set ELAS back to `live`, then redeploy the old revisions if the new ones must go.
- Open: the storefront (`restaurant-frontend`) is not deployed; open legacy threads were not closed (needs the owner's approval of the exact count); idle suspend row for `elas-agent` in `fly_config` is not added yet.
