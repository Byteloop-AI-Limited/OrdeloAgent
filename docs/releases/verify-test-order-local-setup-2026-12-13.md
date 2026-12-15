# Agent Chrome verification rehearsal · 13 December 2026

Agent Chrome is the primary browser for the local verification loop. It opens run tabs in the background and controls the inspected target over loopback CDP. Page actions no longer call Chrome's foreground command. Both Telegram account tabs and the existing WhatsApp Web tab were left open.

## Live local evidence

The backend ran from OrdeloAgent at `94589c5` and the storefront from restaurant-frontend at `325729d`. Both Telegram bot webhooks and the database hook configuration used the local test hosts. Simulated payment was enabled.

| Order | Observed result |
| --- | --- |
| `STRK-AWMW-20` | The checkout contained exactly two TEST3100 items. Simulated authorization succeeded. The first kitchen click failed to register. STRK auto-declined after two minutes, with `payment_released` and `restaurant_declined` events. |
| `STRK-RZRT-21` | The same checkout guard passed. The local kitchen callback accepted the order, and the default 30-minute pickup time applied. The local rider callback accepted dispatch `1593`. The pickup code sent through Telegram produced `food_collected`. The delivery code from the tracking page produced `delivered`, and both the order and dispatch recorded `completed`. |

The completed-order tracking tab reported `visibility=hidden` while it showed **On its way** and **Delivered**. A separate background check filled the storefront search and opened the TEST3100 dialog on a hidden tab. The foreground app stayed the same during the observed background interaction, rider completion send and run-tab cleanup. The test used a read-only database lookup for the restaurant code because the kitchen receipt could not be read in the current chat window. The simulated payment remained at `requires_capture`.

The order rows had no inflight jobs and no WhatsApp subscriptions at cleanup. The test basket started empty. The run tabs were closed, and the dedicated profile held two Telegram tabs and one WhatsApp Web tab afterward.

## Remaining evidence

The local WhatsApp peer ran with `ORDELO_WA_HOLD=on`. The run verified a read from the dedicated WhatsApp tab, including the ByteLoop Ai read-only path. Live WhatsApp sends, progress replies, and the receipt quote-ID assertion remain unverified. A comparable token count from the earlier Agent Desktop phase run was unavailable.
