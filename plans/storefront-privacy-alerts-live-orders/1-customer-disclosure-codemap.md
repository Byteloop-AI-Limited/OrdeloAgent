# Requirement 1 code map: customer details by storefront

Assembled from read-only GPT-6.1 Terra code-mapping workers on 2026-12-10. Patch status from `git apply --check` is in [README](README.md#patch-status). Section IDs (d1, d2, d3, e1, e2) are the worker names. Where sections overlap, **e1/e2 supersede d3** for `food_order_reciept.py`, `food_order_pymodel.py`, `payment.py` and `wa_senders.py`; d3 is kept only for the wrapper module `customer_disclosure.py`. Ignore any statement in a section saying the owner must apply SQL: the owner has authorised the implementer (README).


---

## Section d1

### Implementation notes

- **Assumption:** `food_order.recipient` is the customer key in `customer_master.cust_id`, as in web checkout.
- **Assumption:** direct takeaway customer labels use `takeaway_summary.customer_name`; takeaway receipts currently expose neither an address nor a phone.
- The disclosure function is `SECURITY DEFINER` with a fixed search path and service-only execution, matching the server-only receipt RPC and dashboard projection. The helper functions are also service-only.
- The SQL test installs the new function inside a rolled-back test transaction rather than adding it globally to `MIGRATION_FILES`: its minimal `customer_master` stand-in and added columns remain isolated from other SQL tests.

### 1. New `ordelo_datamodels/restaurant_admin/restaurant_customer_disclosure.sql`

```sql
-- =============================================================================================
-- ordelo_datamodels/restaurant_admin/restaurant_customer_disclosure.sql
-- Restaurant-facing customer disclosure, determined by the order's storefront.
-- =============================================================================================
-- LIVE CHECK    New definitions pending application; existing table and view definitions not checked live.
-- OBJECTS       fn     restaurant_owns_customer(p_storefront text) -> boolean
--                   True only for a direct storefront.
--               fn     outward_postcode(p_postcode text) -> text
--                   Return the normalized outward postcode or NULL.
--               fn     restaurant_customer_disclosure(p_order_number varchar) -> jsonb
--                   Return the restaurant-safe customer fields for one order; missing orders fail closed.
-- REQUIRES      ordering/food_order_additions.sql (food_order.kitchen_note)
--               restaurant-agents: food_order
--               core/customer_master.sql
--               delivery/delivery_summary.sql
--               takeaway/takeaway_summary.sql
-- HOW TO RUN    Apply the REQUIRES objects first, then run this whole file in the Supabase SQL editor.
--               Safe to rerun: CREATE OR REPLACE, REVOKE and GRANT.
-- SIDE EFFECTS  None when applied; calls read order, customer and summary data.
-- HOW IT FITS   ADR 0022: only a direct storefront owns the customer. The order's recipient joins the customer
--               snapshot; delivery_summary supplies the existing direct-delivery address, phone and name.
--               Ordelo orders expose only a non-phone identifier, delivery outward postcode and kitchen note.
-- LIFECYCLE     Missing orders and unknown or NULL storefronts fail closed as Ordelo-owned.
-- CALLED BY     t_receipt_snapshot (restaurant_admin/restaurant_ready_adjust_notices.sql)
--               v_admin_orders (admin_dashboard/v_admin_orders.sql)
--               utils_common/order_management/customer_disclosure.py
-- PYTHON MODEL  utils_common/order_management/customer_disclosure.py CustomerDisclosure
-- SECURITY      SECURITY DEFINER disclosure with fixed search_path; all functions are executable only by service_role.
-- TESTS         tests/sql/test_restaurant_customer_disclosure_sql.py
-- GOTCHAS       W-id customer_master rows are per checkout order. Kitchen notes are not scrubbed for personal data.
--               Apply the column before creating this SQL function and before deploying callers.
-- SEE ALSO      docs/adr/0022-the-storefront-decides-who-sees-customer-details.md
--               ordering/create_food_order_with_items.sql
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- function restaurant_owns_customer(p_storefront text) -> boolean
--   Only 'direct' is restaurant-owned. Reads and writes no tables.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.restaurant_owns_customer (p_storefront text)
    RETURNS boolean
    LANGUAGE sql
    IMMUTABLE
    AS $$
    SELECT
        coalesce(p_storefront, '') = 'direct'
$$;

-- ---------------------------------------------------------------------------------------------
-- function outward_postcode(p_postcode text) -> text
--   Uppercase and trim; use the part before a space, or strip the final three characters from
--   an unspaced postcode of at least five characters. Blank and short unspaced input return NULL.
--   Reads and writes no tables.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.outward_postcode (p_postcode text)
    RETURNS text
    LANGUAGE sql
    IMMUTABLE
    AS $$
    SELECT
        CASE
        WHEN p.value IS NULL OR p.value = '' THEN
            NULL
        WHEN strpos(p.value, ' ') > 0 THEN
            NULLIF (split_part(p.value, ' ', 1), '')
        WHEN length(p.value) < 5 THEN
            NULL
        ELSE
            left(p.value, length(p.value) - 3)
        END
    FROM (
        SELECT
            upper(trim(p_postcode)) AS value) p
$$;

-- ---------------------------------------------------------------------------------------------
-- function restaurant_customer_disclosure(p_order_number varchar) -> jsonb
--   Return customer_owner, customer_label, outward_postcode, address, phone,
--   location_url_allowed, notes and ordelo_rider_line. Missing orders return an empty,
--   Ordelo-owned disclosure. Reads food_order, customer_master and both summary tables.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.restaurant_customer_disclosure (p_order_number varchar)
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
    WITH facts AS (
        SELECT
            f.order_number,
            public.restaurant_owns_customer (f.storefront) AS restaurant_owned,
            coalesce(f.action = 'delivery', FALSE) AS is_delivery,
            f.notes,
            f.kitchen_note,
            cm.cust_name,
            cm.postcode,
            ds.customer_name AS delivery_name,
            ds.customer_address,
            ds.customer_id AS delivery_phone,
            ts.customer_name AS takeaway_name
        FROM
            public.food_order f
            LEFT JOIN public.customer_master cm ON cm.cust_id = f.recipient
            LEFT JOIN public.delivery_summary ds ON ds.order_number = f.order_number
            LEFT JOIN public.takeaway_summary ts ON ts.order_number = f.order_number
        WHERE
            f.order_number = p_order_number
    ),
    projected AS (
        SELECT
            *,
            CASE WHEN is_delivery THEN
                public.outward_postcode (postcode)
            END AS outward,
            CASE WHEN nullif(trim(cust_name), '') IS NULL
                OR trim(cust_name) ~ '^\+?[0-9 ]{7,}$' THEN
                NULL
            ELSE
                trim(cust_name)
            END AS identifier
        FROM
            facts
    )
    SELECT
        coalesce((
                SELECT
                    jsonb_build_object(
                        'customer_owner', CASE WHEN restaurant_owned THEN 'restaurant' ELSE 'ordelo' END,
                        'customer_label', CASE WHEN restaurant_owned THEN
                            CASE WHEN is_delivery THEN delivery_name ELSE takeaway_name END
                        ELSE
                            nullif(concat_ws(' · ', identifier, outward), '')
                        END,
                        'outward_postcode', CASE WHEN restaurant_owned THEN NULL ELSE outward END,
                        'address', CASE WHEN restaurant_owned AND is_delivery THEN customer_address ELSE NULL END,
                        'phone', CASE WHEN restaurant_owned AND is_delivery THEN delivery_phone ELSE NULL END,
                        'location_url_allowed', restaurant_owned,
                        'notes', CASE WHEN restaurant_owned THEN notes ELSE kitchen_note END,
                        'ordelo_rider_line', NOT restaurant_owned AND is_delivery)
                FROM
                    projected),
            jsonb_build_object(
                'customer_owner', 'ordelo',
                'customer_label', NULL,
                'outward_postcode', NULL,
                'address', NULL,
                'phone', NULL,
                'location_url_allowed', FALSE,
                'notes', NULL,
                'ordelo_rider_line', FALSE))
$$;

COMMENT ON FUNCTION public.restaurant_owns_customer (text) IS 'True only for a direct storefront.';

COMMENT ON FUNCTION public.outward_postcode (text) IS 'Return the normalized outward postcode or NULL.';

COMMENT ON FUNCTION public.restaurant_customer_disclosure (varchar) IS 'Return restaurant-safe customer fields according to storefront ownership.';

REVOKE ALL ON FUNCTION public.restaurant_owns_customer (text) FROM PUBLIC, anon, authenticated;

REVOKE ALL ON FUNCTION public.outward_postcode (text) FROM PUBLIC, anon, authenticated;

REVOKE ALL ON FUNCTION public.restaurant_customer_disclosure (varchar) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.restaurant_owns_customer (text) TO service_role;

GRANT EXECUTE ON FUNCTION public.outward_postcode (text) TO service_role;

GRANT EXECUTE ON FUNCTION public.restaurant_customer_disclosure (varchar) TO service_role;
```

### 2. `food_order_additions.sql`

```diff
--- a/ordelo_datamodels/ordering/food_order_additions.sql
+++ b/ordelo_datamodels/ordering/food_order_additions.sql
@@ -2,9 +2,9 @@
 -- ordelo_datamodels/ordering/food_order_additions.sql
 -- Columns, constraints, an index and a guard trigger that OrdeloAgent adds to restaurant-agents' food_order / order_item.
 -- =============================================================================================
--- LIVE CHECK    Existing definitions retained; new dashboard access restrictions/revocation are not applied (2026-10-26).
+-- LIVE CHECK    Existing definitions retained; kitchen_note and dashboard access restrictions/revocation pending application.
 -- OBJECTS       alter  food_order (table owned by restaurant-agents)
---                   columns     origin_channel, storefront, idempotency_key, payment_mode
+--                   columns     origin_channel, storefront, idempotency_key, payment_mode, kitchen_note
 --                   constraints food_order_origin_channel_chk, food_order_storefront_chk, food_order_payment_mode_chk
 --                   indexes     food_order_idempotency_key_uq
 --               alter  order_item (table owned by restaurant-agents)
@@ -26,6 +26,7 @@
 --                   storefront      'direct' | 'ordelo'     which storefront sold it; immutable
 --                   payment_mode    'live' | 'test'         Stripe environment, set by create_food_order_with_items()
 --                   idempotency_key                          web create-order retries return the same order (unique when set)
+--                   kitchen_note                             nullable customer preparation note, separate from delivery instructions
 --                 idx_order_item_order_id serves the admin dashboard views (admin_dashboard/v_admin_orders.sql).
 -- LIFECYCLE     none
 -- CALLED BY     forbid_food_order_origin_change:
@@ -52,6 +53,11 @@
 ALTER TABLE public.food_order
     ADD COLUMN IF NOT EXISTS payment_mode text;
 
+ALTER TABLE public.food_order
+    ADD COLUMN IF NOT EXISTS kitchen_note text;
+
+COMMENT ON COLUMN public.food_order.kitchen_note IS 'Customer kitchen note, separate from delivery instructions.';
+
 ALTER TABLE public.food_order
     DROP CONSTRAINT IF EXISTS food_order_origin_channel_chk;
```

### 3. `create_food_order_with_items.sql`

```diff
--- a/ordelo_datamodels/ordering/create_food_order_with_items.sql
+++ b/ordelo_datamodels/ordering/create_food_order_with_items.sql
@@ -2,9 +2,10 @@
 -- ordelo_datamodels/ordering/create_food_order_with_items.sql
 -- Create an order (food_order) and its lines (order_item) atomically, choosing the payment environment from the items.
 -- =============================================================================================
--- LIVE CHECK    matches the live database (2026-10-16): every object below was compared with the live catalogue.
+-- LIVE CHECK    kitchen_note insertion pending application; previous definition compared live on 2026-10-16.
 -- OBJECTS       fn     create_food_order_with_items(p_order jsonb, p_items jsonb) -> jsonb
 --                   Insert one food_order row and its order_item rows in one transaction and return {order, item_count}.
--- REQUIRES      ordering/order_intake_guard.sql (order_intake_block; called at run time, missing = no refusal)
+-- REQUIRES      ordering/food_order_additions.sql (kitchen_note)
+--               ordering/order_intake_guard.sql (order_intake_block; called at run time, missing = no refusal)
@@ -18,7 +19,7 @@
 --                   -> payment link; the payment callback records the authorisation (record_payment_authorised)
 --                   -> /payment-hooks/payment-complete -> init_delivery() or init_takeaway() starts fulfilment.
 --                 food_order and order_item are defined by restaurant-agents; OrdeloAgent adds columns to food_order in
---                 ordering/food_order_additions.sql (origin_channel, storefront, payment_mode, idempotency_key).
+--                 ordering/food_order_additions.sql (origin_channel, storefront, payment_mode, idempotency_key, kitchen_note).
@@ -41,7 +42,7 @@
 -- ---------------------------------------------------------------------------------------------
 -- function create_food_order_with_items(p_order jsonb, p_items jsonb) -> jsonb
 --   Insert one food_order row and its order_item rows in one transaction and return {order, item_count}.
---   p_order: {order_id, order_number, seq_id, recipient, notes, thread_id, action, total_price, payment_status?,
+--   p_order: {order_id, order_number, seq_id, recipient, notes, kitchen_note?, thread_id, action, total_price, payment_status?,
 --             origin_channel?, storefront?, idempotency_key?}
@@ -73,8 +74,8 @@
         RAISE EXCEPTION 'order_refused: hidden_items' USING ERRCODE = 'P0C02', DETAIL = v_block::text;
     END IF;
 
-    INSERT INTO public.food_order (order_id, order_number, seq_id, recipient, notes, thread_id, action, total_price, payment_status, origin_channel, storefront, payment_mode, idempotency_key)
-        VALUES (p_order ->> 'order_id', p_order ->> 'order_number', (p_order ->> 'seq_id')::integer, p_order ->> 'recipient', p_order ->> 'notes', p_order ->> 'thread_id', p_order ->> 'action', (p_order ->> 'total_price')::double precision, COALESCE(p_order ->> 'payment_status', 'requires_payment'), COALESCE(p_order ->> 'origin_channel', 'whatsapp'), COALESCE(p_order ->> 'storefront', 'direct'), CASE WHEN EXISTS (
+    INSERT INTO public.food_order (order_id, order_number, seq_id, recipient, notes, kitchen_note, thread_id, action, total_price, payment_status, origin_channel, storefront, payment_mode, idempotency_key)
+        VALUES (p_order ->> 'order_id', p_order ->> 'order_number', (p_order ->> 'seq_id')::integer, p_order ->> 'recipient', p_order ->> 'notes', p_order ->> 'kitchen_note', p_order ->> 'thread_id', p_order ->> 'action', (p_order ->> 'total_price')::double precision, COALESCE(p_order ->> 'payment_status', 'requires_payment'), COALESCE(p_order ->> 'origin_channel', 'whatsapp'), COALESCE(p_order ->> 'storefront', 'direct'), CASE WHEN EXISTS (
```

### 4. `web_checkout.py`

```diff
--- a/utils_common/web_ordering/web_checkout.py
+++ b/utils_common/web_ordering/web_checkout.py
@@ -1,3 +1,3 @@
```

The exact line number for this hunk depends on the current file; use this unique context:

```diff
--- a/utils_common/web_ordering/web_checkout.py
+++ b/utils_common/web_ordering/web_checkout.py
@@ -1,5 +1,6 @@
                     "storefront": "ordelo",
                     "idempotency_key": key,
                     "notes": notes,
+                    "kitchen_note": req.notes,
                 }
                 try:
```

### 5. New `tests/sql/test_restaurant_customer_disclosure_sql.py`

```python
"""Restaurant customer disclosure runs as real SQL on the isolated Postgres."""

import pytest

from .conftest import fetch_one, sql_path

pytestmark = pytest.mark.usefixtures("sql_env")


@pytest.fixture
def disclosure_db(db):
    # Keep these stand-ins and the new functions local to each test transaction.
    db.execute("BEGIN")
    db.execute("ALTER TABLE public.food_order ADD COLUMN IF NOT EXISTS storefront text")
    db.execute("ALTER TABLE public.food_order ADD COLUMN IF NOT EXISTS kitchen_note text")
    db.execute(
        """CREATE TABLE IF NOT EXISTS public.customer_master (
            cust_id varchar(12) PRIMARY KEY,
            cust_name text,
            postcode text
        )"""
    )
    db.execute(sql_path("restaurant_customer_disclosure.sql").read_text())
    yield db
    db.execute("ROLLBACK")


def disclosure(db, order_number="DISC-1"):
    return fetch_one(
        db,
        "SELECT public.restaurant_customer_disclosure(%s::varchar)",
        (order_number,),
    )


def insert_order(
    db,
    *,
    storefront="ordelo",
    action="delivery",
    name="W-123",
    postcode="BR6 0TW",
    kitchen_note="No onions",
):
    db.execute(
        "INSERT INTO public.customer_master (cust_id, cust_name, postcode) VALUES (%s, %s, %s)",
        ("W-123", name, postcode),
    )
    db.execute(
        """INSERT INTO public.food_order
           (order_id, order_number, recipient, storefront, action, notes, kitchen_note)
           VALUES ('DISC-1', 'DISC-1', 'W-123', %s, %s, %s, %s)""",
        (storefront, action, "Kitchen and delivery instructions", kitchen_note),
    )
    if action == "delivery":
        db.execute(
            """INSERT INTO public.delivery_summary
               (order_number, customer_name, customer_address, customer_id)
               VALUES ('DISC-1', 'Existing Name', '12 Secret Street', '447700900001')"""
        )
    else:
        db.execute(
            """INSERT INTO public.takeaway_summary (order_number, customer_name, customer_id)
               VALUES ('DISC-1', 'Existing Name', '447700900001')"""
        )


def test_direct_delivery_preserves_existing_fields(disclosure_db):
    insert_order(disclosure_db, storefront="direct")
    assert disclosure(disclosure_db) == {
        "customer_owner": "restaurant",
        "customer_label": "Existing Name",
        "outward_postcode": None,
        "address": "12 Secret Street",
        "phone": "447700900001",
        "location_url_allowed": True,
        "notes": "Kitchen and delivery instructions",
        "ordelo_rider_line": False,
    }


def test_direct_takeaway(disclosure_db):
    insert_order(disclosure_db, storefront="direct", action="takeaway")
    got = disclosure(disclosure_db)
    assert got["customer_owner"] == "restaurant"
    assert got["customer_label"] == "Existing Name"
    assert got["address"] is None
    assert got["phone"] is None
    assert got["notes"] == "Kitchen and delivery instructions"
    assert got["location_url_allowed"] is True
    assert got["ordelo_rider_line"] is False


@pytest.mark.parametrize("storefront", ["ordelo", None, "unknown"])
def test_non_direct_delivery_is_restricted(disclosure_db, storefront):
    insert_order(disclosure_db, storefront=storefront)
    assert disclosure(disclosure_db) == {
        "customer_owner": "ordelo",
        "customer_label": "W-123 · BR6",
        "outward_postcode": "BR6",
        "address": None,
        "phone": None,
        "location_url_allowed": False,
        "notes": "No onions",
        "ordelo_rider_line": True,
    }


def test_missing_order_fails_closed(disclosure_db):
    assert disclosure(disclosure_db, "MISSING") == {
        "customer_owner": "ordelo",
        "customer_label": None,
        "outward_postcode": None,
        "address": None,
        "phone": None,
        "location_url_allowed": False,
        "notes": None,
        "ordelo_rider_line": False,
    }


@pytest.mark.parametrize(
    "name,postcode,label",
    [
        ("W-123", "BR6 0TW", "W-123 · BR6"),
        ("Alice", "br60tw", "Alice · BR6"),
        ("+44 7700 900001", "BR6 0TW", "BR6"),
        ("447700900001", "", None),
        (None, None, None),
        ("Alice", None, "Alice"),
    ],
)
def test_ordelo_identifiers(disclosure_db, name, postcode, label):
    insert_order(disclosure_db, name=name, postcode=postcode)
    assert disclosure(disclosure_db)["customer_label"] == label


@pytest.mark.parametrize("kitchen_note", [None, "No onions"])
def test_takeaway_has_no_postcode_or_rider_line(disclosure_db, kitchen_note):
    insert_order(disclosure_db, action="takeaway", kitchen_note=kitchen_note)
    got = disclosure(disclosure_db)
    assert got["customer_label"] == "W-123"
    assert got["outward_postcode"] is None
    assert got["ordelo_rider_line"] is False
    assert got["notes"] == kitchen_note
    assert got["address"] is None and got["phone"] is None


@pytest.mark.parametrize(
    "postcode,expected",
    [
        ("BR6 0TW", "BR6"),
        (" br60tw ", "BR6"),
        ("", None),
        ("   ", None),
        (None, None),
        ("BR6", None),
        ("AB12", None),
        ("AB123", "AB"),
    ],
)
def test_outward_postcode(disclosure_db, postcode, expected):
    assert fetch_one(
        disclosure_db, "SELECT public.outward_postcode(%s)", (postcode,)
    ) == expected


@pytest.mark.parametrize(
    "storefront,expected",
    [("direct", True), ("ordelo", False), (None, False), ("DIRECT", False)],
)
def test_ownership(disclosure_db, storefront, expected):
    assert fetch_one(
        disclosure_db, "SELECT public.restaurant_owns_customer(%s)", (storefront,)
    ) is expected


def test_service_only_grants(disclosure_db):
    for signature in (
        "public.restaurant_owns_customer(text)",
        "public.outward_postcode(text)",
        "public.restaurant_customer_disclosure(character varying)",
    ):
        assert fetch_one(
            disclosure_db, "SELECT has_function_privilege('service_role', %s, 'EXECUTE')",
            (signature,),
        )
        for role in ("anon", "authenticated"):
            assert not fetch_one(
                disclosure_db, "SELECT has_function_privilege(%s, %s, 'EXECUTE')",
                (role, signature),
            )
```

### 6. Checkout unit test

Append to `tests/utils_common/web_ordering/test_checkout_reuse.py`:

```python
async def test_create_sends_kitchen_note_separately(monkeypatch, checkout_session):
    captured = {}

    class StopAfterPayload(Exception):
        pass

    class Cursor:
        sql = ""

        async def execute(self, sql, params=()):
            self.sql = sql
            if "SELECT create_food_order_with_items" in sql:
                captured.update(params[0].obj)
                raise StopAfterPayload

        async def fetchone(self):
            if "count(*) AS n" in self.sql:
                return {"n": 0}
            if "get_next_daily_seq" in self.sql:
                return {"seq": 1}
            return None

    @asynccontextmanager
    async def context(value=None, **kwargs):
        yield value

    cursor = Cursor()
    conn = SimpleNamespace(
        transaction=lambda: context(),
        cursor=lambda **kwargs: context(cursor),
    )
    pool = SimpleNamespace(connection=lambda: context(conn))
    monkeypatch.setattr(
        checkout, "pg_settings",
        SimpleNamespace(get_pool=AsyncMock(return_value=pool)),
    )

    with pytest.raises(StopAfterPayload):
        await checkout.create(request(notes="No onions"), "new-key")

    assert captured["kitchen_note"] == "No onions"
    assert captured["notes"] == "No onions"
```

### Existing isolated SQL test fixtures

The modified creation RPC requires `kitchen_note` even when the input omits it. At minimum, add it to the stand-in columns in `tests/sql/test_order_intake_guard_sql.py`:

```diff
--- a/tests/sql/test_order_intake_guard_sql.py
+++ b/tests/sql/test_order_intake_guard_sql.py
@@ -25,7 +25,7 @@
 @pytest.fixture(autouse=True)
 def setup(db):
     # create_food_order_with_items writes these live columns; the minimal schema only has some of them
-    for col in ("seq_id integer", "thread_id text", "storefront text", "payment_mode text", "idempotency_key text"):
+    for col in ("seq_id integer", "thread_id text", "storefront text", "payment_mode text", "idempotency_key text", "kitchen_note text"):
         db.execute(f"ALTER TABLE public.food_order ADD COLUMN IF NOT EXISTS {col}")
```

`tests/sql/test_restaurant_notices_script_sql.py` also loads the real creation RPC and must add the same stand-in column before invoking it.

### Apply and verification order

1. Apply `food_order_additions.sql` first, then `create_food_order_with_items.sql`, then `restaurant_customer_disclosure.sql`.
2. Apply downstream receipt/dashboard SQL changes only after the disclosure function exists; deploy Python callers afterward.
3. Format and regenerate the SQL guide, then run isolated tests and drift checking:

```bash
python scripts/datamodels/format_sql.py --check
python scripts/datamodels/build_guide.py
pytest tests/sql/test_restaurant_customer_disclosure_sql.py tests/sql/test_order_intake_guard_sql.py \
  tests/utils_common/web_ordering/test_checkout_reuse.py -q -p no:cacheprovider
python scripts/datamodels/drift_check.py
```

`drift_check.py` requires `ORDELO_LIVE_DB_URI` and a **local throwaway** `ORDELO_TEST_DB_URI`. No tests or live database changes were run in this read-only mapping.


---

## Section d2

### Apply order and deployment

1. Apply the separately supplied `food_order.kitchen_note` schema change and `restaurant_customer_disclosure.sql` helper first. The helper must be executable by the owners of `t_receipt_snapshot` and `v_admin_orders`; its direct RPC grant should remain service-only.
2. Apply the two SQL changes below. Review the live definitions first, as required by the SQL standard; the checked-in receipt file already records other pending changes.
3. Deploy the Python renderer and tests together with the SQL. Rebuild the datamodel guide after header changes and run the drift check after live application.
4. Update `docs/telegram-layer.html` with the same cross-reference rows as the Markdown companion.

`v_admin_orders` already joins `food_order fo`. Both source `customer_name` columns are `text`. `OrderCard.tsx` renders `{order.customer_name}` directly, which React handles safely when null; no frontend diff is needed.

The fake receipt store must also emit the new keys: otherwise its snapshots no longer model the SQL contract.

### `ordelo_datamodels/restaurant_admin/restaurant_ready_adjust_notices.sql`

```diff
--- a/ordelo_datamodels/restaurant_admin/restaurant_ready_adjust_notices.sql
+++ b/ordelo_datamodels/restaurant_admin/restaurant_ready_adjust_notices.sql
@@ -40,6 +40,7 @@
 --                   POST orders with stale receipt copies to /telegram/rest-admin/order-alerts when any are due.
 -- REQUIRES      dispatch/delivery_dispatch.sql
 --               notifications/order_customer_event.sql (restaurant_order_collected, t_receipt_snapshot; read at call time)
+--               restaurant_admin/restaurant_customer_disclosure.sql
 --               dispatch/delivery_inflight.sql
 --               delivery/delivery_summary.sql
 --               takeaway/takeaway_summary.sql
@@ -628,7 +629,7 @@
 -- ---------------------------------------------------------------------------------------------
 -- function t_receipt_snapshot(p_bot_key text, p_order_number text, p_order_type text, p_dispatch_id integer) -> jsonb
 --   Return everything needed to draw one receipt, plus its destinations and reply targets, in one read.
---   Data: reads delivery_dispatch, delivery_inflight, delivery_summary, food_order, order_customer_event, order_item, rider_master, t_sent_messages, takeaway_summary; calls restaurant_admin_label(), t_alert_destinations(), t_receipt_status().
+--   Data: reads delivery_dispatch, delivery_inflight, delivery_summary, food_order, order_customer_event, order_item, rider_master, t_sent_messages, takeaway_summary; calls restaurant_admin_label(), restaurant_customer_disclosure(), t_alert_destinations(), t_receipt_status().
 -- ---------------------------------------------------------------------------------------------
 -- ---------------------------------------------------------------------------------------------
 -- 6. t_receipt_snapshot(bot_key, order_number, order_type, dispatch_id): everything needed to draw ONE receipt.
@@ -637,7 +638,8 @@
 --      {status, rest_ref, dispatch_id,
 --       facts:{order_number, order_type, rest_name, rest_code, pickup_at, pickup_initial, pickup_adjusted_by:{label,phone}|null,
 --              ready_at, ready_by:{label,phone}|null, rider:{id,name}|null, customer:{address, phone}|null,
---              items:[{qty, name, line_total, mods[]}], small_order_fee, total, notes, pay_at_restaurant, completed_at,
+--              customer_owner, customer_label, ordelo_rider_line, items:[{qty, name, line_total, mods[]}],
+--              small_order_fee, total, notes, pay_at_restaurant, completed_at,
 --              accepted_by, accepted_at, accepted_auto, can_collect},
 --    can_collect (P5): takeaway that is pickup_confirmed and ready, so the receipt offers Collected. completed_at for a takeaway is
 --    the 'collected' customer event's time (web orders; NULL for a WhatsApp-origin order).
@@ -659,8 +661,7 @@
     v_adj_by text;
     v_ready_at timestamptz;
     v_ready_by text;
-    v_cust_addr text;
-    v_cust_phone text;
+    v_disclosure jsonb;
     v_dispatch integer := p_dispatch_id;
     v_rider jsonb;
     v_completed timestamptz;
@@ -683,8 +684,6 @@
             s.pickup_adjusted_by,
             s.ready_at,
             s.ready_by,
-            s.customer_address,
-            s.customer_id,
             s.restaurant_admin,
             s.restaurant_update_dtts,
             s.pickup_adjusted_at,
@@ -697,8 +696,6 @@
             v_adj_by,
             v_ready_at,
             v_ready_by,
-            v_cust_addr,
-            v_cust_phone,
             v_acc_by,
             v_acc_at,
             v_adj_at,
@@ -776,6 +773,8 @@
         RAISE EXCEPTION 't_receipt_snapshot: bad order type %', p_order_type;
     END IF;
 
+    v_disclosure := public.restaurant_customer_disclosure (p_order_number::varchar);
+
     SELECT
         * INTO f
     FROM
@@ -799,10 +798,10 @@
             ELSE
                 jsonb_build_object('label', public.restaurant_admin_label (v_ready_by), 'phone', v_ready_by)
             END, 'rider', v_rider, 'customer', CASE WHEN p_order_type = 'delivery' THEN
-                jsonb_build_object('address', v_cust_addr, 'phone', v_cust_phone)
+                jsonb_build_object('address', v_disclosure -> 'address', 'phone', v_disclosure -> 'phone')
             ELSE
                 NULL
-            END, 'items', v_items, 'small_order_fee', f.small_order_fee, 'total', f.total_price, 'notes', f.notes, 'pay_at_restaurant', (p_order_type = 'takeaway'
+            END, 'customer_owner', v_disclosure -> 'customer_owner', 'customer_label', v_disclosure -> 'customer_label', 'ordelo_rider_line', v_disclosure -> 'ordelo_rider_line', 'items', v_items, 'small_order_fee', f.small_order_fee, 'total', f.total_price, 'notes', v_disclosure -> 'notes', 'pay_at_restaurant', (p_order_type = 'takeaway'
                 AND f.payment_status = 'pay_at_rest'), 'completed_at', v_completed, 'accepted_by', CASE WHEN v_acc_by IS NULL THEN
                 NULL
             ELSE
```

### `channels/telegram/rest_admin/receipts/model.py`

The parser defaults a missing or unknown owner to Ordelo and ignores any address or phone supplied in that case. This prevents an old or malformed snapshot from exposing direct-only fields.

```diff
--- a/channels/telegram/rest_admin/receipts/model.py
+++ b/channels/telegram/rest_admin/receipts/model.py
@@ -111,6 +111,9 @@
     accepted_auto: bool = False
     # P5: a ready takeaway can be marked Collected. Defaults to False so a database without the key shows no button.
     can_collect: bool = False
+    customer_owner: str = "ordelo"
+    customer_label: str | None = None
+    ordelo_rider_line: bool = False
 
 
 @dataclass(frozen=True)
@@ -145,6 +148,7 @@
             return None
         f = data["facts"]
         rider = f.get("rider") or {}
+        owner = "restaurant" if f.get("customer_owner") == "restaurant" else "ordelo"
         customer = f.get("customer") or {}
         facts = ReceiptFacts(
             order_number=f["order_number"],
@@ -158,8 +162,8 @@
             ready_by=_actor(f.get("ready_by")),
             rider_id=rider.get("id"),
             rider_name=rider.get("name"),
-            customer_address=customer.get("address"),
-            customer_phone=customer.get("phone"),
+            customer_address=customer.get("address") if owner == "restaurant" else None,
+            customer_phone=customer.get("phone") if owner == "restaurant" else None,
             items=tuple(
                 Line(i.get("qty") or 1, i.get("name") or "", i.get("line_total"), tuple(i.get("mods") or ()))
                 for i in f.get("items") or ()
@@ -176,6 +180,9 @@
             accepted_at=_when(f.get("accepted_at")),
             accepted_auto=bool(f.get("accepted_auto")),
             can_collect=bool(f.get("can_collect")),
+            customer_owner=owner,
+            customer_label=f.get("customer_label"),
+            ordelo_rider_line=bool(f.get("ordelo_rider_line")),
         )
         return cls(
             status=data["status"] or "gone",
@@ -312,9 +319,15 @@
             note = f.notes.strip()
             note = note[:NOTES_LIMIT] + "…" if len(note) > NOTES_LIMIT else note
             parts.append(f"📝 <b>Notes</b>\n<i>{escape(note)}</i>")
-        if f.order_type == "delivery" and (f.customer_address or f.customer_phone):
-            bits = [escape(b) for b in (f.customer_address, f.customer_phone) if b]
-            parts.append("🏠 Customer: " + " — ".join(bits))
+        if f.customer_owner == "restaurant":
+            if f.order_type == "delivery" and (f.customer_address or f.customer_phone):
+                bits = [escape(b) for b in (f.customer_address, f.customer_phone) if b]
+                parts.append("🏠 Customer: " + " — ".join(bits))
+        else:
+            if f.customer_label:
+                parts.append("🏠 Customer: " + escape(f.customer_label))
+            if f.ordelo_rider_line and f.order_type == "delivery":
+                parts.append("🛵 Delivered by Ordelo rider")
         return "\n\n".join(parts)
 
     def _fit(self, viewer: Viewer) -> tuple[str, int]:
@@ -570,10 +583,16 @@
             note = f.notes.strip()
             note = note[:NOTES_LIMIT] + "…" if len(note) > NOTES_LIMIT else note
             blocks.append(InputRichBlockParagraph(text=[RichTextBold(text="📝 Notes"), "\n", RichTextItalic(text=note)]))
-        if f.order_type == "delivery" and (f.customer_address or f.customer_phone):
-            blocks.append(InputRichBlockParagraph(
-                text="🏠 Customer: " + " — ".join(b for b in (f.customer_address, f.customer_phone) if b)
-            ))
+        if f.customer_owner == "restaurant":
+            if f.order_type == "delivery" and (f.customer_address or f.customer_phone):
+                blocks.append(InputRichBlockParagraph(
+                    text="🏠 Customer: " + " — ".join(b for b in (f.customer_address, f.customer_phone) if b)
+                ))
+        else:
+            if f.customer_label:
+                blocks.append(InputRichBlockParagraph(text="🏠 Customer: " + f.customer_label))
+            if f.ordelo_rider_line and f.order_type == "delivery":
+                blocks.append(InputRichBlockParagraph(text="🛵 Delivered by Ordelo rider"))
         return blocks
```

### `ordelo_datamodels/admin_dashboard/v_admin_orders.sql`

```diff
--- a/ordelo_datamodels/admin_dashboard/v_admin_orders.sql
+++ b/ordelo_datamodels/admin_dashboard/v_admin_orders.sql
@@ -12,6 +12,7 @@
 --               view   v_admin_orders_monthly
 --                   v_admin_orders_daily rolled up by month.
 -- REQUIRES      delivery/delivery_summary.sql
+--               restaurant_admin/restaurant_customer_disclosure.sql
 --               restaurant-agents: food_order
 --               takeaway/takeaway_summary.sql
 --               restaurant-agents: order_item
@@ -65,7 +66,11 @@
     existing.rest_confirmation_code,
     existing.pickup_time,
     existing.created_at,
-    existing.customer_name,
+    CASE WHEN public.restaurant_owns_customer (fo.storefront) THEN
+        existing.customer_name
+    ELSE
+        (public.restaurant_customer_disclosure (existing.order_number::varchar) ->> 'customer_label')::text
+    END AS customer_name,
     existing.pickup_day_local,
     existing.created_day_local,
     existing.sort_time,
```

### Receipt tests and fake

```diff
--- a/tests/channels/telegram/test_receipt_model.py
+++ b/tests/channels/telegram/test_receipt_model.py
@@ -27,6 +27,7 @@
         "ready_at": None, "ready_by": None,
         "rider": {"id": "RIDER01", "name": "Sam"} if order_type == "delivery" else None,
         "customer": {"address": "1 Test Street", "phone": "4474"} if order_type == "delivery" else None,
+        "customer_owner": "restaurant", "customer_label": "Customer", "ordelo_rider_line": False,
         "items": [{"qty": 2, "name": "Chicken Shawarma", "line_total": 17.0, "mods": ["extra garlic sauce"]},
                   {"qty": 1, "name": "Fries", "line_total": 3.5, "mods": []}],
         "small_order_fee": 1.0, "total": 21.5, "notes": "Please ring the bell twice",
@@ -64,6 +65,51 @@
     assert t.splitlines()[5].startswith("🔑")  # no status line in the head until something happened
 
 
+@pytest.mark.parametrize("status", ["open@13:00", "picked_up"])
+def test_ordelo_delivery_disclosure_in_html_and_rich(status):
+    v = view(
+        status,
+        customer_owner="ordelo",
+        customer_label="W-123 <name> · BR6",
+        ordelo_rider_line=True,
+        customer={"address": "Secret Street", "phone": "447700900999"},
+        notes="No onions",
+    )
+    rich = rich_text(v.rich)
+    assert "🏠 Customer: W-123 &lt;name&gt; · BR6" in v.text
+    assert "🏠 Customer: W-123 <name> · BR6" in rich
+    for rendered in (v.text, rich):
+        assert "🛵 Delivered by Ordelo rider" in rendered
+        assert "No onions" in rendered
+        assert "Secret Street" not in rendered
+        assert "447700900999" not in rendered
+
+
+def test_ordelo_takeaway_disclosure_in_html_and_rich():
+    v = view(
+        order_type="takeaway",
+        customer_owner="ordelo",
+        customer_label="W-123",
+        ordelo_rider_line=False,
+        notes="No onions",
+    )
+    for rendered in (v.text, rich_text(v.rich)):
+        assert "🏠 Customer: W-123" in rendered
+        assert "No onions" in rendered
+        assert "🛵 Delivered by Ordelo rider" not in rendered
+        assert "1 Test Street" not in rendered
+        assert "4474" not in rendered
+
+
+def test_ordelo_null_label_omits_customer_line_but_keeps_delivery_line():
+    v = view(customer_owner="ordelo", customer_label=None, ordelo_rider_line=True)
+    for rendered in (v.text, rich_text(v.rich)):
+        assert "🏠 Customer:" not in rendered
+        assert "🛵 Delivered by Ordelo rider" in rendered
+        assert "1 Test Street" not in rendered
+        assert "4474" not in rendered
+
+
+def test_missing_owner_fails_closed():
+    s = snap(customer_owner=None, customer_label=None, ordelo_rider_line=False)
+    assert s.facts.customer_owner == "ordelo"
+    assert s.facts.customer_address is None and s.facts.customer_phone is None
+
+
 def test_open_delivery_buttons_are_ready_then_plus_ten_and_twenty():
```

```diff
--- a/tests/channels/telegram/fake_receipt_store.py
+++ b/tests/channels/telegram/fake_receipt_store.py
@@ -63,6 +63,7 @@
             "ready_at": o["ready_at"], "ready_by": label(o["ready_by"]),
             "rider": {"id": "RIDER01", "name": "Sam"} if delivery else None,
             "customer": {"address": "1 Test Street, Orpington", "phone": "447448440754"} if delivery else None,
+            "customer_owner": "restaurant", "customer_label": "Customer", "ordelo_rider_line": False,
             "items": [{"qty": 2, "name": "Chicken Shawarma", "line_total": 17.0, "mods": ["extra garlic sauce"]},
                       {"qty": 1, "name": "Fries", "line_total": 3.5, "mods": []}],
             "small_order_fee": 1.0, "total": 21.5, "notes": "Please ring the bell twice",
```

```diff
--- a/tests/channels/telegram/test_receipts.py
+++ b/tests/channels/telegram/test_receipts.py
@@ -92,6 +92,18 @@
     assert len(store.live()) == 2 and all(r["status"] == "open@13:00" for r in store.live())
 
 
+async def test_snapshot_fake_exposes_direct_disclosure_facts(env):
+    _, store, _, _, _, _ = env
+    snapshot = await store.snapshot(DELIVERY, 10)
+    assert snapshot.facts.customer_owner == "restaurant"
+    assert snapshot.facts.customer_label == "Customer"
+    assert snapshot.facts.ordelo_rider_line is False
+    assert snapshot.facts.customer_address == "1 Test Street, Orpington"
+    assert snapshot.facts.customer_phone == "447448440754"
+    takeaway = await store.snapshot(TAKEAWAY, None)
+    assert takeaway.facts.customer_owner == "restaurant"
+    assert takeaway.facts.customer_address is None
+
+
 async def test_a_new_riders_receipt_replaces_the_old_one_in_each_chat(env):
```

### `docs/telegram-layer.md`

```diff
--- a/docs/telegram-layer.md
+++ b/docs/telegram-layer.md
@@ -202,7 +202,9 @@
 | RPC `t_order_adjust_pickup(p_bot_key, p_tuid, p_order_number, p_minutes)` | `restaurant_ready_adjust_notices.sql` | `restaurant_actions.adjust_pickup` | Telegram +10 / +20 (`Receipts.tap`) | `test_receipts.py`, SQL test (relative to the original pickup) |
 | function `t_receipt_status(p_order_number, p_order_type, p_dispatch_id)` | `restaurant_ready_adjust_notices.sql` | none (used by the functions below) | n/a | SQL test; keys match `receipts/model.py` |
-| RPC `t_receipt_snapshot(p_bot_key, p_order_number, p_order_type, p_dispatch_id)` | `restaurant_ready_adjust_notices.sql` | `ReceiptStore.snapshot` | `Receipts.send`, `refresh` | `test_receipts.py`, SQL test |
+| functions `restaurant_owns_customer`, `outward_postcode`, RPC `restaurant_customer_disclosure(p_order_number)` | `restaurant_admin/restaurant_customer_disclosure.sql` | `customer_disclosure.restaurant_customer_disclosure`; SQL callers `t_receipt_snapshot`, `v_admin_orders` | storefront-based customer disclosure (ADR 0022) | disclosure SQL and wrapper tests |
+| RPC `t_receipt_snapshot(p_bot_key, p_order_number, p_order_type, p_dispatch_id)` | `restaurant_ready_adjust_notices.sql` | `ReceiptStore.snapshot` | `Receipts.send`, `refresh`; customer fields come from `restaurant_customer_disclosure` | `test_receipts.py`, `test_receipt_model.py`, SQL test |
+| view `v_admin_orders` | `admin_dashboard/v_admin_orders.sql` | frontend restaurant-admin orders routes | customer name is direct name or disclosed Ordelo label | dashboard view SQL tests |
 | RPC `t_receipt_sent(...)` | `restaurant_ready_adjust_notices.sql` | `ReceiptStore.receipt_sent` | `Receipts.send` | `test_receipts.py`, SQL test (a newer receipt deletes only older ones) |
```

**Verification status:** These are offline mappings; no tests or live SQL were run. The helper’s live grants and the receipt file’s pending live differences require verification before application.


---

## Section d3

### Verified map

I could not produce and verify all requested diffs and tests in this pass. No files, database objects, or services were changed.

- `admin_order_reciept` currently sends `delivery_summary.customer_address`, `customer_id`, and the live-location URL directly. It calls the restaurant receipt builder before constructing that text.
- `takeaway_admin_order_receipt` includes `food_order.recipient` in `/AdminTakeawayReady` callback data. The callback handler resolves the order from `order_number` and `rest_ref`; it does **not** read `recipient`.
- The restaurant receipt builder reads `order.notes` directly. Its customer-facing sibling must remain unchanged.
- `FoodOrder.gen_capture_payload`, `FoodOrder.gen_payment_intent_payload`, and `_generate_takeaway_payment_url` each put the original notes into payment payloads. Fetching disclosure within each payload-construction path avoids threading it through the webhook and notifier callers; capture retries would fetch once per attempt.
- Both local Go payment-service checkouts contain the requested files. Their `ReceiptContent` has no customer address or phone field. The fallback PDF prints notes, order ID, status, restaurant, items and total; webhook and capture receipt constructors populate notes. Item names/modifications and free-text notes remain potential sources of customer-entered contact details, as acknowledged by ADR 0022.

### Proposed new wrapper

`utils_common/order_management/customer_disclosure.py`:

```python
"""Restaurant-facing customer disclosure.

Database objects (ordelo_datamodels/restaurant_admin/restaurant_customer_disclosure.sql):
  . restaurant_customer_disclosure(): calls restaurant_customer_disclosure RPC.
(end of database objects)
"""

import asyncio
from dataclasses import dataclass
from typing import Literal

from config import client_ordelo_service, logger


@dataclass(frozen=True)
class CustomerDisclosure:
    customer_owner: Literal["restaurant", "ordelo"] = "ordelo"
    customer_label: str | None = None
    outward_postcode: str | None = None
    address: str | None = None
    phone: str | None = None
    location_url_allowed: bool = False
    notes: str | None = None
    ordelo_rider_line: bool = False


async def restaurant_customer_disclosure(order_number: str) -> CustomerDisclosure:
    """Fetch the restaurant-safe projection; failure never exposes customer data."""
    try:
        response = await asyncio.to_thread(
            lambda: client_ordelo_service.rpc(
                "restaurant_customer_disclosure",
                {"p_order_number": order_number},
            ).execute()
        )
        data = response.data
        if not isinstance(data, dict):
            raise ValueError("disclosure RPC did not return an object")
        owner = data.get("customer_owner")
        if owner not in ("restaurant", "ordelo"):
            raise ValueError("disclosure RPC returned an invalid owner")

        def optional_text(key: str) -> str | None:
            value = data.get(key)
            if value is not None and not isinstance(value, str):
                raise ValueError(f"invalid disclosure field: {key}")
            return value

        location_allowed = data.get("location_url_allowed")
        rider_line = data.get("ordelo_rider_line")
        if not isinstance(location_allowed, bool) or not isinstance(rider_line, bool):
            raise ValueError("disclosure RPC returned invalid boolean fields")

        label = optional_text("customer_label")
        postcode = optional_text("outward_postcode")
        notes = optional_text("notes")

        if owner == "ordelo":
            # Do not trust inconsistent sensitive fields in an Ordelo projection.
            return CustomerDisclosure(
                customer_label=label,
                outward_postcode=postcode,
                notes=notes,
                ordelo_rider_line=rider_line,
            )

        return CustomerDisclosure(
            customer_owner="restaurant",
            customer_label=label,
            outward_postcode=postcode,
            address=optional_text("address"),
            phone=optional_text("phone"),
            location_url_allowed=location_allowed,
            notes=notes,
            ordelo_rider_line=rider_line,
        )
    except Exception:
        logger.exception("Customer disclosure lookup failed for order {}", order_number)
        return CustomerDisclosure()
```

**Integration caveat:** the SQL RPC must return both boolean keys even for a missing order; otherwise this wrapper deliberately falls back to the empty Ordelo disclosure.


---

## Section e1

```diff
--- a/utils_common/order_management/food_order_reciept.py
+++ b/utils_common/order_management/food_order_reciept.py
@@ -139,10 +139,14 @@
 # Restaurant-facing receipt (no service or delivery charge, total = total_price)
 # --------------------------------------------------------------------------------------
 
+_NOTES_UNSET = object()
+
 
 def build_wa_order_reciept_for_rest(
     order_id: str = None,
     food_order: FoodOrder = None,
     order_items: List[OrderItem] = None,
+    *,
+    notes_override: str | None | object = _NOTES_UNSET,
 ) -> Tuple[str, str]:
     """Build WhatsApp receipt text for the restaurant.
@@ -155,6 +159,7 @@
         order_id: Order ID to fetch order details (used if food_order not provided).
         food_order: FoodOrder Pydantic model (should be provided with order_items).
         order_items: List of OrderItem Pydantic models (should be provided with food_order).
+        notes_override: Restaurant-safe notes; explicit None suppresses notes.
     """
     if not food_order:
         order = FoodOrder.from_order_id(order_id)
@@ -193,8 +198,9 @@
     if charges_block:
         text_parts.extend(["", charges_block])
     text_parts.extend(["", total_line])
-    if order.notes:
-        text_parts.extend(["", "*Notes:*", f"_{order.notes}_"])
+    notes = order.notes if notes_override is _NOTES_UNSET else notes_override
+    if notes:
+        text_parts.extend(["", "*Notes:*", f"_{notes}_"])
 
     return header, "\n".join(text_parts).strip()
 
--- a/utils_common/waba_utils/wa_senders.py
+++ b/utils_common/waba_utils/wa_senders.py
@@ -61,6 +61,7 @@
 from utils_common.order_management.delivery_pymodels import (
     DeliverySummary,
 )
+from utils_common.order_management.customer_disclosure import restaurant_customer_disclosure
 from utils_common.order_management.food_order_pymodel import FoodOrder
 from utils_common.order_management.food_order_reciept import (
     build_wa_order_reciept_for_rest,
@@ -250,8 +251,12 @@
     order_number = delivery_summary.order_number
     order_id = "-".join(order_number.split("-")[1:])
 
+    disclosure = await restaurant_customer_disclosure(order_number)
     food_order = await asyncio.to_thread(FoodOrder.from_order_id, order_id)
-    rest_header, rest_text = await asyncio.to_thread(build_wa_order_reciept_for_rest, food_order=food_order)
+    rest_header, rest_text = await asyncio.to_thread(
+        build_wa_order_reciept_for_rest, food_order=food_order,
+        notes_override=disclosure.notes,
+    )
 
     # Construct delivery instructions
     ordelo_base_url = await get_restaurant_base_url_async(rest_ref="ORDELO")
@@ -259,15 +264,22 @@
     pickup_time = fmt_uk_time(delivery_summary.pickup_time)
     go = kitchen_instructions.start("delivery", delivery_summary.pickup_time)
 
+    if disclosure.customer_owner == "restaurant":
+        customer_line = f"  🏠 Customer - *{delivery_summary.customer_address}* - *{delivery_summary.customer_id}*\n"
+    else:
+        customer_line = (
+            f"  🏠 Customer: {disclosure.customer_label}\n" if disclosure.customer_label else ""
+        ) + "  🛵 Delivered by Ordelo rider\n"
+    location_lines = (
+        f"    Live Location (once order picked up):\n    {ordelo_base_url}/location-hooks/live-location-map/{delivery_summary.order_number}\n"
+        if disclosure.location_url_allowed else ""
+    )
     delivery_instructions = f"""
 Delivery Details:
   ⏰ Pickup Time - *@{pickup_time}*
   💰 Rider - *{rider_master["rider_name"]} - {rider_master["rider_id"]}*
   🛣️ Confirmation Code - *{delivery_summary.rest_confirmation_code}*
-  🏠 Customer - *{delivery_summary.customer_address}* - *{delivery_summary.customer_id}*
-    Live Location (once order picked up):
-    {ordelo_base_url}/location-hooks/live-location-map/{delivery_summary.order_number}
-    """
+{customer_line}{location_lines}    """
     # Send notifications to restaurant and customer; ToDo - need to add callback to notifications.
     # temp_admins = ["447448440754"]
 
@@ -344,8 +356,12 @@
     order_id = "-".join(order_parts[1:]) if len(order_parts) > 1 else order_number
     resolved_rest_ref = rest_ref or order_parts[0]
 
+    disclosure = await restaurant_customer_disclosure(order_number)
     food_order = await asyncio.to_thread(FoodOrder.from_order_id, order_id)
-    rest_header, rest_text = await asyncio.to_thread(build_wa_order_reciept_for_rest, food_order=food_order)
+    rest_header, rest_text = await asyncio.to_thread(
+        build_wa_order_reciept_for_rest, food_order=food_order,
+        notes_override=disclosure.notes,
+    )
 
     pickup_time_display = fmt_uk_time(pickup_time)
     go = kitchen_instructions.start("takeaway", pickup_time)
@@ -357,11 +373,11 @@
     """
 
     for admin in admins:
         notify_customer = CallbackButtonData(
             action="/AdminTakeawayReady",
-            recipient=food_order.recipient,
             order_number=order_number,
             rest_ref=resolved_rest_ref,
+            **({"recipient": food_order.recipient} if disclosure.customer_owner == "restaurant" else {}),
         )
         await _async_wa_client.send_message(
             to=admin,
--- a/tests/regressions/test_p7_wa_senders.py
+++ b/tests/regressions/test_p7_wa_senders.py
@@ -96,6 +96,13 @@
     from utils_common.order_management import food_order_reciept
 
     food = FoodOrder.model_construct(order_id="ABCD-1", order_number="ELAS-ABCD-1", recipient="4474",
                                      total_price=60, small_order_fee=0, notes=None)
+    async def disclosure(_):
+        return SimpleNamespace(
+            customer_owner="restaurant", customer_label=None, notes=None,
+            location_url_allowed=True,
+        )
+
+    monkeypatch.setattr(wa_senders, "restaurant_customer_disclosure", disclosure)
     monkeypatch.setattr(wa_senders.FoodOrder, "from_order_id", lambda _: food)
     # Eight items exercise a substantial receipt using the real food receipt formatter.
     monkeypatch.setattr(food_order_reciept, "_fetch_order_items", lambda _: [
@@ -132,6 +139,100 @@
     assert sent["text"].count("Chicken Shawarma") == 8
 
 
+@pytest.mark.parametrize("owner", ["restaurant", "ordelo"])
+async def test_delivery_receipt_customer_disclosure(owner, patch_async_wa_client, monkeypatch):
+    from utils_common.order_management.food_order_pymodel import FoodOrder
+    from utils_common.order_management import food_order_reciept
+
+    food = FoodOrder.model_construct(
+        order_id="ABCD-1", order_number="ELAS-ABCD-1", recipient="447400000000",
+        total_price=10, small_order_fee=0, notes="Kitchen note; leave at secret door",
+    )
+    calls = []
+
+    async def disclosure(order_number):
+        calls.append(order_number)
+        return SimpleNamespace(
+            customer_owner=owner,
+            customer_label="W-123 · BR6" if owner == "ordelo" else None,
+            location_url_allowed=owner == "restaurant",
+            notes="Kitchen note; leave at secret door" if owner == "restaurant" else "Kitchen note",
+        )
+
+    async def base_url(**kwargs):
+        return "https://rider.example.com"
+
+    monkeypatch.setattr(wa_senders, "restaurant_customer_disclosure", disclosure)
+    monkeypatch.setattr(wa_senders, "get_restaurant_base_url_async", base_url)
+    monkeypatch.setattr(wa_senders.FoodOrder, "from_order_id", lambda _: food)
+    monkeypatch.setattr(food_order_reciept, "_fetch_order_items", lambda _: [
+        {"quantity": 1, "product_name": "Burger", "price": 10, "modifications": []}
+    ])
+    monkeypatch.setattr(wa_senders.RestaurantMaster, "from_rest_ref", lambda _: SimpleNamespace(
+        rest_name="Elai", get_admins=lambda: ["A1", "A2"],
+    ))
+    pickup = "2026-11-17T23:14:00Z"
+    await wa_senders.admin_order_reciept(
+        SimpleNamespace(
+            order_number=food.order_number, rest_ref="ELAS", pickup_time=pickup,
+            rest_confirmation_code=47, customer_address="1 Secret Street",
+            customer_id="447400000000", restaurant_msg_id="wamid.card",
+        ),
+        {"rider_name": "Sam", "rider_id": "RIDER01"},
+    )
+
+    assert calls == ["ELAS-ABCD-1"]
+    text = patch_async_wa_client.sent[-1].kwargs["text"]
+    if owner == "restaurant":
+        expected_delivery = """
+Delivery Details:
+  ⏰ Pickup Time - *@11:14 PM*
+  💰 Rider - *Sam - RIDER01*
+  🛣️ Confirmation Code - *47*
+  🏠 Customer - *1 Secret Street* - *447400000000*
+    Live Location (once order picked up):
+    https://rider.example.com/location-hooks/live-location-map/ELAS-ABCD-1
+    """
+        assert text.endswith(expected_delivery)
+        assert "_Kitchen note; leave at secret door_" in text
+    else:
+        assert "1 Secret Street" not in text
+        assert "447400000000" not in text
+        assert "live-location-map" not in text
+        assert "🏠 Customer: W-123 · BR6" in text
+        assert "🛵 Delivered by Ordelo rider" in text
+        assert "_Kitchen note_" in text
+        assert "leave at secret door" not in text
+
+
+@pytest.mark.parametrize("owner", ["restaurant", "ordelo"])
+async def test_takeaway_receipt_callback_disclosure(owner, patch_async_wa_client, monkeypatch):
+    import json
+    from utils_common.order_management.food_order_pymodel import FoodOrder
+    from utils_common.order_management import food_order_reciept
+
+    food = FoodOrder.model_construct(
+        order_id="ABCD-1", order_number="ELAS-ABCD-1", recipient="447400000000",
+        total_price=10, small_order_fee=0, notes="Kitchen note; secret delivery note",
+    )
+    calls = []
+
+    async def disclosure(order_number):
+        calls.append(order_number)
+        return SimpleNamespace(
+            customer_owner=owner,
+            notes="Kitchen note; secret delivery note" if owner == "restaurant" else "Kitchen note",
+        )
+
+    monkeypatch.setattr(wa_senders, "restaurant_customer_disclosure", disclosure)
+    monkeypatch.setattr(wa_senders.FoodOrder, "from_order_id", lambda _: food)
+    monkeypatch.setattr(food_order_reciept, "_fetch_order_items", lambda _: [
+        {"quantity": 1, "product_name": "Burger", "price": 10, "modifications": []}
+    ])
+    await wa_senders.takeaway_admin_order_receipt(
+        food.order_number, "2026-11-17T23:14:00Z", "Elai", ["A1"], "wamid.card", "ELAS",
+    )
+    assert calls == [food.order_number]
+    sent = patch_async_wa_client.sent[-1].kwargs
+    callback = json.loads(sent["buttons"][0].callback_data)
+    assert callback["action"] == "/AdminTakeawayReady"
+    assert callback["order_number"] == food.order_number
+    assert callback["rest_ref"] == "ELAS"
+    if owner == "restaurant":
+        assert callback["recipient"] == "447400000000"
+        assert "_Kitchen note; secret delivery note_" in sent["text"]
+    else:
+        assert "recipient" not in callback
+        assert "_Kitchen note_" in sent["text"]
+        assert "secret delivery note" not in sent["text"]
+
+
 async def test_admin_delivery_completed_messages_the_restaurants_admins(patch_async_wa_client: FakeAsyncWhatsApp, monkeypatch):
     monkeypatch.setattr(wa_senders.RestaurantMaster, "get_admins_for", classmethod(lambda cls, rest_ref: ["A1", "A2"] if rest_ref == "ELAS" else []))
     await wa_senders.admin_delivery_completed("ELAS-ABCD-1", "ELAS")
--- a/tests/utils_common/order_management/test_food_order_reciept.py
+++ b/tests/utils_common/order_management/test_food_order_reciept.py
@@ -116,3 +116,22 @@
     assert "Service charge" not in text
     assert "Delivery fee" not in text
     assert "   ↳ _No onions_" in text
+
+
+def test_restaurant_receipt_notes_override_can_replace_or_suppress_notes(monkeypatch) -> None:
+    from utils_common.order_management import food_order_reciept
+
+    monkeypatch.setattr(food_order_reciept, "_fetch_order_items", lambda _: [
+        {"quantity": 1, "product_name": "Burger", "price": 5.0, "modifications": []}
+    ])
+    order = _food_order(notes="Kitchen note; private delivery instruction")
+
+    _, default_text = build_wa_order_reciept_for_rest(food_order=order)
+    _, safe_text = build_wa_order_reciept_for_rest(food_order=order, notes_override="Kitchen note")
+    _, no_notes_text = build_wa_order_reciept_for_rest(food_order=order, notes_override=None)
+
+    assert "_Kitchen note; private delivery instruction_" in default_text
+    assert "_Kitchen note_" in safe_text
+    assert "private delivery instruction" not in safe_text
+    assert "*Notes:*" not in no_notes_text
+    assert "private delivery instruction" not in no_notes_text
```


---

## Section e2

`gen_capture_payload` and `gen_payment_intent_payload` fetch disclosure internally, so their callers in `delivery_hooks.py`, `takeaway_hooks.py`, and `payment.py` need no signature changes.

```diff
--- a/utils_common/order_management/food_order_pymodel.py
+++ b/utils_common/order_management/food_order_pymodel.py
@@ -32,6 +32,7 @@
 from pydantic import BaseModel, Field
 from config import client_ordelo, logger, ms_settings
 from ordelo_datamodels.restaurant_master_pymodel import RestaurantMaster
+from utils_common.order_management.customer_disclosure import restaurant_customer_disclosure
 
 
 # %%
@@ -362,6 +363,7 @@
         Returns:
             dict: A payload with action, payment_mode, rest_payout, and total_amount.
         """
+        disclosure = await restaurant_customer_disclosure(self.order_number)
         order_summary = await self.generate_product_order_summary()
         ordelo_take = round((self.final_order_value or 0) - (self.rest_cost or 0), 2)
         logger.info(
@@ -374,7 +376,7 @@
             "payment_mode": "capture",
             "rest_payout": self.rest_cost,
             "total_amount": self.final_order_value,
-            "notes": self.notes,
+            "notes": disclosure.notes,
             "restRef": self.rest_ref,
         }
 
@@ -471,13 +473,14 @@
         Returns:
             dict: The intent payload for Stripe payment intent creation.
         """
+        disclosure = await restaurant_customer_disclosure(self.order_number)
         order_summary = await self.generate_order_summary_for_payment_intent()
         intent_payload = {
             "items": order_summary.get("items"),
             "currency": "GBP",
             "action": "delivery",
             "manual_mode_capture": True,
-            "notes": self.notes,
+            "notes": disclosure.notes,
             "restRef": self.rest_ref,
         }
         return intent_payload
--- a/utils_common/payment_ms/payment.py
+++ b/utils_common/payment_ms/payment.py
@@ -21,6 +21,7 @@
 import httpx
 from config import ms_settings, logger
 from utils_common.order_management.food_order_pymodel import FoodOrder
+from utils_common.order_management.customer_disclosure import restaurant_customer_disclosure
 
 
 # %%
@@ -96,6 +97,7 @@
 ):
     """Posts the shared product-only takeaway payment payload."""
     payment_uri = food_order.payment_uri
+    disclosure = await restaurant_customer_disclosure(food_order.order_number)
     order_summary = await food_order.generate_product_order_summary()
 
     intent_payload = {
@@ -105,7 +107,7 @@
         "action": "collection",
         "restaurant_confirmation_code": "N/A",
         "manual_mode_capture": manual_mode_capture,
-        "notes": food_order.notes,
+        "notes": disclosure.notes,
         "printonlyjob": is_print_only,
         "restRef": food_order.rest_ref,
     }
--- a/tests/utils_common/order_management/test_food_order_pymodel.py
+++ b/tests/utils_common/order_management/test_food_order_pymodel.py
@@ -18,9 +18,24 @@
 
 from __future__ import annotations
 
+from types import SimpleNamespace
+
+import pytest
+
+from utils_common.order_management import food_order_pymodel
 from utils_common.order_management.food_order_pymodel import FoodOrder
 from tests.fixtures.fake_supabase import FakeSupabaseResponse
 
 
+@pytest.fixture(autouse=True)
+def mock_disclosure(monkeypatch):
+    async def disclose(order_number):
+        return SimpleNamespace(notes="Ring bell")
+
+    monkeypatch.setattr(food_order_pymodel, "restaurant_customer_disclosure", disclose)
+
+
 def _food_order_row(**overrides):
     row = {
         "order_id": "ABCD-1",
@@ -179,6 +194,34 @@
     }
 
 
+@pytest.mark.parametrize(
+    ("owner", "disclosed_notes"),
+    [
+        ("restaurant", "No onions; leave at the blue door"),
+        ("ordelo", "No onions"),
+        ("ordelo", None),
+    ],
+)
+async def test_payment_payload_notes_use_restaurant_disclosure(
+    monkeypatch, patch_supabase_client, owner, disclosed_notes
+) -> None:
+    order = _food_order(notes="No onions; leave at the blue door")
+    calls = []
+
+    async def disclose(order_number):
+        calls.append(order_number)
+        return SimpleNamespace(customer_owner=owner, notes=disclosed_notes)
+
+    monkeypatch.setattr(food_order_pymodel, "restaurant_customer_disclosure", disclose)
+    patch_supabase_client.register(
+        table="order_item",
+        verb="select",
+        response=FakeSupabaseResponse(data=[{"product_name": "Burger", "quantity": 1, "price": 10.0, "modifications": []}]),
+    )
+
+    assert (await order.gen_capture_payload())["notes"] == disclosed_notes
+    assert (await order.gen_payment_intent_payload())["notes"] == disclosed_notes
+    assert calls == [order.order_number, order.order_number]
+
+
 async def test_takeaway_capture_payload_uses_collection_product_items(
     patch_supabase_client,
 ) -> None:
--- a/tests/utils_common/payment_ms/test_payment.py
+++ b/tests/utils_common/payment_ms/test_payment.py
@@ -3,18 +3,31 @@
 from __future__ import annotations
 
 import json
+from types import SimpleNamespace
 
 import httpx
+import pytest
 import respx
 
 from utils_common.payment_ms import payment
 
 
+@pytest.fixture(autouse=True)
+def mock_disclosure(monkeypatch):
+    async def disclose(order_number):
+        return SimpleNamespace(notes="No onions")
+
+    monkeypatch.setattr(payment, "restaurant_customer_disclosure", disclose)
+
+
 class _TakeawayOrder:
     payment_uri = "https://payment.example.com/payment-url"
+    order_number = "ELAS-ABCD-1"
     notes = "No onions"
     rest_ref = "ELAS"
 
     async def generate_product_order_summary(self) -> dict:
         return {
@@ -75,6 +88,40 @@
     }
 
 
+@pytest.mark.parametrize(
+    ("owner", "disclosed_notes"),
+    [
+        ("restaurant", "No onions; leave at the blue door"),
+        ("ordelo", "No onions"),
+        ("ordelo", None),
+    ],
+)
+@pytest.mark.parametrize("mode", ["manual", "automatic", "print_only"])
+@respx.mock
+async def test_takeaway_payload_notes_use_restaurant_disclosure(
+    monkeypatch, owner, disclosed_notes, mode
+) -> None:
+    order = _TakeawayOrder()
+    order.notes = "No onions; leave at the blue door"
+    calls = []
+
+    async def disclose(order_number):
+        calls.append(order_number)
+        return SimpleNamespace(customer_owner=owner, notes=disclosed_notes)
+
+    monkeypatch.setattr(payment, "restaurant_customer_disclosure", disclose)
+    route = respx.post(order.payment_uri).mock(
+        return_value=httpx.Response(200, json={"url": "https://pay.example.com/result"})
+    )
+
+    if mode == "manual":
+        await payment.generate_takeaway_manual_payment_url(order)
+    else:
+        await payment.generate_automatic_payment_url(order, is_print_only=mode == "print_only")
+
+    payload = json.loads(route.calls[0].request.content)
+    assert payload["notes"] == disclosed_notes
+    assert payload["printonlyjob"] is (mode == "print_only")
+    assert calls == [order.order_number]
+
+
 _RETURN_URLS = {
     "success_url": "https://restaurant-test.ordelo.app/checkout/return?order=ELAS-ABCD-1",
     "cancel_url": "https://restaurant-test.ordelo.app/checkout?resume=1",
--- a/tests/regressions/test_p7d_test_order_safety.py
+++ b/tests/regressions/test_p7d_test_order_safety.py
@@ -6,13 +6,14 @@
   * delivery capture / cancel on such an order fail softly (the test service has no such thread -> HTTP 4xx, caught, None);
   * takeaway 'test_no_payment' returns before ANY HTTP call (one overwatch reconciliation message);
   * takeaway 'pay_at_rest' makes exactly ONE request, a print-only job, to the TEST service;
-  * generate_product_order_summary / gen_capture_payload read order_item only (no outside call).
+  * product summaries read order_item; capture payloads also request restaurant disclosure.
 respx raises on any request that has no registered route, so an unexpected host fails the test."""
 
 from __future__ import annotations
 
 import json
+from types import SimpleNamespace
 from unittest.mock import AsyncMock
 
 import httpx
@@ -24,9 +25,19 @@
 from tests.fixtures.fake_supabase import FakeSupabaseResponse
 from utils_common.order_management import food_order_pymodel
 from utils_common.order_management.food_order_pymodel import FoodOrder
+from utils_common.payment_ms import payment
 from watomation.routers import delivery_hooks, takeaway_hooks
 
+
+@pytest.fixture(autouse=True)
+def mock_disclosure(monkeypatch):
+    async def disclose(order_number):
+        return SimpleNamespace(notes="STRK test order")
+
+    monkeypatch.setattr(food_order_pymodel, "restaurant_customer_disclosure", disclose)
+    monkeypatch.setattr(payment, "restaurant_customer_disclosure", disclose)
+
+
 TEST_BASE = ms_settings.stripe_url_test
 LIVE_BASE = ms_settings.stripe_url
 ITEMS = [
```

