# Requirement 3 code map: live-order pulse on /rest-admin/orders

From read-only GPT-6.1 Terra workers, 2026-12-10: c3 (cue: helper, card, CSS), d4 (refresh design spec), e3 (refresh diffs and tests). Paths are relative to restaurant-frontend.


---

## Section c3

### Code map

Paths are relative to `restaurant-frontend/` unless otherwise noted.

| File:line | Current behaviour | Change |
|---|---|---|
| `app/rest-admin/orders/_lib/types.ts:7` | Defines seven known card statuses. | Classify the four specified live statuses; unknown values fail closed. |
| `OrdeloAgent/ordelo_datamodels/admin_dashboard/v_admin_orders.sql:88` | Filters on London day of `COALESCE(pickup_time, dtts)`. | No SQL change; use `pickup_time ?? created_at` in the client helper. |
| `app/rest-admin/orders/OrderCard.tsx:28` | Card has an inline border and expanded shadow. | Add a separate overlay for the live border; leave badge and inline styles intact. |
| `app/globals.css:169` | Update animation temporarily animates the card’s border and shadow. | Animate the overlay, not the card, so both effects coexist. |
| `app/rest-admin/orders/OrdersView.tsx:53` | Visible-tab polling fetches page one and summary every 30 seconds. | Also refresh previously loaded live-status cards by number; retain request cancellation and query guards. |
| `app/rest-admin/orders/_lib/merge.ts:3` | Merges page one while retaining the unchanged paginated tail. | Merge refreshed tail records by order number, without treating them as new first-page orders. |
| `app/api/rest-admin/orders/route.ts:15` | Returns one tenant-scoped, filtered keyset page. | Support bounded batches of order numbers without applying the page-one limit. |
| `lib/rest-admin-session.ts:29,253` | Middleware context and scoped client constrain `v_admin_orders` by `rest_ref`. | Reuse this path for the batch lookup. |

### Diffs

**These are partial proposed diffs, not an apply-ready implementation plan.** I verified the relevant files and the date rule, but did not complete or validate the batching, polling, merge and test diffs. Those are necessary for the freshness requirement, so the UI diffs alone must not be shipped.

```diff
--- /dev/null
+++ b/app/rest-admin/orders/_lib/is-live-order.ts
@@
+import type { RestAdminOrder } from './types'
+
+const liveStatuses = new Set<string>([
+  'restaurant_unconfirmed',
+  'unassigned',
+  'assigned',
+  'pickup_confirmed',
+])
+
+export function isLiveOrder(order: RestAdminOrder, now: Date): boolean {
+  if (!liveStatuses.has(order.status) || Number.isNaN(now.getTime())) return false
+  const orderDate = new Date(order.pickup_time ?? order.created_at)
+  if (Number.isNaN(orderDate.getTime())) return false
+  const londonDay = (date: Date) =>
+    date.toLocaleDateString('en-CA', { timeZone: 'Europe/London' })
+  return londonDay(orderDate) === londonDay(now)
+}
```

A separate child overlay avoids overriding the inline border, expanded shadow, or `admin-card-update` animation:

```diff
--- a/app/rest-admin/orders/OrderCard.tsx
+++ b/app/rest-admin/orders/OrderCard.tsx
@@
 import type { RestAdminOrder, RestAdminOrderItem } from '@/app/rest-admin/orders/_lib/types'
+import { isLiveOrder } from './_lib/is-live-order'
 import CommissionBar from './CommissionBar'
@@
     onRetryItems,
+    now,
 }: {
@@
     onRetryItems: () => void
+    now: Date
 }) {
@@
         >
+            {isLiveOrder(order, now) && (
+                <span aria-hidden className="admin-live-border" />
+            )}
             {/* Accent edge — only shown when expanded */}
```

```diff
--- a/app/globals.css
+++ b/app/globals.css
@@
 @keyframes admin-card-update { 0%, 30% { border-color: var(--admin-accent-hi); box-shadow: 0 0 0 2px var(--admin-accent-soft); } }
 @media (prefers-reduced-motion: reduce) { .admin-update > div { animation: none; outline: 2px solid var(--admin-accent); } }
+.admin-live-border {
+  position: absolute;
+  inset: -1px;
+  border: 2px solid var(--admin-status-ok);
+  border-radius: inherit;
+  pointer-events: none;
+  animation: admin-live-border-pulse 2s ease-in-out infinite;
+}
+@keyframes admin-live-border-pulse {
+  0%, 100% { opacity: .55; }
+  50% { opacity: 1; }
+}
+@media (prefers-reduced-motion: reduce) {
+  .admin-live-border { animation: none; opacity: 1; }
+}
 .admin-items > :not([hidden]) ~ :not([hidden]) { border-color: var(--admin-border); }
```

The missing `OrdersView.tsx` diff must supply `now` and update it on each successful poll, including when no order data changed. It must also avoid a server/client hydration mismatch and update the clock around London midnight. The current first-page merge only calls `setOrders` when it finds additions or changes, so relying on that render alone is insufficient.

**No SQL change is proposed**; `build_guide.py` is not needed for the above frontend-only change.

### Tests

The frontend has `@testing-library/react` and jsdom. These tests are required but **their complete diffs were not prepared**:

- `app/rest-admin/orders/_lib/is-live-order.test.ts`: all four live statuses; terminal and unknown statuses; pickup versus creation fallback; London midnight and BST boundaries; invalid dates.
- `app/rest-admin/orders/_lib/merge.test.ts`: page-one additions, changed loaded tail, unchanged tail retention, deduplication, and terminal transition.
- `app/api/rest-admin/orders/route.test.ts`: bounded batch validation, tenant scoping, more than one batch, no page-limit truncation, and database failure.
- `app/rest-admin/orders/OrdersView.test.tsx`: visible 30-second polling, tail transition to terminal, failed batch reports paused updates, filter-change/abort race, and a load-more response racing a poll.
- `app/rest-admin/orders/OrderCard.test.tsx`: live overlay present/absent while status text and expanded styles remain unchanged.

From `restaurant-frontend/`:

```sh
NODE_OPTIONS=--no-experimental-webstorage npm test
npm run lint
npx tsc --noEmit
npm run build
```

I did not run these commands.

### Work packages

1. **Batch route** — owns `app/api/rest-admin/orders/route.ts` and its tests. Reuse the scoped client; bound input and split client requests into batches. Acceptance: no cross-restaurant rows and no silent truncation.
2. **Refresh and merge** — owns `OrdersView.tsx`, `_lib/merge.ts`, and their tests; depends on package 1. Acceptance: a loaded tail card changing to terminal updates on the next successful visible poll, including concurrent load-more and filter changes.
3. **Cue** — owns `OrderCard.tsx`, `_lib/is-live-order.ts`, `app/globals.css`, and their tests; coordinate the `now` prop with package 2. Acceptance: correct London-day classification, both themes, static reduced-motion border, unchanged badge and expanded shadow.

### Live verification

Follow `OrdeloAgent/.claude/skills/verify-test-order-local-setup/SKILL.md` and `docs/live-order-test-harness.md`. The shared database is production: the **owner** controls routing and services; do not switch URLs, restart servers, or run harness reset stages without approval.

1. Run the skill’s preflight and confirm the test storefront, local frontend checkout, routing, STRK timeout policy and Telegram webhook destination. Obtain the STRK dashboard through Telegram `/manage`; open `/rest-admin/orders`.
2. Place a STRK collection order containing only **TEST3100 × 2** at `https://restaurant-test.ordelo.app/town/orpington/strk`, and simulate payment. Record the order number. Observe the awaiting-confirmation badge and green pulse.
3. Decline in the restaurant Telegram bot. On the visible dashboard, verify the badge changes and the pulse stops after the next successful poll, approximately 30 seconds. Accept alone is **not** a stop condition: `unassigned`, `assigned`, and `pickup_confirmed` are all specified as live. A timeout stops the pulse only when the configured policy yields a non-live status; auto-accept does not.
4. Repeat with the card loaded beyond page one, if enough appropriate test orders exist. Verify the terminal transition without reloading. Check expanded shadow and transient update highlight, dark and light themes, and Chrome reduced-motion emulation.
5. Read-only evidence for the recorded order:

```sql
SELECT order_number, rest_ref, type, status, pickup_time, created_at,
       sort_day_local,
       (now() AT TIME ZONE 'Europe/London')::date AS london_today
FROM public.v_admin_orders
WHERE rest_ref = 'STRK' AND order_number = '<order-number>';
```

Expected: today’s `sort_day_local`; initially `restaurant_unconfirmed`, then `declined` after a successful decline. Correlate the row, Telegram action, dashboard observation and local frontend logs. Finish the test journey and report any outstanding order, as the skill requires.

### Open risks

- **Incomplete plan:** batching, merge, polling and test diffs still need implementation and review.
- Visible-tab polling and network failures cannot guarantee a 30-second update; the existing error must remain visible.
- View rows can disappear or move outside the selected date range after a pickup change; refresh handling for missing rows must be explicitly tested.
- A successful collection can remain `pickup_confirmed`; under the decided rule it continues to pulse on its London order day.


---

## Section d4

### Code map

| File | Verified current behaviour | Required change |
|---|---|---|
| `app/api/rest-admin/orders/route.ts` | Queries `v_admin_orders`, applies date/type filters and keyset pagination, and returns `{ orders, nextCursor }` without `sort_time`. | Add a separate validated `order_numbers` branch before applying filters and pagination. Return the same response shape with `nextCursor: null`. |
| `lib/rest-admin-session.ts` | `getRestAdminSupabaseClient()` gets the middleware-provided restaurant context; `v_admin_orders` is automatically scoped with `.eq('rest_ref', session.rest_ref)` after `.select()`. | Reuse this client for the batch query. Do not construct an unscoped client. |
| `middleware.ts` | `/api/rest-admin/:path*` goes through the restaurant-admin cookie gate. | No auth change needed. Route unit tests alone do not prove middleware enforcement. |
| `app/rest-admin/orders/_lib/merge.ts` | Prepends new first-page rows and replaces matching loaded rows, leaving the rest unchanged. | Accept refreshed tail rows separately; replace matching existing rows in place, count changed rows as changed—not added—and give first-page rows precedence on overlap. |
| `app/rest-admin/orders/OrdersView.tsx` | Every 30 seconds while visible, fetches page one and summary. One `AbortController` and sequence/query checks protect the request; failures show `Updates paused.` | Fetch live loaded rows absent from the returned first page in batches of at most 50, using the same signal. Apply only after all requests succeed and the existing guards pass. |
| `app/rest-admin/orders/_lib/cursor.ts` | `PAGE_SIZE` is 10; route cap is 50. | A loaded tail can exceed one batch, so the client must chunk it. |
| `vitest.config.ts`, `tests/setup.ts` | Colocated `*.test.ts(x)` tests run in jsdom with Testing Library cleanup. | Add colocated route, merge and component tests. |

**Assumption:** The separate cue work supplies `app/rest-admin/orders/_lib/is-live-order.ts` with the `isLiveOrder(order, now)` signature and London-day behaviour shown in the supplied partial map.

### Implementation details that need care

1. Distinguish an absent `order_numbers` parameter from an empty one. Reject empty entries, lowercase or other invalid characters, more than 50 entries, and repeated parameter keys with a 400 response. Use `.in('order_number', numbers)` on the already scoped query. The batch branch must not apply `from`, `to`, `type`, `cursor`, or the ordinary page limit.
2. Determine the tail **after page one returns**: take currently loaded cards whose numbers are absent from that page and for which `isLiveOrder(order, new Date())` is true. Fetch all chunks with the poll controller’s signal. A failed batch must take the existing refresh-error path rather than reporting a successful refresh.
3. A load-more request can finish during a poll. Merge against the latest state using a functional `setOrders` update, not only the snapshot captured when polling began. Newly loaded cards not included in that poll’s batch remain unchanged until the next poll.
4. Rows missing from a batch response should remain in the loaded list; absence is not proof of deletion. A returned terminal row should replace its live predecessor and no longer be selected for the next batch.
5. Keep the existing query/sequence/abort checks before committing results. Filter changes and unmounts must cancel the page, summary and batch requests.

### Verification and risks

I did not prepare the requested complete unified diffs or complete test code, and did not run tests. In particular, the concurrent load-more/poll state update and component-test timing need implementation and verification before this plan is used as an apply-ready patch.

Tests should cover batch validation and tenant scoping, first-page overlap, more than 50 live tail cards, terminal transitions, missing rows, batch failure, hidden-tab polling, abort/filter changes, and a load-more response racing a poll. Mocking the scoped client verifies route usage but not the actual middleware-and-proxy security boundary; test that boundary separately.

From `restaurant-frontend/`:

```sh
NODE_OPTIONS=--no-experimental-webstorage npm test
npm run lint
npm run build
```

Other risks: visible-tab polling and network failures do not guarantee a 30-second update; batch responses are not a transactional snapshot across chunks; and the proposed date-aware helper stops refreshing a live-status card once it is no longer on the current London day.


---

## Section e3

Assumption: the cue work adds `_lib/is-live-order.ts` with the supplied `isLiveOrder(order, now)` signature.

```diff
--- a/app/api/rest-admin/orders/route.ts
+++ b/app/api/rest-admin/orders/route.ts
@@ -16,6 +16,16 @@
     const sb = getRestAdminSupabaseClient()
     const url = new URL(req.url)
 
+    const batchParams = url.searchParams.getAll('order_numbers')
+    let numbers: string[] | null = null
+    if (batchParams.length) {
+        numbers = batchParams[0].split(',')
+        if (
+            batchParams.length !== 1 || numbers.length > 50 ||
+            numbers.some(number => !/^[A-Z0-9-]+$/.test(number))
+        ) return NextResponse.json({ error: 'invalid_order_numbers' }, { status: 400 })
+    }
+
     const from = url.searchParams.get('from')          // 'YYYY-MM-DD' London-local
     const to = url.searchParams.get('to')              // 'YYYY-MM-DD' London-local
     const type = url.searchParams.get('type') ?? 'all' // 'all'|'delivery'|'takeaway'
@@ -36,6 +46,20 @@
         'total_price,rest_cost,commission_rate,sort_time',
     )
 
+    if (numbers) {
+        const { data, error } = await q.in('order_number', numbers)
+        if (error) {
+            return NextResponse.json(
+                { error: 'query_failed', detail: error.message },
+                { status: 500 },
+            )
+        }
+        const rows = (data ?? []) as unknown as RawOrderRow[]
+        return NextResponse.json({
+            orders: rows.map(({ sort_time: _st, ...rest }) => rest),
+            nextCursor: null,
+        })
+    }
     if (from) q = q.gte('sort_day_local', from)
     if (to)   q = q.lte('sort_day_local', to)
     if (type === 'delivery' || type === 'takeaway') q = q.eq('type', type)
--- a/app/rest-admin/orders/_lib/merge.ts
+++ b/app/rest-admin/orders/_lib/merge.ts
@@ -1,17 +1,27 @@
 import { RestAdminOrder } from './types'
 
-/** Merge the polled first page without discarding a user's paginated tail. */
-export function mergeOrders(previous: RestAdminOrder[], incoming: RestAdminOrder[]) {
+/** Merge the first page and refreshed tail without discarding loaded cards. */
+export function mergeOrders(
+  previous: RestAdminOrder[],
+  incoming: RestAdminOrder[],
+  tail: RestAdminOrder[] = [],
+) {
   const existing = new Map(previous.map(order => [order.order_number, order]))
-  const latest = new Map(incoming.map(order => [order.order_number, order]))
-  const added = incoming.filter(order => !existing.has(order.order_number))
-  const changed = incoming.filter(order => {
+  const firstPage = new Map(incoming.map(order => [order.order_number, order]))
+  const latest = new Map(tail.map(order => [order.order_number, order]))
+  // The page-one response wins even if a batch also contains that number.
+  firstPage.forEach((order, number) => latest.set(number, order))
+  const added = Array.from(firstPage.values()).filter(order => !existing.has(order.order_number))
+  const changed = previous.filter(order => {
     const old = existing.get(order.order_number)
-    return old && JSON.stringify({ ...old, items: undefined }) !== JSON.stringify({ ...order, items: undefined })
+    const updated = latest.get(order.order_number)
+    return old && updated &&
+      JSON.stringify({ ...old, items: undefined }) !== JSON.stringify({ ...updated, items: undefined })
   })
   return {
     orders: [...added, ...previous.map(order => latest.get(order.order_number) ?? order)],
     added: added.map(order => order.order_number),
     changed: changed.map(order => order.order_number),
   }
 }
--- a/app/rest-admin/orders/OrdersView.tsx
+++ b/app/rest-admin/orders/OrdersView.tsx
@@ -10,6 +10,7 @@
 import SummaryStrip from './SummaryStrip'
 import TypeFilter, { type OrderTypeFilterValue } from './TypeFilter'
 import { mergeOrders } from './_lib/merge'
+import { isLiveOrder } from './_lib/is-live-order'
 
 const toLocalDate = (date: Date) => date.toLocaleDateString('en-CA', { timeZone: 'Europe/London' })
 
@@ -65,6 +66,24 @@
       ])
       if (!listRes.ok || !summaryRes.ok) throw new Error('Request failed')
       const [list, summary]: [RestAdminOrderListResponse, SummaryKpis] = await Promise.all([listRes.json(), summaryRes.json()])
+      if (controller.signal.aborted || id !== sequence.current || query !== activeQuery.current) return
+      const tail: RestAdminOrderListResponse['orders'] = []
+      if (!replace) {
+        const firstPageNumbers = new Set(list.orders.map(order => order.order_number))
+        const now = new Date()
+        const numbers = ordersRef.current
+          .filter(order => !firstPageNumbers.has(order.order_number) && isLiveOrder(order, now))
+          .map(order => order.order_number)
+        for (let offset = 0; offset < numbers.length; offset += 50) {
+          const params = new URLSearchParams({ order_numbers: numbers.slice(offset, offset + 50).join(',') })
+          const response = await fetch(`/api/rest-admin/orders?${params}`, { signal: controller.signal })
+          if (!response.ok) throw new Error('Request failed')
+          const batch: RestAdminOrderListResponse = await response.json()
+          tail.push(...batch.orders)
+          if (controller.signal.aborted || id !== sequence.current || query !== activeQuery.current) return
+        }
+      }
       if (controller.signal.aborted || id !== sequence.current || query !== activeQuery.current) return
       setKpis(summary)
       setRefreshError('')
@@ -76,13 +95,13 @@
         setLoadedQuery(query)
         setMessage('Orders updated for the selected filters.')
       } else {
-        const merged = mergeOrders(ordersRef.current, list.orders)
+        const merged = mergeOrders(ordersRef.current, list.orders, tail)
         if (merged.added.length || merged.changed.length) {
           const headerBottom = document.querySelector('header')?.getBoundingClientRect().bottom ?? 0
           const visible = Array.from(root.current?.querySelectorAll<HTMLElement>('[data-order]') ?? []).find(element => element.getBoundingClientRect().bottom > headerBottom)
           if (visible && document.body.style.position !== 'fixed') anchor.current = { element: visible, top: visible.getBoundingClientRect().top }
-          setOrders(merged.orders)
           setHighlighted([...merged.added, ...merged.changed])
           setMessage(`${merged.added.length ? `${merged.added.length} new ${merged.added.length === 1 ? 'order' : 'orders'}. ` : ''}${merged.changed.length ? `${merged.changed.length} ${merged.changed.length === 1 ? 'order' : 'orders'} updated.` : ''}`)
         }
+        setOrders(previous => mergeOrders(previous, list.orders, tail).orders)
       }
     } catch {
       if (controller.signal.aborted || id !== sequence.current || query !== activeQuery.current) return
--- /dev/null
+++ b/app/rest-admin/orders/_lib/merge.test.ts
@@ -0,0 +1,77 @@
+import { describe, expect, it } from 'vitest'
+import { mergeOrders } from './merge'
+import type { RestAdminOrder } from './types'
+
+function order(number: string, status: RestAdminOrder['status'] = 'assigned'): RestAdminOrder {
+  return {
+    order_number: number,
+    rest_ref: 'STRK',
+    type: 'delivery',
+    status,
+    rest_confirmation_code: 1234,
+    pickup_time: null,
+    created_at: '2026-01-01T12:00:00Z',
+    customer_name: number,
+    total_price: 10,
+    rest_cost: 8,
+    commission_rate: 0.2,
+  }
+}
+
+describe('mergeOrders', () => {
+  it('prepends first-page additions and refreshes loaded tail in place', () => {
+    const a = order('A')
+    const b = order('B')
+    const c = order('C')
+    const refreshed = order('C', 'completed')
+    const result = mergeOrders([a, b, c], [order('NEW'), a], [refreshed])
+
+    expect(result.orders).toEqual([order('NEW'), a, b, refreshed])
+    expect(result.added).toEqual(['NEW'])
+    expect(result.changed).toEqual(['C'])
+  })
+
+  it('gives page one precedence over overlapping tail rows', () => {
+    const original = order('A')
+    const page = order('A', 'declined')
+    const tail = order('A', 'completed')
+    const result = mergeOrders([original], [page], [tail])
+
+    expect(result.orders).toEqual([page])
+    expect(result.changed).toEqual(['A'])
+    expect(result.added).toEqual([])
+  })
+
+  it('retains missing rows and ignores tail rows that were not loaded', () => {
+    const a = order('A')
+    const b = order('B')
+    const result = mergeOrders([a, b], [a], [order('OTHER', 'completed')])
+
+    expect(result.orders).toEqual([a, b])
+    expect(result.added).toEqual([])
+    expect(result.changed).toEqual([])
+  })
+
+  it('deduplicates page-one additions and counts changed rows only once', () => {
+    const old = order('A')
+    const updated = order('A', 'completed')
+    const added = order('NEW')
+    const result = mergeOrders([old], [added, added, updated], [updated, updated])
+
+    expect(result.orders).toEqual([added, updated])
+    expect(result.added).toEqual(['NEW'])
+    expect(result.changed).toEqual(['A'])
+  })
+
+  it('ignores item-only differences when determining highlights', () => {
+    const old = order('A')
+    const withItems = {
+      ...old,
+      items: [{ product_name: 'Tea', quantity: 1, price: 2, modifications: null }],
+    }
+    const result = mergeOrders([old], [], [withItems])
+
+    expect(result.orders).toEqual([withItems])
+    expect(result.changed).toEqual([])
+  })
+})
--- /dev/null
+++ b/app/api/rest-admin/orders/route.test.ts
@@ -0,0 +1,98 @@
+import { beforeEach, describe, expect, it, vi } from 'vitest'
+import { NextRequest } from 'next/server'
+import { GET } from './route'
+import { getRestAdminSupabaseClient } from '@/lib/rest-admin-session'
+
+vi.mock('@/lib/rest-admin-session', () => ({
+  getRestAdminSupabaseClient: vi.fn(),
+}))
+
+const mockedClient = vi.mocked(getRestAdminSupabaseClient)
+
+function request(query: string) {
+  return new NextRequest(`http://localhost/api/rest-admin/orders?${query}`)
+}
+
+describe('GET order_numbers batches', () => {
+  const inQuery = vi.fn()
+  const select = vi.fn()
+  const from = vi.fn()
+
+  beforeEach(() => {
+    inQuery.mockReset()
+    select.mockReset()
+    from.mockReset()
+    select.mockReturnValue({ in: inQuery })
+    from.mockReturnValue({ select })
+    mockedClient.mockReset()
+    mockedClient.mockReturnValue({ from } as unknown as ReturnType<typeof getRestAdminSupabaseClient>)
+  })
+
+  it.each([
+    ['empty value', 'order_numbers='],
+    ['empty first entry', 'order_numbers=%2CA'],
+    ['empty last entry', 'order_numbers=A%2C'],
+    ['empty middle entry', 'order_numbers=A%2C%2CB'],
+    ['lowercase', 'order_numbers=abc'],
+    ['whitespace', 'order_numbers=A%20B'],
+    ['invalid punctuation', 'order_numbers=A.B'],
+    ['repeated keys', 'order_numbers=A&order_numbers=B'],
+    ['more than 50 entries', `order_numbers=${Array.from({ length: 51 }, (_, i) => `A${i}`).join(',')}`],
+  ])('rejects %s with 400', async (_description, query) => {
+    const response = await GET(request(query))
+
+    expect(response.status).toBe(400)
+    expect(await response.json()).toEqual({ error: 'invalid_order_numbers' })
+    expect(from).not.toHaveBeenCalled()
+    expect(inQuery).not.toHaveBeenCalled()
+  })
+
+  it('uses the scoped client and returns all batch rows without page filters or limit', async () => {
+    const numbers = Array.from({ length: 50 }, (_, i) => `STRK-${i}`)
+    const rows = numbers.map(order_number => ({
+      order_number,
+      rest_ref: 'STRK',
+      sort_time: '2026-01-01T12:00:00Z',
+    }))
+    inQuery.mockResolvedValue({ data: rows, error: null })
+    const params = new URLSearchParams({
+      order_numbers: numbers.join(','),
+      from: '2020-01-01',
+      to: '2020-01-02',
+      type: 'takeaway',
+      cursor: 'ignored',
+      limit: '1',
+    })
+
+    const response = await GET(request(params.toString()))
+    const body = await response.json()
+
+    expect(response.status).toBe(200)
+    expect(mockedClient).toHaveBeenCalledOnce()
+    expect(from).toHaveBeenCalledExactlyOnceWith('v_admin_orders')
+    expect(select).toHaveBeenCalledOnce()
+    expect(inQuery).toHaveBeenCalledExactlyOnceWith('order_number', numbers)
+    expect(body.nextCursor).toBeNull()
+    expect(body.orders).toHaveLength(50)
+    expect(body.orders).toEqual(rows.map(({ sort_time: _sortTime, ...row }) => row))
+  })
+
+  it('returns an empty batch when the scoped query finds no rows', async () => {
+    inQuery.mockResolvedValue({ data: null, error: null })
+
+    const response = await GET(request('order_numbers=STRK-1'))
+
+    expect(response.status).toBe(200)
+    expect(await response.json()).toEqual({ orders: [], nextCursor: null })
+  })
+
+  it('reports a batch query error', async () => {
+    inQuery.mockResolvedValue({ data: null, error: { message: 'database unavailable' } })
+
+    const response = await GET(request('order_numbers=STRK-1'))
+
+    expect(response.status).toBe(500)
+    expect(await response.json()).toEqual({
+      error: 'query_failed',
+      detail: 'database unavailable',
+    })
+  })
+})
```
