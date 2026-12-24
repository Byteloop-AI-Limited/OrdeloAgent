# Verify: rider location in the Ordelo WhatsApp chat (14 December 2026)

Live run of the chat's `share_rider_location` ([plan](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/ordelo-wa-rider-location/PLAN.md), [operations §14](../ordelo-wa-operations.md)) on the local setup: OrdeloAgent on 3100 and the ordelo-wa peer on 3101, routed through the test hosts. Rider lohithNwg (Telegram), the `Ordelo Agg` chat in WhatsApp Web, and the owner tapping **📍 Share current location** on their phone. Confirmation codes and invitation tokens are left out.

## Code under test

| Repo | Commits |
| --- | --- |
| OrdeloAgent | `1899724` SQL, `ac639a9` Python, `c5dc770` docs; fixes found in this run: `42c0838` (button share with two pending rows), `7495409` (Telegram tap hint), `2e11070` (one share sends one pin, applied live) |
| restaurant-agents | `168f0e0` peer, `74cf842` reply wording, `85bc71a` docs |

## Orders

- **STRK-HCFA-23** (dispatch 1605): steps 1-4 and the first share. Two earlier orders, STRK-BHBC-21 and STRK-CPNF-22, auto-declined because the kitchen Telegram tab was stale (reload and bring to front fixed it).
- **CRDO-DHDU-24** (dispatch 1607, placed by the owner): steps 2 and 5-9 after the fixes, inside the 30 minutes after pickup.

## Results

| Step | What was done | Result |
| --- | --- | --- |
| 1 | Ask before pickup | Answer from the order facts; no `wa_location_request` row. Pass |
| 2 | Ask within 5 min of pickup | One pin "Collected from the restaurant at 15:45" quoting the receipt; "Here's where your rider collected your order at 15:45 UK time; they're on their way." No rider prompt. Pass |
| 3 | Ask after the pickup pin is 5 min old (15:51) | "I've asked your rider to share their location…"; the rider got "Your customer is asking where you are." and the prompt ending "👇 Tap 📍 Share current location at the bottom of your screen." Pass |
| 4 | Ask again within the cooldown | "I've already asked your rider…"; no second prompt; a second pending row. Pass |
| 5 | Owner's button share (15:53:30) | Observation `telegram_current`; both pending rows `delivered` at 15:53:32; **one** pin "Rider's location at 15:53". Pass |
| 6 | Ask after the pin is 5 min old (15:58) | Prompt #2; "I've asked your rider to share their location again…". Not answered on purpose. Pass |
| 7 | Ask after the cooldown (16:04) | "We've already asked your rider twice. Here's their last shared location at 15:53 UK time…" with the 15:53 pin re-sent; no third prompt. "Yes please" raised one `late_delivery` case (alert accepted for 3 recipients); a repeat got "We've already passed this…" and no new case. Pass |
| 8 | Missed wake (peer down) | Not run live: the owner runs the servers and they are never stopped. Covered by the SQL (`_unclaimed`) and offline sweep tests |
| 9 | Ask after delivery | "Your order was delivered. There is no rider location available now." No new row. Pass (also on STRK-HCFA-23) |
| Cleanup | STOP, Yes | "Done. You won't get Ordelo marketing messages…"; no active subscription for the chat; the rider has no inflight job; the run's storefront tab closed |

## Defects found and fixed in this run

1. **A button share was dropped** (`42c0838`). A Telegram button share has no reply-to, so correlation falls back to the rider's pending rows. A prompt plus a coalesced "already asked" row are two rows on one job and were treated as ambiguous. Correlation now counts distinct jobs. This was there before this feature but the chat's "already asked" rows hit it on every second ask.
2. **The same pin was sent twice** (`2e11070`, applied live). On STRK-HCFA-23 one share fulfilled both rows, each woke the chat, and two identical pins arrived. `ordelo_wa_rider_location_claim` now claims sibling rows (same observation and destination) together under an advisory lock; finish and expiry cover them. Re-run on CRDO-DHDU-24: one pin.
3. **Riders miss the share button** (owner request, `7495409`). Telegram only offers a location button in the reply-keyboard area under the message box. The Telegram prompt now says where to tap and how to reveal the keyboard. It was already a normal (notifying) send.

## Observations, not changed

- 30 minutes after pickup, a location ask escalates `late_delivery` instead (plan rule, by design). On STRK-HCFA-23, two hours after pickup, "Can you share my rider's live location please?" raised a support case; that order could not test steps 6-7.
- A vague "Where is my rider now?" was answered from the order facts without the tool; an explicit location ask calls it.
- Prompt #2's row (`d2287258`) stayed `pending` after delivery. Rows expire lazily on the next share or demand; every path rechecks the inflight job.
- My storefront checkout stopped at review (no payment) when the owner placed CRDO-DHDU-24; any draft it made was left unpaid.

## Tests

- Offline: `tests/ordelo/test_wa_location.py`, `tests/ordelo/test_rider_messaging.py`, `tests/channels/telegram` pass except two failures that also fail on a clean checkout (`test_inbox`, `test_rider_dashboard`).
- Isolated SQL: 1644 passed; the two `test_restaurant_notices_script_sql.py` failures also fail on a clean checkout. Three new tests for sibling claims.
