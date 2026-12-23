---
status: accepted; live since 16 Dec 2026
---

# ADR 0024: Testers are per restaurant and the rider pool moves on every switch

On 16 December 2026 the owner replaced ADR 0023's global tester roster with active tester memberships per restaurant. Test entry requires at least one tester, and removing the last tester while in test is refused. The person record and its Telegram link remain shared, and the existing `is_tester` response key means membership of the requested restaurant.

The single pool in `ordelo_config.test_riders` moves on **every** test entry and exit, not just first entry and last exit: entry sets dummy/car/in-shift; exit returns all pool riders to that restaurant's regular city with their configured vehicle or bicycle and retains shift. This deliberately permits one restaurant leaving test to move riders while another remains in test, and can leave riders in shift for real-town offers. Missing or invalid pool data refuses a switch. Configuring the pool itself does not move riders.

Every entry upserts a £50 `TEST3100` item. Live menus hide it, but the owner chose to retain live intake acceptance of a crafted TEST3100 basket, which selects test payment. Deployment of the related backend, SQL and data scripts remains subject to owner approval and the ordered plan; no live rollout is implied by this decision.

See [restaurant-mode.md](../restaurant-mode.md), [test-orders.md](../test-orders.md), and [the implementation plan](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/2026-12-16-test-mode-testers-test-item-rider-pool.md).
