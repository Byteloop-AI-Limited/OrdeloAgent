# From a WhatsApp pin or postcode to the right restaurant list

Implementation proposal · 17 December 2026 · No runtime changes

**Decision.** Resolve the shopping town in the Next.js server that owns the storefront catalogue. Call it through the peer's existing DiscoveryClient, from the same menu action used by buttons and tools. Open the matching town immediately. Keep OrdeloAgent responsible for delivery eligibility, minimum order and checkout. No Google town search, new database table, new model tool or additional OrdeloAgent endpoint is needed for this version.

## 1. What the customer should experience

Keep the welcome. With no useful shopping location, **Open menu** asks “What’s your postcode? You can also share your location or browse towns.” Keep both options. Change the native request to “Share a pin to find your nearest Ordelo town.”

| Customer action | WhatsApp response | First web screen |
|---|---|---|
| Shares a pin near Orpington | “The nearest Ordelo town is Orpington. Browse restaurants there.” **Open menu** | Orpington restaurant cards immediately. A suggested postcode, if available, is editable under delivery controls. |
| Types a postcode alone or “Post code is br66dn” | Normalize to BR6 6DN. If Orpington qualifies, send the same town card. | Same town page. No extra town question or mandatory second postcode entry. |
| Asks “Who delivers to BR6 6DN?” | Use the existing eligibility tool. Answer from actual results. If a menu link is requested, use the same town resolver. | A browse match alone never promises delivery. |
| Chooses **Browse towns** | Send the generic picker immediately. | No location lookup, saved-town redirect or attached hint. |
| Sends a point outside coverage | “We don’t have an Ordelo town within five miles of there. You can still browse all towns.” | Generic town picker, no invented nearest result. |
| Sends an unknown postcode / lookup fails | “I couldn’t find that postcode” / “I couldn’t check nearby towns just now.” Offer another postcode or **Browse towns**. | The fallback works without a location. |

The example postcode and pin are independent inputs. The screenshots show a hint card and a later town question. They do not establish the pin coordinates, the suggested postcode, the URL actually opened or the then-live catalogue. Use controlled fixtures for both reproductions. No customer data was submitted to a geocoder during planning.

## 2. Why the current flow stalls

1. **The pin succeeds at a different task.** The peer asks postcodes.io for one postcode within 300 m. It creates a two-hour hint, clears shopping_town and builds a generic /town link. The screenshot's “Check the suggested postcode…” is the hint success copy. This is consistent with a successful lookup. It does not demonstrate a failed webhook.
2. **The website waits for confirmation.** Only /town reads that hint today. LandingGate prefills a form. Submitting it asks which restaurants can deliver. The backend returns the town of the first deliverable restaurant, which can be null after closing or outside delivery coverage. That is a poor way to decide which menus someone can browse.
3. **The sentence and bare postcode follow different paths.** The peer searches the whole string for a postcode but uses fullmatch on the entire message to set menu intent. A sentence can reach the model with the postcode masked. The model can ask for a town even though the runtime already has the postcode. A bare postcode still ends at the hint-only page.
4. **There are two Open menu controls.** A URL button goes straight to a page. A reply button invokes the graph. Fix both at their common destination builder. Preserve the welcome and its existing decision about whether to show a link.
5. The earlier [conversation accuracy plan](whatsapp-conversation-accuracy.md) deliberately used a hint and web confirmation. Replace its navigation rule for matched locations. Retain confirmation for delivery and support existing links.

## 3. Ownership and the five-mile rule

The storefront already stores Orpington (51.3747, 0.0983) and Salisbury (51.0693, −1.7957) in its town registry. These are configured reference points. A mathematical centroid would require choosing a boundary, which can differ from the area customers mean by a town. Use a reviewed town-centre point for each launch, record its source and review date in onboarding, check it visually against the shopping district, and add inside/outside fixtures. Avoid averaging restaurants, which would move coverage whenever one joins. No Google call per town or customer pin.

- Define a separate MENU_RADIUS_KM = 5 × 1.609344 = **8.04672 km**. Use existing Haversine distance, inclusive and unrounded. Keep the existing 20 km order-finder default unchanged. This measures straight-line proximity to a town, independent of road distance and restaurant pricing.
- For a pin use its original coordinates directly. For a typed full postcode use the existing server-side postcode point. A postcode point approximates an area. Do not infer a town from BR or from a postal locality. Do not convert a pin to a postcode and back for ranking.
- Proposed meaning of “live” for automatic selection is a live ordering storefront with at least one web branch in the town classified as listed by the same rules as the public catalogue. Exclude held-only, unpublished, empty and test-only towns. Do not exclude temporarily closed kitchens. Manual browsing can still show browse-only towns. This is a storefront visibility policy. Verify before release whether operations also require an independent restaurant-mode filter. If so, obtain the authoritative feed before enabling automatic selection, never infer mode from opening hours.
- Filter first, then choose the closest qualifying centre within range. Sort equal distances by slug for stability. Missing or invalid centres fail onboarding tests and are skipped with a configuration alert. An unusable catalogue is unavailable, not proof of no coverage. A named town overrides distance when explicitly chosen. Keep a way to switch towns.
- **Why this server?** It already owns centres, holds, slugs, listing and postcode lookup. The existing browser route enforces same-origin requests and uses 20 km. The agent needs a bounded read-only contract. OrdeloAgent's Google helpers solve address and delivery questions. Moving discovery there now duplicates town data or creates a round trip back to Next.js. Reconsider a backend move if several clients need independent geography and OrdeloAgent becomes the authoritative town registry. Move the data and algorithm together then.

## 4. Proposed wire contract

Add **POST /api/web/menu-town** alongside /api/web/postcode-town. Share the underlying functions. Keep the latter's browser origin check, response and radius intact. Follow the existing read-only discovery pattern in /api/web/eligibility?view=availability. Accept exactly one JSON form.

```json
{"postcode":"BR6 6DN"}
```

```json
{"pin":{"lat":51.3747,"lon":0.0983}}
```

The pin here is the configured centre, not the customer's coordinates. Fix the radius and candidates on the server. Never accept a caller-supplied URL, radius, town override, customer ID or restaurant list.

| HTTP | Response | Meaning |
|---|---|---|
| 200 | `{"status":"matched","town":{"town_slug":"orpington","display_name":"Orpington"}}` | Both values come from the same eligible catalogue row. |
| 200 | `{"status":"outside_coverage"}` | Valid point, healthy catalogue, no eligible centre in range. |
| 200 | `{"status":"unknown_postcode"}` | Valid format but no postcode point. |
| 400 / 413 | `{"error":"invalid_request"}` | Bad shape, invalid postcode, non-finite or out-of-domain coordinates, or oversized body. |
| 503 | `{"error":"unavailable"}` | Disabled mode, broken catalogue, timeout, malformed provider response or dependency failure. |

Use the existing small JSON reader, strict types, both coordinate bounds and the peer's supported GB bounds. Reject nulls, booleans, numeric strings and extra keys. Distinguish a provider 404 from missing coordinates in a successful response. The current postcode helper coerces values with Number and can turn null longitude into zero. Harden it with regression tests for the order finder. Keep live mode checks and isolated fixtures. No cookies, redirects, database writes or order effects. Return only public town data. Apply ingress rate limiting and no-store responses. Do not spoof Origin or share the privileged web key with the peer. If deployment requires private access, use an independently scoped service credential.

Agent calls the configured HTTPS storefront origin with redirects disabled, bounded response size and one six-second overall budget. Validate the discriminated response and CatalogueTown shape. Map transport failures, 429, malformed payloads and unknown statuses to unavailable. Do not synchronously retry. The server derives the town from the same listing helper as the catalogue so a second catalogue fetch is unnecessary for a fresh match.

## 5. Implementation sequence and code map

Paths are relative to the named checkout. Line numbers describe the inspected working trees, based on OrdeloAgent e7af537, restaurant-agents 2dd7c45 and restaurant-frontend 262473c. New paths are proposals.

### A. restaurant-frontend — implement and test discovery first

| File and anchor | Work |
|---|---|
| `config/restaurants.ts:71–72,304–343` | Keep TOWNS, getAllTowns and centre as the single source. Require a finite, reviewed centre for each selectable town. |
| `app/api/web/catalogue/route.ts:9–25`, `lib/web/hold.ts:94` | Extract shared web listing projection including restaurantHold and listing_state. Use it in both routes. Preserve catalogue JSON. No preview-cookie override for the agent. |
| `lib/web/towns.ts:8–29` | Reuse distanceKm and nearestTown with the explicit menu limit and stable candidate order. Preserve MAX_TOWN_KM. |
| `lib/web/postcode.ts`, `lib/web/postcode-location.ts:10–26` | Reuse normalisePostcode and locatePostcode. Reject malformed provider coordinates and separate missing results from errors. Keep fixture prefix heuristics out of live traffic. |
| `app/api/web/postcode-town/route.ts:14–36`, `lib/web/origin.ts:6–15`, `app/api/web/eligibility/route.ts:47–73` | Reference implementations for location lookup, browser-only origin checks and bounded read-only server calls. Leave existing clients compatible. |
| New `lib/web/menu-town.ts` and `app/api/web/menu-town/route.ts` | Pure matching function over eligible towns, thin POST handler, postcode lookup only when needed, no Google or pricing calls. Add adjacent unit and route tests. |

### B. restaurant-frontend — make the direct town page useful

| File and anchor | Work |
|---|---|
| `app/(web)/town/page.tsx:17–21`, `components/ordelo/LandingGate.tsx:15–45` | Keep generic Browse towns and old hint-only links functional. Reuse readPostcodeHint. Do not auto-submit the old form. |
| `app/(web)/town/[town]/page.tsx:29–60,86,122` | Accept an optional hint only with via=wa. Read it server-side with a bounded fallback. The path selects the town even if the hint is expired. Show town cards without an interstitial. |
| `components/ordelo/TownControls.tsx`, `components/ordelo/PostcodeForm.tsx:11–32,52–70` | Pass initialPostcode into the existing form. Show a compact “Check delivery” action with editable suggestion, no automatic modal. Collection remains available. Only explicit submission updates location through the existing eligibility route. |
| `lib/web/server-context.ts`, `app/api/web/eligibility/route.ts:72–79` | For a new suggestion conflicting with existing delivery context, suppress stale eligibility badges, district and ranking until confirmed. Do not overwrite cookies on GET. Preserve basket and mode. Show a clear change-location action. On confirmation refresh results, even if every kitchen is closed. |
| `components/ordelo/EntryCapture.tsx:13–34`, `app/api/web/entry/route.ts`, `app/api/web/checkout-sessions/route.ts:65–81` | Preserve via, hint and basket when removing entry. Verify the entry notice and checkout claim still work. Clear a used hint after confirmation/dismissal without racing entry capture. Never forward hint into restaurant links. |

Do not redirect through a restaurant page. The destination is a town listing. No automatic order, profile update, delivery selection or subscription on opening. Treat an opaque hint as a bearer link, keep the full postcode out of card copy and URLs, and avoid exposing it in the page outside the existing editable confirmation control.

### C. restaurant-agents — peer only

All paths below are under `apps/ordelo_agg/src/ordelo_wa_agent/`. Preserve peer isolation. No changes to shared restaurant graphs, other apps or worker setup.

| File and anchor | Work |
|---|---|
| `inbound.py:66–79`, `graph.py:1241–1287,1302–1319`, `menu_navigation.py:16–17` | Keep inbound deduplication, message-bound callbacks, ten-minute pending request, consumed/expired checks, active order refusal and priority of privacy, token, consent and support paths. Never start lookup before those guards. |
| `graph.py:151,940–957,1067` | Keep extraction separate from intent. Recognize a single bare postcode or anchored location-only phrases such as “my postcode is …”, “post code is …”, “postcode: …” and “show menus near …”, allowing spaces, case and punctuation. Do not replace fullmatch with a global search trigger. Multiple postcodes need clarification. Mixed questions stay on the appropriate tool path. |
| `discovery.py:28–35,48–93,128–153,209–232` | Add typed DiscoveryClient.resolve_menu_town using existing origin validation and bounded reader. Keep eligibility separate. For later “what’s open here?” use a validated current shopping town if no new town was given. Do not use a town as a delivery postcode. |
| `graph.py:604–655,734–739,799–840,1266–1287` | Centralize matching in ConversationActions.menu, shared by welcome, menu tool and direct actions. Pass the original pin through RunContext. Resolve once per turn. First-turn welcome must retain the location and send only one card. Prevent model-supplied text from claiming a different town. |
| `location.py:16–31` | Keep postcode_for only for optional pin prefill or explicit eligibility. Run it concurrently with pin matching under the same time budget, with a short best-effort deadline. A missing postcode must never suppress a good pin match. Do not send coordinates to a second provider for ranking. |
| `links.py:16–80`, `storefront.py:35–37,102–103`, `messages.py:20–24`, `menu_card.py:29–44` | Give town precedence over hint for destination and copy. Use shopping_link with the validated slug. Append the existing opaque hint when available and preserve with_entry. A hint-write failure still gives the town URL. Entry failure follows existing plain-link behavior. Update location request and error copy. |
| `hold.py:12–59` | Hold bypasses normal navigation. Exercise the ordinary peer path in fixtures and verify the effective hold before a live canary. Do not change hold configuration for this feature. |

**State transitions.** Treat the chosen town and optional hint as a pair in the existing shopping_town and shopping_hint fields. On match, replace both atomically. Store only slug and opaque token/expiry, never pin coordinates. Create the hint only after successful town resolution. On an explicit town change clear the old hint. On a new unresolved location clear stale targeting and suppress saved-town fallback for that attempt. On plain Open menu revalidate the stored town, attach only an unexpired paired hint, and keep the town after hint expiry. Handle legacy hint-only state with the existing generic prefill until expiry. Browse towns always bypasses location. Keep inferred towns session-scoped and do not overwrite the saved profile. Invalidate a pending pin when a typed replacement wins. Verify a late pin cannot reverse that decision.

For support and discovery questions keep model input masked. The existing checkpoint may contain original inbound text. Do not introduce new raw postcode fields in checkpoints, traces or tool outputs. Review existing retention separately before changing transcript semantics. Avoid logging provider request URLs, request bodies, entry or hint tokens. Use outcome, source, elapsed time, and optionally public town slug for diagnostics.

### D. OrdeloAgent — retain these authorities

| File and anchor | Contract to preserve |
|---|---|
| `utils_common/maps_service/address_resolver.py:111,156,371,423` | Address lookup and driving routes remain separate from straight-line menu discovery. |
| `utils_common/web_ordering/availability.py:264–333,382–473`, `utils_common/web_ordering/common.py:10–18` | Existing Google geocoding, restaurant availability and pricing. First deliverable town depends on order and opening status. Never use that value as the initial browse decision. |
| `watomation/routers/web_hooks.py:35–67,230–233`, `utils_common/ordelo_wa/hint.py`, `ordelo_datamodels/ordering/ordelo_wa_hint.sql` | Preserve authenticated eligibility and expiring hint read. No new RPC, API key distribution or SQL migration. |
| `docs/ordelo-wa-operations.md:282`, `plans/ordelo-wa-conversation/whatsapp-conversation-accuracy.md:47–52` | At implementation, update the operating guide and acceptance criteria for town-first navigation, optional prefill, covered vs deliverable and failure copy. Update matching peer and frontend guides. |

## 6. Proof and rollout

1. **Matcher and contract.** Add tests for 0, 4.999, 5.000 and 5.001 miles, two close towns in reverse insertion order, missing centre, nearby held town with another eligible town, all held, after hours, invalid point, unknown postcode, provider timeout, bad JSON, null longitude, oversized input and disabled mode. Check the pin branch makes zero forward geocoder calls. Keep the 20 km order finder and browser origin tests green.
2. **Agent replay.** Extend apps/ordelo_agg/tests/test_menu_navigation.py (especially the generic URL assertion around line 180), test_location.py, test_discovery.py and test_conversation.py. Run the exact screenshot sentence after the prior hint card as well as after the initial question. Assert one direct town URL with via=wa, optional hint and entry, matching copy, no extra model or order lookup on an ordinary location answer, no repeated town question. Test first message, pin without nearby postcode, explicit town, retry, stale callback, duplicate delivery, swapped location, old checkpoint, expired hint, active order, STOP, redemption, eligibility and order-support questions.
3. **Storefront integration.** Add town-page and TownControls tests with valid, missing and expired hints, mismatched saved district, collection mode and previous basket. Exercise EntryCapture and checkout claim tests. Use fixture Playwright to open the exact generated URL on mobile, see Orpington cards before any submission, edit the postcode, check delivery and verify entry survives. Repeat with Salisbury, all closed, a non-deliverable address and Browse towns. Fixtures that map every BR prefix to Orpington are insufficient for distance tests. Feed explicit points to the pure matcher.
4. **Release in order.** Ship compatible storefront API and town-page support first. Probe the deployed contract with controlled test inputs. Then ship the peer. Confirm configured storefront base, web mode and hold state. With explicit authorization, canary on a test WhatsApp account using a known nearby postcode and a separately verified pin. Inspect the actual URL and first screen, then verify delivery confirmation. Do not change shared routing or send live messages as part of an offline run.
5. **Monitor and roll back.** Count matched, outside, unknown, unavailable, hint failures and subsequent repeated location prompts by input type. Alert on a spike relative to the canary baseline. Roll back the peer first if navigation or attribution regresses. Leave the compatible storefront in place for issued links. No data migration to reverse.

**Baseline checked during planning.** The current storefront's lib/web/towns.test.ts and app/api/web/postcode-town/route.test.ts passed 11 tests with NODE_OPTIONS=--no-experimental-webstorage on Node 26.3.0 to avoid a localStorage teardown failure. These cover existing behavior only. The five-mile policy and end-to-end journey remain to be implemented and verified.
