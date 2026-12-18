# Ordelo Payment and Order Flow

Use the [canonical glossary](../GLOSSARY.md) for authorization, capture, release and refund. Payment-service printing and the staff kitchen receipt can both follow an assignment. Staff use the kitchen receipt as their preparation instruction.

> Current test-order policy: new orders use Stripe test only with an exact `TEST3100` item. Test delivery offers go only to eligible overwatch riders. See [test-orders.md](test-orders.md) for the fixed payment environment and deployment cutover.

**Version:** 1.0
**Last Updated:** 2026-02-14

This document covers the order creation and payment lifecycle within OrdeloAgent, from pre-order validation through payment completion and routing to either delivery or takeaway initialization. For delivery-specific phases, see `docs/delivery_process.md`. For takeaway-specific phases, see `docs/takeaway_flow.md`.

---

## Table of Contents

1. [Overview](#overview)
2. [Pre-Order Validation](#pre-order-validation)
   - [Minimum Order Value by Coordinates](#minimum-order-value-by-coordinates)
   - [Minimum Order Value by Postcode](#minimum-order-value-by-postcode)
   - [Postcode Validator](#postcode-validator)
3. [Order Creation](#order-creation)
   - [Commission and Restaurant Payout (Delivery vs Collection)](#commission-and-restaurant-payout-delivery-vs-collection)
4. [Payment Paths](#payment-paths)
   - [Stripe Payment (Delivery)](#stripe-payment-delivery)
   - [Stripe Payment (Takeaway)](#stripe-payment-takeaway)
   - [Pay-at-Restaurant (Takeaway Only)](#pay-at-restaurant-takeaway-only)
5. [Payment Completion Handler](#payment-completion-handler)
6. [Address Capture](#address-capture)
7. [Supporting Operations](#supporting-operations)
8. [Status Transitions](#status-transitions)
9. [Webhook Endpoints](#webhook-endpoints)

---

## Overview

The order and payment flow begins when a customer places an order through the restaurant frontend. The system validates the order, creates database records, generates a payment URL, and upon payment completion routes the order to either the delivery or takeaway initialization path.

### High-Level Flow

```
Pre-Order Validation (min order value check)
  → POST /create-order/{rest_ref} (order + order_items created in DB)
  → Payment URL returned to frontend
  → Customer completes payment (Stripe) or pays at restaurant
  → POST /payment-complete (Stripe webhook) or POST /pay-at-restaurant/{rest_ref}
  → Routes to init_delivery() or init_takeaway() based on food_order.action
  → DB triggers fire restaurant confirmation webhooks
```

---

## Pre-Order Validation

Before creating an order, the frontend can check whether the customer's location meets the minimum order value requirements.

### Minimum Order Value by Coordinates

**Endpoint:** `GET /order-hooks/get-min-order-value`

**Parameters:**

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `customer_latitude` | float | Yes | Customer latitude |
| `customer_longitude` | float | Yes | Customer longitude |
| `restaurant_latitude` | float | No | Restaurant latitude (must pair with longitude) |
| `restaurant_longitude` | float | No | Restaurant longitude (must pair with latitude) |
| `rest_ref` | str | No | Restaurant reference (used when lat/lon not provided) |

Either `restaurant_latitude`/`restaurant_longitude` or `rest_ref` must be provided. If `rest_ref` is given without explicit coordinates, the restaurant's coordinates are resolved from `restaurant_master` via `RestaurantMaster.from_rest_ref()`.

The endpoint calls the pricing microservice (`_call_pricing_service`) and returns the minimum order value for the `car` vehicle type. Returns `-1` if the customer is outside the delivery range.

**Response:**
```json
{
  "status": "ok",
  "min_order_value": 10.0,
  "source": "service"
}
```

**Source:** `watomation/routers/order_hooks.py:52-124` (`get_min_order_value`)

### Minimum Order Value by Postcode

**Endpoint:** `GET /order-hooks/get-min-order-value-by-postcode`

**Parameters:**

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `customer_postcode` | str | Yes | Customer UK postcode |
| `restaurant_postcode` | str | No | Restaurant UK postcode (when `rest_ref` absent) |
| `rest_ref` | str | No | Restaurant reference (preferred over postcode) |

Resolves postcodes to coordinates via `address_resolver.get_address_from_postcode()` before delegating to the same pricing service lookup. Either `restaurant_postcode` or `rest_ref` must be provided.

**Source:** `watomation/routers/order_hooks.py:127-199` (`get_min_order_value_by_postcode`)

### Postcode Validator

**Endpoint:** `GET /order-hooks/postcode-validator/{postcode}`

Validates a UK postcode using the address resolver and returns the resolved address data.

**Source:** `watomation/routers/order_hooks.py:304-317` (`validate_postcode`)

---

## Order Creation

**Endpoint:** `POST /order-hooks/create-order/{rest_ref}`

**Request Model:** `CreateOrderRequest`

```json
{
  "recipient": "447448440754",
  "thread_id": "1239876lkjsd",
  "order_items": [
    {
      "order_id": "placeholder",
      "product_name": "Chicken Burger",
      "sku": "chicken_burger",
      "quantity": 1,
      "price": 20
    }
  ],
  "order_type": "delivery",
  "notes": "No onions"
}
```

| Field | Type | Description |
|-------|------|-------------|
| `recipient` | str | Customer phone number |
| `thread_id` | str | WhatsApp thread ID |
| `order_items` | List[OrderItem] | Items with sku, quantity, price, product_name |
| `order_type` | str | `"delivery"` or `"takeaway"` |
| `notes` | str? | Optional order notes |

### Order Creation Logic

**Source:** `utils_common/order_management/order_service.py:174-306` (`create_order_with_items`)

1. **Sequence number**: Calls `get_next_daily_seq` RPC to get the daily sequence counter
2. **Order reference**: Uses `new_order_reference()` to derive phone-based references or generate random references for synthetic web customer keys.
3. **Order ID**: `{order_reference}-{seq_number}` (e.g., `KDDV-21`)
4. **Order number**: `{REST_REF}-{order_reference}-{seq_number}` (e.g., `ELAS-KDDV-21`)
5. **Atomic creation RPC**: `create_food_order_with_items` inserts `food_order` with `payment_status = 'requires_payment'`, the requested fulfilment action and item-derived `payment_mode`: exact `TEST3100` means test; otherwise live. Before inserting it calls `order_intake_block` (`ordering/order_intake_guard.sql`) for the order number's restaurant: a closed date (`service_hours_json.dates`) refuses with SQLSTATE P0C01 and a hidden menu item with P0C02. WhatsApp orders map these to `restaurant_closed` / `items_unavailable` in `order_service._insert_order_rpc`; any error inside the guard allows the order.
6. **order_item INSERT**: The same RPC inserts all items linked to the order_id. Any failure rolls back the transaction; no separate compensating delete is used.
7. **Final order value**: After insert, `FoodOrder.from_order_id()` is called, which triggers `update_final_order_value_in_db()` for delivery orders (calls pricing microservice to calculate fees)

### Commission and Restaurant Payout (Delivery vs Collection)

`food_order.rest_cost` is what the restaurant is paid and `food_order.commission_rate` is the rate behind it. Delivery and collection orders derive both in different places, from different inputs.

| | Delivery | Collection (takeaway) |
|---|---|---|
| Where it is calculated | Deployed AWS Lambda `pricing-service`, called from `FoodOrder.update_final_order_value_in_db()` | This repo, `FoodOrder.update_takeaway_financials_in_db()` |
| Where the rate is stored | Hardcoded in the Lambda (`config/restaurant_config.py`, per `rest_ref`). No database column and no `ordelo_config` key | `restaurant_master.collection_commission` (database) |
| Rate source for CHAI | 0.20 (`"chai"` entry in `RESTAURANT_CONFIGS`) | 0.10 |
| Restaurant payout | `rest_cost = F - commission_rate x F` (`F` = `total_price`) | `rest_cost = round(total_price x (1 - commission) - 0.25, 2)`, a flat £0.25 is also deducted |
| `final_order_value` | `F` + service charge + delivery fee (+ small-order fee) | `total_price` only, no fees |
| Changing the rate | Edit the Lambda config and redeploy it | Update `restaurant_master.collection_commission` |

**Delivery flow** (verified against the deployed `pricing-service` package on 2026-12-18; its source is not in this repository, so re-check after any change to the Lambda):

1. `FoodOrder.get_final_order_value()` (`utils_common/order_management/food_order_pymodel.py`) POSTs `total_food_value` (the order's `total_price`), the restaurant and customer coordinates and `rest_ref` (lowercased) to `ms_settings.pricing_url`. That URL is an HTTP API Gateway (`/prod/pricing`, `eu-west-2`) in front of the Lambda `pricing-service`.
2. The Lambda calls `get_restaurant_config(rest_ref)`. A per-restaurant entry in `RESTAURANT_CONFIGS` overrides `DEFAULT_RESTAURANT_CONFIG`; an unknown `rest_ref` gets the defaults.
3. For each vehicle type it searches commission rate (`base_commission_rate` to `max_commission_rate`), service-charge rate (7% to 10%, capped at £2.00) and delivery fee (£1.49 to £2.49), choosing the combination that gets profit closest to the restaurant's `target_profit` with the smallest extra charge to the customer. Defaults are commission 15% to 20% and `target_profit` £0.15. CHAI and the other overridden restaurants fix commission at 20% (`base` = `max` = 0.20), so only the service charge and delivery fee can move; CHAI's `target_profit` is £0.70.
4. The response carries `rest_cost`, a `breakdown` (service charge, delivery fee, `commission_rate`, `commission`, `payment_processing_fee`, `profit`) and one entry per vehicle. The backend copies `rest_cost`, `service_charge`, `delivery_fee`, `small_order_fee` and `commission_rate` into `food_order`; the rate on the order is a record of what the Lambda returned, not a setting.

**Profit per delivery order** = commission + service charge + delivery fee - rider payout - card fee, where the card fee is `2% x F + £0.20` (food value only, not the fees) and the rider payout is distance-based (CHAI: £4.85 base plus £1.00 per mile beyond the first). Worked example, `CHAI-WNYB-33` (F = £20.90, 1.93 miles, scooter):

| Line | Amount |
|---|---|
| Commission (20% of £20.90) | £4.18 |
| Service charge (7% of £20.90) | £1.46 |
| Delivery fee | £1.49 |
| Rider payout | -£5.78 |
| Card fee (2% of £20.90 + £0.20) | -£0.62 |
| **Profit** | **£0.74** |
| Restaurant (`rest_cost`) | £16.72 |

**Discounts.** The Lambda sees only one food value. If a storefront discount is already applied to the item prices (as the 5% Ordelo discount is), `total_price` is the discounted subtotal and the restaurant payout, commission and service charge are all calculated on that discounted amount. The restaurant therefore bears about 80% of the discount and Ordelo about 20%. Paying the restaurant on the undiscounted list price would need a separate field in the pricing payload and a change in the Lambda; it is not supported today.

**Known limitation.** The delivery commission cannot be changed per restaurant from the database. A `delivery_commission` column on `restaurant_master`, passed to the Lambda with a fallback to the hardcoded config, would match how `collection_commission` already works.

### Payment URL Generation

After the order is created, a payment URL is generated based on the order type:

| Order Type | Function | Payment Mode | Fees Included |
|------------|----------|--------------|---------------|
| `delivery` | `generate_payment_intent_url()` | Manual capture (`manual_mode_capture: true`) | Service charge, delivery fee, small order fee |
| `takeaway` | `generate_takeaway_manual_payment_url()` | Manual authorization (`manual_mode_capture: true`) | Product items only; capture receipts exclude fee rows |

Both functions POST to the Stripe payment service at the `payment_uri` derived from `FoodOrder.payment_uri`, which constructs the URL as:
```
{stripe_url}/threads/{thread_id}/orders/{order_id}/payment-url
```

The two services remain separate: `payment` uses `ms_settings.stripe_url` for live orders; `wrenPayment` uses `ms_settings.stripe_url_test` for test orders. Only an exact `TEST3100` item in a newly created order selects test mode. Customer overwatch membership, restaurant identity, URL parameters and application hostname do not select it. Capture and cancellation reuse the order's stored mode and selected endpoint. See [test-orders.md](test-orders.md#retained-payment-and-wren-services) for the endpoint table and complete lifecycle.

**Response:**
```json
{
  "status": "success",
  "order_id": "KDDV-21",
  "recipient": "447448440754",
  "thread_id": "1239876lkjsd",
  "order_number": "ELAS-KDDV-21",
  "payment_intent_url": "https://checkout.stripe.com/...",
  "service_charge": 1.50,
  "delivery_fee": 3.00,
  "small_order_fee": 0,
  "notes": "No onions"
}
```

**Source:** `watomation/routers/order_hooks.py:212-300` (`create_order`)

---

## Payment Paths

### Stripe Payment (Delivery)

```
Customer → Stripe Checkout (manual capture) → Stripe webhook
  → POST /payment-hooks/payment-complete
  → food_order.payment_status = 'requires_capture'
  → handle_payment_complete() → restaurant webhook notification
  → init_delivery_summary() → init_delivery RPC
  → delivery_summary created → DB triggers → restaurant confirmation flow
```

Payment is captured later during the inflight phase (when a rider is assigned) via `capture_payment()`.

### Stripe Payment (Takeaway)

```
Customer → Stripe Checkout (manual authorization, action=collection) → Stripe webhook
  → POST /payment-hooks/payment-complete
  → food_order.payment_status = 'requires_capture'
  → handle_payment_complete() → restaurant webhook notification
  → init_takeaway_summary() → init_takeaway RPC
  → takeaway_summary created → DB triggers → restaurant confirmation flow
  → pickup_time first becomes non-null → capture_takeaway_payment()
  → Stripe capture, restaurant payout, one COLLECTION receipt
```

Authorization stores the PaymentIntent and does not print. Capture happens only
when pickup time is finalized, including configured auto-accept inserts. The
payment-service wire action is `collection`; the Ordelo `food_order.action`
remains `takeaway`.

### Pay-at-Restaurant (Takeaway Only)

```
Restaurant frontend → POST /payment-hooks/pay-at-restaurant/{rest_ref}
  → Validates order_type == 'takeaway'
  → food_order.payment_status = 'pay_at_rest'
  → handle_payment_complete() → restaurant webhook notification
  → init_takeaway_summary() → init_takeaway RPC
  → takeaway_summary created → DB triggers → restaurant confirmation flow
```

Pay-at-restaurant is restricted to takeaway orders only. The endpoint returns HTTP 400 if `order_type != "takeaway"`.

**Source:** `watomation/routers/payment_hooks.py:171-215` (`pay_at_restaurant`)

---

## Payment Completion Handler

**Endpoint:** `POST /payment-hooks/payment-complete`

**Trigger:** Stripe success webhook

**Source:** `watomation/routers/payment_hooks.py:96-135` (`payment_complete_path`)

### Processing Steps

1. **Extract order_id** from Stripe webhook payload at `data.object.metadata.orderID`
2. **Update payment status**: Sets `food_order.payment_status` to `requires_capture`
3. **Notify restaurant**: Schedules `handle_payment_complete()` as a background task, which POSTs the food order data to the restaurant's `order-payment-complete` webhook at:
   ```
   {restaurant_webhook_url}/order-payment-complete/{recipient}/{thread_id}
   ```
4. **Route by action**: Based on `food_order.action`:
   - `"delivery"` → schedules `init_delivery_summary()` background task → calls `init_delivery` RPC
   - `"takeaway"` → schedules `init_takeaway_summary()` background task → calls `init_takeaway` RPC
   - Unknown action → logs warning, skips summary initialization

### init_delivery_summary vs init_takeaway_summary

| Function | RPC Called | Creates | Source |
|----------|-----------|---------|--------|
| `init_delivery_summary()` | `init_delivery(p_cust_id, p_order_number)` | `delivery_summary` record | `watomation/routers/payment_hooks.py:80-90` |
| `init_takeaway_summary()` | `init_takeaway(p_cust_id, p_order_number)` | `takeaway_summary` record | `watomation/routers/takeaway_hooks.py:132-142` |

Both are synchronous functions run as background tasks via `BackgroundTasks.add_task()`.

---

## Address Capture

**Endpoint:** `POST /order-hooks/capture-address`

**Request Model:** `CaptureAddressRequest`

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `recipient` | str | Yes | Customer phone number |
| `rest_ref` | str | Yes | Restaurant reference code |
| `house_number` | str | No | House number |
| `building_name` | str | No | Building name |
| `street_name` | str | No | Street name |
| `locality` | str | No | Locality |
| `city` | str | Yes | City |
| `county` | str | No | County |
| `postcode` | str | Yes | UK postcode |
| `country` | str | No | Country |
| `latitude` | float | Yes | Customer latitude |
| `longitude` | float | Yes | Customer longitude |

### Processing Steps

1. Constructs a `CustomerMaster` record from the request fields (uses `recipient` as `cust_id` and `cust_name`)
2. Upserts into `customer_master` table via Supabase REST
3. Notifies the restaurant service by POSTing to the `order-address-update` webhook:
   ```
   {restaurant_webhook_url}/order-address-update/{recipient}
   ```

**Source:** `watomation/routers/order_hooks.py:321-382` (`capture_address`)

---

## Supporting Operations

### Active Thread Lookup

**Endpoint:** `GET /order-hooks/get-active-thread/{rest_ref}/{recipient}`

Proxies the request to the restaurant's `get-active-thread` webhook. Returns the upstream response content and status directly.

**Source:** `watomation/routers/order_hooks.py:413-440` (`get_active_thread`)

### Stale Thread Termination

**Database function:** `job_terminate_stale_active_threads()`

The five-minute PostgreSQL job derives `rest_ref` from each stale active thread,
uses the latest root checkpoint to exclude retained conversations, and sends one
batch directly to each restaurant's
`POST /thread-hooks/{rest_ref}/terminate-stale-active-threads` endpoint. The
Ordelo application is not part of this dispatch path.

### Payment Complete Test

**Endpoint:** `POST /payment-hooks/payment-complete-test/{order_number}`

A test endpoint that directly triggers `init_delivery_summary` or `init_takeaway_summary` without requiring a Stripe webhook. Accepts `recipient` and `action` query parameters.

**Source:** `watomation/routers/payment_hooks.py:141-154` (`payment_complete_test_path`)

---

## Status Transitions

### food_order.payment_status

```
requires_payment (initial, set at order creation)
  ├── requires_capture (Stripe payment complete → manual capture pending)
  └── pay_at_rest (pay-at-restaurant path → no Stripe involved)
```

### Complete Order-to-Initialization Journey

```
1. POST /create-order/{rest_ref}
   └── food_order created
       ├── payment_status = 'requires_payment'
       ├── action = 'delivery' | 'takeaway'
       └── Payment URL returned to frontend

2a. Stripe Payment Path
    └── Customer completes Stripe checkout
        └── POST /payment-complete (Stripe webhook)
            ├── payment_status → 'requires_capture'
            ├── handle_payment_complete() → restaurant notified
            └── food_order.action routing:
                ├── 'delivery' → init_delivery_summary()
                │   └── init_delivery RPC → delivery_summary created
                │       └── [DB triggers → delivery flow continues]
                └── 'takeaway' → init_takeaway_summary()
                    └── init_takeaway RPC → takeaway_summary created
                        └── [DB triggers → takeaway flow continues]

2b. Pay-at-Restaurant Path (takeaway only)
    └── POST /pay-at-restaurant/{rest_ref}
        ├── payment_status → 'pay_at_rest'
        ├── handle_payment_complete() → restaurant notified
        └── init_takeaway_summary()
            └── init_takeaway RPC → takeaway_summary created
                └── [DB triggers → takeaway flow continues]
```

---

## Webhook Endpoints

### Order Hooks (`/order-hooks/`)

| Endpoint | Method | Purpose | Source |
|----------|--------|---------|--------|
| `/order-hooks/get-min-order-value` | GET | Minimum order value by coordinates | `order_hooks.py:52` |
| `/order-hooks/get-min-order-value-by-postcode` | GET | Minimum order value by postcode | `order_hooks.py:127` |
| `/order-hooks/create-order/{rest_ref}` | POST | Create order and return payment URL | `order_hooks.py:212` |
| `/order-hooks/postcode-validator/{postcode}` | GET | Validate UK postcode | `order_hooks.py:304` |
| `/order-hooks/capture-address` | POST | Capture customer address and notify restaurant | `order_hooks.py:338` |
| `/order-hooks/get-active-thread/{rest_ref}/{recipient}` | GET | Proxy active thread lookup to restaurant | `order_hooks.py:413` |

### Payment Hooks (`/payment-hooks/`)

| Endpoint | Method | Trigger Source | Purpose | Source |
|----------|--------|----------------|---------|--------|
| `/payment-hooks/payment-complete` | POST | Stripe webhook | Process payment, route to delivery/takeaway init | `payment_hooks.py:96` |
| `/payment-hooks/payment-complete-test/{order_number}` | POST | Manual/test | Test init without Stripe | `payment_hooks.py:141` |
| `/payment-hooks/pay-at-restaurant/{rest_ref}` | POST | Restaurant frontend | Pay-at-restaurant takeaway orders | `payment_hooks.py:171` |

### Thread Hooks (`/thread-hooks/`)

| Endpoint | Method | Trigger Source | Purpose | Source |
|----------|--------|----------------|---------|--------|
| `/thread-hooks/run-system-message` | POST | Operational support | Inject system message into active thread | `thread_hooks.py:125` |

### External Webhooks Called

| Webhook Path | Called By | Purpose |
|--------------|----------|---------|
| `order-payment-complete/{recipient}/{thread_id}` | `handle_payment_complete()` | Notify restaurant of payment |
| `order-address-update/{recipient}` | `capture_address()` | Notify restaurant of customer address |
| `get-active-thread/{rest_ref}/{recipient}` | `get_active_thread()` | Proxy thread lookup |

---

*End of Payment and Order Flow Documentation*
