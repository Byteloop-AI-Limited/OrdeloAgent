# Ordelo chat ordering and updates

Business terms for the Ordelo WhatsApp chat, read alongside the [canonical OrdeloAgent glossary](../../GLOSSARY.md). Owner decisions behind them are in [decisions](decisions.md).

**Ordelo chat**:
The conversation with Ordelo's own WhatsApp number (app key `ORDELO_WA`), distinct from any restaurant's WhatsApp service.
_Avoid_: restaurant chat, aggregator agent

**Shopping link**:
A link from the Ordelo chat to the storefront town page, marked as a WhatsApp entry. Anyone opening it, including someone it was forwarded to, starts their own fresh order. It remembers which chat it was sent to, never who opens it. A checkout started from it fills in the saved delivery address of the chat it was sent to (owner, 8 Dec 2026), but it gives no access to existing orders. While that chat has an order in progress, it cannot start a new order.
_Avoid_: order-update invitation, private order-page link

**Chat-started order**:
An order placed from a shopping link. It is credited to Ordelo, and by default its updates go to the Ordelo chat that originally received the link. The buyer can untick that at checkout. Every eligible checkout started from the link during its 24-hour life claims it, including a reopened link (owner, 8 Dec 2026; replaces "the first eligible checkout claims the link"). Each distinct order created on that checkout can receive its own subscription subject to the checkout choice and binding checks.
_Avoid_: WhatsApp order (that means a restaurant-chat order)

**Linked chat**:
The one Ordelo chat an order currently sends progress updates to. An order gets one either by being chat-started or when someone with the order page sends an order-update invitation. It lasts until STOP or the end of the WhatsApp reply window.
_Avoid_: verified originating chat, any chat holding a link

**Progress update**:
A message about where an order is (paid, accepted, pickup time, ready, on its way, delivered) with no private details: no address, items, money, contact numbers, codes or tracking links.

**Order-update invitation**:
A one-use message, issued only from a page with full access to the order, which its holder may forward. One Send of it links the sending chat to that order for progress updates. Opening it alone does nothing. It confers no order details, saved details or buyer relationship, and never changes Sales credit.
_Avoid_: shopping link, private order-page link

**Private order-page link**:
A link permitting someone to view one order page at the detail level of its order access grant. It is separate from an order-update invitation.
_Avoid_: order-update invitation, order number

**Inbound sender claim**:
The number a received message says it comes from. The claim alone proves neither control of that WhatsApp number nor permission to see saved or private information.
_Avoid_: proved destination

**Chat code check**:
Ordelo sends a short code to the chat, and the customer types it on the web page. Passing it proves the person at the page currently controls that chat, for one purpose: releasing saved details to a checkout, or unlocking order details in the chat.
_Avoid_: login, verification of identity

**Order details in chat**:
Items, total and the restaurant's phone number for one order, sent to its linked chat only after a chat code check from the order page.
_Avoid_: progress update

**Postcode hint**:
A postcode the customer typed or pinned in the Ordelo chat, pre-filled on the storefront for them to confirm. It is a suggestion, not a confirmed location, and is never saved.

**Saved delivery address**:
An address the customer explicitly chose to remember for future Ordelo orders, together with the last confirmed town and postcode. It is released only when its postcode matches the checkout's, and only to a checkout that either claimed a shopping link sent to that chat or passed a chat code check (owner, 8 Dec 2026: anyone holding a forwarded shopping link can see it, an accepted risk). Using a different address once does not replace it; Replace and Forget are explicit. It is separate from restaurant customer records and past orders.
_Avoid_: customer master, profile import

**Fulfilment restaurant**:
The restaurant supplying the menu and pricing and doing the kitchen and delivery work. It keeps the order on its Orders report and keeps its cut, but gets no Sales credit for a chat-started order.
_Avoid_: credited business, "owns the sale"

**Credited business**:
The one business that receives an order's Sales count and item gross: Ordelo for a chat-started order, the restaurant otherwise. Credit changes reporting only; payments, the receiving entity and the restaurant's cut are unchanged. An ordinary web order that later gets a linked chat stays credited to the restaurant.
_Avoid_: fulfilment restaurant, proceeds

**Customer WhatsApp sender**:
The app that sends a customer's WhatsApp messages about an Ordelo-chat order: always Ordelo. A restaurant's own chat is never a fallback, including on errors.

**Guest ordering**:
Buying without signing in to a membership account. There is no Ordelo membership today.

**Optional membership**:
A possible future signed-in relationship with Ordelo, separate from a linked chat, saved details or permission for one order.
