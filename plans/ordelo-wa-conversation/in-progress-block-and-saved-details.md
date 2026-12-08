# One order at a time per chat, chat-link saved details, and retiring the return preflight

Owner decisions, 8 Dec 2026 (grilling session). Terms are in [GLOSSARY.md](GLOSSARY.md) ("Chat with an order in
progress") and [the aggregator glossary](../ordelo-whatsapp-aggregator/GLOSSARY.md) ("Shopping link", "Chat-started
order", "Saved delivery address"). The work is **complete only when the local verification loop in section 7 passes**.

## 1. Why

**Bug (8 Dec 2026, chat 4474…0754).** At 14:45 the customer started `STRK-ZFTM-29` from the chat's "Open menu"
link. At 14:47, while it was still waiting for the restaurant, they reopened the old link from the chat history and
placed `CRDO-YNPY-30`. The restaurant accepted the second order. The rows show what went wrong:

| Order | Checkout thread | Credited to Ordelo WA | Chat subscriptions |
|---|---|---|---|
| STRK-ZFTM-29 | `WEB-f0b60450…` | yes | 1 |
| CRDO-YNPY-30 | `WEB-698c59f1…` | yes | **0** |

The link's entry token had already been claimed by the first checkout. `ordelo_wa_entry_claim` uses first-wins, so it
refused the second checkout and `ordelo_wa_entry_subscribe` subscribed nothing. The chat never learned about the
order: `linked_orders` and the agent's answers both left it out.

**Feature.** At the moment the saved-address code check is offered only on `?via=wa` checkouts. That is the wrong way
round. A customer who came from the chat already uses WhatsApp, so they should just get their address. A customer who
came from the web is the one who needs the code.

## 2. Decisions

| # | Decision |
|---|---|
| D1 | Retire the `profile_return` preflight (`ORDELO-RETURN-`) completely, in its own phase. It is not live, and the peer never calls `issue()`, so nothing can start it. |
| D2 | **Order in progress** means the phone number's current Ordelo chat thread has `retain_thread = True` in its agent state. Only the peer's existing code reads this: `ThreadDatabase.current`, `GraphRunner.snapshot`, `graph.in_progress` and `graph.open_order`. Order rows are never used to decide it. OrdeloAgent keeps the S1 fence and never reads peer checkpoints. |
| D3 | Route: storefront → OrdeloAgent `POST /web/entry/status` (web key) → peer `POST /entry-status` (sha256 of the entry token) → new SQL `ordelo_wa_entry_destination` → the peer's existing functions. The phone number never leaves the database or the peer. |
| D4 | The block runs at two points. (1) When the link opens (`/api/web/entry`), the page is replaced by a notice showing the order number and a **Back to WhatsApp** button, with no order-page link. (2) At checkout start, a 409 `order_in_progress` with the same notice. **Fail open:** if the peer is down or slow (over about 2 s), the customer is let through. Only links that carry an entry token are checked. |
| D5 | **Every** checkout that carries the token during the link's 24 hours claims it, and each order subscribes the chat. First-claim-wins is removed and the entry cookie is no longer deleted after a checkout. |
| D6 | A checkout that claimed a link fills in the saved delivery address of that chat's number with no code, and allows Remember, Replace and Forget. The existing postcode-match rule stays. The owner accepts the risk that someone with a forwarded link sees the address. |
| D7 | Every **delivery** checkout that did not claim a link (plain web, an expired link, or a link with no entry) gets the code option. The code releases the saved address only. It does not subscribe the chat and does not move Sales credit. The existing rate limits stay. |

**Accepted risk (record in ADR 0030).** Because subscriptions expire 23 h 50 m after the *link* was created, a late
re-claim can lose its subscription before the order finishes. Its later events are then dropped (agent-and-threads D9),
`retain_thread` stays True and the chat blocks new links until the thread's 24 h idle cap closes it. This needs a late
re-claim *and* a long order, which is rare. Follow-up in `docs/to-do.md`: clear `retain_thread` when an order's event is
dropped for an expired subscription.

ADRs to write in this change, in `restaurant-agents/docs/adr/`, the Ordelo WA series:
- **0030:** a shopping link cannot start an order while its chat has an order in progress, and that is decided from the chat agent's state rather than order rows.
- **0031:** a claimed shopping link proves the chat for saved details. This records the forwarded-link risk and supersedes the "code only" rule in the `ordelo_wa_profile.sql` SECURITY header.

## 3. Codemap

Repositories: **OA** = `/Users/basavaraj/bloop/OrdeloAgent`, **RA** = `/Users/basavaraj/bloop/restaurant-agents`
(the peer is `apps/ordelo_agg/src/ordelo_wa_agent`), **FE** = `/Users/basavaraj/bloop/restaurant-frontend`. All three
are on `feature/ordelo-wa-chat-agent`.

### 3.1 Data flow after the change

```
Chat "Open menu" ─ RA links.py with_entry() ─ ordelo_wa_entry_create(token_hash, sender) ─┐
                                                                                          ▼
Browser /town/..?via=wa&entry=T ─ FE EntryCapture ─ POST /api/web/entry ─ FE entry/route.ts (sets cookie)
     └─ OA POST /web/entry/status {entry:T} ─ OA ordelo_wa/entry.py status()
          └─ RA POST /entry-status {token_hash} ─ RA ThreadDatabase.entry_destination() ─ SQL ordelo_wa_entry_destination
               └─ threads.current(sender) ─ runner.snapshot(thread) ─ in_progress(state) / open_order(state)
     ◄─ {result: in_progress, order_number, whatsapp_url} | {result: clear}  (any error: clear = fail open)
     └─ FE OrderInProgressNotice replaces the page

Checkout start ─ FE checkout-sessions/route.ts ─ OA POST /web/checkout-sessions ─ OA web_checkout.start()
     ├─ entry present: the same status() check ─ in_progress: WebError("order_in_progress", 409)
     └─ _claim_entry() ─ SQL ordelo_wa_entry_claim (adds an ordelo_wa_entry_checkout row; no first-wins)
Order create ─ OA web_checkout.create() ─ _subscribe_chat() ─ SQL ordelo_wa_entry_subscribe (looks the thread up in ordelo_wa_entry_checkout)
Saved details ─ FE SavedDetails ─ OA /web/profile/* ─ SQL ordelo_wa_profile_session():
     destination = a verified code check  OR  the destination of an entry this checkout claimed
```

### 3.2 SQL (OA `ordelo_datamodels/`)

| File | Change |
|---|---|
| `ordering/ordelo_wa_entry.sql` | Add table `ordelo_wa_entry_checkout(token_hash bytea REFERENCES ordelo_wa_entry ON DELETE CASCADE, thread_id text PRIMARY KEY, claimed_at timestamptz)`, with RLS on and the same revokes as `ordelo_wa_entry`. Backfill it from `ordelo_wa_entry.claimed_thread_id` (idempotent `INSERT … ON CONFLICT DO NOTHING`). **`ordelo_wa_entry_claim(bytea, text)`** (line 79): keep the `web_session_meta … utm ? 'ordelo_wa_basket'` guard; insert a claim row when the entry exists and `expires_at > now()`, with no `claimed_thread_id IS NULL` condition; keep writing `claimed_*` on the first claim for compatibility; return true when the thread has a claim row. **`ordelo_wa_entry_subscribe`** (line 110): find the entry through `ordelo_wa_entry_checkout.thread_id = p_thread_id`. **New `ordelo_wa_entry_destination(p_token_hash text) RETURNS text`**: the destination of **any entry row still present**, expired or not. The hourly purge deletes rows a day after they expire, so an expired link opened during an in-progress order is still blocked; only claiming checks expiry. Returns NULL for unknown tokens; hex input validated as in `_create`. Grants: the peer's `ThreadDatabase` pool connects as the database owner, and `ordelo_wa_thread_current` is revoked from `PUBLIC, anon, authenticated, service_role` (`agent_threads/ordelo_wa_threads.sql:203`), so use the same revoke and grant nothing. Header: OBJECTS, LIFECYCLE ("claimed by every checkout during its 24 h"), CALLED BY (new peer caller), SECURITY (remove the first-wins residual and describe forwarded-link reuse), GOTCHAS. Purge: CASCADE covers claim rows. |
| `ordering/ordelo_wa_profile.sql` | **`ordelo_wa_profile_enabled`** (line 85): `mode = 'delivery'` and an unexpired session only. Drop `utm ? 'ordelo_wa_basket'`. **`ordelo_wa_profile_session`** (line 144): return the newest verified check's destination, **or else** the destination of the entry claimed by this thread (`ordelo_wa_entry_checkout` join `ordelo_wa_entry`, entry not expired). `read`, `remember` and `forget` inherit this. **`remember`** also inserts the profile row (version 1, `ON CONFLICT DO NOTHING`) before its versioned update, so a link-proven chat with no saved row can Remember (implementation finding, recorded in ADR 0031). **`ordelo_wa_profile_read`** (line 154) adds `"proof": "link"|"code"` to every result, and `"result": "not_verified"` stays the code-mode signal. No new function. The frontend needs no change for link mode: `read` returns `ok`, so `apply()` fills the address and the code button never renders. Header: HOW IT FITS, SECURITY (the link proof, see ADR 0031), GOTCHAS ("every delivery checkout"), REQUIRES `ordering/ordelo_wa_entry.sql`. |
| `ordering/ordelo_wa_profile_return.sql` | Phase 5: delete the file. Add `ordelo_datamodels/migrations/drop_ordelo_wa_profile_return.sql`, which drops the functions, tables and `ordelo_wa_return_browser_role` (guarded `IF EXISTS`; nothing is live). Remove `ordelo_wa_return_purge()` from `ordelo_wa_profile_purge()` in `ordelo_wa_profile.sql`. |
| Generated | `python scripts/datamodels/build_guide.py` (never hand-edit `catalog.json` or the guide), then `python scripts/datamodels/drift_check.py` after the live apply. |

### 3.3 OrdeloAgent Python (OA)

| File | Change |
|---|---|
| `utils_common/ordelo_wa/entry.py` (**new**) | `async def status(entry: str) -> EntryStatus`: sha256 hex the token and POST `{token_hash}` to `{get_ordelo_wa_app_url_async()}/entry-status` with an httpx timeout of 2 s. Return the `EntryStatus(result: 'in_progress'|'clear', order_number: str | None)` dataclass. **Every** exception or non-200 response returns `clear` and logs a warning with only the error type. Never log the token. Build `whatsapp_url` (`https://wa.me/<number>`) from the `chat_number` the peer returns. Do not call `progress.peer_number()`, whose 5 s timeout would exceed the budget. The module docstring names the peer route and the SQL file, as the CLAUDE.md RPC standard requires. |
| `watomation/routers/web_hooks.py` | New `@router.post("/entry/status")` under `require_key`. Body `EntryStatusRequest(entry: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$"))`. Returns `entry.status()` with the `PRIVATE` headers. `/profile/status` (line 238) also returns the proof mode (`link` or `code`). |
| `utils_common/web_ordering/web_checkout.py` | `start()` (line 109): when `basket and entry`, call `entry.status(entry)` **before** inserting the session; if in progress, `raise WebError("order_in_progress", 409)`. `WebError(error, status, **details)` (`utils_common/web_ordering/common.py:45`) already exposes extra keys, so pass `order_number=…, whatsapp_url=…`. A reused checkout never bypasses the gate: `resume()` (line 188) raises `payment_already_processed` 409 once its order is paid, and the storefront then calls `start()` again with the entry cookie, which D5 keeps. `_claim_entry` (line 155): update the docstring ("every checkout claims"). `_subscribe_chat` is unchanged. |
| `utils_common/ordelo_wa/profile.py` | Update the docstring ("every delivery checkout; a claimed link proves the chat"). `available()` follows the SQL. |
| `utils_common/ordelo_wa/profile_return.py`, `watomation/routers/peer_profile_hooks.py`, and their router include in `watomation/fapp_ordelo_agent.py` | Phase 5: delete them and remove the include. |
| Tests | `tests/utils_common/ordelo_wa/test_entry_status.py` (**new**): in progress, clear, peer 500, timeout, bad JSON, all with httpx mocked. `tests/utils_common/ordelo_wa/test_entry.py`: a second checkout with the same token claims and subscribes, and start refuses with 409 while in progress. `tests/watomation/routers/` web_hooks tests: the `/web/entry/status` route needs the key and validates the pattern. `tests/utils_common/ordelo_wa/test_profile.py`: link mode and code mode. Phase 5: delete `test_profile_return.py` and `tests/sql/test_ordelo_wa_profile_return_sql.py`. |
| SQL tests (`ordelo-sql-test-db` skill) | `tests/sql/test_ordelo_wa_entry_sql.py`: two claims on one token both succeed and both orders subscribe; an expired entry refuses; `entry_destination` returns the number for live and expired-but-present tokens and NULL for unknown or malformed ones; the backfill is idempotent. `tests/sql/test_ordelo_wa_profile_sql.py`: a claimed-link session reads, remembers and forgets without a check; a web delivery checkout is enabled; collection is not; postcode mismatch still holds. |

### 3.4 Peer (RA `apps/ordelo_agg/src/ordelo_wa_agent`)

| File | Change |
|---|---|
| `runner.py` `ThreadDatabase` (line 25) | `async def entry_destination(self, token_hash: str) -> str | None` calls `SELECT public.ordelo_wa_entry_destination(%s)`, in the same style as `current()` (line 42). |
| `runner.py` `GraphRunner` | `async def in_progress_for(self, sender) -> str | None | bool`: `thread = await self.threads.current(sender)`, then `state = await self.snapshot(thread)` if there is a thread, then `in_progress(state)` and `open_order(state)` from `graph.py:212-224`. Do not take `locked(sender)`: this is read-only and must stay fast. Reuse these functions; do not copy their logic. |
| `app.py` (routes around line 144) | `@app.post("/entry-status")` with body `{token_hash: ^[a-f0-9]{64}$}`. Resolve the destination; when it is unknown or expired, return `{"result": "clear"}`. Otherwise return `{"result": "in_progress", "order_number": …, "chat_number": <the peer's own public number, cached as in /web-chat>}` or `clear`. The customer's phone number is never returned or logged. A 2 s internal budget. On an exception, return 503 (OA fails open). It needs no auth header: it reveals one bit to someone who already holds the token, and the same applies to `/web-chat`. Record that reasoning in ADR 0030. |
| `graph.py:721-725` (`RETURN` branch), `profile_return.py`, `app.py:35,137` (`ProfileReturn` wiring), `settings.py:17` | Phase 5: delete them. `inbound.py` and `links.py` lose any `ORDELO-RETURN-` token parsing (grep `RETURN`). |
| Tests (`apps/ordelo_agg/tests/`) | `test_entry_status.py` (**new**): fake `ThreadDatabase` and snapshot; retained gives in progress with the selected order; not retained, no thread or unknown token give clear; the response never contains the phone. `test_in_progress.py`: extend if helpers move. Phase 5: delete `test_profile_return.py` and the RETURN cases in `test_redeem.py:84` and `test_conversation.py:191`. |

### 3.5 Storefront (FE)

| File | Change |
|---|---|
| `app/api/web/entry/route.ts` | After setting the cookie, call `entryStatus(token)` (new in `lib/web/api.ts`, `liveRequest('/web/entry/status')`; fixtures return `clear`). Return `{ ok: true, status }`. On any error, return `{ ok: true, status: { result: 'clear' } }`. |
| `components/ordelo/EntryCapture.tsx` | Read the response. On `in_progress`, render `<OrderInProgressNotice orderNumber whatsappUrl />` as a full-page overlay. It still strips `entry` from the URL. |
| `components/ordelo/OrderInProgressNotice.tsx` (**new**) | Copy: "You already have an order in progress (ORDER). You can start a new order once it's delivered, collected or cancelled." One button: **Back to WhatsApp** (`whatsappUrl`, hidden when absent). No order-page link. Works at phone width. Use the existing `r-*` tokens. |
| `app/api/web/checkout-sessions/route.ts` | Line 120: **stop deleting `ENTRY_COOKIE`** (D5). Map the backend 409 `order_in_progress` to `json({ error: 'order_in_progress', order_number, whatsapp_url }, 409)`. Phase 5: remove the `RETURN_COOKIE` and `profileReturnRequest` logic (lines 66-73 and 103-119). |
| `lib/storefront/session.ts` | Add `'order_in_progress'` to the `CheckoutStart` error union (and `orderNumber` and `whatsappUrl`); `createWebCookieSession.checkout()` maps it. |
| `components/storefront/basket/StorefrontBasket.tsx`, `components/ordelo/CheckoutFlow.tsx` | On `order_in_progress`, show `OrderInProgressNotice`. |
| `components/ordelo/CheckoutFlow.tsx` (saved details) | Render `SavedDetails` for **every** delivery checkout, not only when `basket` (`?via=wa`) is set; Remember no longer needs `basket` (implementation finding: without it D7/V6 cannot happen). |
| `components/ordelo/SavedDetails.tsx` | Update the docstring. In link mode the status result is `ok` with `proof: 'link'`, so `apply()` already fills the address and the code UI never shows. Do not render the code button when `proof === 'link'`. The copy for code mode is unchanged. |
| `lib/web/api.ts` | Add `entryStatus()`. Phase 5: delete `profileReturnRequest` (line 103). |
| Phase 5 deletions | `components/ordelo/SavedDeliveryReview.tsx`, `app/(web)/saved-delivery/`, `app/api/web/profile/return/`, `lib/web/profile-return.ts`, and the `RETURN_COOKIE` imports. |
| Tests (vitest, run with `NODE_OPTIONS=--no-experimental-webstorage`) | `app/api/web/entry/route.test.ts`: in progress, clear, backend error gives clear. `app/api/web/checkout-sessions/route.test.ts:113-126`: **change** the expectation to "keeps the entry cookie", and add a 409 mapping case. A new `components/ordelo/OrderInProgressNotice.test.tsx`. Session adapter test for the new error. Also run `npm run lint` and `npm run build`. |

### 3.6 Docs

- `docs/ordelo-wa-operations.md`: replace "Discovery and guest saved-address preflight" with "One order at a time and chat-link saved details". Cover the route chain, fail-open, the apply order and the drop script.
- `plans/ordelo-wa-conversation/agent-and-threads.md` D7 and line 69: remove `ORDELO-RETURN-`.
- `docs/to-do.md`: drop `ordelo_wa_entry.claimed_thread_id` once the claim table has been live for 24 h.
- ADRs 0030 and 0031 (section 2). The glossaries are already updated.

## 4. Phases and order

| Phase | Content | Depends on |
|---|---|---|
| P0 | Coordinator writes `contract.md`: the HTTP shapes for `/web/entry/status` and `/entry-status`, the 409 body, the `proof` field, the SQL signatures, and these **required log markers** (no token or phone in any): OA `ordelo_wa entry_status result=<in_progress|clear> reason=<ok|peer_error_type>`; OA `web_checkout start refused=order_in_progress`; peer `ordelo_wa: entry_status result=<…>`; FE server `entry status=<…>`. Section 7 greps for these. | — |
| P1 | SQL (3.2, except the return drop) and SQL tests | P0 |
| P2 | OrdeloAgent Python (3.3, except deletions) and tests | P0; uses P1 signatures |
| P3 | Peer endpoint (3.4, except deletions) and tests | P0 |
| P4 | Storefront (3.5, except deletions) and tests | P0 |
| P5 | Retire the preflight across all three repos, plus the drop script | P1–P4 merged locally |
| P6 | Docs, ADRs, `build_guide.py` | P1–P5 |
| P7 | **Local verification loop (section 7)** | everything; this is the gate for "complete" |

**There is one database (production Supabase), so applying the SQL is a production release** of D5–D7 for the
*deployed* code, before the local loop runs. The deployed storefront, OrdeloAgent and peer already call these RPCs:
- every production web delivery checkout starts showing the code option (`ordelo_wa_profile_enabled`);
- chat-link checkouts start auto-filling the saved address (`ordelo_wa_profile_session` and `read`);
- reopened links re-claim and subscribe (`ordelo_wa_entry_claim` and `subscribe`).

The in-progress block itself needs the new code, so it is not live until deploy. **Owner decision (8 Dec 2026): apply
in place.** Applying `ordelo_wa_entry.sql` and `ordelo_wa_profile.sql` is the production release of D5–D7; there are no
`_v2` functions. The purge is safe: `ordelo_wa_profile_purge()` already guards `ordelo_wa_return_purge()` with
`to_regprocedure` (line 271).

Apply order on live (owner approval needed for each): `ordelo_wa_entry.sql`, then `ordelo_wa_profile.sql`, then the drop
script. Deploy only after that: peer first (the new route is additive), then OrdeloAgent, then the storefront. The old
storefront still deletes the entry cookie, which only means fewer re-claims and is harmless.

## 5. Running the implementation in Rex panes (Sonnet, medium effort)

The coordinator (this session) keeps its context clean. It writes the contract and briefs, reads the short reports,
assigns cross-reviews, and alone does the live SQL applies and live checks after owner approval.

**Setup**

```zsh
REX="/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex"   # not on PATH
RUN=/private/tmp/claude-501/-Users-basavaraj-bloop-OrdeloAgent/<session>/scratchpad/inprogress-block
mkdir -p "$RUN"   # contract.md, brief-<pane>.md, report-<pane>.md (30 lines max each)
"$REX" ls --json | jq -c '.sessions[] | {label, session_id}'   # reuse session "agents"; create panes freely
```

**Confirm the model first.** Run `claude --model claude-sonnet-5-5 --effort medium -p "reply ok"` once. If the identifier
is refused, ask the owner for their Sonnet alias (rex-cli-verification skill). Never substitute another model silently.

**Launch a pane** (one per phase; the prompt goes **before** `--add-dir`, or `--add-dir` swallows it):

```zsh
PROMPT="Read $RUN/brief-p1.md and $RUN/contract.md and do the work. Write $RUN/report-p1.md (≤30 lines: result, files, tests run with pass/fail counts, blockers). Do not apply SQL to the live database, do not commit, do not touch the running servers."
created=$("$REX" window new -s "$agents_session" p1-sql -c /Users/basavaraj/bloop/OrdeloAgent --json)
block=$(printf '%s' "$created" | jq -r '.block_ids[0]')       # keep window and block IDs for the whole run
"$REX" send -s "$agents_session" -b "$block" --submit \
  "claude --permission-mode bypassPermissions --model claude-sonnet-5-5 --effort medium '$PROMPT' --add-dir /Users/basavaraj/bloop/restaurant-agents --add-dir /Users/basavaraj/bloop/restaurant-frontend --add-dir $RUN"
"$REX" send-key -s "$agents_session" -b "$block" Down Enter    # trust prompt for the scratchpad; do not re-send the prompt
"$REX" block call -s "$agents_session" -b "$block" process     # liveness only; results come from report-p1.md
```

Check `"$REX" send --help` and `send-key --help` once per run, because flags can vary by version.

| Pane | Cwd | Brief scope | Tests it must run |
|---|---|---|---|
| p1-sql | OA | 3.2 (without the return drop) | `ordelo-sql-test-db` skill: `tests/sql/test_ordelo_wa_entry_sql.py`, `test_ordelo_wa_profile_sql.py` |
| p2-backend | OA | 3.3 (without deletions) | `pytest tests/utils_common/ordelo_wa tests/watomation/routers`, `ruff check .` |
| p3-peer | RA | 3.4 (without deletions) | `uv run pytest apps/ordelo_agg/tests` |
| p4-front | FE | 3.5 (without deletions) | `NODE_OPTIONS=--no-experimental-webstorage npx vitest run`, `npm run lint`, `npm run build` |
| p5-retire | OA (adds RA and FE) | Every "Phase 5" row | all of the above |
| review-x | any | Cross-review: p1↔p2, p3↔p4, then p5 by p2 | reads diffs, writes `review-<pane>.md` |

**Rules for every brief**
- Each brief carries the matching codemap rows verbatim, the relevant decisions D1–D7, and the CLAUDE.md RPC standard
  (wrapper docstring ↔ SQL header cross-references, `asyncio.to_thread` around Supabase calls, a fake RPC in tests).
- **No commits, no live database writes, no `ordelo_config` changes,** and never stop or restart the running servers.
  The servers reload on save, so every save must stay importable. Write SQL files but do not apply them.
- Report only through the report file. The coordinator reads `report-*.md` and does not capture pane output, except
  to check liveness.
- P1–P4 run in parallel after P0. P5 starts only when P1–P4 reports are green and their cross-reviews are clean.
- If Sonnet is unavailable or out of quota, stop and ask the owner. Do not silently switch models.

## 6. Pre-live checks (coordinator)

1. Read every report and review. Rerun the four test commands once in the coordinator shell.
2. Show the owner the live SQL diff. After approval, apply `ordelo_wa_entry.sql`, then `ordelo_wa_profile.sql`, each
   in one transaction (the `database-operations` skill).
3. Run `python scripts/datamodels/drift_check.py` and record the result.
4. Apply the return drop script only after P5's code is running locally (it is a no-op on live, where nothing exists).

## 7. Local verification loop: the completion gate

The implementation is **not complete** until every scenario below passes on the local stack. Each one needs three
pieces of evidence: what the customer sees, a log line, and a read-only database row. This loop uses the
[verify-test-order-local-setup](../../.claude/skills/verify-test-order-local-setup/SKILL.md) and
[rex-cli-verification](../../.claude/skills/rex-cli-verification/SKILL.md) skills and
[the local testing runbook](../../docs/local-testing-runbook.md).

**Stack (owner-run, in Rex session `RunServices`; never stopped or restarted by the coordinator):**

| Block | Process | Public host |
|---|---|---|
| backend | OrdeloAgent uvicorn :3100 | `rider-agent-test.ordelo.app` |
| frontend | restaurant-frontend `next dev` :3000 | `restaurant-test.ordelo.app` |
| peer | Ordelo WA peer :3101 | `rest-agent-test.ordelo.app` |
| tunnel | cloudflared | — |

**Preflight**
- `python .claude/skills/verify-test-order-local-setup/scripts/db_evidence.py preflight`.
- `ordelo_config.ORDELO_APP_URL`, `RESTAURANT_MENU_APP_URL` and `ORDELO_WA_APP_URL` must point at the test hosts, and
  the peer number's Meta webhook must point at the tunnel. The **owner** switches routing (runbook section 5), never
  the agent.
- Confirm that each running process's cwd is this checkout, and that the branch has the changes
  (`lsof -a -p <pid> -d cwd`).
- Find the block IDs with `"$REX" block ls -s "$services_session" --json`. Grep logs with
  `"$REX" capture -s "$services_session" -b <block> --trim --unwrap | rg -F <marker> | tail -n 8`.

Use only STRK and `TEST3100` (two items, £19.00), simulated payment, the owner's Chrome (l0hith profile, tabs not
windows), and the WhatsApp chat with Ordelo Agg in WhatsApp Web.

| # | Scenario | Pass evidence |
|---|---|---|
| V1 | In the chat, tap **Open menu** and place a STRK `TEST3100` order with simulated payment. Leave it unaccepted. | Order page shown; frontend log `POST /api/web/entry 200`; peer log `/entry-status` → clear; DB: one `ordelo_wa_entry_checkout` row for that thread and one `ordelo_wa_subscription` row. |
| V2 | While V1 is unaccepted, reopen **the same old link** from the chat history. Repeat with a link older than 24 hours if one is in the history: it must also be blocked. | A full-page notice naming V1's order with Back to WhatsApp, and no menu. Backend log `entry_status result=in_progress`; peer log `entry_status result=in_progress`. `/debug` in the chat shows `retain_thread: True`. |
| V3 | Race: open the link in tab B **before** V1 is paid, pay V1 in tab A, then press checkout in tab B. | Notice from the 409 `order_in_progress`. Backend log `start refused=order_in_progress`. DB: no `web_session_meta` row for tab B's checkout. |
| V4 | Let V1 finish (decline it in Telegram or let it time out, then `/debug` shows `retain_thread: False`). Reopen the old link and place order 2. | Menu shown, no block. DB: **two** `ordelo_wa_entry_checkout` rows for one token hash, and a subscription for order 2. In the chat, order 2's progress update arrives, `/debug` `linked_orders` includes order 2, and asking "what about my order?" names order 2. |
| V5 | A chat-link delivery checkout for a number with a saved address and the same postcode. | Address filled with "We filled in your saved address", **no code button**. Tick Replace, pay, and check that `ordelo_wa_profile.version` goes up. Forget clears the address (version +1). |
| V6 | A plain web delivery checkout (`/town/orpington/strk`, no `via=wa`). | The "Ordered with Ordelo on WhatsApp before?" code option. Send the code from WhatsApp, enter it, and the address fills in. DB: an `ordelo_wa_profile_check` row verified; the order has **no** subscription and **no** `ordelo_wa_order` credit row. |
| V7 | A web collection checkout. | No Saved details panel. |
| V8 | Fail-open. The servers are never stopped: prove it with the offline tests (peer 500 or timeout gives clear), and live only if the owner approves temporarily pointing `ORDELO_WA_APP_URL` at a dead port and then restoring it. | Test names and pass counts, or live: the menu still opens and the backend log shows a warning with the error type only. |
| V9 | The retired preflight is gone. | `/saved-delivery` returns 404; `/api/web/profile/return/start` returns 404; the peer has no `ORDELO-RETURN-` handling (grep); `drift_check.py` is clean. |
| V10 | Regression: the standard verify-test-order run (kitchen accept, rider, delivery, chat progress updates). | As in the skill's report template. |

**Close-out:** write `docs/releases/in-progress-block-and-saved-details-<date>.md` with each scenario's evidence,
phone numbers masked. The owner restores routing (runbook section 7). Only then report the work as complete. Any
scenario that failed or was skipped is reported as such, never as passed.
