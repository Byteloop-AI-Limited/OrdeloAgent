# ELAS move and delivery support: live run, 21 Dec 2026

Branches `feature/elas-move-delivery-support` (OrdeloAgent, restaurant-agents, restaurant-frontend). Nothing was pushed or deployed: the Fly apps, the peer and `restaurant.ordelo.app` still run the old code. The SQL was applied to production (11:26 GMT, owner-approved) and is backward compatible.

ELAS ran from a worktree on port 3101 with its WABA callback pointed at the local tunnel; ELAS ran in test mode during the run. Afterwards `elas_agent` and `elas_waba` are back on `prod`, ELAS is `live`, `DELIVERY_FAILED_ENABLED` is `false`, and the legacy app answered a message. SFCS and BNAT were not touched.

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
| S9 Failed Delivery | Pass with and without a support case; the customer notice is now agent-written and reached the customer |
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
