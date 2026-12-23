# Ordelo WhatsApp conversation accuracy verification

8 December 2026. This run covers the timing, welcome and shopping-location slice. [Implementation plan](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/ordelo-wa-conversation/whatsapp-conversation-accuracy.md)

## V0 · Routing and test prerequisites

- The 3100 backend, 3000 storefront and 3101 WhatsApp peer listeners use the OrdeloAgent, restaurant-frontend and restaurant-agents project checkouts respectively. Baseline revisions were `8ebc7dd`, `48aea24` and `275dfca`, with existing uncommitted work in all three.
- Shared backend, storefront and outbound peer configuration select the respective test hosts. Local and tunnel peer identity both returned `ORDELO_WA`. Meta reported the WhatsApp business account webhook on the peer tunnel. The application fallback was a separate host. Inbound receipt from the local peer remains to be established with the actual test chat.
- The kitchen and rider bots each had zero pending webhook updates. Both route taps to deployed Telegram handlers and the shared database. Simulated payment is enabled. Two eligible Overwatch riders were on shift at preflight.
- Read-only live inspection found the existing status RPC without the timestamp projection and no town-only profile RPC. The earlier retention SQL approval did not cover these changes.

## V1 · Baseline and integration

| Suite | Existing worktree baseline |
| --- | --- |
| OrdeloAgent WA, web ordering and private-access tests | 293 passed, 1 skipped |
| Peer suite without disposable Postgres | 87 passed, 5 skipped |
| Eight storefront contract files | 41 passed with `NODE_OPTIONS=--no-experimental-webstorage`. Default Node 26 runs failed in test setup when JSDOM storage was unavailable. |

## Live acceptance ledger

Record the masked reply, buttons, destination, UTC and London times, observed receipt, current order facts and result for each prompt and tap.

| Gate | Surface | Status |
| --- | --- | --- |
| V2 Welcome and navigation | Designated WhatsApp chat and existing Chrome window | Pending |
| V3 Chat-started delivery | STRK TEST3100 × 2, simulated payment, deployed Telegram handlers | Pending |
| V4 Direct-web collection | STRK TEST3100 × 2, simulated payment, deployed kitchen handler | Pending |
| V5 Customer break session | Customer-supplied wording and actual button taps | Pending |
| V6 Defect retests and cleanup | Exact wording, paraphrase and neighboring step | Pending |

### Additional isolated baseline

- Disposable PostgreSQL peer suite passed all 92 tests.
- The full SQL suite produced 879 passes, one skip and two failures in `test_restaurant_notices_script_sql.py`. The same two stage-0 failures reproduced from a clean `8ebc7dd` source archive. The relevant WhatsApp suites remain a separate gate.
V2 · 09:08 UTC/London · Agent typed “Hi”; WhatsApp rendered the short welcome, one updates/STOP sentence and the Open menu reply button. The agent tapped the button. The saved-town card was labeled Orpington and the link confirmation showed the test storefront /town/orpington.

### Integrated checks and live SQL

- Peer tests with disposable PostgreSQL passed all 152 cases. Ruff passed. Native webhook fixtures exercised the actual PyWa request and reply handling, both location choices, duplicate updates, expiration, saved town, and bound and legacy status actions.
- Backend contract tests passed 299 cases with one skip. The full SQL suite passed 884 cases with one skip and the two clean-HEAD stage-0 failures. The focused WhatsApp SQL suite passed all 135.
- Storefront contract tests passed all 46 cases in nine files. TypeScript passed. The live test-host dated-hours response carried scheduled ordering state and the configured cutoff.
- At 09:06 UTC the owner-approved SQL dry run rolled back. The committed apply verified the two service-only reads, empty unauthorised scopes and identical milestone and staging definitions. The full database drift script could not initialize the scratch schema because its PostgreSQL installation lacks the vector extension.
- All four Rex panes produced scoped work. The conversation worker hit its usage limit after writing code and fixtures. The conductor corrected its fixture to use the installed async API and include the webhook header, then ran the combined suites.

### Scripted WhatsApp and browser observations

| UTC and London time | Case and observed result |
| --- | --- |
| 09:08 | Typed **Hi**. Observed a short welcome, one updates/STOP sentence and a real **Open menu** reply button. Tapped it. Saved-town card copy named Orpington and its URL opened the test storefront at `/town/orpington`. The browser listed local restaurants. |
| 09:10–09:13 | Chose STRK from the landing page. Starting basket was empty. Checked **TEST3100 × 2**, the WhatsApp-origin updates checkbox and the test-order notice before simulated payment. The tracking page opened after the click. The live row showed test routing and Ordelo credit. A claimed entry matched the chat destination and there was one active subscription with zero invitations. The payment ticket was accepted and the payment-authorised card was observed in WhatsApp. |
| 09:13 | Typed “Where is my order right now?” before kitchen accept. WhatsApp reported payment authorised, restaurant decision pending and unavailable arrival estimate. The live order was still unconfirmed. |
| 09:15 | Tapped a real **Check status** button scoped to the delivery order after assignment. WhatsApp reported the current rider assignment and labelled the 09:42 UK time restaurant pickup estimate. The typed “How long?” follow-up gave approximately 27 minutes to restaurant pickup and said the arrival estimate was unavailable. |
| 09:16–09:17 | The rider pickup code was submitted in the designated rider bot. The selected dispatch became `pickedup` at 09:16:00 UTC. Ticket version 4, `on_its_way`, was accepted and the card was observed in WhatsApp. Repeated “How long?” after pickup. WhatsApp gave the current transit status and no arrival estimate. The first accessibility press on an earlier card timed out. A fresh press on the visible in-transit card returned “Your order is on its way. I don't have an arrival estimate yet.” |
| 09:20–09:21 | Submitted the delivery completion through the designated rider bot. The dispatch status became completed and the confirmed delivered event was recorded at 09:20:49 UTC. Ticket version 5 had provider acceptance. |
| 09:22–09:24 | The first direct-web collection checkout had no chat-origin checkbox and no Ordelo credit. Before opening the invitation there were zero invitations and zero subscriptions. Opening it created one invitation and zero subscriptions. Pressing Send created one active subscription. The two-minute restaurant confirmation window elapsed during this verification. The order auto-declined and its payment authorisation was released. Repeated the journey with kitchen acceptance scheduled immediately after payment. |

### Retest notes

The live pre-pickup status button returned a pickup estimate without the unavailable-arrival statement. Updated the deterministic button response to state when arrival ETA is unavailable in every active delivery phase. The new pre-pickup webhook fixture and the existing in-transit fixture pass. The peer suite now has 153 passes. The delivery had already completed, so the original pre-pickup case was rerun in isolation.

The refreshed live API denied both RPCs to the anonymous role and served empty, correctly scoped responses to the service role. No protected order was used.
