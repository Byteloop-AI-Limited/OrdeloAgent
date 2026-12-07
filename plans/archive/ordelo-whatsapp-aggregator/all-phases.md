# Ordelo WhatsApp: execution roadmap for all phases

5 December 2026 · complete planning roadmap, **not implementation or release authorization**. For the subsequent combined implementation of conversation, membership foundations and settlement, use the [current roadmap](../../ordelo-wa-conversation/README.md) and [technical plan](../../ordelo-wa-conversation/technical-implementation.md). [Decision register](../../ordelo-whatsapp-aggregator/decisions.md) distinguishes accepted behavior from recommendations; [implementation design](implementation-plan.md) holds the detailed contracts and source evidence. This roadmap gives sequence, ownership, acceptance and recovery without replacing that evidence.

**Accepted app key and home · 5 December 2026.** Use exact `ORDELO_WA` for the distinct customer-flow peer in restaurant-agents, including its thread namespace and `ORDELO_WA_APP_URL` configuration key. The peer requires no restaurant master row for app identity. SFCS remains the operational restaurant for its orders. File paths and data contracts are specified in the [technical implementation handoff](technical-implementation.md).

**Next coding task:** S0.1 — characterize the existing customer-key/legacy read-write seams and notifier worker behavior with offline fixtures; draft the scoped-master, unsigned-entry proof fixtures and internally authenticated peer contract, with failing examples for wrong audience, profile-key leakage and an old worker skipping `whatsapp_agg`. No real PII or live calls. This supplies the first S1/S1a implementation seam; future invitation or membership choices do not block it.

**Owner decision · 6 December 2026 (governs over J3 entry-proof text below and in linked docs):** no six-digit code or any proof at entry. The Ordelo number is a public entry point: message Ordelo → open a plain town link (`/town/<slug>?via=wa`) → browse → check out; anyone opening the link starts a fresh order, and a forwarded link is useful. Verification happens only where it protects something: saved details (S1a), private existing orders (existing page grants), and linking an order to a WhatsApp chat for updates (S2/S3). `via=wa` is the reporting-credit marker, not authentication. [Decision](../../ordelo-whatsapp-aggregator/decisions.md#owner-decision--6-december-2026-plain-shopping-link-no-entry-code)

## Route through the plan

[Scope and decisions](#scope-and-decisions) · [Dependencies and historical releases](#dependencies-and-historical-releases) · [Shared proposed contracts](#shared-proposed-contracts) · [S0 foundations](#s0-current-slice-preflight-and-contracts) · [S1 chat entry](#s1-unsigned-chat-entry-and-plain-shopping-link) · [S1a returning shopper](#s1a-scoped-customer-master-and-return-choices) · [S2 checkout/order](#s2-scoped-shopping-and-atomic-order-creation) · [S3 updates and answers](#s3-automatic-updates-and-order-scoped-answers) · [S4 release](#s4-integrated-release-and-inflight-recovery) · [S5 shared invitations](#s5-later-web-order-opt-in) · [S6 optional location](#s6-optional-chat-location-and-address-intake) · [F1 finance review](#f1-separately-scheduled-finance-review) · [M1 future membership](#m1-optional-membership-follow-on) · [Execution decisions](#execution-decisions-and-evidence).

## Scope and decisions

**6 December 2026 plan corrections.** The S1–S4 deliverables and acceptance below specify a plain entry link (owner decision above; the earlier fresh-entry-proof correction is superseded), protected reply continuation, checkout cancel recovery, the Sales/Orders split and event recovery from authoritative writes.

The first complete product release is **S0–S4, including S1a**: Ordelo chat → existing storefront → order → automatic updates and authorized answers. S1 alone is not that release. S5 is later ordinary-web opt-in; S6 adds optional location input. F1 is a separately scheduled finance review after S4, with current payments/cut preserved; M1 plans a future optional account/membership seam; it is not a mandate to build sign-in now.

**Latest accepted attribution correction · 5 December 2026:** “If alice started in the ordelo chat, ONLY ordelo wa agent should send the updates to her. SFCS WA is not in the scope at all. I do want to account Ordelo for such orders and not SFCS.” J3 customer WhatsApp sending is **Ordelo only**, and order accounting/reporting credit is **exclusively Ordelo**, never SFCS or both. This supersedes earlier “SFCS retains the sale” language for attribution. SFCS remains the operational restaurant, not the credited source of that order. No restaurant customer-WA fallback, retry or chat callback is allowed, including offline/error paths; staff/kitchen operations remain separate. Payment path/payee are now settled unchanged to the same entity; preserve existing order-time cut behavior. Separate F1 reviews economics/reports/refunds without approving a new split or settlement.

**Finance owner answer · 5 December 2026, accepted:** “1, keep the current payments. The payments will go to same entity. The restaurant's cut is something that occurs during the order creationg. Lets review this in the finance phase”. Keep the current payment path and same receiving entity. Preserve the owner-described order-creation restaurant-cut behavior; this review does not assert a precise formula/path beyond static evidence. Ordelo-only order/sales reporting credit changes neither payee nor entitlement to all proceeds. No new payout, split or formula is approved. [F1 finance review](finance-review.md) is separately scheduled after S4, not a prerequisite for primary J3 beyond normal compatibility.

**Reporting clarification · 5 December 2026:** exclusive Ordelo J3 credit includes **both order count and existing reported Gross**, using the same existing report cohort, date/type/status filters and gross definition. For `SFCS-ASDF-20` with £20 reported item-gross, Ordelo receives +1 order / £20 credited sales and SFCS +0 / £0 credited sales; SFCS still fulfils the order and retains its existing cut. £20 credited sales is not Ordelo revenue, cut, payout or all proceeds. Keep payee/cut measures independent and unchanged. This supersedes counts-only/pending-gross wording; F1 later reviews economics, not whether existing Gross follows the accepted credit. Apply this credit to commercial Sales JSON/CSV/UI and the Ordelo credit report. The Orders page keeps SFCS fulfilment workload, with explicit fulfilment Gross and existing average labels on both initial render and refresh.

**Latest owner update · 5 December 2026:** “No authentication. But a restaurant id would be helpful, to distinguish Ordelo Whatsapp orders from regular restaurant specific WA orders.” Accepted for the new public webhook: unsigned, no signature or customer sign-in. **J4 issuer:** “Only someone with full access to the order page”; backend verifies exact `full`, never recovered/status-only. [unsigned-entry](unsigned-entry.md) is the single protocol reference for proposed J3 proof and accepted single-Send J4; service-to-service authorization is separate from public webhook signatures. Previous signatures-as-precondition and issuer-open statements are superseded, including in older research until its dated update.

**Final J4 owner steer · 5 December 2026:** “If a customer has opened the link and has messaged that they would need updates, with the wa.link with above as prefullied msg, they should get updates.” J4 accepted flow: exact-full page holder mints a valid opaque order/purpose-scoped invitation → Alice may forward it → Ben opens WhatsApp and presses Send once → atomic redemption immediately activates progress/timing for the callback’s claimed sending number. Open/preview alone is inert. No extra tap, button, code, challenge, login, allowlist, sender-possession check, separate provider correlation or new proof prerequisite. Validate/redeem atomically, dedupe, throttle and support STOP; keep raw invitation tokens out of logs and AI. No private details, future profile or buyer access.

Unsigned ingress cannot prove the named sender personally sent the message. A holder of a valid invitation can forge attribution to another number, causing unsolicited progress/timing. Token validation, dedupe and rate limits reduce abuse but do not prove sender control. This is a residual risk of the accepted flow, not a claim that the owner explicitly accepted security risk or legal compliance, and it adds no extra approval release gate.

For `SFCS-ASDF-20`, keep operational `fulfilment_rest_ref=SFCS` (the existing `rest_ref`) for prefix, menu/pricing, kitchen and fulfilment. J3 has conceptual `credited_to=Ordelo` and `customer_wa_sender=Ordelo app only`; customer address and destination/subscription remain order-specific. These are separate axes, not approved column names. The selected `ORDELO_WA` source app distinguishes entry and feeds exclusive report credit. Ordinary web plus later J4 opt-in stays web-origin with its existing attribution; subscribing cannot re-credit it. A RestaurantMaster row is unnecessary for app identity. Provider inbox setup remains a release prerequisite. Current payment path/same receiving entity and existing owner-described order-time cut behavior are preserved; F1 reviews them without approving a new split/formula.

**J3 entry (6 Dec owner decision):** unsigned shopping message → plain town link → browse → fresh guest checkout carrying `via=wa`. No code, challenge, shopping reference or browser proof. Ownership checks, if any, sit at the saved-details step (S1a) and the chat-linking step (S3). Never spread J4 single-Send trust to rich data.

Accepted boundaries throughout:

- Ordelo must not replace the selling restaurant reference. The accepted app key is `ORDELO_WA`, separate from operational restaurant identity. The operational restaurant retains prefix, menu/pricing, kitchen and fulfilment; J3 order credit and customer WA sending are exclusively Ordelo. Current payments/same entity and existing cut behavior are accepted unchanged; finance review is F1. D4 places a new peer in restaurant-agents; using its restaurant factory with a fake identity does not satisfy this.
- J3 verified chat-origin orders receive direct-equivalent authorized rich updates and order Q&A. Current assignment/stage/freshness gates still apply; raw bearer page grants never enter LLM context.
- J4 unused invitations may intentionally be forwarded. **Send** expresses interest; one Send on a valid invitation immediately activates only progress/timing for that order in both updates and Q&A. No private address/items/money/contacts/codes/precise tracking/bearer links or rich tools. Another richer order in the same chat never upgrades it.
- On return, offer Alice her last confirmed **Ordelo** town/postcode and a saved address only after explicit Remember. Confirm/change before checkout. One-off, Replace and Forget are separate; no silent restaurant-address or order-snapshot import.
- Guest web checkout and direct restaurant ordering remain supported. D24 no web checkout name/phone and D27 no web customer callbacks to restaurant conversations remain. Kitchen/admin workflows continue.

**Architecture recommendation, not owner-picked schema:** a dedicated Ordelo-scoped `customer_master` row holds reusable saved address; a private verified inbox/sender binding and keyed companion hold provenance, confirmed pair, save/version and revocation state. The key is non-phone/non-W or a reviewed typed equivalent and never enters recipient/order/payment paths. If 12-character compatibility or effective isolation cannot meet this, explicitly revisit before PII. See [profile design](implementation-plan.md#3a-ordelo-profile-and-return-choices), [customer-master evidence](customer-master.md) and [return-flow evidence](returning-customer.md).

Only someone with full access to the order page may mint J4 invitations; the server must verify exact `full`, never recovered/status-only or cookie presence. Exact invitation/subscriber counts, TTL, retention and revocation durations are not approved by this roadmap. Optional provider choice, membership privileges and historical-order claims are future decisions.

## Dependencies and historical releases

| Work | Prerequisite to implementation / activation | Can proceed independently |
|---|---|---|
| S0 | Local source baseline; owner intent already recorded | Fake-data characterization and contract drafts need no S5/M1 policy |
| S1 | S0 internal peer identity design; constitutional accommodation before runtime changes | Plain-link reply and storefront marker need no backend storage |
| S1a | S0 key/access design; an ownership check chosen for the saved-details step; actual isolation before PII | Profile fake persistence/UI work can run alongside S1 |
| S2 | S1 `via=wa` entry marker, S1a selected profile/draft versions, scope/origin decision before durable writes | Pure-web/direct characterization can proceed from S0 |
| S3 | S2 immutable order and credit, a chosen order→chat linking step, S0 channel/worker contract | Typed event/redaction/thread projection tests can precede checkout integration |
| S4 | Integrated S1/S1a/S2/S3 and all current release gates | Runbook/config/capability tests begin during S0; this is not a late safety patch |
| S5 | S3/S4 permission, cursor, worker and stop foundations; invitation lifecycle configuration before activation | Invitation/grant/minimal-Q&A fixtures can be built after contracts stabilize; no J3 dependency on finishing S5 |
| S6 | Scoped profile/draft and S2 eligibility/address rules; mapping contract before activation | Resolver fakes and correction UX may run alongside S3/S5; S5 is not required |
| F1 | Schedule after S4 with read-only economics/report fixtures; normal S2/S4 payment/cut compatibility still applies | Independent of S5/S6/M1; no first-release dependency or approved settlement change |
| M1 | Stable scoped profile and explicit future account/link policy before activation | Provider-neutral link/unlink state-machine design only; no first-release gate |

| Historical R-series | Current interpretation |
|---|---|
| R0 | Earlier storefront fixtures/prototype, not proof the present deployed frontend is ready |
| R1a/R1b | Existing order/payment/notifier foundation; preserve current contracts and ADR 0006 rather than recreate old pilot flags |
| R2/R3/R3.1 | Historical payment/web rollout and cleanup claims. Reuse present source; obtain current operational evidence, especially collection capture, jobs, return behavior and grants |
| R4 | Older tracking-first handoff plus aggregator-entry proposals. Current release deliberately delivers J3 first through S1–S4; independent J4 handoff is S5 |
| R5 | Historical later list. Current scoped return/profile update is now in S1a; optional pin intake is S6; accounts/membership remain M1, not required delivery |

The old plan's [§4 bind-only phone/profile proposal](../../ordelo-agg-plan-cc.md#L310) does not govern new shopping provisioning: create/retrieve the scoped profile before an order; do not use `web_customer_link` to give invitation recipient Ben buyer ownership. Source folders lack Git metadata; historical branch/hash/release claims are provenance, not current deployment evidence.

## Shared proposed contracts

These are reviewable contract proposals, not implemented endpoints or accepted policy. Exact names may change together across callers/tests.

| Seam | Required contract / state |
|---|---|
| Internally authorized peer → OrdeloAgent | Versioned internal command envelope with authenticated caller, receiving Ordelo inbox, narrow operation scope, audience, issued/expiry times, nonce, body hash and stable inbound/request idempotency key. Proposed operations: shopping-claim issue/confirm, scoped-profile read/mutate, J4 invitation consume. Web order creation remains the existing frontend/backend responsibility |
| Peer authentication | Recommend per-request signed service assertions over canonical body hash with rotating server-held keys, or an equivalently reviewed mutually authenticated transport. Backend allowlists peer/inbox and permitted operations; validates exact audience, freshness and replay; resolves independent J3 proof state or valid J4 invitation state owned by the backend; service identity does not authenticate unsigned inbound sender/text. Server derives the target inbox from configured endpoint/client and the challenge destination from its shopping reference, never browser substitution or claimed webhook inbox; no browser-provided sender authorizes profile/order access |
| Replay and authority | Same caller/idempotency/body returns original redacted result; changed body is conflict. Reject wrong audience, caller, inbox, scope, expired assertion, unsupported J3 proof reference or nonce misuse before profile/bind effects; J4 validates invitation and claimed sender without new sender proof. Credentials do not grant arbitrary order reads/binds. Context/order must come from backend-issued challenge/invitation records; derive effective detail from purpose, never requested `full` |
| Browser → frontend/backend | Existing same-origin protections plus opaque browser/scope/draft references and versions. The frontend accepts no trusted sender field. Internal peer credentials/proof material are not forwarded to browser or LLM. Bind J3 context inside order transaction; the peer cannot attach itself to an arbitrary submitted order number |
| Scoped profile | One active binding per `(Ordelo inbox,sender)` regardless of epoch. Epoch rejects stale work separately. Scoped master + companion writes are atomic, idempotent and conditional on profile version; explicit Forget clears saved fields and caches without clearing independent pair or order snapshots |
| J3 draft / cookie | Reuse eligibility calculation while persisting its output in verified server draft and serving scoped town/storefront reads. Do not reuse eligibility POST's cookie-writing branch unchanged. J3 confirm/resume and premises/postcode checks use authorized server projection. No profile-derived postcode/address in either `ordelo_loc` or `ordelo_co`; pure-web tab keeps its own location/mode |
| Order and event | Existing W-backed order transaction gains immutable verified J3 association, permission/provenance and durable bind/thread intent; independent page subscription preserved. Typed event projection plus per-order sequence/cursor, unique outbox pair and idempotent thread projection; no raw legacy webhook forwarding |
| Worker capability | Before first aggregator bind, **every active claimer/dispatcher/sweep** supports and correctly scopes `whatsapp_agg`, or these rows are physically isolated/excluded from old workers. A new sender flag alone cannot prevent old dispatchers terminally writing `skipped` |

**Migration discipline:** use additive owner SQL with the repository's source headers, dependency order, security and caller references; preserve old request/default behavior. No migration or DB command is executed here. Plan the schema expansion, capability deployment and disable/retirement order with each slice. Preserve ADR 0019's scheduled-work ownership; do not add application polling loops. Present raw credentials only to deterministic transport where required, never to models or generic event logs.

## S0. Current-slice preflight and contracts

**Owner/repo:** backend implementer leads OrdeloAgent; chat implementer owns restaurant-agents ingress/composition; frontend implementer owns restaurant-frontend cookies/readers. Operational owner supplies later deployed evidence.

**Ordered deliverables:**

1. Characterize J1 BNAT/ELAS, SFCS source offline-reply exception, ordinary J2 web and notification behavior with fake clocks/clients. List current key/read/write/cookie/worker seams.
2. Draft the internally authenticated peer contract above and unsigned-entry proof adapter fixtures, scoped-master key/access strategy and fake persistence adapters. Review D4 peer accommodation and J3 origin/provenance deviation; resolve each before its affected code/slice. Do not reopen accepted J3/J4 detail or recall behavior.
3. Specify all-worker capability/fencing before first bind, additive schema owner files, controls and an evidence checklist. Inventory old direct SQL claimers as well as shared helpers: they may bypass a new claim interface.
4. Record S5 count/TTL/lifecycle questions for S5; exact-full issuer is already settled. Future invitation mechanics and membership/provider choices do not block S1/S1a or first-release J3.

**Contract/migration:** no production schema in S0; draft scoped row/binding/companion constraints, positive recipient-key guards, peer assertion verifier and worker capability matrix. Inventory effective row/column/role/API access separately from source grants. Legacy by-ID hooks and privileged callers must not expose scoped rows.

**Deterministic acceptance:** fake wrong-audience/scope/forged-browser-sender attempts have zero effects; two epochs leave one active pair; simulated old worker would skip an aggregator row and the proposed fence prevents access; profile key cannot become recipient; legacy baseline fixtures unchanged. These are future implementation tests, not checks run by this writing task.

**Release/rollback:** design/fixtures only; no runtime activation or PII. Keep the new path disabled. Roll back drafts/test scaffolding without changing existing paths. Real effective-access and deployed-worker proof are activation gates, not reasons to stop fake-data work.

**First item:** S0.1 offline characterization plus the failing peer/key/mixed-worker cases named at the top.

## S1. Unsigned chat entry and plain shopping link

*Rewritten for the 6 December owner decision; the earlier browser-proof S1 is superseded.*

**Owner/repo:** restaurant-agents peer leads; restaurant-frontend needs no S1 change (the town pages serve the link as is); OrdeloAgent has no S1 runtime change beyond the S0.1 fences.

**Ordered deliverables:**

1. Compose the separate `ORDELO_WA` customer entrypoint in restaurant-agents under D4 (ADR-0026), with its own receiving number, client and handlers, on the owner-selected unsigned public webhook. Do not borrow restaurant factory identity or rider/admin handlers.
2. Classify shopping versus other text deterministically (no LLM). A shopping message gets one reply per provider message id: the storefront town link `<storefront>/town/<slug>?via=wa` for a recognised town hint, otherwise `/town?via=wa`. The storefront base comes from `ordelo_config`, not a peer setting. Other text gets a fixed help reply.
3. The existing town pages already serve the link unchanged (extra query parameters are ignored). S2 carries `via=wa` with the basket to order creation for credit; it never selects saved data, a chat or an order.

**Contract/migration:** none. No claim, challenge, scope or peer-command tables; no peer→backend or backend→peer calls; no shared secret. The S0.1 peer envelope stays available for later phases that need a service call.

**Deterministic acceptance:** a shopping message with and without a town hint returns the matching link once, including provider redelivery of the same message id; unknown towns fall back to `/town`; the reply contains no sender number or token; two peer apps with fake inbox clients stay isolated; no rider/restaurant side effects; restaurant runtimes still reject the peer key and thread namespace.

**Release/rollback:** ship with the Ordelo number’s webhook pointed at the peer by hand. S1 alone must not be advertised as completed chat ordering (updates arrive in S3). Disable by pointing the webhook away; nothing else depends on it.

**First item:** construct the peer with two fake inbox clients and prove the plain-link reply and inbox isolation through the public handler seam.

## S1a. Scoped customer master and return choices

**Owner/repo:** OrdeloAgent owns storage/authorization/mutations; peer retrieves before restaurant; frontend owns confirm/change/Remember/Replace/Forget. Depends on S0 protections and an ownership check at the saved-details step (6 Dec: there is no entry proof to reuse); no checkout or S5 required for profile provisioning.

**Ordered deliverables:**

1. Implement reviewed dedicated scoped master, private binding and companion with empty first-use state. Enforce collision-safe non-phone/non-W key and one active inbox/sender pair across epochs. Never touch phone/W rows or consent.
2. Implement narrow independently authorized profile projection and versioned idempotent mutations; returning Alice gets confirmed pair and only explicitly remembered address, before selecting a restaurant.
3. Confirm pair atomically; keep its postcode separate from saved address postcode. Implement one-off draft use separately from actual scoped-master Save/Replace/Forget writes and faithful null clears.
4. Integrate J3 private server draft, scoped eligibility/town reader and opaque cookie/projection path; do not call existing cookie-writing eligibility/address branches unchanged for attributed J3. Keep existing pure web intact.

**Contract/migration:** additive protected scope/companion/binding and typed guards, or explicitly revisit storage if safe 12-character compatibility fails. `read`, `confirm_pair`, `remember`, `replace`, `forget` accept authenticated scope, request ID and expected version; only deliberate commands mutate saved state. No flat/instructions loss through legacy coercions. Source [details](implementation-plan.md#3a-ordelo-profile-and-return-choices) and [return note](returning-customer.md).

**Deterministic acceptance:** initial/return without order, no remember, remembered address, pair/address conflict, one-off change, Save/Forget race, stale response, duplicate provisioning/key collision, unsupported profile-key path and legacy by-ID attack. Decode actual J3 cookies after confirm/resume: no derived postcode/address in `ordelo_loc` or `ordelo_co`; parallel pure-web location stays. No J4-only Ben shopper link or legacy/order snapshot import.

**Release/rollback:** schema/access first, backend capability second, UI/peer enable last. No backfill of phone/W/order addresses. Before PII prove effective access including bypass callers. Independently disable enrollment/recall/mutation on incident, retain safe fresh shopping and existing order snapshots; keep compatible readers until pending mutations drain. Do not undo Forget by restoring a database-era snapshot as the profile.

**First item:** implement an in-memory profile mutation adapter and fake private binding, proving Save/Replace/Forget affects the scoped master representation only.

## S2. Scoped shopping and atomic order creation

**Owner/repo:** frontend leads attributed draft/scope propagation; OrdeloAgent owns transaction and idempotency; the `via=wa` marker supplies J3 credit only. Requires S1/S1a, P1 scope choice and explicit origin/provenance resolution before durable creation.

**Ordered deliverables:**

1. Add explicit basket scope to attributed navigation, checkout/resume/address and create; scope-aware server map prevents last-cookie-wins attribution across tabs. Preserve ordinary web’s branch. Today Stripe cancel returns to `/checkout?resume=1` without a basket selector. Correlate J3 cancel to the original authorized basket and quote, or offer a visible safe restart without choosing the latest cookie/cart. [Return URL](../../../utils_common/payment_ms/return_urls.py#L49)
2. Confirm final location, run existing eligibility/holds/availability/minimum rules, and freeze selected draft version before order creation. Saved profile changes never edit a committed order.
3. In the existing web transaction create fresh per-order W row, order/items and request snapshot plus the immutable exclusive Ordelo J3 credit (from `via=wa`) and Ordelo customer-sender association, any S1a profile association, and the independent page subscription; persist recoverable intents for any cross-store work. *6 Dec:* no chat/thread is known at checkout; S3 links the order to a chat afterwards.
4. Implement the [credit/report contract and actual source edges](implementation-plan.md#4a-exclusive-j3-accounting-credit-and-customer-sender): backend separate one-row credit projection (preserve shared operational views, Orders SSR and refresh summaries and their existing derived average), exclusive daily/monthly credited order count and existing reported Gross, preserving the existing cohort/definition, frontend Sales API/CSV/UI and proposed strictly platform-authorized Ordelo report; tenant allowlist injection is insufficient authorization. Label Orders count, Gross and existing average as fulfilment on initial render and after filters. Preserve tenant filters. Do not relabel monetary fields as Ordelo revenue/payout.
5. Preserve current payment destination/path and existing order-time cut behavior without new payout/split/formula; characterize order-creation compatibility with fixtures. Keep network payment generation outside order commit. Recover eligible same-key requests from original stored input/association; changed input conflicts. Adapt J3 premises checks to server draft rather than `co.address`.

**Contract/migration:** extend attributed request with opaque scope/draft version, never sender/profile key as authority. Recommend existing `web/ordelo` plus immutable entry provenance; this deviates from historical `whatsapp/ordelo` and needs explicit recorded resolution. Preserve W recipient, WEB thread, operational restaurant and existing payment mode, with current payee/cut behavior preserved and no new split/formula. Add association/intent constraints and fingerprint compatibility without re-keying old orders.

**Deterministic acceptance:** two J3 links and a pure-web tab, same restaurant/different modes; stale cookie response; changed postcode; paid restart; order/intent/quote failure points. Remember A → commit/lost response → Replace/Forget → eligible replay returns original W snapshot A. Expired/paused/paid/invalid replay can reject but never creates another association/order or restores saved A. Validate collection and delivery. **£20 J3 Sales and Orders.** For the eligible J3-only cohort, Ordelo Sales JSON/CSV/UI shows 1/£20 and SFCS Sales shows 0/£0. SFCS Orders shows 1 fulfilled / £20 fulfilment Gross and £20 existing average where shown, on SSR and after filter refresh. Assert unchanged tenant filters, payee and cut. Retry and later J4 preserve attribution. **Stripe cancel after a parallel checkout (S2/S4).** Start J3 payment, change checkout in a pure-web tab, then follow the J3 cancel return. With valid original authority, reopen that basket and quote. With missing or invalid original authority, show a safe fresh restart. Verify the pure-web tab remains intact.

**Release/rollback:** deploy compatible backend before attributed frontend, gate on capability and all-worker readiness before first bind. Preserve payment/fulfilment on committed orders during disable. Keep capable readers/intents; never “roll back” by changing order origin, recipient or association. No SFCS customer WA fallback/retry/error callback is allowed; Ordelo only. No required automatic update may be silently dropped to finish checkout.

**First item:** extend the create seam with fake context/draft resolution and failure injection around the existing transaction boundaries.

## S3. Automatic updates and order-scoped answers

**Owner/repo:** OrdeloAgent notifier/event/read model leads; peer owns sender and agent-thread adapter; frontend owns masked destination and page continuity. Requires S2 durable association; event/DTO tests may precede integrated checkout.

**Ordered deliverables:**

1. *6 Dec:* add the order→chat linking step (for example a “Get updates on WhatsApp” prefilled message from the order page, redeemed once by `ORDELO_WA`, as in J4). Decide with the owner whether rich J3 updates/answers need an ownership check at that step; until then the link grants J4-level progress/timing only.
2. Extend customer notifier with versioned aggregator projection, per-order sequence/subscription cursor and shared publish/sweep rules. Preserve independent page event history and restaurant callback behavior.
3. Build per-event direct-parity matrix for J3 proactive fields; implement approved stage visibility and transport/template selection. Do not forward raw webhook bodies.
4. Persist idempotent event→order-thread projection intent independent of outbound send. For the supported pickup revision, record an ordered durable revision or intent at the admin `restaurant_order_adjust_pickup` write. For payment, persist intent at the applied inbox commit or recover from that authoritative fact even if the first publisher never writes an event row. Use the same logical event key in live and repair paths. Maintain several active/past orders with per-order authority. [Pickup write](../../../ordelo_datamodels/restaurant_admin/restaurant_ready_adjust_notices.sql#L308) · [Payment inbox commit](../../../ordelo_datamodels/payment/record_payment_authorised.sql#L62)
5. Keep a protected pending question outside graph/model history. Fresh purpose-bound authorization, optionally browser-mediated, resumes the same question and order using current read-only data. Verify the bound chat and live entitlement before private hydration and before ORDELO_WA sends the answer. Insufficient proof yields no private hydration or send. This path works with delayed projection and before the first notification. If refresh fails omit cached codes/location. Private maps need bounded authorized current-assignment capability or are withheld.
6. Implement STOP/revoke checks, provider-acceptance versus delivery evidence, safe catch-up and operations outcomes. Scheduled repair follows ADR 0019.

**Contract/migration:** typed event/envelope and projection version, per-order ordering, unique event/subscription ledger, permission version and repair cursor. Initial recommended ambiguous-send policy preserves one attempted send unless idempotency makes retry safe; do not change restaurant at-most-once policy or promise exactly once. Additive event/cursor fields must have backward-readable semantics.

**Deterministic acceptance:** duplicate/reordered events and interrupted projection/send; live/sweep overlap; bind racing event; stale assignment after terminal state; two orders plus past-order question; refresh outage/revocation. No raw bearer grants/model traces; no early/stale code/location or arbitrary order lookup. J4 fixture can coexist but never gets rich data/tools.

Run **Protected pending reply before first notification** with projection and push delayed, wrong-order or stale proof denied, and later fresh purpose-bound authorization completing the original question to the bound chat. Run **Delivery pickup revision 18:10 → 18:30** through the supported admin +20 write. Assert a durable revision, updated page and authorized chat, and no stale reversion when older work runs. Run **Authorization committed before publish** through the applied payment inbox, inject process loss before the first background publish and assert no initial event row. Recovery must create one logical `payment_authorised` event, apply one effective projection and dispatch eligible work without reapplying payment/capture or duplicating sends. Drive these tests through the real write paths with offline fixtures and keep the provider-send ambiguity policy.

**Release/rollback:** activate only with all workers capable/fenced under S4; keep separate proactive-send and rich-read/hydration controls. On identity incident pause both as needed while retaining STOP and safe private page. Preserve cursor/ledger; resume with revalidation and bounded summary, never full-history flood or old direct callback replay.

**First item:** implement the deterministic J3 event field/visibility projection with fake clock/current-assignment reader through notifier's existing dispatch seam.

## S4. Integrated release and inflight recovery

**Owner/repo:** cross-repo release owner coordinates backend, peer and frontend implementers; operational owner supplies configuration/provider/job/privilege evidence. Requires S1/S1a/S2/S3, not S5/S6/F1/M1.

**Ordered deliverables:**

1. Verify source contract versions, additive schema/dependency order, protected master access, internal peer/inbox/audience keys and independent proof capability, frontend capability and return URLs. Obtain current operational evidence for real grants, receiving-number setup, message templates/window, installed jobs/wakeup target, collection capture and support ownership. Source merges and old reports do not prove readiness.
2. **Before first aggregator subscription:** enumerate every live publisher/claimer/dispatcher/sweep/process/revision. Upgrade all to supported channel behavior, or isolate/exclude aggregator work so old code cannot claim, backfill or terminally skip it. A flag in the new process alone is insufficient; if old code issues broad SQL, stop/drain it or enforce an exclusion it cannot bypass.
3. Deploy expansion → compatible backend/profile/claimers → unsigned public peer/protected internal adapter → attributed frontend → authorized bounded cohort/canaries. Keep new entry disabled until capable-worker and privacy gates pass.
4. Shadow and reconcile commercial Sales and the Ordelo credit report’s credited count and existing reported Gross separately from SFCS Orders fulfilment summaries against distinct order IDs and existing London-day/month/mode/cohort filters/definition, preserving cut/payee measures independently; switch API/CSV/UI together. Backfill only audited durable J3 evidence; legacy/unknown stays explicit. Retain credit-aware readers or isolate J3 during downgrade, never re-credit it to SFCS. Verify unchanged payment path/same receiving entity and existing order-time cut behavior; F1 is no launch prerequisite. No launch with a tag-only implementation; see §4a design.
5. Publish independent disable controls for entry, binds, profiles, proactive sends and rich read/hydration; classify committed unpaid, authorized and inflight orders. Specify recovery owner, audit evidence and compatible rollback artifacts.

**Contract/migration:** capability/version acceptance manifest and explicit claim eligibility by channel/version; no unsupported envelope reaches a legacy dispatcher. Preserve existing scheduling and idempotency ledgers. Recovery of any already `skipped` aggregator row needs audited intent/outcome review and dedupe, not bulk resetting attempts/status.

**Deterministic acceptance:** offline mixed-worker harness runs an old dispatcher that would mark `whatsapp_agg` skipped beside a new one. Under supported isolation, old worker cannot see/claim/backfill those rows, new worker processes once, restaurant/page work stays intact. Exercise worker downgrade/restart/sweep and validate no terminal skip, duplicate or lost bind. Repeat **Stripe cancel after a parallel checkout** and **£20 J3 Sales and Orders** from S2, and the S3 pending-reply and authoritative-write tests through the integrated offline recovery harness with fake transports. Inject the payment fault after applied commit with no customer event row, and drive the pickup test from the admin write. Preserve ambiguous-send handling. Run [full regression matrix](implementation-plan.md#8-acceptance-and-regression-matrix), including decoded cookies, profile/replay, J3/J4 mixed permissions and credited count/Gross versus fulfilment reconciliation. Offline Ordelo transport failures, repairs and retries must produce zero SFCS customer WA calls.

**Release/rollback:** release S0–S4 as one complete J3 product. On rollback keep a **capable reader/claimer**, or isolate/pause new channel work before any older image resumes. Do not let rollback reintroduce the skip placeholder. Disable new issuance/binds first; for identity/privacy incidents also pause rich answers and sends. Continue payment/kitchen/dispatch/page for inflight orders, retain intents and approved destination. Preserve exclusive Ordelo credit on all committed J3 orders; older reports must not silently count them under SFCS. No schema contraction/key removal until all old/new contracts and retained work drain; shared restaurant runtime changes follow its coordinated app-release rule.

**First item:** write the worker inventory/capability matrix and offline downgrade/fence test before enabling any new subscription.

## S5. Later web-order opt-in

**Owner/repo:** OrdeloAgent grants/subscriptions leads, frontend page action and peer single-Send invitation redemption complete it. Depends on S3/S4 foundations and phase-specific invitation lifecycle configuration before activation. **Not a first-release J3 prerequisite.**

**Ordered deliverables:**

1. Enforce accepted exact-full page access server-side; implement immediate one-Send redemption and finalize lifecycle configuration. Distinguish invitation issuance count, subscriber count and single-use consumption. No one-destination-per-order decision is inferred.
2. Authorized page issues purpose-bound verifier-only invitation; no ordinary page token in prefill or LLM. Alice may forward unused invitation to Ben.
3. One Send with a valid invitation immediately and atomically consumes under chosen policy and records only recipient/order progress-timing permission and cursor; opening/preview does nothing. No shopper/buyer/profile ownership link.
4. Add minimal outbound and Q&A DTO, stop/revoke states and bounded catch-up. Existing generic `status_only` view is too broad; exclude payment/contact/map/page paths and all private content before hydration.

**Contract/migration:** invitation issuer/consume and minimal recipient-status contracts; recommend per-invite single use, bounded expiry, replay-idempotent consume, scoped idempotent STOP and minimal retention, all clearly proposed mechanics. Schema already allowing `wa_handoff` is not an implemented consumer. Preserve J3 attribution and buyer grant.

**Deterministic acceptance:** Alice web → forwarded unused invite → Ben presses Send once with valid invitation → immediate progress/timing only, including denied item/total/address/code/map/link questions. Assert no additional tap/challenge/login/proof step. A forged claimed sender with a valid invitation demonstrates the documented residual; no rich/profile/buyer access follows. Invalid token, duplicate consume, wrong purpose, expiry/revoke, races and stop do not broaden scope. Alice's page and Ben's different rich J3 order remain unchanged. Test multiple invitations according to chosen count policy without assuming one invite equals one subscriber limit.

**Release/rollback:** capability first, issuer UI last; own S5 enable control. Disable new mint/consume if needed, preserve truthful stop/status/page behavior and J3 release. Never promote existing invite recipients or reset consumed invitations during rollback.

**First item:** implement a fake invitation-consume state machine and minimal DTO tests; see [opt-in contracts](opt-in-plan.md#final-owner-decision-and-trust-boundary) and [release/acceptance](opt-in-plan.md#release-rollback-metrics-and-offline-acceptance) for detailed contracts and policy defaults.

## S6. Optional chat location and address intake

**Owner/repo:** peer captures input; OrdeloAgent resolves/validates and owns profile/draft writes; frontend shows correction and eligibility. Depends on scoped draft/profile and S2 address rules. S5 is independent; optional new input does not gate ordinary town/postcode ordering.

**Ordered deliverables:**

1. Add explicit optional pin/free-text input and bounded resolver adapter; document uncertainty and provider failure. Existing restaurant shared-pin handler logs a reverse-geocode result but is not Ordelo profile persistence.
2. Suggest town/postcode; resolve conflict with confirmed pair, remembered address or current draft; require confirmation before updating confirmed pair/checkout.
3. Write a one-off validated checkout draft by default. Only explicit Remember/Replace writes scoped master. Retain fixed postcode/sector, server-controlled centroid/minimum and approximate-pin warning rules.
4. Keep chooser/collection and manual address correction usable when lookup fails. No hidden import into phone rows or direct restaurant callbacks.

**Contract/migration:** normalized hint/result includes precision/freshness/failure, not authority; reuse existing backend eligibility/address DTOs behind bounded adapter. No new schema required unless approved scoped address extension fields need it. Provider/geocoder implementation is replaceable; choose one saved-address baseline, not a mirror.

**Deterministic acceptance:** stub exact/partial/out-of-sector/no-result/timeout; matching/conflicting pair and saved postcode; one-off versus Remember/Forget; stale resolver response; profile changed during checkout; failed geocoding never claims door precision or bypasses eligibility. Assert J3 cookies/parallel-web invariant.

**Release/rollback:** enable optional intake separately after confirmed flow passes. Disable resolver/pin entry without affecting typed town/postcode/address, saved choices, J3/J4 or committed orders. Retain explicit precision on existing snapshots; never reinterpret approximate historical pins as exact.

**First item:** write the resolver/correction acceptance table using controlled coordinates, then implement the fake adapter; see [S6 journey](location-and-membership.md#s6-customer-journey-proposed) and [acceptance](location-and-membership.md#s6-acceptance-pack-to-implement-not-run-in-this-review).

## F1. Separately scheduled finance review

**Owner/repo:** finance/product owner reviews business interpretation; OrdeloAgent backend/payment/report implementer maps source contracts; frontend report implementer owns labels/CSV consistency. Schedule **after S4**, independent of S5/S6/M1. It is not a primary J3 prerequisite beyond normal payment/cut compatibility. [Finance review](finance-review.md) holds the detailed review; no settlement implementation is commissioned by this phase.

**Ordered deliverables:**

1. Inventory existing order-time total/restaurant-cut/commission facts and exact source paths with fake orders; distinguish owner-described order-creation behavior from statically demonstrated code. Record current receiving entity/payment/capture/refund paths without changing them.
2. Reconcile the accepted axes: J3 credit exclusively Ordelo, operational fulfilment SFCS, unchanged payee and existing cut. Compare order-time economic snapshots against operational reports, exclusive-credit Sales/CSV and any exports. Existing reported Gross already follows the sole credited party with order count; reconcile it now under its current definition/cohort. Credited sales are not revenue, cut, payout, gross proceeds or a new entitlement; F1 approves no new settlement definition.
3. Review delivery/collection, cancellation/refund/partial-refund/retry cases where supported; identify how existing accounting represents them. If policy or source is missing, record a proposed contract and explicit owner question rather than inventing a formula or implying refund support exists.
4. Produce review findings, concrete follow-up tickets and any separately required monetary-policy decisions. No new payout/split/formula/commission rate, merchant reconfiguration or settlement is approved; a future change needs its own plan/authorization.

**Contract/migration:** review existing stored order-time economics and idempotent payment references; an immutable review snapshot is proposed, not a claim that an immutable economics ledger exists today; no migration, reprice/backfill, recut of old orders or transfer of money. Any future report correction must preserve auditability and the exclusive-credit/fulfilment distinction. Current S2/S4 deliver payment/creation compatibility now and do not wait for F1.

**Deterministic acceptance:** fixture J3 SFCS-ASDF-20 has Ordelo credit but identical existing payment destination/path and order-time cut as the equivalent current checkout; retry cannot recalculate committed economics. Ordinary web + J4 and direct restaurant retain baseline. Reconcile existing credited count/Gross without double counting and distinguish credited sales from revenue, cut, payout and actual proceeds; refund examples match supported current source or are labelled unanswered. No changed monetary behavior is approved by a successful review.

**Release/rollback:** review artifacts only; no settlement deployment. Existing J3/payment/fulfilment continues. If a report interpretation is corrected later, version/reconcile it and retain the previous audited artifact; never undo accepted Ordelo credit or mutate immutable economic snapshots to force a report balance.

**First item:** build a source-linked table of order-time economic fields, current payee/payment/capture/refund edges and report measures using offline fixtures, then review it with the finance owner.

## M1. Optional membership follow-on

**Owner/repo:** future backend account/link owner in OrdeloAgent, frontend account UX, peer proof/recovery integration. This is a bounded **future plan**, not authorization to build sign-in/provider integration now. Depends on stable protected profile seam and explicit future linking/benefit/retention policy; no first-release gate.

**Ordered deliverables and staged acceptance:**

1. M1.0 design provider-neutral verified `(issuer,subject)` link records and account/profile separation using fake proofs. Decide permitted claims, account/session lifecycle, linked-profile cardinality, recovery and benefits. No contact/email/name match auto-merges.
2. M1.1 prove the current scoped profile/binding **and** independently authenticated account in one short-lived, audience/purpose-bound link flow. Atomic unique-link/conflict handling; repeat request idempotent. Tests reject forwarded proof, stale session, wrong audience and concurrent accounts claiming one profile.
3. M1.2 add explicit unlink, device/session revocation and recovery. Stage tests for unlink while shopping, shared device, lost WhatsApp access, recycled sender, account deletion and two identities with overlapping order interests. Never transfer another person's profile/history or J4 interest into ownership.
4. M1.3 only after separate approval choose a provider and implement an adapter/optional UX. Guest ordering stays available. Membership benefits require explicit scoped decisions; no automatic order-grant, rider-contact or notification upgrade.

**Contract/migration:** additive private provider-link/session records reference the stable internal profile through a narrow verified link seam; provider subject/token never becomes `cust_id` or W recipient. Model account deletion separately from profile/WhatsApp unlink and legal order retention. No provider-specific schema/Google implementation selected here.

**Release/rollback:** fake adapter/state machine first, then bounded optional cohort after approved policy and operational setup. Independent account/link/benefit switches; disabling login leaves guest, existing W orders and J3/J4 permissions intact. Invalidate compromised sessions/links without erasing immutable orders or another recipient's subscription. Keep a compatible link reader or retire sessions before downgrade. Unlink is reversible only by fresh proof; deletion/erasure cannot be “rolled back” by resurrecting a forgotten address.

**First item when commissioned:** define link/unlink proof and conflict state machine with fake issuers, then validate it against [future membership scope](location-and-membership.md#separately-deferred-phase-m-optional-membership) and [migration/rollback](location-and-membership.md#migration-rollback-and-future-acceptance); do not start provider SDK work now.

## Execution decisions and evidence

| Decision type | Practical recommendation / required evidence | When it gates work |
|---|---|---|
| Accepted owner behavior | Preserve J3 rich/J4 capped/return-choice/operational restaurant boundaries and exclusive Ordelo J3 credit/sender; implementation cannot narrow or broaden them silently | All slices |
| Owner architecture resolution | D4 peer accommodation and proposed `web/ordelo + entry provenance` deviation need recorded resolution; accepted `ORDELO_WA` peer identity stays separate from the operational restaurant | Before affected runtime/durable creation, not before offline fixtures |
| Implementer mechanics | Recommend explicit per-basket scope, one active binding pair, versioned server draft, transactional profile/association writes, per-order cursor and typed DTOs. Exact key/schema/assertion transport chosen after compatibility review | Before the affected contract is implemented; no universal identity framework needed |
| Configurable security defaults | Recommend short-lived single-use browser challenges/invitations, context no longer than checkout, revocable recognition and bounded retained proofs. Pick explicit values in fake tests/config drafts; no numeric owner policy is implied | Operational/owner review before those lifetimes activate for customers; not a reason to leave the phase unplanned |
| S5 policy | Only someone with full access to the order page may mint J4 invitations; the server must verify exact `full`, never recovered/status-only or cookie presence. Invitation/subscriber counts, completed-order eligibility, TTL and STOP/revoke/retention scope need explicit decisions | S5 activation only |
| Monetary scope | Current payment path/same entity and existing owner-described order-time cut are accepted unchanged. F1 reviews economics/reports/refunds without changing settlement; Ordelo credit never implies all proceeds | F1 is separately scheduled after S4; S2/S4 preserve existing payment/cut compatibility and implement exclusive existing count/Gross credit now |
| S6 choices | Resolver timeout/precision implementation can be selected by implementer; optional input/storage/privacy changes must stay within accepted confirmation/remember scope | S6 only |
| M1 policy | Provider, link cardinality, recovery, account deletion, historical claims and benefits require future explicit scope | M1 implementation/activation only |
| Operational proof | Current effective privileges/J3 proof and internal service boundary, all worker revisions/fencing, jobs, number/templates, real-device UX, collection capture, returns, monitoring/support and privacy retention | Before relevant production capability, not asserted from local files |

This is a complete execution plan with explicit activation decisions, not a claim that implementation gates passed. Record subsequent answers in [decisions](../../ordelo-whatsapp-aggregator/decisions.md), add/supersede ADRs without rewriting accepted history, and update the affected contract/source documentation together. The detailed [implementation acceptance matrix](implementation-plan.md#8-acceptance-and-regression-matrix) remains the common release checklist. Main chat owns final independent verification of this roadmap and the companion phase plans.
