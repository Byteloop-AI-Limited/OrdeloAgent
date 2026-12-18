# Web customer contact and the Contact customer reveal: plan and code map

Prepared 18 December 2026 on branch `feature/web-guest-checkin` in OrdeloAgent, restaurant-frontend and restaurant-agents. This is a plan; no code has been changed yet.

The decisions are recorded in [ADR 0025](../../docs/adr/0025-web-checkout-captures-customer-contact-and-the-w-id-stays-the-key.md) and [ADR 0026](../../docs/adr/0026-restaurants-see-ordelo-customer-contact-only-by-an-audited-reveal.md). The terms **Customer contact** and **Contact reveal** are defined in [GLOSSARY.md](../../GLOSSARY.md). The receipt history is in [customer-information-on-receipt-history.md](../../docs/customer-information-on-receipt-history.md).

The architecture review, with five deepening candidates and before/after diagrams, is a temporary local file that is not in the repo: `/var/folders/d9/gsj0n0wn3_3c36_x9x2051x40000gn/T/architecture-review-20261218-214755.html`.

## 1. Decisions (owner, 18 Dec 2026)

| # | Decision |
|---|---|
| D1 | Every web order, delivery **and** collection, requires a name and a phone, entered in the Details step that also holds the address and saved details. |
| D2 | Checkout shows a notice that the restaurant may need to reach the customer about this order, and will see the name and number only in that case. |
| D3 | Storage uses the WhatsApp channel's `customer_master`: the name goes in `cust_name` and the phone in a new contact-phone column. The per-order **W-id stays** `cust_id` / `recipient` (ADR 0025). |
| D4 | Any valid number is accepted, with UK as the default region. It is stored as digits-only E.164 (for example `447700900123`), with no OTP. |
| D5 | Ordelo-storefront kitchen receipts never show name or phone in the body. The **Telegram** receipt has a **Contact customer** button, and a tap reveals name and phone to the admin who tapped. Every reveal is audited (ADR 0026). |
| D6 | For Ordelo orders, the receipt body and the `/manage` "Customer" column show the **outward postcode only**: no W-id and no name. |
| D7 | A reveal is allowed until **24 h after the order completes**. |
| D8 | Only Telegram has the button. WhatsApp receipts, printed receipts and the dashboard have no reveal. |
| D9 | The rider's **Contact Customer** button sends the web customer's name and phone for the assigned delivery. |
| D10 | A chat-started checkout (the Ordelo WhatsApp agent's `via=wa` link) **prefills** the phone with the verified chat number, and the customer can edit it. |
| D11 | **Saved details** cover name and phone as well as the address. This also allows a warm welcome later. |
| D12 | **Direct-storefront** orders are unchanged: the restaurant owns the customer, and its receipts keep the address and phone in the body (ADR 0026). |
| D14 | **Rider offers**, which go to several riders before one accepts, show the **full delivery postcode**, never the customer name. Name and phone reach only the assigned rider, through Contact Customer. |
| D13 | The future login is email-code membership. It claims orders explicitly, and a phone match never merges accounts (ADR 0025). |

## 2. Target design

```
Checkout Details (both modes)            Backend                                   Database
 name + phone + notice  ──/api/web/contact──▶ POST /web/contact ──validate──▶ web_session_meta.contact (draft)
 address (delivery)     ──/api/web/address──▶ POST /web/address              web_session_meta.address
 Remember (saved)       ──/api/web/profile──▶ ordelo_wa_profile_remember ──▶ ordelo_wa_profile.address + contact
 Continue               ──/api/web/orders───▶ create(): requires draft contact,
                                             INSERT customer_master(cust_id=W-id, cust_name=name, cust_phone=phone, …)

Kitchen (Telegram)   receipt body: "Customer: BR6 · Ordelo rider"   [Contact customer]
                     tap ord:<order>:d:cc ─▶ Receipts.reveal ─▶ t_contact_reveal(bot, tg_user, order)
                        ─▶ audit row + {name, phone} sent privately to the tapping admin

Rider                Contact Customer ─▶ order_customer_contact(order) ─▶ ContactCard(name, phone)
```

**The customer contact module** (architecture candidate 1) is one SQL-owned projection, `order_customer_contact(order_number)`. It answers "who placed this order and how can they be reached" for both channels:
- **Web orders:** `cust_name` and `cust_phone`.
- **Direct WhatsApp orders:** `cust_name` (skipped when it is the key or looks like a phone), and the digit key as the phone.

The rider tool and the reveal read the projection instead of `isdigit()` or `cust_name ≠ cust_id`. The interface is provisional until we explore candidate 1.

### 2.1 Customer contact module: interface (designed 18 Dec, candidate 1)

Owner answers, in order of the grilling questions:
- **Scope:** contact readers only. The channel-routing guards stay on `is_web_customer_key`.
- **Phone source:** the module derives the phone, and nobody backfills it.
- **Freshness:** a live read of `customer_master`.
- **Design:** the conductor designs it; no paid design workers.

**Constraint (BSUIDs).** Meta now sends a business-scoped user ID (`user_id`) in every message webhook. Users who adopt a WhatsApp username may stop exposing their phone number ([Meta: business-scoped user IDs](https://developers.facebook.com/documentation/business-messaging/whatsapp/business-scoped-user-ids)). So the WhatsApp key (`cust_id` / `recipient`) must be treated as **opaque**, and `cust_phone` must never be set from `wa_id` by assumption. A phone is contact data only when the module can name where it came from.

**SQL (authoritative):** `ordelo_datamodels/ordering/customer_contact.sql`

| Object | Interface | Rule held inside |
|---|---|---|
| `customer_display_name(p_name text, p_key text) → text` | an immutable helper; NULL when the name is no real name | the name is blank, equals the key, or looks like a phone (`^\+?[0-9 ]{7,}$`). This is the one place for the "is this a person's name" rule. |
| `order_customer_contact(p_order_number varchar) → jsonb` | `{result: 'ok' \| 'no_contact' \| 'not_found', name, phone, phone_source: 'checkout' \| 'whatsapp_number' \| null}`; service_role only | 1. Joins `food_order.recipient → customer_master`. 2. Name: `customer_display_name(cust_name, cust_id)`. 3. Phone: `cust_phone` (`'checkout'`). 4. Otherwise, the **transitional rule**: `origin_channel = 'whatsapp'` and the key matches `^[1-9][0-9]{6,14}$` returns the key (`'whatsapp_number'`). A BSUID-shaped or W-id key yields no phone. 5. `no_contact` when there is neither a name nor a phone. |

When WhatsApp writers start storing a Meta-supplied phone in `cust_phone`, the transitional rule can be deleted **inside this function only**.

**Python wrapper:** `utils_common/order_management/customer_contact.py`, using the RPC pattern.

```python
@dataclass(frozen=True)
class CustomerContact:
    name: str | None
    phone: str | None          # E.164 digits, no '+'
    phone_source: Literal["checkout", "whatsapp_number"] | None

async def order_customer_contact(order_number: str) -> CustomerContact | None   # None = not_found
async def reveal_contact(bot_key: str, tg_user_id: int, order_number: str) -> RevealOutcome
```

**Callers in this change:**
- The rider tool (`rider_agent.py:695-726`).
- `t_contact_reveal`, which calls the SQL function directly.
- The Ordelo WhatsApp name claim (`ordelo_wa_progress.sql:817-820`), which swaps `cust_name IS DISTINCT FROM cust_id` for `customer_display_name`.

The disclosure function also drops its own phone-like regex (`restaurant_customer_disclosure.sql:122-127`) in favour of the helper, for the direct-order label. **Not migrated, by decision:** `is_web_customer_key` in the decline, payment-event, `notify_address` and order-reference paths. These answer "which channel", not "how to reach", and are tracked as follow-up candidate 3.

**Deletion test:** remove the module, and the phone rule reappears in the rider tool, the reveal and the WhatsApp claim. The BSUID migration would then have to edit all three, so the module earns its place.

**Test surface:** the SQL matrix in `tests/sql/test_customer_contact_sql.py` covers:
- a web order with contact, and one without;
- WhatsApp with a digit key;
- WhatsApp with a BSUID-shaped key (no phone);
- a W-id key on a WhatsApp-origin order (no phone);
- a phone-like name, a name equal to the key;
- a missing order.

The Python fake in `tests/utils_common/test_customer_contact.py` mirrors every `result` value.

**Restaurant disclosure** (candidate 2) keeps ADR 0022's mechanism. The SQL label rule changes to *outward postcode only* for Ordelo orders. The snapshot gains `can_reveal_contact`, so renderers draw the button without deciding policy.

## 3. Code map

Line numbers were taken from the 18 Dec working tree. The SQL rules in `agents.md` apply: canonical capability files, the 13-section header, idempotent DDL, `build_guide.py` and `drift_check.py`.

### 3.1 OrdeloAgent: SQL (apply first)

| File | Change | Tests |
|---|---|---|
| `ordelo_datamodels/core/customer_master.sql:45-59` | `ADD COLUMN IF NOT EXISTS cust_phone text` plus CHECK `^[1-9][0-9]{6,14}$`. Update header §1/§3 and the comment on line 65: "cust_id is a phone (WhatsApp) or a W-key (web); cust_phone is the web customer contact". | new `tests/sql/test_customer_master_sql.py` (check constraint) |
| `ordelo_datamodels/ordering/web_session_meta.sql:38-57` | `ADD COLUMN contact jsonb`: the checkout's draft `{name, phone}`. Resume and Remember read it. | `tests/sql/test_web_checkout_reuse_sql.py` |
| **new** `ordelo_datamodels/ordering/customer_contact.sql` | `order_customer_contact(p_order_number) → jsonb {result, name, phone, origin_channel, storefront}`. Joins `food_order.recipient → customer_master`. Phone is `coalesce(cust_phone, recipient when origin_channel='whatsapp' and recipient is digit-shaped)`. Name is `cust_name` unless it is empty, equals `cust_id`, or looks like a phone. `REVOKE` from public/anon/authenticated; service_role only. | **new** `tests/sql/test_customer_contact_sql.py`: web with/without contact, WA direct, phone-like name, missing order |
| `ordelo_datamodels/restaurant_admin/restaurant_customer_disclosure.sql:116-140` | The Ordelo `customer_label` becomes the **outward postcode only**: drop the `identifier · ` prefix (D6). Direct orders are unchanged (D12). Address and phone stay NULL for Ordelo. | `tests/sql/test_restaurant_customer_disclosure_sql.py:108-160`: label expectations change (`Alice · BR6` → `BR6`) |
| **new** `ordelo_datamodels/restaurant_admin/customer_contact_reveal.sql` | Table `customer_contact_reveal(id, order_number, rest_ref, bot_key, tg_user_id, admin_phone, result, created_at)` with RLS on and no grants. RPC `t_contact_reveal(p_bot_key, p_tg_user_id, p_order_number) → {result: ok\|not_authorised\|not_ordelo\|expired\|no_contact\|not_found, name, phone}`: (1) authorises the Telegram user against the order's restaurant roster, the same rule as the Ready/Collected taps; (2) requires `storefront ≠ 'direct'`; (3) applies the window `now() ≤ completed_at + 24h`, reusing the snapshot's `completed_at` (delivery `delivery_dispatch.delivered_at`; takeaway collected event, `restaurant_ready_adjust_notices.sql:650,766`); (4) reads `order_customer_contact`; (5) **always** inserts an audit row, refusals included. | **new** `tests/sql/test_customer_contact_reveal_sql.py`: every `result`, the audit row on every path, grants |
| `ordelo_datamodels/restaurant_admin/restaurant_ready_adjust_notices.sql:655-832` (`t_receipt_snapshot`) | Add `facts.can_reveal_contact` (Ordelo-owned, contact present, inside the window), next to `customer_owner` at :807. `facts.customer` stays as it is (direct only). Keep the 17 Dec dispatch-time facts. Mirror the change in a new migration; do not replay `migrations/2026-12-day1-dispatch-times.sql`. | `tests/sql/test_restaurant_ready_adjust_notices_sql.py:448-470` matrix plus a `can_reveal_contact` case |
| `ordelo_datamodels/ordering/ordelo_wa_profile.sql:76-310` | Profile gains `contact jsonb`. `remember` copies `web_session_meta.contact` alongside the address (:262-291). `read` returns `contact` (:197-219). For collection, which has no locked postcode, `read` returns the contact only. **This changes restaurant-agents ADR 0031** ("collection gets no saved details"). Retention stays at 12 months unused. | `tests/sql/test_ordelo_wa_profile_sql.py`, `test_ordelo_wa_profile_return_sql.py` |
| `ordelo_datamodels/ordering/ordelo_wa_entry.sql` (checkout claim, :268-328) | Expose the claimed entry's `destination` to `start()` for the D10 prefill, through a service-only RPC or the existing claim result. | `tests/sql/test_ordelo_wa_entry*` |
| `docs/to-do.md` | Add: `customer_master` RLS is off with anon grants and now holds phone numbers; it has no retention for web contact rows. | — |

`init_delivery.sql:135-200` and `init_takeaway.sql:99-154` need **no change**: the real name flows into `*_summary.customer_name` on its own. `ordelo_wa_progress.sql:817-824` then returns the real name to the Ordelo WhatsApp chat, which gives the warm welcome for free.

### 3.2 OrdeloAgent: Python

| File | Change | Tests |
|---|---|---|
| `pyproject.toml` | Add `phonenumbers` and run `uv sync`. | — |
| **new** `utils_common/web_ordering/contact.py` | `normalise_contact(name, phone, region="GB") → Contact`: E.164 digits; name trimmed to 1–60 characters, not digit-only, no URLs. Pure function. | **new** `tests/utils_common/web_ordering/test_contact.py` |
| `utils_common/web_ordering/web_checkout.py` | **`contact()`** (new, beside `address()` :239-324): validate, then `UPDATE web_session_meta SET contact`. **`start()`** :135-170: return the chat prefill phone when an entry was claimed (D10). **`create()`**: refuse `contact_required` (422) when the draft has no contact (see the rollout flag in §4). Insert `cust_name=name, cust_phone=phone` at :464-488; the W-id stays `cust_id`. Add the contact snapshot to the idempotency fingerprint at :350-362, alongside the address. | `tests/utils_common/web_ordering/test_web_contract.py`, `test_checkout_reuse.py` |
| `watomation/routers/web_hooks.py` | Add `POST /web/contact` (`require_key`, the same shape as `/web/address`). The `/web/checkout-sessions` response gains `prefill_phone`. | router tests next to the existing web hook tests |
| **new** `utils_common/order_management/customer_contact.py` | The RPC-pattern wrapper: `order_customer_contact()` and `reveal_contact()` (`t_contact_reveal`) through `asyncio.to_thread` and `client_ordelo_service`. The module docstring names both SQL files, and the SQL headers name this module. | **new** `tests/utils_common/test_customer_contact.py` with a fake RPC that covers every `result` |
| `utils_common/ordelo_wa/profile.py:40-76` | `read` and `remember` carry the contact. | `tests/utils_common/ordelo_wa/test_profile*.py` |
| `channels/telegram/callbacks.py:29-42` | `OrderAction.a` gains `"cc"` (Contact customer). The longest pack, `ord:<order>:d:cc:0`, stays under 64 bytes. | `tests/channels/telegram/test_callbacks*.py` |
| `channels/telegram/rest_admin/orders.py:27-35` | Route `a == "cc"` to `receipts.reveal(query, action)`. | `tests/channels/telegram/test_receipts.py` |
| `channels/telegram/rest_admin/receipts/__init__.py:122-150` | New `Receipts.reveal`: call `reveal_contact(bot_key, query.from_user.id, order)`. On `ok`, send a private message to the tapping user with the name and the phone (Telegram auto-links numbers to call) and answer the tap. Map each other `result` to a short toast. Do **not** redraw the receipt or add the contact to any copy. | `tests/channels/telegram/test_receipts.py`, `fake_receipt_store.py` |
| `channels/telegram/rest_admin/receipts/model.py` | `ReceiptFacts` gains `can_reveal_contact`, parsed in `from_json` :173-223. `_order_action_rows` adds a **Contact customer** row when it is true. The Ordelo body branches (:423-427, :687-691) already print `customer_label`, which now holds the postcode. The `from_json` address/phone gate stays (direct only). | `tests/channels/telegram/test_receipt_model.py:87-140` |
| `ordelo/rider_messaging/offers.py:43` ← `ordelo_datamodels/dispatch/delivery_dispatch.sql:154`, `dispatch/rider_offer_alert.sql:273` | **Required (ADR 0026):** the rider offer goes to every offered rider before acceptance. Today its drop-off label is `delivery_summary.customer_name`, which is the W-id now and would become the real name. Per D14, the drop-off label becomes the **full delivery postcode**: add `customer_postcode` to the dispatch payload (`delivery_dispatch.sql:146-157`, `rider_offer_alert.sql:273`) instead of `customer_name`. | `tests/ordelo/rider_messaging/test_offers*.py`, rider demo renderers (`ordelo_surveys/demo/rider/render.py`, `sim_offer/render.py`) |
| `ordelo/agents/rider_agent.py:695-726` | Replace `isdigit()` with `order_customer_contact`. Send `ContactCard(name=f"{name} · {order}", phone=phone)`, or the existing "no number" text when there is none (D9). | `tests/utils_common/web_ordering/test_web_contract.py:327-331` |
| `utils_common/waba_utils/wa_senders.py:269-272, 368-371` | No code change: the label becomes the postcode through disclosure. Update the expected text. | `tests/regressions/test_p7_wa_senders.py:135-257` |
| `docs/telegram-layer.md` §6 (+ HTML companion) | Add rows for `customer_contact_reveal` and `t_contact_reveal` (defining file, Python caller, tests) and the `cc` action. Run `python scripts/datamodels/build_guide.py`. | — |

The decline-path key checks (`delivery_hooks.py:1531`, `takeaway_hooks.py:265`) stay correct because the W-id is still the key. Candidate 3 (route through the Customer notifier) is optional hardening, not required for this feature.

### 3.3 restaurant-frontend

| File | Change | Tests |
|---|---|---|
| `package.json` | Add `libphonenumber-js` (pin a version at least two weeks old). | — |
| **new** `lib/web/contact.ts` | `parseContact(name, phone)` with default region `GB` → `{name, phone: E.164 digits}` or field errors. Server and client share it. | **new** `lib/web/contact.test.ts` |
| `lib/web/types.ts:38-70` | Add `WebContact`. The profile read result gains `contact`. The checkout start response gains `prefill_phone`. | — |
| `lib/web/cookies.ts:69-86` | `CheckoutCookie` gains `contact?` (signed, HttpOnly), so resume after a Stripe cancel refills it, as `address` does today. | `lib/web/cookies` tests |
| **new** `app/api/web/contact/route.ts` | Check `assertWebOrigin` and the `ordelo_co` cookie, validate with `parseContact`, forward to `/web/contact`, refresh the cookie. Errors are `{error:'invalid_contact', fields}`. | **new** `route.test.ts` |
| `lib/web/api.ts:117-155` | Add `captureContact()`. `startCheckout` passes `prefill_phone` through. | `api` tests |
| `app/api/web/checkout-sessions/route.ts:31-111` | Keep `prefill_phone` in the cookie draft for the page. | `route.test.ts` |
| `app/(web)/checkout/page.tsx:53-99` | Pass `savedContact={co.contact}` and the prefill to `CheckoutFlow`. | — |
| `components/ordelo/CheckoutFlow.tsx` | **Details step (:488-596):** a new "Your contact details" fieldset at the top, for both modes, with the D2 notice, **Name** (`autoComplete="name"`) and **Phone** (`type="tel"`, `inputMode="tel"`, `autoComplete="tel"`). `Field` (:689-713) gains `type`/`inputMode` props. **`submitDetails` (:263-361):** validate on the client first (the form is `noValidate`), then call `/api/web/contact` for both modes **before** address, remember and order. Add the contact to the idempotency key (:326). **Review (:604-650):** show the name and a masked phone. | `CheckoutFlow.test.tsx` |
| `components/ordelo/SavedDetails.tsx` | `onFill` fills the contact as well as the address. Offer it for collection, contact only (D11). Remember/Replace cover the contact. | `SavedDetails.test.tsx` |
| `app/api/web/profile/[action]/route.ts:10-30` | Pass `contact` through on `status/verify`. | `route.test.ts` |
| `app/privacy/page.tsx`, `components/privacy/CustomerPrivacy.tsx` | Privacy wording: the name and phone are collected for the order and shared with the restaurant only on a contact reveal, and with the assigned rider. | `e2e/privacy.spec.ts` |
| `e2e/` | **new** checkout-details spec, with the APIs intercepted: contact required in both modes, prefill on `via=wa`, resume after cancel. | — |

The direct-storefront paths (`app/api/checkout/route.ts`, `app/address-update/*`) are **not touched** (D12). The goldens in `tests/goldens/whatsapp-checkout.golden.test.tsx` must stay green.

### 3.4 restaurant-agents

| File | Change |
|---|---|
| `apps/ordelo_agg/src/ordelo_wa_agent/progress.py:454-462` | No change. The order-started message receives the real name from `ordelo_wa_order_event_claim`. Check that `messages.display_name` (:30-39) accepts typical names. |
| `docs/adr/0031-…saved-details.md` | Add a note: saved details now hold the contact and are offered for collection (contact only). |
| Warm welcome (D11 follow-up) | Optional later: greet a returning chat by its saved profile name. Out of scope here. |

### 3.5 Out of scope, by decision

Printed receipts and the payment-service contract, WhatsApp kitchen-receipt reveal, dashboard reveal, direct-storefront receipts, Google/Facebook login.

## 4. Rollout order

1. **SQL**: apply all §3.1 files and the snapshot migration, then run `drift_check.py`. Effect from that moment: Ordelo receipt and dashboard labels switch from `W-id · BR6` to `BR6`, including existing Telegram receipts when they refresh.
2. **OrdeloAgent**: deploy with `create()` accepting a missing contact, controlled by the `ordelo_config` key `WEB_CONTACT_REQUIRED=false`. The reveal button appears only once contact exists.
3. **restaurant-frontend**: deploy the Details fieldset and the contact route.
4. Set `WEB_CONTACT_REQUIRED=true`. Verify end to end with a STRK TEST3100 order, delivery and collection, using the `verify-test-order-local-setup` and `telegram-vertification-loop` skills: tap Contact customer, check the audit row, check the rider card, check the WhatsApp receipt label.

## 5. Risks and open items

1. **WhatsApp-only restaurants cannot reveal** (D8). Admins whose alert channel is WhatsApp only have no way to reach Ordelo customers. Check `admin_roster` channels before go-live.
2. **Name-reader sweep (18 Dec).** I searched every non-test reader of `customer_name` / `cust_name` in the three repos. The restaurant-facing readers are covered by disclosure (receipts, WhatsApp senders, `v_admin_orders`), except for rider offers, which are now a required row in §3.2. These surfaces do not read the name: Telegram order cards, rider `/job`, the sys-admin pages. The Ordelo WhatsApp progress claim is customer-facing, so it is fine.
3. **Feedback notice.** `restaurant_notifier.py:240` and `wa_senders.py:236` show `cust_name (cust_id)` to restaurant admins. The name comes from the feedback request body (`customer_hooks.py:158-177`), not from `customer_master`, so this change cannot leak it. If a web-order feedback caller is ever added, it must send no name.
4. **Cancelled or declined orders and the 24 h window.** Decide whether a cancelled or declined order counts as completed at its cancel time.
5. **Retention.** `customer_master` has no purge. Decide how long a web contact phone is kept (for example 30 days after completion, then null `cust_phone`).
6. **RLS.** `customer_master` RLS is off with anon grants (`core/customer_master.sql:29-35`). Adding phones raises the stakes; see `docs/to-do.md`.
7. **Direct-storefront name overwrite.** `/order-hooks/capture-address` sets `cust_name = recipient` (`order_hooks.py:372-389`). This existing bug makes direct receipts and the projection lose the WhatsApp profile name. Candidate 4 would fix it.
8. **BSUID readiness beyond this change.** `customer_master.cust_id` and `cust_rest_map.cust_id` are `varchar(12)`, too short for a BSUID. The direct-storefront agents (restaurant-agents, sfcs) and Ordelo WhatsApp destinations still key everything by `wa_id`. This plan keeps phone and key apart through the module only; migrating the keys to `user_id` is a separate piece of work.
9. **Thread id format.** Two `create_thread` DDLs disagree (`restaurant-agents …/thread_mgmnt.sql:68` uses the `WEB-` prefix, `thread_mgmnt_ddl.sql:81` uses a bare uuid). Nothing in this plan depends on it.

## 6. Architecture candidates (from the review)

1. Customer contact module (Strong): its projection is in §3.1.
2. Collapse the disclosure gates (Strong): partly in scope through `can_reveal_contact`; the full collapse would be follow-up work.
3. Route all customer messages through the Customer notifier (Worth exploring).
4. One customer-record writer (Worth exploring): fixes risk 7.
5. Keep contact off the identity path (Speculative): settled by ADR 0025.
