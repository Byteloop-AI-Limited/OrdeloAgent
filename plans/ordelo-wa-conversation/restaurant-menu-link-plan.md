# Restaurant menu link: Open menu goes straight to the named restaurant

Status: **deferred** (owner, 15 December 2026): not being implemented now; tracked in `docs/to-do.md`. Owner decisions taken in a grilling session the same day.
Repos: `restaurant-agents` (peer `apps/ordelo_agg`), `restaurant-frontend` (storefront). No SQL change in `OrdeloAgent`.
Branch: `feature/wa-support` in both repos (the only branch the owner tracks). No worktrees unless the owner asks.

## 0. Prerequisite (owner approval needed)

This plan builds on three changes that were **uncommitted** when it was written (15 December 2026):

- the loose restaurant-name matcher, `Discovery._match_restaurant` in `discovery.py`
- the `restaurants_in_town` fallback prompt text in `graph.py`, with its tests in `test_discovery.py`
- storefront `nicknames` in `config/restaurants.ts` and `app/api/web/catalogue/route.ts`, plus the new `route.test.ts`

Line numbers below are from that working tree. Before any worker starts, commit those changes on `feature/wa-support`
in both repos with the owner's approval. Each worker diff must then contain only this plan's changes.

## 1. Goal

When a WhatsApp customer explicitly asks to order from one named restaurant ("I want to order from Chai Place",
"send me the Strikers menu"), the **Open menu** card opens that restaurant's storefront page instead of the town page:

```
today:  https://restaurant-test.ordelo.app/town/orpington?via=wa&entry=<token>
target: https://restaurant-test.ordelo.app/town/orpington/chai?via=wa&entry=<token>
```

`via=wa` (sales attribution) and `entry=<token>` (links the resulting order to this chat) must survive every hop until
`EntryCapture` stores the entry cookie.

## 2. Owner decisions (do not re-litigate)

| # | Decision |
|---|---|
| D1 | **Trigger:** only an explicit ask to order from / see the menu of one named restaurant. An hours question or other mention keeps the town link. Amends ADR-0029 ("The website owns restaurant choice"). |
| D2 | **Resolution:** the model passes the name as the customer said it: `send_menu_link(restaurant="Chai Place")`. The app resolves it with the same loose matcher as `opening_hours` (`Discovery._match_restaurant`). Unknown or ambiguous: fall back to the normal town link, never a guess. The app, not the model, builds the URL from the catalogue's `town_slug` and `restaurant_slug`. |
| D3 | **Town clash:** the restaurant's own town wins. The chat's `shopping_town` becomes that town and `shopping_hint` is cleared, so a later plain Open menu opens the same town. If the restaurant is listed in several towns, prefer the chat's current shopping town when it is one of them, else the first catalogue listing. |
| D4 | **Closed restaurant:** still send the restaurant link. The card body says it is closed now and when it next opens (from `opening_hours`). |
| D5 | **Entry:** fix the storefront so every `via=wa` redirect on the restaurant page keeps `entry`. Add a regression test for landing directly on a restaurant page. |
| D6 | Entry stays bound to the chat only. No restaurant column, no SQL change. |
| D7 | Not sticky: the restaurant is used for this one card only. A later Open menu reply button opens the town. The CTA button text stays "Open menu"; the body line names the restaurant. |
| D8 | While an order is in progress, no menu link of any kind (unchanged; `ConversationActions.menu` seam 2). |
| D9 | Deploy order: storefront first, then peer. Until the storefront fix is live, a restaurant link loses `entry`. |

## 3. Root-cause fact behind D5 (verified)

`restaurant-frontend/app/(web)/town/[town]/[rest]/page.tsx`:

- line 31-35: old slug (`found.redirectTo`) → `redirect(sourceLink(path + dish, true, basket))`, which drops `entry`.
- line 36-42: wrong town → `redirect(sourceLink(primary + dish, true, basket))`, which drops `entry`.
- line 45: `via=wa` without `basket` → `redirect(sourceLink(..., true, randomBytes(16).toString('hex')))`, which drops `entry`.

A fresh peer link never has `basket`, so line 45 always fires and `entry` is lost before `EntryCapture`
(`components/ordelo/EntryCapture.tsx:13-31`, mounted in `app/(web)/layout.tsx:38`) runs. The town page
(`app/(web)/town/[town]/page.tsx:29-30`) does not redirect, which is why today's town links work.

## 4. Code map

### 4.1 Storefront (`/Users/basavaraj/bloop/restaurant-frontend`), ship first

| File | Change | Call sites to update |
|---|---|---|
| `lib/web/checkout-source.ts:6` `sourceLink(path, viaWhatsApp, basket?)` | Add an optional 4th argument `entry?: string`. Append `&entry=<entry>` only when `viaWhatsApp` and `entry` matches `/^[A-Za-z0-9_-]{43}$/` (the same shape `EntryCapture` accepts); otherwise ignore it. Keep the existing 3-argument behaviour byte-for-byte. | `app/(web)/town/page.tsx`, `app/(web)/town/[town]/page.tsx:30`, `app/(web)/checkout/page.tsx`: unchanged (no entry there). |
| `app/(web)/town/[town]/[rest]/page.tsx:24` | Add `entry?: string` to the `searchParams` type. Pass `searchParams.entry` as the 4th argument in all three WA redirects (lines 33, 39, 45). Non-WA `permanentRedirect` paths are unchanged. | n/a |
| `lib/web/checkout-source.test.ts` | Cases: entry appended with via+basket; malformed entry dropped; no via → path unchanged; 3-argument calls unchanged. | |
| `app/(web)/town/[town]/[rest]/page.test.tsx` (new) | Mock `next/navigation` `redirect`/`permanentRedirect`/`notFound` to throw a captured URL. Cases: (a) `via=wa&entry=T` without basket redirects to `...?via=wa&basket=<32 hex>&entry=T`; (b) old slug with via+entry keeps entry; (c) wrong town with via+entry keeps entry; (d) no via → permanent redirect without entry. No existing test mocks `next/navigation` `redirect` against a server page (checked 15 December 2026), so W1 builds this mock from scratch with `vi.mock('next/navigation', ...)`. Also mock `@/lib/web/server-context` (`eligibilityFor`, `readHold`, `readWebContext`) and `@/lib/storefront/getStorefront`, or assert only on the redirect throw that happens before they run. | |

Notes: `EntryCapture` already strips `entry` from the URL after capture with `router.replace`, so the token does not linger.
Do not move capture into middleware (rejected option).

### 4.2 Peer (`/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent`), ship second

Design (codebase-design vocabulary): keep the seam where it is. `ConversationActions.menu` stays the one module every menu
path goes through. `OrderingLinks.build` stays the one module that turns a destination into an attributed URL. The
restaurant becomes one more destination kind behind those two interfaces, so the model's tool, the welcome path and the
first-turn rewrite all gain the feature with no separate URL code.

| File:line | Change |
|---|---|
| `discovery.py` (new public method next to `shopping_town`, line 74) | `async def shopping_restaurant(self, value: str, prefer_town: str \| None = None) -> tuple[CatalogueBranch, CatalogueTown] \| None`. Load the catalogue (`_catalogue`) and run `_match_restaurant(catalogue.restaurants, value, catalogue.towns)` (line 102). The matches must be one restaurant: their `(rest_ref, menu_id)` pairs must all be the same, otherwise return `None`. **Order matters:** do not reuse `_lookup`'s dict dedupe (line 160-166), because it keeps the *last* listing and would drop the town preference. Instead take the first match whose `town_slug == prefer_town`, else the first match in catalogue order. Return that branch together with its `CatalogueTown` from `catalogue.towns`, so `menu()` does not read the catalogue again. Unknown or ambiguous names return `None` and never raise; network errors propagate, and the caller catches them. |
| `storefront.py:35` `shopping_link(base, town)` | Add `restaurant: str \| None = None`. With both town and restaurant: `/town/<town>/<restaurant>?via=wa` (both `quote(..., safe='')`). Restaurant without town is a programming error: ignore restaurant. `Storefront.link(town, restaurant=None)` (line 102) passes it through. Update the module docstring. |
| `links.py:15` `OrderingLink` | `destination` gains `"restaurant"`; new field `restaurant: CatalogueBranch \| None = None`. `menu_line()` returns `messages.MENU_RESTAURANT.format(restaurant=..., town=...)` for it. |
| `links.py:34` `OrderingLinks.build` | New keyword `restaurant: CatalogueBranch \| None = None`. When set, destination is `"restaurant"`, URL is `storefront.link(restaurant.town_slug, restaurant.restaurant_slug)`, and the `hint` argument is ignored. Entry stays `with_entry(url, sender)` (line 67) unchanged. |
| `messages.py:20` | Add `MENU_RESTAURANT = "Open the {restaurant} menu ({town})."` and `MENU_RESTAURANT_CLOSED = "{restaurant} is closed right now. {next_open}"`. Have the owner review the wording before release. |
| `graph.py:521` `ConversationActions.town` | Add a sibling `async def restaurant(self, value, prefer_town)` wrapping `discovery.shopping_restaurant` with the same try/except + `logger.warning("ordelo_wa: catalogue restaurant unavailable ...")` → `None`. |
| `graph.py:536` `ConversationActions.menu(..., town=None, answer="", welcome="", picker=False)` | New keyword `restaurant: str \| None = None`. After the `in_progress` guard (seam 2, unchanged) and before the town/hint branches: if `restaurant` and not `picker`, resolve it with `self.restaurant(restaurant, state.get("shopping_town"))`. On a hit `(branch, town)`: `updates.update(shopping_town=branch.town_slug, shopping_hint={})`, call `self.links.build(context.sender, restaurant=branch, town=town)`, and skip the town/hint/saved-town chain. On a miss, continue exactly as today (an explicit `town` argument, then the stored hint/town/saved town). |
| `graph.py` closed check (inside the hit branch above) | D4: call the discovery `opening_hours` lookup for `local_date=today, instant=context.now` (same call shape as the `opening_hours` tool, line 704-706). The storefront `/api/restaurant-hours/{menu_id}` route (`restaurant-frontend/app/api/restaurant-hours/[id]/route.ts:33-40`) returns `date`, `time_zone`, `local_intervals`, `schedule_source`, `venue_state`, `online_order_state` (`open` / `closed` / `paused` / `held`), `scheduled_order_state`, and, when not held, `cutoff_minutes` and `next_open_at` (ISO instant or `null`). The peer reads it at `discovery.py:179`. If `online_order_state != "open"`, add `MENU_RESTAURANT_CLOSED`. When `next_open_at` is set, `{next_open}` is "It opens again at HH:MM" (London time, adding the weekday if it is not today). When `next_open_at` is `null`, as for held and some paused states, use "It isn't taking online orders right now." Any lookup error means no closed line (fail open). |
| `graph.py:761` tool `send_menu_link(town=None, answer="")` | Add `restaurant: str \| None = None` and pass it to `actions.menu`. Docstring: "Supply restaurant only when the customer explicitly asks to order from or see the menu of one named restaurant; pass the name as given." |
| `graph.py:731` tool `send_welcome_message(answer, town, open_menu)` | Add `restaurant: str \| None = None`; include it in `menu_requested` (line 744) and pass it to `actions.menu` (line 749). Reset it with the others on the greeting-only path (line 739). |
| `graph.py:1046-1049` first-turn rewrite | Already copies `request_menu["args"]` into the welcome call, so `restaurant` flows through. Add a test; no code change expected. |
| `graph.py:1178-1185` reply-button callback `open_menu` | Unchanged (D7: a tap on a reply button has no restaurant, so it opens the town). |
| `graph.py:173-177` PROMPT | Replace "All shopping buttons open the relevant town or picker; never ask the customer to pick a restaurant in chat or claim that a menu button opens a particular branch." with: "When the customer explicitly asks to order from, or see the menu of, one named restaurant, call send_menu_link with restaurant set to the name as given (no lookup needed first). Otherwise shopping buttons open the town or picker. Never ask the customer to pick a restaurant in chat, and do not claim a button opens a restaurant unless you passed restaurant." Keep the earlier rule that a question about a branch does not change the shopping location. |
| `hold.py:48` | Unchanged (hold welcome always opens `HOLD_TOWN`). |
| `progress.py:177`, `privacy.py:80` | Unchanged (other URL builders). |

### 4.2a Every call site (grep, 15 December 2026)

Command: `grep -n "actions.menu(\|self.menu(\|links.build(\|storefront.link(\|shopping_link(" apps/ordelo_agg/src/ordelo_wa_agent/*.py`
and `grep -rn "sourceLink(" app components lib` in the storefront.

| Call site | What it is | Change |
|---|---|---|
| `graph.py:475` `self.menu(context, state)` | `text_reply`, after Check status finds no chat orders | Unchanged (no restaurant) |
| `graph.py:750` `actions.menu(..., town=town, ...)` | `send_welcome_message` | **Pass `restaurant=restaurant`** |
| `graph.py:764` `actions.menu(..., town=town, answer=answer)` | `send_menu_link` tool | **Pass `restaurant=restaurant`** |
| `graph.py:780` `actions.menu(runtime.context, runtime.state)` | `send_options`, after a no-access status | Unchanged |
| `graph.py:1201` `actions.menu(context, state)` | `send_menu` node: refusal while an order is in progress | Unchanged |
| `graph.py:1209` `actions.menu(..., picker=True)` | `send_menu` node: Browse towns | Unchanged |
| `graph.py:1219` `actions.menu(..., picker=...)` | `send_menu` node: reply-button Open menu / location | Unchanged (D7) |
| `graph.py:578` `self.links.build(sender, town=..., hint=..., postcode_picker=...)` | Inside `menu()` | **Add the restaurant branch before it** (4.2) |
| `links.py:44` `self._storefront.link(town_slug)` | Inside `OrderingLinks.build` | **Pass `restaurant_slug`** for the restaurant destination |
| `hold.py:48` `self._storefront.link(HOLD_TOWN)` | Hold welcome | Unchanged |
| `storefront.py:103` `shopping_link(base, town)` | `Storefront.link` | **Pass `restaurant`** |
| storefront `app/(web)/town/page.tsx:25` `sourceLink(..., viaWhatsApp)` | Town index links | Unchanged |
| storefront `app/(web)/town/[town]/page.tsx:30` `sourceLink(path, via)` | Town page links to restaurants | Unchanged (entry already in the cookie) |
| storefront `app/(web)/town/[town]/[rest]/page.tsx:33,39,45` | WA redirects | **Pass `searchParams.entry`** |
| storefront `app/(web)/checkout/page.tsx:86,94` | Back to menu / change postcode | Unchanged |

### 4.3 Peer tests (`/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/tests`)

| File | New cases |
|---|---|
| `test_discovery.py` | `shopping_restaurant`: "chai place" → CHAI branch; "strikers" → STRK; unknown → None; shared word (the `STPZ` fixture) → None; listed in two towns → prefers `prefer_town`, else first. |
| `test_menu_navigation.py` | (1) `send_menu_link(restaurant="Chai Place")` sends a CTA URL `/town/orpington/chai?via=wa&entry=...` with body `MENU_RESTAURANT`. (2) State: `shopping_town="orpington"`, `shopping_hint={}`. (3) Chat on Orpington + restaurant in Salisbury → URL `/town/salisbury/elai...`, `shopping_town="salisbury"`. (4) Unknown restaurant → today's town link, unchanged. (5) Stored postcode hint + restaurant → restaurant link, hint cleared. (6) Closed now → closed line present; hours error → no closed line, link still sent. (7) Order in progress → `ORDER_IN_PROGRESS`, no card. (8) A later reply-button `open_menu` tap → town link (not sticky). (9) Entry RPC failure → plain restaurant link without entry (existing fail-open). |
| `test_menu_navigation.py` or `test_phase0_routing.py` | First-turn rewrite: model calls `send_menu_link(restaurant=...)` on a new chat → `send_welcome_message` receives `restaurant`. |
| storefront link unit test (wherever `shopping_link` is tested; else add to `test_menu_navigation.py`) | `shopping_link(base, "orpington", "chai")` and the quoting of odd slugs. |
| `test_discovery.py` prompt test | PROMPT contains the new restaurant rule and no longer contains "claim that a menu button opens a particular branch". |

## 5. Docs and ADR (same change)

- `restaurant-agents/docs/adr/0029-ordelo-peer-conversation-follows-sfcs-agent-pattern.md`: add **Amendment (owner, 15 December 2026)** after line 71: explicit restaurant order asks open the restaurant page (D1-D3, D7); the website still owns restaurant choice in every other case.
- `OrdeloAgent/plans/ordelo-wa-conversation/GLOSSARY.md`: add **Restaurant menu link**: the Open menu CTA for one named restaurant, `/town/<town>/<restaurant_slug>?via=wa&entry=…`.
- `OrdeloAgent/docs/ordelo-wa-operations.md`: one line under the shopping link section noting the restaurant destination and the deploy order.
- Update the `storefront.py` and `links.py` module docstrings.

## 6. Execution: sub-agents (Codex gpt-6.1-terra, medium) via pi-rex in Rex

The conductor (Claude) owns decomposition, review and integration and does not write the feature code itself.
Workers run through the pi-rex skill (`Skill pi-rex:pi-rex`) with
`pi --model openai-codex/gpt-6.1-terra --thinking medium --tools +codemode`, launched with
`scripts/run_worker.sh` in a Rex pane (Rex CLI: `/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex`;
create a session with `rex new <label> --json`, then `rex split -s <session> -b <anchor> --focus=false --keep-open ...`).
Each worker gets a written brief (this plan's section + acceptance criteria), and a private run record. Workers do not
commit, push or deploy.

| Worker | Owns (disjoint files) | Acceptance |
|---|---|---|
| W1 storefront | `lib/web/checkout-source.ts`, its test, `app/(web)/town/[town]/[rest]/page.tsx`, new `page.test.tsx` | `NODE_OPTIONS=--no-experimental-webstorage npx vitest run` all green; `npx tsc --noEmit` clean; `npm run lint` clean; then `git checkout tsconfig.tsbuildinfo`. |
| W2 peer | `discovery.py`, `storefront.py`, `links.py`, `messages.py`, `graph.py`, tests in 4.3 | `uv run --package ordelo-wa-agent pytest apps/ordelo_agg/tests -q` green; `uv run ruff check apps/ordelo_agg` clean. Must not touch `packages/restaurant-agent-runtime/.../llm_setting.py` (another session's file). |
| W3 docs (after W2) | Section 5 files | Text matches the merged code; the ADR amendment cites D1-D3, D7. |

W1 and W2 run in parallel (separate repos). The conductor reviews each diff against this plan, reruns the test commands
itself, and only then starts verification. If a worker hits a quota limit, record it and pick the next eligible model as the
pi-rex skill describes (Claude Sonnet pane), noting the change in the run record.

## 7. Verification loop: local stack + agent-chrome

Use the project skill `verify-test-order-local-setup` for the local stack and the `agent-chrome` skill for WhatsApp Web.
The owner switches routing; the agent never does (`RESTAURANT_MENU_APP_URL` = `https://restaurant-test.ordelo.app`
→ localhost:3000; peer on localhost:3101, see `docs/local-testing-runbook.md`).

1. **Start/restart local services:** storefront on :3000 from the W1 working tree (`npm run dev` or the runbook's command);
   peer on :3101: `uv run --package ordelo-wa-agent uvicorn ordelo_wa_agent.main:app --host 127.0.0.1 --port 3101 --reload`
   from `/Users/basavaraj/bloop/restaurant-agents` (the RunServices Rex pane).
2. **Storefront-only check (before the peer):** mint an entry with the peer's `OrderingLinks.with_entry` (or reuse one from
   step 3), open `https://restaurant-test.ordelo.app/town/orpington/chai?via=wa&entry=<token>` in an agent-chrome storefront
   tab, and confirm: final URL has `basket=` and no `entry`; the `entry` cookie is set (CDP `Network.getCookies`); the
   `/api/web/entry` POST returned 200 (local log). Repeat with an old slug and with a wrong town.
3. **Chat checks in the owner's existing WhatsApp Web tab** (reuse `wa-tab`; never open new windows or WhatsApp tabs),
   chat "Ordelo Agg":
   - "I want to order from Chai Place": the CTA body names The Chai Place. Read the link from the "Open this link?" dialog
     (`[role=dialog]` innerText over CDP port 9222), click "No, cancel", then `ac web open URL`. Expect
     `/town/orpington/chai?via=wa&entry=<masked>`. The page lands on the Chai Place menu.
   - "Strikers menu please": expect `/town/orpington/strk...`.
   - "What time does Strikers open?": an hours answer, and if a menu card is sent it is the **town** link (D1).
   - "Order from Elai" with the chat on Orpington: expect `/town/salisbury/...` (D3).
   - Unknown name ("order from Pizza Palace"): expect the town link or picker, no error.
   - A closed-now restaurant: the closed line and the next opening are in the body, and the link is still sent (D4).
4. **Entry claim end to end (one run):** from the Chai Place or Strikers restaurant link, place a STRK `TEST3100` order
   with simulated payment per `verify-test-order-local-setup`. Confirm the checkout shows the WhatsApp updates checkbox, and
   `ordelo_wa_entry.claimed_thread_id` is set for this chat's thread (database-operations skill, read only). Confirm the
   first progress message arrives in the chat. Then finish the order per the skill's cleanup.
5. **Evidence:** mask every `entry=` token and code. Close only the run's storefront tabs. Write the report to
   `OrdeloAgent/docs/releases/verify-restaurant-menu-link-2026-12-<dd>.md` with the URL shapes seen, DB rows and test counts.

## 8. Release

1. Commit storefront (W1) on `feature/wa-support`, deploy the storefront, and repeat step 7.2 against the deployed host.
2. Commit peer + docs on `feature/wa-support`, deploy the peer, repeat step 7.3 (first two bullets) in production-routed
   WhatsApp only with owner approval.
3. Rollback: the peer change alone is safe to revert (town links resume). The storefront change is additive (only adds
   `entry` to WA redirects) and can stay.

Commits, deploys and routing switches need the owner's go-ahead at each step.

## 9. Out of scope

- Binding entry to a restaurant (D6), sticky restaurant choice (D7), changing the CTA button label.
- Multi-restaurant baskets (baskets are restaurant-scoped already).
- Nicknames: already shipped in `config/restaurants.ts` (`nicknames`) and used by `_match_restaurant`.
