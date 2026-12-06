# Storefront paths for the WhatsApp aggregator (research)

Planning note only. Source read on 2026-12-05 from `restaurant-frontend` (Next 14 app router, `app/(web)/`) and `OrdeloAgent/utils_common/web_ordering/`. No live calls made.

## 1. Key findings

1. **The postcode can't go in a URL.** The postcode is saved only by `POST /api/web/eligibility`, which sets the signed HttpOnly cookie `ordelo_loc` and the cookie `ordelo_mode` ([eligibility/route.ts:44-61](/Users/basavaraj/bloop/restaurant-frontend/app/api/web/eligibility/route.ts:44)). `PostcodeForm` says so outright: "the postcode never goes in a URL" ([PostcodeForm.tsx:9](/Users/basavaraj/bloop/restaurant-frontend/components/ordelo/PostcodeForm.tsx:9)). `POST /api/web/postcode-town` is POST for the same privacy reason, and it returns only `town_slug` without setting a cookie ([postcode-town/route.ts:14-33](/Users/basavaraj/bloop/restaurant-frontend/app/api/web/postcode-town/route.ts:14)). Nothing reads `?postcode=` or `?mode=`.
2. **You can't deep-link into checkout.** `/checkout` needs the signed cookie `ordelo_co`. Without it the page shows "Your checkout has expired" ([checkout/page.tsx:19-34](/Users/basavaraj/bloop/restaurant-frontend/app/(web)/checkout/page.tsx:19)). `ordelo_co` is created only by `POST /api/web/checkout-sessions` from the storefront, which checks the origin with `assertWebOrigin` ([checkout-sessions/route.ts:27-88](/Users/basavaraj/bloop/restaurant-frontend/app/api/web/checkout-sessions/route.ts:27)). Delivery checkout also needs `ordelo_loc`, or it returns `422 needs_postcode` (line 49).
3. **The mode defaults to delivery.** `readMode` returns `'collection'` only for that exact value and `'delivery'` for anything else ([cookies.ts:110](/Users/basavaraj/bloop/restaurant-frontend/lib/web/cookies.ts:110)). Collection is set by `POST /api/web/mode` ([LandingGate.tsx:28](/Users/basavaraj/bloop/restaurant-frontend/components/ordelo/LandingGate.tsx:28)).
4. **An order page needs an access cookie.** `/town/{town}/orders/{N}` shows full detail only with that order's access cookie, or status only with a lookup session. Otherwise it shows "Check your order". The order number on its own grants nothing ([orders/[orderNumber]/page.tsx:14-34](/Users/basavaraj/bloop/restaurant-frontend/app/(web)/town/[town]/orders/[orderNumber]/page.tsx:14)). The link to share is the secret link `/o/{token}`: it sets the access cookie and sends a 303 to the clean `page_path` ([o/[token]/route.ts:17-31](/Users/basavaraj/bloop/restaurant-frontend/app/(web)/o/[token]/route.ts:17)).
5. **The backend builds `page_path` as `/town/{town}/orders/{order_number}`** in four places: [web_checkout.py:550](../../utils_common/web_ordering/web_checkout.py:550), [customer_order_view.py:218](../../utils_common/web_ordering/customer_order_view.py:218), [order_lookup.py:76](../../utils_common/web_ordering/order_lookup.py:76) and [web_hooks.py:205](../../watomation/routers/web_hooks.py:205). The town comes from the backend registry [common.py:11-16](../../utils_common/web_ordering/common.py:11), which must stay in step with the frontend `towns[0]`.
6. **All of these paths depend on a build flag.** If `NEXT_PUBLIC_WEB_ORDERING_MODE` is not `fixtures` or `live`, every web route returns 404 ([lib/web/mode.ts:11-19](/Users/basavaraj/bloop/restaurant-frontend/lib/web/mode.ts:11)). The flag is inlined at build time.
7. Town availability depends on runtime WEB_HOLD. The configured launch date controls copy for a held town. Production hold state was not checked. See [hold.ts](/Users/basavaraj/bloop/restaurant-frontend/lib/web/hold.ts).

**What this means for the aggregator:** WhatsApp can link only to the town, restaurant, dish, short-link, secret order-link and find-order pages. The customer has to type the postcode, and start checkout, in the browser. If the agent needs a town from a postcode, it should pick one server-side, by the same rule as `nearestTown(point, towns)` ([lib/web/towns.ts](/Users/basavaraj/bloop/restaurant-frontend/lib/web/towns.ts)), and then send `/town/{slug}`.

## 2. Town and restaurant data (current)

| Town slug | Restaurant slugs (id = slug; no `slug` override in config) | Backend REST_REF |
|---|---|---|
| `salisbury` | `elas`, `sfcs` | ELAS, SFCS |
| `orpington` | `bnat`, `crms`, `strk`, `crdo` | BNAT, CRMS, STRK, CRDO |

Sources: `towns:` / `webOrderingEnabled: true` entries in [config/restaurants.ts:156-285](/Users/basavaraj/bloop/restaurant-frontend/config/restaurants.ts:156); `getWebRestaurants` [:340](/Users/basavaraj/bloop/restaurant-frontend/config/restaurants.ts:340); `getPrimaryRestaurantPath` = `/town/{towns[0]}/{slug}` [:364](/Users/basavaraj/bloop/restaurant-frontend/config/restaurants.ts:364). The REST_REF is `(orderApiName ?? id).toUpperCase()`. `chks` and `wren` are not web-listed.

## 3. URL input matrix

| URL | Inputs honoured | Cookies read | Outcome | Source |
|---|---|---|---|---|
| `/town` | none | — | Landing page with the postcode gate (POST eligibility → `/town/{town_slug}`), or "collect" (POST mode → `/town/{slug}`) | [town/page.tsx](/Users/basavaraj/bloop/restaurant-frontend/app/(web)/town/page.tsx), [LandingGate.tsx:14-30](/Users/basavaraj/bloop/restaurant-frontend/components/ordelo/LandingGate.tsx:14) |
| `/town/{town}` | `town` (case-insensitive via `getTown`) | `ordelo_loc`, `ordelo_mode`, preview | Unknown town → "We're not in that town yet" plus a list of towns (HTTP 200, not 404). Known town with no restaurants → 404. Cards show eligibility for the saved postcode. | [town/[town]/page.tsx:27-59](/Users/basavaraj/bloop/restaurant-frontend/app/(web)/town/[town]/page.tsx:27), [restaurants.ts:321](/Users/basavaraj/bloop/restaurant-frontend/config/restaurants.ts:321) |
| `/town/{town}/{rest}` | `town`, `rest`, `?dish=<id>` only | `ordelo_loc`, `ordelo_mode`, preview | Unknown town or rest → 404. Old slug → 308 to the current slug. Rest not in that town → 308 to its primary path. Hold → strip shown, checkout off. | [town/[town]/[rest]/page.tsx:22-31,61](/Users/basavaraj/bloop/restaurant-frontend/app/(web)/town/[town]/[rest]/page.tsx:22) |
| `/r/{rest}` | `rest` | — | 308 to `/town/{primary}/{slug}`, or plain-text 404 (noindex) | [r/[rest]/route.ts](/Users/basavaraj/bloop/restaurant-frontend/app/(web)/r/[rest]/route.ts) |
| `/checkout` | `?resume=1`, `?order=<N>` (only with a matching `ordelo_co.idem` and the access cookie) | `ordelo_co` (required), `ordelo_loc`, access, preview | No `ordelo_co` or expired → "checkout has expired" with a link to `/town`. Hold → back to the menu. Foreign `order` → "isn't part of your current checkout". | [checkout/page.tsx](/Users/basavaraj/bloop/restaurant-frontend/app/(web)/checkout/page.tsx) |
| `/checkout/return`, `/checkout/fixture-pay` | payment return params | `ordelo_co` | Post-payment pages; not for agents to link to | [checkout/return](/Users/basavaraj/bloop/restaurant-frontend/app/(web)/checkout/return/page.tsx) |
| `/town/{town}/orders/{N}` | `N` (uppercased) | the order's access cookie or lookup session | No access → "Check your order" with a link to `/orders/find`. Wrong town in the path → redirect to `view.page_path`. | [orders/[orderNumber]/page.tsx:18-38](/Users/basavaraj/bloop/restaurant-frontend/app/(web)/town/[town]/orders/[orderNumber]/page.tsx:18) |
| `/o/{token}` | `token` (URL-decoded) | — | Valid → sets the access cookie, then 303 to `page_path`. Invalid → 303 to `/orders/find?link=invalid`. `no-store`, `no-referrer`, `noindex`. | [o/[token]/route.ts](/Users/basavaraj/bloop/restaurant-frontend/app/(web)/o/[token]/route.ts) |
| `/orders/find` | `?link=invalid` (alert banner) | the browser's order cookies, `ordelo_loc` | Recent orders on this browser, plus a postcode lookup form | [orders/find/page.tsx](/Users/basavaraj/bloop/restaurant-frontend/app/(web)/orders/find/page.tsx) |
| `/preview` | `?token=…&next=/same-site/path`, `?exit=1` | — | Sets or clears the hold-preview cookie. `next` must be a same-site path, otherwise `/town`. | [preview/route.ts](/Users/basavaraj/bloop/restaurant-frontend/app/(web)/preview/route.ts) |
| any of the above with `?postcode=` / `?mode=` | **ignored** | — | Treat as no input | findings 1 and 3 |

## 4. Verification cases (for the implementation plan; run against fixtures mode or the local tunnel)

1. **Link builder:** for each REST_REF in section 2, the agent's restaurant link equals `/town/{towns[0]}/{id}`. Assert against `getPrimaryRestaurantPath` or a copied fixture, and fail on drift with `common.py` `RESTAURANTS[ref]['town']`.
2. **Town link:** `/town/salisbury` and `/town/ORPINGTON` render the town page. `/town/london` renders "not in that town yet" (status 200, so a link checker must assert on content, not status).
3. **Cross-town rest:** `/town/salisbury/strk` returns 308 to `/town/orpington/strk`. `/town/salisbury/nope` returns 404.
4. **Short link:** `/r/crms` returns 308 to `/town/orpington/crms`. `/r/chks` returns 404 because it is not web-listed.
5. **Dish deep link:** `/town/orpington/strk?dish=<menu id>` opens the dish. An unknown dish id should degrade to the menu; check `OrdeloMenuContainer`.
6. **Postcode not in the URL:** `/town/orpington?postcode=BR6+0JA` behaves exactly like `/town/orpington` and sets no `ordelo_loc`. The agent must not generate such URLs, and a unit test should reject any generated URL that contains a postcode.
7. **Postcode → town (server-side):** an Orpington postcode maps to `orpington`, a Salisbury postcode (e.g. SP1) to `salisbury`, and a far postcode to `null` (the agent then offers the towns list). This mirrors the `postcode-town` and `nearestTown` contract.
8. **Checkout cold link:** a cold GET of `/checkout` shows "Your checkout has expired". The agent must never send `/checkout` links.
9. **Order link:** the agent sends `/o/{token}`, never the bare `/town/{t}/orders/{N}`. A cold GET of the bare path shows "Check your order". An invalid token returns 303 to `/orders/find?link=invalid`.
10. Exercise held and released towns under explicit fixture configuration. Verify browsing, checkout and existing order access separately.
11. **Mode off:** with `NEXT_PUBLIC_WEB_ORDERING_MODE` unset, every path above returns 404. The aggregator should check that the mode is enabled (or keep a config flag) before sending links.

## 5. Open questions for the planner

- Should the aggregator read the base URL (tunnel or prod host) from `ordelo_config`, as the local-testing runbook does with app URLs, or from settings?
- The town list is duplicated in three places: the frontend `config/restaurants.ts`, the backend `common.py` `RESTAURANTS`, and whatever the agent uses. Pick one source, or add a drift test.
- Does the agent need to pre-fill the postcode? If so, it needs a new signed-handoff route in the frontend, much like `/o/{token}`. Today none exists.
