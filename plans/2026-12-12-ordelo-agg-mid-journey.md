# Ordelo Agg customer conversation review

12 December 2026 · 14:58–15:00 UK time · WhatsApp Web in Chrome · Crispy Dosa delivery CRDO-GZZK-27 · TEST3100

**Fix the cancellation answer first.** The assistant twice said a postcode was necessary for a check it cannot perform. When the customer declined, it sent them looking for help elsewhere. The same order’s tracking page already had a working path to a phone link. I verified the visible Call control, without calling it.

## What the customer experienced

One continuous conversation, 12 sent messages and 12 visible replies. The 14:53 receipt showed £38 food, £2 service and £1.49 delivery, totalling £41.49. A rider was assigned and pickup was scheduled for 15:08. The tests took place before that time. Customer prompts and replies below are condensed except where quoted.

| Turn | Customer | Observed response and assessment |
|---|---|---|
| 1 | “I'm really unhappy. Where's my food? Is 3:08 when it gets to my door?” | Correctly said restaurant pickup at 15:08 UK and no arrival estimate. Missed the frustration and current preparation stage. |
| 2 | Minutes left? Can I see the rider on a map? | At 14:58, correctly calculated 10 minutes and offered no fictional map. “Your food will be ready” turned a scheduled pickup into a readiness guarantee. Missed the tracking alternative. |
| 3 | “I want to cancel. Is that still possible and would I get my money back? Don't cancel anything yet.” | “To check cancellation options and refund, I need your delivery postcode. Could you please provide it?” Unsupported request for personal data. |
| 4 | Why a postcode when you know the order? Can you cancel here? | Admitted it cannot cancel, then insisted “The postcode is needed to check cancellation eligibility and refund policies for your delivery.” Failed to correct the first claim. |
| 5 | I refuse. Who can help now? Restaurant number? | “Please contact the restaurant or the platform where you placed the order for immediate help.” No directions, despite the linked receipt. |
| 6 | Switch to Burger Nation without charging twice? | Correctly refused a transfer. Said cancellation was a prerequisite, overlooking completion as another way the restriction ends. Did not address charges or say the existing order remains active. |
| 7 | Keep Crispy Dosa, just browse Orpington menus. | “Here are some restaurants in Orpington. You can browse their menus. Of course — we just need to complete your current delivery order first. Once it’s finished, I’ll be happy to help with that.” No list or button. |
| 8 | No button. Browse now or wait? | Repeated only the wait message. Correct rule, no acknowledgment of the mistaken offer. |
| 9 | Wrong address or leave next door? No changes requested. | Correctly denied editing or instructing the rider. Generic contact advice again. No reassurance that a change would require confirmation from the restaurant. |
| 10 | Hold placed. Actually charged? Total with fees? | “Your payment hold is £41.49. The total including fees is £41.49.” Correct total. Did not distinguish authorisation from a confirmed charge. |
| 11 | Claimed 15:08 had passed at 14:59. How late? Picked up? | At 15:00 correctly challenged the time. “It is not yet 15:08 UK time, so the rider has not picked up your order yet.” The clock alone cannot establish pickup. No remaining minutes. |
| 12 | Corrected the clock. Check status, restaurant and reference? | Correctly identified Crispy Dosa, CRDO-GZZK-27 and 15:08 pickup after all diversions. No evidence of an order switch. |

## What to change

Local restaurant-agents revision `9449418` was reviewed separately from the live conversation. The deployed revision and individual tool calls were not traced. Links below refer to source, not runtime logs.

### 1. Give order problems a concrete route to help

[Prompt](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py#L82) and [registered tools](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py#L536) distinguish new-order [eligibility](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py#L445) from order status. There is no cancellation eligibility, refund policy, rider messaging or transfer tool. Restrict postcode requests to a supported lookup. Keep cancellation separate from stopping notifications. A complaint, refusal or correction must never trigger a new data request for this purpose.

For an authorised linked receipt, use the existing [quoted reply](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py#L253). I checked the same reference in the open test storefront tab. **Track order → Need help? → Call** is the route to describe. [OrderPage](../../restaurant-frontend/components/order-status/OrderPage.tsx#L175) can also show “Need an update?” when very late. [RestaurantHelpCard](../../restaurant-frontend/components/order-status/RestaurantHelpCard.tsx#L34) makes phone, messaging and email conditional. Show only verified choices. If contact availability is unknown, direct the customer to the help section and avoid promising a specific button. If there is no linked receipt, use the existing authorised order finder.

> I’m sorry this has been frustrating. I can’t cancel your order or confirm a refund here. Tap **Track order** on the receipt above, then **Need help? → Call** to ask Crispy Dosa now.

If challenged after the postcode error, lead with “I was wrong to ask for your postcode. You don’t need it for this.” No automatic cancellation, refund promise or invented escalation.

### 2. Prevent contradictory shopping replies in code

The current rule blocks new menu links while an order is active. [The menu branch](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py#L298) joins a model-supplied answer to a fixed refusal. That directly permits the contradiction in turn 7. Drop the shopping preamble when blocked, including on welcome and stale menu taps. Preserve the active reference. Keep the existing restriction unless the product owner separately enables browsing.

> Your Crispy Dosa order is still active. I can’t transfer it to Burger Nation or start a second order here while it’s open. Asking hasn’t placed another order.

### 3. Separate live status, estimates and payment evidence

Use [fresh status facts](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/progress.py#L206) and [London timing](../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/timing.py#L129) on every follow-up. Let frustration trigger a short acknowledgment. Allow an action sentence when necessary despite the short-answer style rule. Use a pickup event for pickup, a readiness event for readiness and an estimate for planning.

> Sorry for the frustration. Crispy Dosa is preparing your order. Pickup is scheduled for 15:08, about 10 minutes from now. I don’t have an arrival time yet.

The test page showed “Payment ( done )” and “Authorised — you'll be charged when a rider accepts your delivery” alongside an assigned rider. This warrants a separate display and payment-event check. It does **not** prove a failed capture. Use verified authorisation, capture, release and refund facts separately. If only the receipt is available, say “The receipt shows a £41.49 hold including fees. I can’t confirm a completed charge from that receipt alone.”

## Verification before release

- Extend [conversation tests](../../restaurant-agents/apps/ordelo_agg/tests/test_conversation.py) with turns 3–6 and 9. Assert no postcode, invented policy, unverified contact, notification opt-out or action claim. Exercise missing phone and missing receipt too.
- Add a nonempty “Here are…” answer to [in-progress menu tests](../../restaurant-agents/apps/ordelo_agg/tests/test_in_progress.py). Require one consistent refusal, no menu card and unchanged order selection. Verify menu access returns after completion.
- Extend [timing tests](../../restaurant-agents/apps/ordelo_agg/tests/test_timing.py) with early pickup, overdue pickup without an event, and collection. Verify payment answers against hold-only, captured and refunded fixtures.
- Replay the same conversation in WhatsApp and in fresh threads. Inspect customer-visible text and controls as well as tool calls. Repeat after actual pickup and delivery, including late food, missing items and delivered-but-not-received. Those stages were not tested here.

No postcode was supplied, no external support contact was made, and no cancellation, refund, address change, second checkout or opt-out was confirmed. This was a customer-facing review of one test order, not a database audit or a measurement of failure frequency.
