# Web customer contact and the Contact customer reveal: plan and code map

Prepared 18 December 2026 on branch `feature/web-guest-checkin` in OrdeloAgent, restaurant-frontend and restaurant-agents.

**Status, 19 Dec 2026 01:25 GMT: implemented and verified on the local loop.** Stage-1 SQL is live (00:45 GMT, §5.1 fallback policy for `customer_master`); the Python and frontend are merged on `feature/web-guest-checkin` in both repos but **not deployed**; `WEB_CONTACT_REQUIRED` is still off. Live scenarios L1–L11 passed; L12 (24 h expiry) is pending after 01:15 GMT on 20 Dec. Report: [docs/releases/web-customer-contact-local-verification-2026-12-19.md](../../docs/releases/web-customer-contact-local-verification-2026-12-19.md). The SQL applied to live, statement by statement: [ordelo_datamodels/migrations/2026-12-web-customer-contact.sql](../../ordelo_datamodels/migrations/2026-12-web-customer-contact.sql) (checked against the live catalogue on 19 Dec). What remains before production: deploy OrdeloAgent then restaurant-frontend (stages 2–4 in one go, since stage-1 SQL is already live), decide retention (§5.3), check Telegram admins per restaurant (§5.4.1), then stage 5. ELAS runs on the service key since 19 Dec (owner deploy); the full `customer_master` revoke is deferred by the owner and stays on the §5.1 fallback policy (docs/to-do.md).

**Revised 18 Dec 2026** after an adversarial design review (source snapshot `19ec4ad`). The review approved ADRs 0025 and 0026 and found five changes to the plan. All five were checked against the code and accepted; §7 lists what changed.

The decisions are recorded in [ADR 0025](../../docs/adr/0025-web-checkout-captures-customer-contact-and-the-w-id-stays-the-key.md) and [ADR 0026](../../docs/adr/0026-restaurants-see-ordelo-customer-contact-only-by-an-audited-reveal.md). The terms **Customer contact** and **Contact reveal** are defined in [GLOSSARY.md](../../GLOSSARY.md). The receipt history (ADR 0022, then this change) is summarised in ADR 0026.

## 1. Decisions (owner, 18 Dec 2026)

| # | Decision |
|---|---|
| D1 | Every web order, delivery **and** collection, requires a name and a phone, entered in the Details step that also holds the address and saved details. |
| D2 | Checkout tells the customer that the restaurant may ask for the contact to resolve a query about this order, and that the assigned delivery rider can ask for it. Nobody else sees it. |
| D3 | Storage uses the WhatsApp channel's `customer_master`: the name goes in `cust_name` and the phone in a new `cust_phone` column. The per-order **W-id stays** `cust_id` / `recipient` (ADR 0025). |
| D4 | Any valid number is accepted, with UK as the default region, and no OTP. It crosses the network as `+`-prefixed E.164 and is stored as digits-only E.164 (for example `447700900123`). |
| D5 | Ordelo-storefront kitchen receipts never show name or phone in the body. The **Telegram** receipt has a **Contact customer** button, and a tap reveals name and phone privately to the admin who tapped. Every attempt is audited (ADR 0026). |
| D6 | For Ordelo orders, the receipt body and the `/manage` "Customer" column show the **outward delivery postcode only**: no W-id and no name. An Ordelo collection shows no customer line. |
| D7 | A reveal is allowed once a kitchen receipt has been sent, until **24 h after the order is completed, cancelled or declined**. A rider withdrawing while the order continues does not start the clock. An unknown terminal time means refuse. |
| D8 | Only Telegram has the button. WhatsApp receipts, printed receipts and the dashboard have no reveal. |
| D9 | The rider's **Contact Customer** button sends the web customer's name and phone, for the **currently assigned** rider only. |
| D10 | A chat-started checkout (the Ordelo WhatsApp agent's `via=wa` link) **prefills** the phone with the verified chat number, and the customer can edit it. Editing it never changes the chat that gets updates. |
| D11 | **Saved details** cover name and phone as well as the address. Collection gets a contact-only path. This also allows a warm welcome later. |
| D12 | **Direct-storefront** orders are unchanged: the restaurant owns the customer, and its receipts keep the address and phone in the body (ADR 0026). |
| D13 | The future login is email-code membership. It claims orders explicitly, and a phone match never merges accounts (ADR 0025). |
| D14 | **Rider offers**, which go to several riders before one accepts, show the **full delivery postcode and the street address**, never the customer name. Name and phone reach only the assigned rider, through Contact Customer. |
| D15 | **Release blocker:** raw access to `customer_master` is restricted before the first real contact is written. Web fulfilment summaries keep the W-id placeholder in `customer_name`. |

D7's cancellation and decline rule and D14's street-address line were confirmed by the owner during the review. Kitchen receipts go out only after acceptance (owner, 18 Dec), so a declined order never has a receipt to reveal from.

## 2. Target design

```
Checkout Details (both modes)                Backend                                   Database
 name + phone + notice ┐
 address (delivery)  ──┼─/api/web/address──▶ POST /web/address              web_session_meta.address (unchanged)
 Remember (saved)    ──┼─/api/web/profile──▶ ordelo_wa_profile_remember(…, p_contact, version)
 Continue            ──┴─/api/web/orders───▶ create(contact): validate, fingerprint,
                                              INSERT customer_master(cust_id=W-id, cust_name, cust_phone)   ← protected row
                                              init_delivery / init_takeaway: summary.customer_name = W-id   ← placeholder

Kitchen (Telegram)  body: "Customer: BR6 · Ordelo rider"   [Contact customer]
                    tap ord:<order>:d:cc ─▶ Receipts.reveal ─▶ t_contact_reveal(bot, tg_user, order)
                       sent receipt? current admin? Ordelo? inside window? ─▶ audit row ─▶ {name, phone}
                       ─▶ private message to the tapper ─▶ t_contact_reveal_delivered(audit_id, ok)

Rider               Contact Customer ─▶ rider_customer_contact(dispatch, rider)
                       current assignment? ─▶ order_customer_contact ─▶ ContactCard(name, +phone, wa_id only for a WhatsApp number)
```

Who can read a customer contact:

```mermaid
flowchart TD
    A[Checkout Details] --> B[Create-order transaction]
    B --> C[Protected customer row per W-id]
    C --> D[order_customer_contact projection]
    D --> E[Sent receipt + current restaurant admin + eligible order]
    D --> F[Current rider assignment]
    E --> G[Audit, then private Telegram message]
    F --> H[Contact card for the assigned delivery]
```

### 2.1 Customer contact module: interface (candidate 1)

Owner answers, in order of the grilling questions:
- **Scope:** contact readers only. The channel-routing guards stay on `is_web_customer_key`.
- **Phone source:** the module derives the phone, and nobody backfills it.
- **Freshness:** a live read of `customer_master`.
- **Design:** the conductor designs it; no paid design workers.

**Constraint (BSUIDs).** Meta now sends a business-scoped user ID (`user_id`) in every message webhook. Users who adopt a WhatsApp username may stop exposing their phone number ([Meta: business-scoped user IDs](https://developers.facebook.com/documentation/business-messaging/whatsapp/business-scoped-user-ids)). So the WhatsApp key (`cust_id` / `recipient`) is **opaque**, and `cust_phone` is never set from `wa_id` by assumption. A phone is contact data only when the module can name where it came from.

**SQL (authoritative):** `ordelo_datamodels/ordering/customer_contact.sql`

| Object | Interface | Rule held inside |
|---|---|---|
| `customer_display_name(p_name text, p_key text) → text` | an immutable helper, internal to this file; NULL when the name is no real name | the name is blank, equals the key, or looks like a phone (`^\+?[0-9 ]{7,}$`). |
| `order_customer_contact(p_order_number varchar) → jsonb` | `{result: 'ok' \| 'no_contact' \| 'not_found', name, phone, phone_source: 'checkout' \| 'whatsapp_number'}`; service_role only | 1. Joins `food_order.recipient → customer_master`. 2. Name: `customer_display_name(cust_name, cust_id)`. 3. Phone: `cust_phone` (`'checkout'`). 4. Otherwise, the **transitional rule**: `origin_channel = 'whatsapp'` and the key matches `^[1-9][0-9]{6,14}$` returns the key (`'whatsapp_number'`). A BSUID-shaped or W-id key yields no phone. 5. **`ok` requires a phone**: a name-only legacy row is `no_contact`, because both callers exist to place a call. |

When WhatsApp writers start storing a Meta-supplied phone in `cust_phone`, the transitional rule can be deleted **inside this function only**.

**Actor checks stay at each caller's own seam**, not in the projection:
- `t_contact_reveal` (§3.1) checks the sent receipt, the current admin, the storefront and the window.
- `rider_customer_contact(p_dispatch_id, p_rider_id)` (§3.1) checks that this rider holds the active assignment for that dispatch, then calls the projection. A queued agent request after a reassignment gets `not_assigned`.

**Python wrapper:** `utils_common/order_management/customer_contact.py`, using the RPC pattern (`asyncio.to_thread`, `client_ordelo_service`).

```python
@dataclass(frozen=True)
class CustomerContact:
    name: str | None
    phone: str                 # E.164 digits, no '+'
    phone_source: Literal["checkout", "whatsapp_number"]

async def rider_customer_contact(dispatch_id: int, rider_id: str) -> RiderContactOutcome   # ok | not_assigned | no_contact | not_found
async def reveal_contact(bot_key: str, tg_user_id: int, order_number: str) -> RevealOutcome
async def reveal_delivered(audit_id: int, delivered: bool) -> None
```

**Callers in this change:** the rider tool and the Telegram reveal. Not changed: the disclosure label (its own phone-like regex stays; it reads summaries, not this projection) and the Ordelo WhatsApp name claim (`ordelo_wa_progress.sql:817-820` reads `customer_master` and already filters `cust_name = cust_id`). **Not migrated, by decision:** `is_web_customer_key` in the decline, payment-event, `notify_address` and order-reference paths. These answer "which channel", not "how to reach", and are follow-up candidate 3.

**Deletion test:** remove the module, and the phone-origin rule reappears in the rider tool and the reveal. The BSUID migration would then have to edit both, so the module earns its place.

**Test surface:** `tests/sql/test_customer_contact_sql.py` covers a web order with and without contact; WhatsApp with a digit key; a BSUID-shaped key (no phone); a W-id key on a WhatsApp-origin order (no phone); a phone-like name; a name equal to the key; a name-only row (`no_contact`); a missing order; and `rider_customer_contact` for the assigned, a losing, a cancelled and a reassigned rider. The Python fake in `tests/utils_common/test_customer_contact.py` mirrors every `result` value.

**Restaurant disclosure** (candidate 2) keeps ADR 0022's mechanism. The SQL label rule changes to *outward delivery postcode only* for Ordelo orders. The snapshot gains `can_reveal_contact`, so renderers draw the button without deciding policy.

## 3. Code map

Line numbers were taken from the 18 Dec working tree. The SQL rules in `agents.md` apply: canonical capability files, the 13-section header, idempotent DDL, `build_guide.py` and `drift_check.py`.

### 3.1 OrdeloAgent: SQL

| File | Change | Tests |
|---|---|---|
| `ordelo_datamodels/core/customer_master.sql:29-65` | **(Stage 1, blocker)** `ADD COLUMN IF NOT EXISTS cust_phone text` plus CHECK `^[1-9][0-9]{6,14}$`. Restrict raw access: enable RLS and `REVOKE` from `anon`/`authenticated`, **after** the caller audit in §5.1 proves every writer uses the service key or a SECURITY DEFINER RPC. Update the SECURITY header (now "RLS OFF; default grants") and the comment: "cust_id is the customer key (WhatsApp number or W-id); cust_phone is the checkout contact phone". | new `tests/sql/test_customer_master_sql.py`: check constraint; `anon` and `authenticated` get 42501 on select/insert/update |
| `ordelo_datamodels/delivery/init_delivery.sql:137-180`, `takeaway/init_takeaway.sql:100-107` | **(Stage 1)** For a W-id key (`is_web_customer_key`), write the key, not `cm.cust_name`, into `*_summary.customer_name`. The key test is safe here because every W-id order is an Ordelo-storefront order (`web_checkout.py:523` hard-codes `storefront: "ordelo"`), so no direct receipt reads a placeholder. Both summaries are anon-readable (`takeaway_summary.sql:50`, `delivery_summary.sql:91`). Direct WhatsApp keeps the profile name. | `tests/sql/test_restaurant_customer_disclosure_sql.py`, `test_restaurant_ready_adjust_notices_sql.py`: a unique synthetic name never appears in either summary |
| **new** `ordelo_datamodels/ordering/customer_contact.sql` | `customer_display_name`, `order_customer_contact` and `rider_customer_contact(p_dispatch_id, p_rider_id)` as in §2.1. The rider function requires `delivery_dispatch.rider_id = p_rider_id AND status IN ('assigned','pickedup')` for that dispatch. `REVOKE` from public/anon/authenticated; service_role only. | **new** `tests/sql/test_customer_contact_sql.py` (matrix in §2.1) |
| `ordelo_datamodels/restaurant_admin/restaurant_customer_disclosure.sql:116-140` | The Ordelo `customer_label` becomes the **outward delivery postcode only**: drop `identifier` from the `concat_ws`. An Ordelo collection has no `outward`, so its label is NULL (no customer line). The optional collection lookup postcode (`CheckoutFlow.tsx:269`) stays private. Direct orders are unchanged (D12). | `tests/sql/test_restaurant_customer_disclosure_sql.py:108-200`: `Alice · BR6` → `BR6`; Ordelo collection → NULL; role privileges |
| **new** `ordelo_datamodels/restaurant_admin/customer_contact_reveal.sql` | Table `customer_contact_reveal(id, order_number, rest_ref, bot_key, tg_user_id, admin_phone, result, delivered, delivered_at, created_at)`, RLS on, no grants. **Shared window rule** `order_contact_window(p_order_number) → {eligible, closes_at}`, used by both the snapshot and the reveal (below). RPC `t_contact_reveal(p_bot_key, p_tg_user_id, p_order_number) → {result: ok\|not_authorised\|not_ordelo\|no_receipt\|expired\|no_contact\|not_found, audit_id, name, phone}`: (1) `t_order_admin_phone(bot, tuid, rest_ref)` on **every** tap (`restaurant_order_decision.sql:337`); (2) storefront must be explicitly Ordelo; (3) a `t_sent_messages` row with `kind='receipt'` for the order exists (`t_sent_messages.sql:52`); (4) `order_contact_window`; (5) `order_customer_contact`; (6) inserts the audit row on every path, in the same transaction that returns the contact, so a failed insert releases nothing. RPC `t_contact_reveal_delivered(p_audit_id, p_delivered)` records the private-message outcome separately. | **new** `tests/sql/test_customer_contact_reveal_sql.py`: before the receipt is sent; active with no terminal time; just before / at / after 24 h; cancellation; decline; missing terminal time; reassignment; revoked admin; a second deliberate tap; audit on every path; grants |
| (same file) `order_contact_window` | Terminal time = `coalesce(delivery_summary.closed_at, takeaway_summary.closed_at)` (§5.2, `ordering/order_closed_at.sql`), so completion, no-rider timeout and decline all use one column and redispatch needs no special case. A cancelled rider assignment while the order continues never touches the summary status, so it does not start the clock. Eligible: the summary status is open **and** the order is younger than a backstop (48 h after `food_order.order_dtts`, owner confirmed 19 Dec), or `now() <= closed_at + 24 h`. The backstop stops an order stuck open (for example a delivery left at `assigned`) staying revealable forever. A terminal status with NULL `closed_at` is **not** eligible. | (as above) |
| `ordelo_datamodels/restaurant_admin/restaurant_ready_adjust_notices.sql:655-832` (`t_receipt_snapshot`) | Add `facts.can_reveal_contact` (Ordelo-owned, contact present, `order_contact_window` eligible), next to `customer_owner` at :807. The admin is **not** checked here (the snapshot is per order); the reveal checks it per tap. Mirror the change in a new migration; do not replay `migrations/2026-12-day1-dispatch-times.sql`. The status-only refresh scans 3 days (`:972`), so after the window closes old buttons can remain drawn: the live check in `t_contact_reveal` is what refuses them. | `tests/sql/test_restaurant_ready_adjust_notices_sql.py:448-470` matrix plus `can_reveal_contact` cases |
| `ordelo_datamodels/telegram/t_housekeeping.sql:65-76` | No change. The ledger purge keeps closed receipt rows for `v_ledger_days` (default 30), well beyond the 24 h window. Note the dependency in the header's SEE ALSO. | — |
| `ordelo_datamodels/ordering/ordelo_wa_profile.sql` | Profile gains `contact jsonb`. Three explicit changes for collection: **(a)** `ordelo_wa_profile_enabled` (:107) drops `mode = 'delivery'`, so both proofs (:167) work in both modes; **(b)** code verification (:252-262) provisions or touches the profile but **only overwrites `town_slug`/`postcode` for a delivery session**, so a collection never NULLs the last delivery postcode; **(c)** `ordelo_wa_profile_remember(p_thread_id, p_cust_id, p_expected_version, p_contact jsonb DEFAULT NULL)` takes the contact the backend validated from the submitted form, bound to the version; for collection it writes the contact only and keeps any saved address; for delivery it still requires street and postcode (:271). `read` returns `contact`; for collection it returns the contact only. `forget` gains a trailing `p_scope text DEFAULT 'address'` (`'address' \| 'contact' \| 'all'`) that matches the UI label (:301). New parameters go **last with defaults** and each function keeps one signature (no overloads: PostgREST cannot pick between overloads called by name), so the deployed backend keeps working after stage 1. Code-before-link proof precedence is kept. **This changes restaurant-agents ADR 0031.** Retention stays at 12 months unused (:312). | `tests/sql/test_ordelo_wa_profile_sql.py:118+`, `test_ordelo_wa_profile_return_sql.py`: address-only, contact-only and missing profiles; both proofs; stale version; expired link; collection after delivery keeps the postcode; Forget then read in both modes |
| `ordelo_datamodels/ordering/ordelo_wa_entry.sql:140-150` (claim) | Expose the **successfully claimed, unexpired** entry's `destination` to `start()` for the D10 prefill, through a service-only RPC. Do **not** reuse `ordelo_wa_entry_destination` (:333), which deliberately returns expired entries. | `tests/sql/test_ordelo_wa_entry*`: expired entry gives no prefill |
| `ordelo_datamodels/dispatch/delivery_dispatch.sql:146-157`, `dispatch/rider_offer_alert.sql:273` | **(Stage 3)** Add `customer_postcode` (the full postcode of the order's delivery address) to both offer payloads. Keep `customer_name` in the payload until stage 3 has shipped everywhere, then drop it. | `tests/sql/…` for both producers |
| `docs/to-do.md` | Update the RLS security-review entry (:50-52): `customer_master` is now restricted (or record the blocker), and the summaries carry no web names. Add the retention decisions from §5.3. | — |

### 3.2 OrdeloAgent: Python

| File | Change | Tests |
|---|---|---|
| `pyproject.toml` | Add `phonenumbers` and run `uv sync`. | — |
| **new** `utils_common/web_ordering/contact.py` | `normalise_contact(name, phone, region="GB") → Contact`: accepts `+`-prefixed E.164 or a national number; stores E.164 digits; name trimmed to 1–60 characters, not digit-only, no URLs. Pure function. The backend is the authority on validity. | **new** `tests/utils_common/web_ordering/test_contact.py`: UK national, UK `+44`, non-UK (`+353`, `+91`), whitespace, digits-only stored value round-trips without becoming a GB national number; same examples as the frontend test |
| `utils_common/web_ordering/web_checkout.py` | **`create()`** takes `contact` on the request. It validates with `normalise_contact` and refuses `contact_required` / `invalid_contact` (422) when `WEB_CONTACT_REQUIRED` is on. It uses the **same normalised values** for the customer insert (`cust_name=name, cust_phone=phone` at :464-488; the W-id stays `cust_id`) and for the idempotency fingerprint (:350-365). A legacy fingerprint (no contact) is accepted **only** for the unpaid attempt that was actually created before the requirement (`:428` reuse path). **`start()`** (:135-170): return `prefill_phone` when an unexpired entry was claimed (D10). **Resume** (Stripe cancel, `page.tsx:54`): return the order's contact, masked, plus the full value through the scoped checkout path for editing. No `contact()` endpoint and no draft column. | `tests/utils_common/web_ordering/test_web_contract.py`, `test_checkout_reuse.py:144+`: two tabs with distinct contacts on one checkout; lost response; Stripe cancel then resume; contact edit; pre-feature unpaid retry after the flag flips |
| `watomation/routers/web_hooks.py` | The create-order model gains `contact`. `/web/checkout-sessions` returns `prefill_phone`. The profile remember route passes the contact. | router tests next to the existing web hook tests |
| **new** `utils_common/order_management/customer_contact.py` | The RPC-pattern wrapper (§2.1): `rider_customer_contact()`, `reveal_contact()`, `reveal_delivered()`. The module docstring names both SQL files, and the SQL headers name this module. | **new** `tests/utils_common/test_customer_contact.py` with a fake RPC that covers every `result` |
| `utils_common/ordelo_wa/profile.py:40-76` | `read`, `remember(contact=…)` and `forget(scope=…)` carry the contact. | `tests/utils_common/ordelo_wa/test_profile*.py` |
| `channels/telegram/callbacks.py:29-42` | `OrderAction.a` gains `"cc"` (Contact customer). The longest pack, `ord:<order>:d:cc:0`, stays under 64 bytes. | `tests/channels/telegram/test_callbacks*.py` |
| `channels/telegram/rest_admin/orders.py:27-35` | Route `a == "cc"` to `receipts.reveal(query, action)`. Deduplicate a redelivered callback by `query.id`; a second deliberate tap is a new audited reveal. | `tests/channels/telegram/test_receipts.py` |
| `channels/telegram/rest_admin/receipts/__init__.py:83, 122-150` | New `Receipts.reveal`: call `reveal_contact(bot_key, query.from_user.id, order)`. On `ok`, send a private message to `query.from_user.id` with the name and `+phone`, then `reveal_delivered(audit_id, True)` and answer the tap. If the private send fails (blocked, never started), `reveal_delivered(audit_id, False)` and answer with a private alert ("Open a private chat with this bot, then tap again"). **Never** fall back to the shared chat. Map each other `result` to a short toast. Do not redraw the receipt or add the contact to any copy. | `tests/channels/telegram/test_receipts.py`, `fake_receipt_store.py`: render and callback tested separately; blocked DM |
| `channels/telegram/rest_admin/receipts/model.py` | `ReceiptFacts` gains `can_reveal_contact`, parsed in `from_json` :173-223. `_order_action_rows` (:466) adds a **Contact customer** row when it is true. The Ordelo body branches (:423-427, :687-691) print `customer_label`, now the postcode or nothing. The `from_json` address/phone gate stays (direct only). | `tests/channels/telegram/test_receipt_model.py:87-140`: rich, HTML fallback and redraw |
| `ordelo/rider_messaging/offers.py:43` | **(Stage 2, before the SQL)** Accept both payload shapes: `Drop off location - *{customer_postcode}*` when present, else a neutral `*Drop off*` label for old payloads (never the name). Keep the `customer_address` line (D14). Avoid printing the postcode twice when the address already ends with it. | `tests/ordelo/test_rider_offers_golden.py:5+`: old and new payloads, first offer and reminder, Telegram and WhatsApp; rider demo renderers (`ordelo_surveys/demo/rider/render.py`, `sim_offer/render.py`) |
| `ordelo/agents/rider_agent.py:682-726` | Replace the `delivery_summary` lookup and `isdigit()` with `rider_customer_contact(state["dispatch_id"], ctx.recipient)` (`ctx.recipient` is the rider id, `rider_agent.py:135`, for both WhatsApp and Telegram riders, `jobs.py:190`), inside `asyncio.to_thread` (through the wrapper). `ok` sends `ContactCard(name=f"{name} · {order}", phone=phone, phone_source=…)`; `not_assigned` and `no_contact` keep the existing "no number, contact operations" text. | `tests/ordelo/agents/test_rider_agent.py`, `test_web_contract.py:327-331`: losing, cancelled and reassigned rider, including a queued request |
| `ordelo/rider_messaging/whatsapp.py:78` (+ `ContactCard`) | `ContactCard` gains `phone_source`. The WhatsApp adapter sends `phone=f"+{phone}"` and sets `wa_id` **only** when `phone_source == 'whatsapp_number'`. The Telegram adapter formats `+phone` for dialing. | adapter tests: the actual WhatsApp contact object for a web order has no `wa_id`; the direct rider path is unchanged |
| `utils_common/waba_utils/wa_senders.py:269-272, 368-371`, `utils_common/payment_ms/payment.py:100` | No code change: the label becomes the postcode through disclosure. Update expected text; assert no name in the WhatsApp receipt and the print/payment payload. | `tests/regressions/test_p7_wa_senders.py:135-257` |
| `docs/telegram-layer.md` §6 (+ HTML companion) | Rows for `customer_contact_reveal`, `t_contact_reveal`, `t_contact_reveal_delivered` and the `cc` action. Run `python scripts/datamodels/build_guide.py`. | — |

The decline-path key checks (`delivery_hooks.py:1531`, `takeaway_hooks.py:265`) stay correct because the W-id is still the key.

### 3.3 restaurant-frontend

| File | Change | Tests |
|---|---|---|
| `package.json` | Add `libphonenumber-js` (pin a version at least two weeks old). | — |
| **new** `lib/web/contact.ts` | `parseContact(name, phone)` with default region `GB` → `{name, phone: '+E.164'}` or field errors. Used for instant feedback only; the backend decides validity. Same examples as the Python test. | **new** `lib/web/contact.test.ts` |
| `lib/web/types.ts:38-70` | Add `WebContact`. `CreateOrderRequest` gains `contact`. The profile read result gains `contact`. The checkout start response gains `prefill_phone`. | — |
| `app/api/web/orders/route.ts:47-67` | **Add `contact` to the rebuilt request** (the route whitelists fields, so anything not listed is silently dropped). Map the backend's `invalid_contact` field errors through. | `route.test.ts` |
| `app/api/web/checkout-sessions/route.ts:31-111` | Pass `prefill_phone` to the page. Show it with a leading `+`. | `route.test.ts` |
| `app/(web)/checkout/page.tsx:53-99` | Pass the prefill, and on resume the order's contact (from the backend, not a cookie), to `CheckoutFlow`. | — |
| `components/ordelo/CheckoutFlow.tsx` | **Details step (:488-596):** a "Your contact details" fieldset at the top, for both modes, with the D2 notice naming the restaurant and the assigned delivery rider, **Name** (`autoComplete="name"`) and **Phone** (`type="tel"`, `inputMode="tel"`, `autoComplete="tel"`). `Field` (:689-713) gains `type`/`inputMode`. **`submitDetails` (:263-361):** validate on the client (the form is `noValidate`), keep the contact in component state, send it on the create-order request and include it in the idempotency key (:326). No separate contact call. **Review (:604-650):** show the name and a masked phone taken from the order. | `CheckoutFlow.test.tsx`: both modes, contact required, prefill, resume |
| `components/ordelo/SavedDetails.tsx:145` | Derive actions from `has_address` **and** `has_contact`. `onFill` fills the contact as well as the address. Offer contact-only for collection (D11). Remember/Replace send the submitted contact. Forget states its scope. | `SavedDetails.test.tsx` |
| `app/api/web/profile/[action]/route.ts:10-30` | Pass `contact` through on `status/verify/remember`, and `scope` on `forget`. | `route.test.ts` |
| `app/privacy/page.tsx:21`, `components/privacy/CustomerPrivacy.tsx` | Name and phone are collected for the order and shared with the restaurant only on a contact reveal, and with the assigned delivery rider. Not used for marketing. Retention as decided in §5.3. | `e2e/privacy.spec.ts` |
| `e2e/` | **new** checkout-details spec with the APIs intercepted: contact required in both modes, prefill on `via=wa`, resume after cancel, two tabs. | — |

The direct-storefront paths (`app/api/checkout/route.ts`, `app/address-update/*`) are **not touched** (D12). The goldens in `tests/goldens/whatsapp-checkout.golden.test.tsx` must stay green.

### 3.4 restaurant-agents

| File | Change |
|---|---|
| `apps/ordelo_agg/src/ordelo_wa_agent/progress.py:454-462` | No change. The order-started message receives the real name from `ordelo_wa_order_event_claim`, which reads `customer_master` directly. Check that `messages.display_name` (:30-39) accepts typical names. |
| `docs/adr/0031-…saved-details.md` | Add a note: saved details now hold the contact and are offered for collection (contact only). |
| Warm welcome (D11 follow-up) | Optional later: greet a returning chat by its saved profile name. Out of scope here. |

### 3.5 Out of scope, by decision

Printed receipts and the payment-service contract (beyond asserting no name), WhatsApp kitchen-receipt reveal, dashboard reveal, direct-storefront receipts, Google/Facebook login, the broader disclosure refactor, a general customer-record writer, the notifier rewrite.

## 4. Rollout order

Stages 1 and 3 change SQL that deployed code already calls, so every SQL change must work with the code currently deployed: new columns nullable, new parameters last with defaults, payload fields added before old ones are removed, nothing dropped until stage 4 has shipped.

1. **Protect the data (SQL).** Finish the caller audit (§5.1). Restrict `customer_master`; add nullable `cust_phone`; make `init_delivery` / `init_takeaway` keep the W-id placeholder for web keys; add `customer_contact.sql`, `customer_contact_reveal.sql` and the profile changes; change the disclosure label. Run `drift_check.py`. Verify denied reads and writes with ordinary roles, then exercise checkout, direct WhatsApp and both fulfilment initialisers, and grep the raw summaries and restaurant-visible outputs for a unique synthetic name. Effect from this moment: Ordelo receipt and dashboard labels switch from `W-id · BR6` to `BR6`.
2. **Readers that accept both shapes (OrdeloAgent).** Deploy the offer renderer with the old/new payload fallback, the receipt model with `can_reveal_contact`, and the rider contact lookup with its assignment check. `create()` accepts a missing contact (`WEB_CONTACT_REQUIRED=false`).
3. **Offer SQL.** Switch both offer producers to `customer_postcode`. Verify first offers and reminders on Telegram and WhatsApp.
4. **Capture and reveal together.** Deploy the restaurant-frontend Details fieldset and the reveal button. Exercise delivery and collection, both WhatsApp proof routes, old unpaid retries and direct-storefront regressions.
5. **Require contact.** Set `WEB_CONTACT_REQUIRED=true`. Confirm that every in-scope restaurant has a reachable Telegram admin (§5.4) and that retention is in place. Verify end to end with a STRK TEST3100 order, delivery and collection, using the `verify-test-order-local-setup` and `telegram-vertification-loop` skills: tap Contact customer, check the audit row, check the rider card and its WhatsApp contact object, check the WhatsApp receipt label.

## 5. Blockers and open items

### 5.1 Release blocker: who reads and writes `customer_master`

Its header says "RLS OFF; Supabase default grants (anon and authenticated can read and write)" (`core/customer_master.sql:29`), and `docs/to-do.md:50-52` records the same for the summaries. Caller audit so far:
- **OrdeloAgent:** `client_ordelo` / `client_ordelo_service` use the service-role key; the pool connects as `postgres`. Safe.
- **restaurant-agents:** `create_client(rest_url, service_key)` (`restaurant_agent_runtime/config/pg_setting.py:91`). Safe.
- **sfcs (old repo) and elai (live ELAS):** both build their client from `sbase_ordelo_rest_key`, which the 18 Dec read of the `ordelo-agent-env` secret shows is the **anon** key (`role=anon`; `sbase_ordelo_service_key` is `role=service_role`). They read `customer_master` directly and create customers through the Ordelo API.
  - The old sfcs repo is retired: live SFCS and BNAT run from `restaurant-agents/apps/*` (service key since `bd24ec1`, 13 Nov), and its App Runner service `sfcs-agg` is paused.
  - **ELAS is live from the elai repo**: App Runner `elas-agg` (image `byteloop/elai-agent:latest`, pushed 5 Dec, auto-deploy on) took ELAS-CQTU-22 on 18 Dec. ELAS has no Fly app yet (`restaurant-agents/apps/elas` exists but is not deployed).
  - ELAS already fails one anon read on every order: its logs show `permission denied for table food_order` on 20 Nov, 8 Dec, 11 Dec and 18 Dec, in the agent tool `verify_if_payment_complete` (`elai/rest_agent/agents/delivery.py:389`, a read of the order's payment status) (`docs/to-do.md`, "ELAS runs on the anon key").
  - **How the anon callers were established (18 Dec):** live `pg_stat_statements` (read-only) shows `anon` has run about 10,000 `customer_master` statements since February 2025, including inserts and address/lat-lon reads; the counts are cumulative, so they include the old sfcs and bnat repos before their 13 Nov move. Current callers were then narrowed by deployment: Fly `sfcs-agent` and `bnat-agent` run restaurant-agents (service key); App Runner `sfcs-agg` and `ElaiBAgent` are paused; the `elai-agent` and `ordelo-agent` Lambdas had no invocations in 30 days; payment-service, wren-payment-service, rider-registration-backend and restaurant-menu-manager do not reference `customer_master`. That leaves `elas-agg` as the one running anon caller.
  - **Fix prepared, not deployed (18 Dec):** `elai/config/pg_setting.py` and `sfcs/config/pg_setting.py` now build both clients with `service_key`, as restaurant-agents does. Uncommitted in both repos.
  - **Stage 1 prerequisite:** ELAS must run with the service key before `customer_master` is restricted. Either rebuild and push `elai-agent:latest` (App Runner redeploys on push), or move ELAS to the Fly `elas-agent` app from restaurant-agents. If stage 1 cannot wait, the fallback is RLS on `customer_master` with a policy that lets `anon` reach only non-web rows (`cust_id !~ '^W'`), so web contact rows are protected while old anon readers keep working; the full revoke follows the ELAS move.
- **restaurant-frontend:** no direct `customer_master` reads found in `.ts/.tsx`; it reads other tables with the publishable key.
- **RPCs** that touch `customer_master` (`init_delivery`, `init_takeaway`, `ordelo_wa_order_event_claim`, disclosure): check each is SECURITY DEFINER or called with the service key.

### 5.2 Cancellation time

No order-level cancellation timestamp existed. **Implemented 18 Dec (not applied to live):** [`ordelo_datamodels/ordering/order_closed_at.sql`](../../ordelo_datamodels/ordering/order_closed_at.sql) adds `closed_at` to `delivery_summary` and `takeaway_summary`, stamped by one `BEFORE INSERT OR UPDATE OF status` trigger for **every** writer, SQL or Python.
- An order ends when its summary status becomes `completed`, `timedout` (delivery, no rider) or `declined`. Neither summary has a `cancelled` status. Every order-level cancellation reaches one of these: the payment-release queue is filled only after `declined` or `timedout`, and the late-payment reject happens before any summary (and so any receipt) exists.
- Re-writing the same terminal status keeps the first stamp; moving to another terminal status re-stamps; leaving the terminal set clears it.
- History is not backfilled: a terminal status with NULL `closed_at` is "ended at an unknown time" and the reveal refuses it.
- Tests: `tests/sql/test_order_closed_at_sql.py` (13 cases, passing). The owner confirmed receipts go out only after acceptance, so the decline case is covered by the same column but never reached by the reveal.

### 5.3 Retention

The 24 h window controls new reveals only. Define separately:
- the per-order contact (`customer_master.cust_name`/`cust_phone` for W-id rows; proposal: null both 30 days after the terminal time);
- the opted-in saved-details profile (currently 12 months unused);
- the reveal audit (metadata only, no contact; proposal: 12 months).

Name and phone are deleted together. There is no draft contact, so abandoned checkouts retain none (`lifecycle.py:125` keeps session metadata, which no longer holds contact).

### 5.4 Other risks

1. **WhatsApp-only restaurants cannot reveal** (D8). Check `admin_roster` channels before step 5.
2. **Name-reader sweep (18 Dec).** The restaurant-facing readers are covered by disclosure, the summary placeholder and the offer change. Telegram order cards, rider `/job` and the sys-admin pages do not read the name.
3. **Feedback notice.** `restaurant_notifier.py:240` and `wa_senders.py:236` show `cust_name (cust_id)`; the name comes from the feedback request body (`customer_hooks.py:158-177`). A future web-order feedback caller must send no name.
4. **Direct-storefront name overwrite.** `/order-hooks/capture-address` sets `cust_name = recipient` (`order_hooks.py:372-389`), and the shared client uses the service role. Existing bug; candidate 4.
5. **BSUID readiness beyond this change.** `customer_master.cust_id` and `cust_rest_map.cust_id` are `varchar(12)`, too short for a BSUID; the direct agents and Ordelo WhatsApp destinations still key by `wa_id`. Separate work.
6. **Thread id format.** Two `create_thread` DDLs disagree; nothing here depends on it.

## 6. Architecture candidates (from the review)

1. Customer contact module (Strong): §2.1, kept small; actor checks stay at each caller.
2. Collapse the disclosure gates (Strong): only `can_reveal_contact` is in scope; the full collapse is deferred.
3. Route all customer messages through the Customer notifier (Worth exploring): deferred.
4. One customer-record writer (Worth exploring): deferred; fixes risk 5.4.4.
5. Keep contact off the identity path (Speculative): settled by ADR 0025.

## 7. What the adversarial review changed

| Finding | Before | Now |
|---|---|---|
| 1. Protect the customer row | `customer_master` left open; real names copied into both summaries | D15, stage 1 blocker, caller audit §5.1, W-id placeholder in summaries |
| 2. Commit the reviewed contact | `POST /web/contact` → `web_session_meta.contact` draft → signed cookie → create | Contact on the create request; one validation for insert and fingerprint; Remember takes the submitted contact with the version; resume reads the order |
| 3. Receipt and lifecycle in the reveal | Roster + nullable `completed_at` | Sent receipt + per-tap admin + Ordelo + shared window rule over completion/cancel/decline; audit before release; delivery outcome recorded separately; no shared-chat fallback |
| 4. Offer vs contact card | SQL removes `customer_name` first; tool reads by order; `wa_id = phone` | Dual-shape renderer first; postcode + street; `rider_customer_contact` checks the assignment; `wa_id` only for a WhatsApp number |
| 5. Collection saved details | Mode check only | Proofs in both modes; collection never NULLs the delivery postcode; contact-only remember; scoped Forget; prefill from an unexpired claim |
| Implementation (19 Dec) | — | Open owner decisions: (1) the chat-number prefill rides in the signed HttpOnly `ordelo_co` cookie (not the submitted contact); (2) saved details replace the chat-number prefill unless the customer typed. See the verification report |
| Alignment | §2.1 and §3.1 listed different projection fields; disclosure and WA claim were to call the name helper | One field list; helper internal to the projection; disclosure and WA claim unchanged |

## 8. Local verification loop (added 19 Dec 2026)

The owner asked for the change to be built and proved on the local stack while they are away, committing after each run that passes. This section is how that is done.

### 8.1 What "local" means here

- **One database: production Supabase.** `python -m ordelo_env status` on 19 Dec showed every `local_loop` service (and `ordelo-backend`, the rider WhatsApp number) on `test`, so **all live restaurants (CRDO, CHAI, BNAT, CRMS, STRK) are served by the local checkouts** on 3100 (OrdeloAgent), 3101 (restaurant-agents peer) and 3000 (restaurant-frontend). They reload on save.
- So workers never edit the live checkouts. Each worker gets its own git worktree; its result is merged into the live checkout as one change, only after its offline tests pass. SQL is applied live **before** the code that calls it, and every live SQL change follows §4's compatibility rule (deployed code keeps working).
- **Stage 1 live uses the §5.1 fallback**, not the full revoke: RLS on `customer_master` with `anon` limited to `cust_id !~ '^W'` rows, because `elas-agg` still reads it with the anon key. The full revoke waits for the ELAS fix (owner decision). Nothing is pushed or deployed; `elai-agent:latest` is not touched.
- `WEB_CONTACT_REQUIRED` stays **off** for the whole run: the deployed storefront also posts to the local backend while routing is on `test`, and it sends no contact. The "required" path is proved offline.
- Rider and kitchen taps use `--order <run order>` on a STRK `TEST3100` order only. The rider account also receives real offers.

### 8.2 Test customer

Customer **Lohit**, phone `447448440754` (the WhatsApp Web account that chats with `Ordelo Agg`). Before each scenario that needs a first-time customer:

```sql
SELECT * FROM public.reset_customer_first_interaction('447448440754');        -- preview: no active orders
SELECT * FROM public.reset_customer_first_interaction('447448440754', true);  -- apply (owner-authorised, 19 Dec)
```

Then a fresh storefront visit (checkout cookies cleared). The reset keeps order history and per-order W-id rows.

### 8.3 Evidence per scenario

Each scenario is proved three ways: what the screen or chat shows (Agent Chrome), the local log line, and a read-only database row (`db_evidence.py order`, plus the rows named below). Phone numbers and confirmation codes are masked in reports.

| # | Scenario | Pass when |
|---|---|---|
| L1 | Web **delivery**, first-time customer: Details asks for name and phone with the D2 notice; empty and invalid phone are refused in the browser; order placed with simulated payment | `customer_master` W-id row has `cust_name`, `cust_phone`=`447448440754`; both `*_summary.customer_name` hold the W-id; `anon` cannot select that row |
| L2 | Kitchen receipt (Telegram) for L1 | Body shows the outward postcode only, no name/W-id; **Contact customer** button present (`can_reveal_contact`) |
| L3 | Tap **Contact customer** | Private message to the kitchen admin with name and `+447448440754`; `customer_contact_reveal` row `result=ok`, `delivered=true`; the shared receipt is unchanged |
| L4 | Rider offer for L1 | Offer shows postcode + street, no customer name (old/new payload) |
| L5 | Rider accepts, asks to contact the customer | Contact card with name and `+447448440754`; WhatsApp contact object would carry no `wa_id` (offline assertion); delivery completed |
| L6 | After completion | `delivery_summary.closed_at` stamped; a reveal still works (inside 24 h) |
| L7 | Web **collection** | Contact required; receipt has no customer line; reveal works; collection completes (`pickup_confirmed` + ready) |
| L8 | Chat-started (`via=wa`) order | Phone prefilled `+447448440754`; editable; edited number reaches `cust_phone`, updates still go to the chat |
| L9 | Saved details | Remember stores the contact; a new checkout fills name and phone; collection offers contact-only; Forget clears the chosen scope |
| L10 | Declined order | No receipt, so no button and `t_contact_reveal` → `no_receipt` |
| L11 | Regressions | Direct WhatsApp order path and direct-storefront goldens unchanged (offline); deployed-shape create request without `contact` accepted |
| L12 (end) | 24 h expiry | A reveal on an L-order closed more than 24 h earlier → `expired` (left to the end of the run, as asked) |

Offline proofs that cannot be shown live: `WEB_CONTACT_REQUIRED=true` refusals, legacy-fingerprint retry, revoked admin, reassigned or losing rider, the 48 h open-order backstop and the exact 24 h boundary (isolated SQL tests set `closed_at` and `order_dtts` directly).

### 8.4 Order of work

1. Baseline commit (plan, ADRs, `closed_at`).
2. SQL slice (worker, worktree) → isolated SQL tests → apply live → `drift_check.py` → commit.
3. Frontend slice (worker, worktree) → vitest/lint/build → merge → commit.
4. Python slice (worker, worktree, after the SQL is live) → pytest → merge → commit.
5. Live runs L1–L11, fixing and re-running until each passes; commit after each passing run with its report in `docs/releases/`.
6. L12 last.
