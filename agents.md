# OrdeloAgent — Agents, Modules, and How Things Fit Together

> **Telegram layer:** [interactive guide](docs/telegram-layer.html) and [agent context](docs/telegram-layer.md) cover the restaurant-admin and rider bots, webhook routes, the bot registry, invite and rider-link flows, database-function (RPC) pattern and R5-R6 availability pauses. Add to the change log there whenever the Telegram layer changes.

> **Rider invite links:** given a rider phone number, run `python scripts/create_rider_invite.py <phone>` (venv active, `PYTHONPATH="$PWD"`) and return the printed `t.me/ByteloopRidersBot?start=ri_...` URL; it is personal (send privately), and `?start=join` is the common link that still asks for the phone. Details: `.claude/skills/database-operations/SKILL.md` ("Rider invites").

> **Alerts and notifications:** [interactive guide](docs/alerts-and-notifications.html), [agent context](docs/alerts-and-notifications.md), and [canonical vocabulary](GLOSSARY.md) cover customer progress, restaurant-app callbacks, rider/admin alerts and overwatch. Existing transport statuses must not be described as confirmed message delivery.

> **Web ordering implementation:** see the [interactive playground](docs/web-ordering-playground.html) and [matching agent context](docs/web-ordering-playground.md) for checkout identity, tables, payment/fulfilment flows and differences from the separate proposal.

> **Restaurant mode (ADR 0023):** [operator guide](docs/restaurant-mode.md) and [interactive playground](docs/restaurant-mode-playground.html) cover live / test / closed, admin memberships and testers, how hours and city edits are applied in each mode, the refused direct writes, `python -m ordelo_env` and order intake.

> **Payment services and testing:** [human guide](docs/test-orders.html) and [agent context](docs/test-orders.md) document the retained `payment` and `wrenPayment` endpoints. Only an exact `TEST3100` item selects test for a new order; test delivery offers go only to eligible riders in town `dummy`. There is no retrospective order repair requirement.

This document maps the codebase structure and explains how agents, webhooks, messaging, and data layers work together. Use it as your starting point and as a quick index for searching code.

## Service identities

Use the [shared service vocabulary](GLOSSARY.md#service-identities-and-routing) when interpreting requests, selecting routing targets and reporting service status. Match the requested route to its exact `ordelo_env` target before switching.

| Preferred name | Names used in requests | `ordelo_env` target | Project and entry point |
| --- | --- | --- | --- |
| **Ordelo app URL** | `ordelo_api`, Ordelo backend, rider agent | `ordelo_api` | OrdeloAgent (this repository). [FastAPI entry point](watomation/fapp_ordelo_agent.py) |
| **rider-waba** | Main WhatsApp, Bloop WhatsApp | `ordelo-backend` | OrdeloAgent (this repository). [WhatsApp webhook app](watomation/fapp_ordelo_agent.py) |
| **ordelo-customer waba** | `ordelo-agg-waba`, Ordelo customer agent | `ordelo_wa_api` | [`restaurant-agents/apps/ordelo_agg`](../restaurant-agents/apps/ordelo_agg/). [`ordelo-wa-agent` entry point](../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/main.py) |
| **Ordelo customer WhatsApp webhook** | Customer WABA webhook, Meta callback | `ordelo_agg_waba` | [`ordelo-wa-agent` webhook app](../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/app.py) |

In a routing request, **Ordelo backend** means `ordelo_api`. The exact CLI target `ordelo-backend` selects rider-waba. **Ordelo-customer waba**, **ordelo-agg-waba** and **Ordelo customer agent** mean `ordelo_wa_api` (`ORDELO_WA_APP_URL`). When the request explicitly names the customer WhatsApp webhook, use `ordelo_agg_waba`. See the [service registry](config/environments.yaml).

## Local testing and routing

Follow the [local testing runbook](docs/local-testing-runbook.md) for startup, shell preparation and Cloudflare Tunnel routing. Use `python -m ordelo_env` for service routing and restaurant mode (all switching rules are in `ordelo_env/switchboard.py`; the CLI, `watomation/routers/sys_admin_env.py` and the environment watch route `watomation/routers/env_hooks.py` are thin callers; restaurant names come from the database, not the YAML); use the sys-admin page or membership RPCs for the regular admin roster. Direct UPDATEs of the derived restaurant fields are refused.

**Local test hosts (Cloudflare Tunnel).** All services normally run locally in the Rex pane `RunServices`; use these hosts for local testing and verification. Config excerpt and switching steps: [runbook](docs/local-testing-runbook.md).

| Hostname | Local service | What runs there |
| --- | --- | --- |
| `https://rest-agent-test.ordelo.app` | `http://localhost:3101` | ordelo-wa-agent, an app of the restaurant-agents project (`apps/ordelo_agg`); start command in the [runbook](docs/local-testing-runbook.md#projects-and-ports) |
| `https://elas-agg-test.ordelo.app` | `http://localhost:3101` | same 3101 process |
| `https://rider-agent-test.ordelo.app` | `http://localhost:3100` | OrdeloAgent (`watomation/fapp_ordelo_agent.py`) |
| `https://restaurant-test.ordelo.app` | `http://localhost:3000` | restaurant-frontend (Next.js) |

## Related projects

These repositories are sibling checkouts under `/Users/basavaraj/bloop`.

- [restaurant-frontend](../restaurant-frontend/) — the Next.js restaurant frontend for storefronts, checkout, order status, and frontend session validation.
- [restaurant-agents](../restaurant-agents/) — the restaurant WhatsApp ordering agents. Inspect this repository for customer conversations, active threads, and endpoints called by OrdeloAgent.
- [payment-service](../payment-service/) — the live payment service (`payment`).
- [wren-payment-service](../wren-payment-service/) — the test payment service (`wrenPayment`). See the [test-order guide](docs/test-orders.md) for how OrdeloAgent selects the payment service.

Trace cross-project issues through these folders as needed, reading each project's `AGENTS.md` before working there. WhatsApp ordering session validation runs from the frontend's `/api/verify-session` through OrdeloAgent's `/order-hooks/get-active-thread/{rest_ref}/{recipient}` to the restaurant agent's `/thread-hooks/get-active-thread/{rest_ref}/{recipient}`; OrdeloAgent resolves the restaurant service using `ordelo_config.<REST_REF>_APP_URL`.

### Bloop project zips

Use the project-local [zip-transfer skill](.agents/skills/zip-transfer/SKILL.md) to export tracked files, a commit snapshot, or uncommitted changes from OrdeloAgent, restaurant-agents and restaurant-frontend. It defaults to the workspace's `zips/` directory and validates the Git-selected file inventory. Inspect the archive before importing. A delta checkpoints local project work in Git and leaves the imported changes uncommitted. An explicit full refresh replaces the selected project folders and commits them from the Bloop root.

## Project Skills

- **[telegram-api](.claude/skills/telegram-api/SKILL.md)** — Use for migrating this project's WhatsApp/PyWa messaging and handlers to Telegram with aiogram 3.31.0, or implementing Telegram interactions. Includes the Ordelo message inventory, official API documentation links, implementation examples, and source references for six FastAPI/aiogram repositories. Read the skill before Telegram migration work; preserve existing delivery/payment rules and LangGraph state.
- **[ordelo-menu-refresh](.claude/skills/ordelo-menu-refresh/SKILL.md)** — Use to re-price a `<rest_ref>_menu` against the restaurant's Deliveroo capture: Deliveroo list price in `price`, our price in `discounted_price`, items no longer sold go out of stock (never deleted), new items inserted, missing images mirrored to S3, with snapshot, guarded SQL and rollback.
- **[ordelo-seo](.claude/skills/ordelo-seo/SKILL.md)** — Use after a confirmed menu change or to publish and refresh search and food discovery pages: research restaurant profiles, classify dishes offline, list page candidates, `check` copy, run the delivery-coverage audit, `sync` to the database (dry run first, one explicit first release; live writes need the owner's go), print the Google Business Profile ordering links and report Search Console results. Script: `.claude/skills/ordelo-seo/scripts/seo.py`; plan `plans/ordelo-search-discovery.md`.
- **[Verify test order on local setup](.claude/skills/verify-test-order-local-setup/SKILL.md)** — Use to verify a change end to end on the local setup: place a TEST3100 order on the Strikers storefront, simulate payment, accept/decline and deliver through Telegram Web, and check the tracking page, logs and database.
- **[rider-survey](.claude/skills/rider-survey/SKILL.md)** — Use to send a Telegram survey or readiness check to riders, report on it, remind non-responders, close it, retry failed sends, or invite riders to the `/demo` practice delivery (rider bot) or practice order (restaurant bot) and report on demo results, with `python -m ordelo_surveys` (package `ordelo_surveys/`). Includes the preflight, approval gate and troubleshooting; reference in [docs/telegram-surveys.md](docs/telegram-surveys.md).
- **[Telegram Vertification Loop](.claude/skills/telegram-vertification-loop/SKILL.md)** — Use to verify aiogram handlers, callbacks, webhooks, and database-backed Telegram actions with offline tests and clearly scoped live evidence.


## High‑Level Overview

- Domain: On‑demand delivery for restaurants with WhatsApp as the primary interface for riders/customers and a backend orchestrated via LangGraph + Postgres.
- Core runtime: FastAPI app integrates a WhatsApp client (pywa_async) and exposes webhook routes that are triggered by DB events (Supabase/Postgres) and third‑party services.
- Agents: LangGraph agents coordinate delivery workflows, persist state via a Postgres checkpointer, and interact via tools (send instructions, verify codes, live tracking links, etc.).
- Data: Supabase (Postgres) for delivery tables and functions; HTTP REST and direct pool (psycopg_pool) for reads/writes. Live location events captured from OwnTracks; location routing via webhooks.


## Key Components

1) FastAPI + WhatsApp Integration
- App entry: `watomation/fapp_ordelo_agent.py` — sets up FastAPI, configures WhatsApp client, registers message/callback/flow handlers, and includes routers:
  - Delivery webhooks: `watomation/routers/delivery_hooks.py`
  - Location hooks: `watomation/routers/location_hooks.py`
  - Twilio/web onboarding helpers: `watomation/routers/twilio_webhook.py`
- WhatsApp handlers:
  - Messages: `watomation/on_message_wa_handler.py` (`process_wa_msg`), plus utility commands (`/test`, `/reset`, `/live`, `/flow`).
  - Callback buttons: `watomation/on_callback_wa_handler.py` (`dispatch_response`) for Accept/Decline dispatch; `rider_request_location`.
  - Flows (WA Flows): `watomation/on_flow_request_wa_handler.py` (Customer address capture) and `watomation/on_flow_request_postcode_search.py` (Postcode search).

2) Agents (LangGraph/LangChain)
- Rider Agent orchestration:
  - Graph + Tools: `ordelo/agents/rider_agent.py` — tools and graph for the inflight rider journey.
    - `send_delivery_instructions` — initial pickup/dropoff instructions.
    - `verify_restaurant_confirmation_code` — confirms pickup and marks `delivery_dispatch.status='pickedup'`.
    - `verify_customer_confirmation_code` — completes delivery and calls `dispatch_complete_func`.
    - `notify_pickup_time_adjusted` — notifies the inflight rider when the restaurant adjusts the pickup time (reads `pickup_time` from graph state, refreshed via `state_update_dict`).
    - `cancel_delivery_before_pickup` — rolls back an assigned dispatch pre‑pickup and reopens dispatching.
    - `terminate_delivery_job` — closes the delivery job/thread without a tracking link.
    - `request_rider_current_location` — sends the WhatsApp current-location prompt; only called when `wa_location_request_id` is set in graph state (see `ordelo/wa_location.py`'s `WaLocation._prompt_rider_via_agent`), so every location ask stays in the agent's thread history.
    - Graph control nodes: `agent_node`, `respond_node`, `ToolNode`.
  - Runner helpers: `ordelo/agents/agent_runner.py` —
    - Invoke graph per message: `run_rider_agent_w_custom_msg`
    - Initialize graph for accepted job: `init_ordelo_graph`
- General chat (Byteloop): `ordelo/agents/byteloop_agent.py` — minimal ReAct agent used for non‑delivery conversations.
- Shared LLM/utilities: `utils_common/lg_utils.py` — prompt builders, LLM instance, config/thread helpers, message/state utilities.

3) Application Handlers (Delivery Utilities)
- `ordelo/agent_app_handlers.py` — glue between graph tools, WhatsApp, and DB/Webhooks:
  - Generate OwnTracks start/stop config URLs: `create_start_job_config`, `create_stop_job_config`
  - Delivery instructions: `_send_delivery_instructions`
  - Rider event webhooks: `post_rider_event_customer_cc`, `post_rider_event_restaurant_cc`
  - Live map URL: `get_live_map_location_url`
  - Initial accept/decline handler: `initial_handle_of_rider_response`
  - Live location check: `is_live_location_enabled`

4) Webhooks and Routers
- Delivery hooks: `watomation/routers/delivery_hooks.py`
  - Dispatch to rider WA message: `wa_send_delivery_dispatch_request_to_rider`
  - Inflight init (DB trigger → init graph, rider notify): `delivery_inflight_graph_init_hook`
  - Missed dispatches notify + flag: `notify_missed_dispatches_hook`
  - Food ready notify via tool call: `notify_food_ready_for_pickup`
  - Pickup-time adjust (admin changes an already-set pickup time): `admin_order_reciept` sends +10/+20 buttons (`/AdminAdjustPickupTime{10,20}`) → `on_callback_wa_handler.admin_adjust_pickup_time` sets `delivery_summary.restaurant_confirmation_status='restaurant_pickuptime_adjusted'` → `trigger_restaurant_updates` → `restaurant_confirmation_flow` (`trigger_reason='restaurant_pickuptime_adjusted'`) → `_handle_restaurant_pickuptime_adjusted` resolves the inflight rider and runs `notify_pickup_time_adjusted`.
  - Delivery timed out notify: `delivery_timedout`
  - Availability enquiries (DB scheduled jobs → webhook → WA fan-out):
    - `shift_availability_enquiry_hook`
    - `admin_availability_enquiry_hook`
- Location hooks: `watomation/routers/location_hooks.py`
  - Live map redirect (Google Maps or map page): `live_location_map`
  - Rider zone events to restaurant webhooks: `notify_rider_location_event`
  - Prompt rider if tracking null/outdated: `notify_rider_null_or_outdated_location`
- Twilio/web onboarding: `watomation/routers/twilio_webhook.py` and `utils_common/waba_es/`
  - WhatsApp Embedded Signup page + callback pipeline
  - Facebook Graph API integrations to onboard phone numbers and verify setup

5) Data, DB Helpers, and Models
- Supabase/Postgres settings and pool: `config/pg_setting.py`
  - Provides `pg_settings.client` (Supabase REST client) and `get_pool()` for async psycopg_pool.
  - Vector store integration (PGVector) configured but not central to rider flow.
- DB utilities (REST + pool): `utils_common/db_utils`
  - REST wrappers and SQL filters: `sbase_rest_ops.py` (call functions, select/insert/update/delete)
  - Async pool helpers: `sbase_pool_ops.py` (insert model, execute arbitrary SQL)
  - Realtime ref (example): `sbase_realtime_ref.py`
- Threading and LangGraph checkpointer
  - Threads table helpers: `utils_common/thread_management/thread_handler.py`
  - Checkpointer init script (one‑time): `utils_common/thread_management/initialize_db.py`
- Data models (Pydantic): `ordelo_datamodels`
  - Delivery and dispatch models: `delivery_pymodels.py`
  - Location model for OwnTracks payloads: `location_pymodels.py`
  - SQL: schema, functions, jobs in capability folders under `ordelo_datamodels/` (see `ordelo_datamodels/README.md` and the SQL standard below)

6) Configuration and Settings
- Central import hub: `config/__init__.py`
- Project: `config/project_setting.py` (base URL, project root)
- WhatsApp Business: `config/waba_setting.py` (business account, provider, catalog helpers). Offers `_async_wa_client` and `_sync_wa_client`.
- Postgres/Supabase: `config/pg_setting.py` (URIs, REST URL/key, async pool)
- Webhook URL building: `config/params.py` (`get_webhook_url(rest_ref, type)`)
- LLM model/keys: `config/llm_setting.py`
- Logger wiring: `config/logger_setting.py`
- AWS Secrets loader: `aws_setting.py` (loads all env into `agent_env`)

7) Edge Functions (Supabase Deno)
- App Runner manager: `utils_common/edge_functions_sbase/edge_app_runner_manager.ts` — pause/resume AWS App Runner services via signed edge function.
- OwnTracks ingest: `utils_common/edge_functions_sbase/edge_owntracks-webhook.ts` — push incoming OwnTracks JSON to `pgmq_public.send('owntracks')` queue.


## End‑to‑End: How the Pieces Work Together

1) Dispatch → Rider (Accept/Decline)
- DB trigger calls webhook: `POST /delivery-hooks/delivery-dispatch` with a list of dispatch payloads.
- `delivery_hooks.wa_send_delivery_dispatch_request_to_rider` builds “Accept/Decline” buttons with JSON callback payloads. Rider receives a WhatsApp message.
- Rider taps a button → WhatsApp Callback → `watomation/on_callback_wa_handler.dispatch_response`.
  - Validates the order still exists in `delivery_summary`.
  - If the order is already inflight:
    - Same rider + **Decline for the same `dispatch_id`** → treat as **pre‑pickup cancellation** and allow through.
    - All other taps are blocked with “already on job / taken by another rider”.
  - For non‑inflight orders, forwards to `ordelo/agent_app_handlers.initial_handle_of_rider_response`.

`initial_handle_of_rider_response` performs lightweight DB transitions:
  - Accept on `delivery_summary.status='unassigned'` → `delivery_dispatch.status='accepted'`.
  - Decline:
    - If the decline targets a dispatch already `status='assigned'`, `dispatch_actions.respond_to_offer` (the shared Accept/Decline path) forces `request_cancel_confirmation` by running the rider graph with `cancel_request=True` (no LLM, no system message); the rider then confirms Yes and the agent calls `cancel_delivery_before_pickup`.
    - Otherwise it marks the dispatch `status='declined'`.

2) Becoming Inflight and Initializing the Agent
- When a rider is assigned (DB transitions to inflight), a DB trigger calls `POST /delivery-hooks/delivery-inflight-graph-init` with `delivery_detail`.
- The route schedules:
  - Restaurant notification webhook (`post_rider_event_inflight`).
  - LangGraph init (`init_ordelo_graph`) which:
    - Seeds messages so the agent sends delivery instructions; it does not create a tracking checkpoint.

3) The Rider Agent Flow in Practice
- Tools available:
  - Send instructions (pickup/drop + meta), and offer “Pickup/Dropoff Location” buttons which round‑trip back to agent via callback.
  - Native WhatsApp current-location responses are handled by `on_wa_location_handler` only when an authorised WaLocation request is pending.
  - Verify restaurant and customer confirmation codes; on success the customer/restaurant webhooks fire and DB status is updated (`dispatch_complete_func`).
  - Pre‑pickup cancellation:
    - `cancel_delivery_before_pickup` calls `dispatch_cancel_before_pickup`, reopens dispatching and closes the rider thread at once. The reason is a button handled by `ordelo/cancel_reasons.py` (`rider_cancel_reason_set`), with no agent and no thread. The job card is redrawn by `ordelo/rider_job_card.py`; a No tap, an expired confirmation or typed text goes through the `restoreCard` graph node (the transient state field `card_note` carries its one-line note).
- On each incoming rider message, the WA handler `process_wa_msg` locates the active thread for that rider and runs `run_rider_agent_w_custom_msg(recipient, human_msg=..., thread_id=...)`.
- The agent responds either directly (respond node → WhatsApp) or by executing tools (ToolNode), which themselves perform WhatsApp sends and DB operations.

4) Live Location
- The rider agent asks for a WhatsApp current location when an authorised request is pending (`request_rider_current_location`). It has no tool that starts or stops OwnTracks; `send_start_live_tracking_link` and `end_delivery` are defined but not registered in `_rider_agent_tools`.
- OwnTracks webhook (either custom or Supabase edge) enqueues location; separate processes persist to `rider_location` and/or emit zone transitions into `rider_location_event`.
- Restaurant/customer webhooks for zone transitions are emitted from `location_hooks.notify_rider_location_event`.
- Live map URL can be requested: `/location-hooks/live-location-map/{order_number}` resolves current lat/lon and redirects to Google Maps.

5) Ending the Job
- After successful customer confirmation code verification, the agent calls DB function `dispatch_complete_func` and marks WA thread inactive.
- `/reset` command exists to force thread reset; `/cleardis` calls a Supabase RPC to clear dispatch for testing.

6) Scheduled Availability Enquiries (DB → API → WhatsApp)
- Two non-critical “availability enquiry” flows are run via scheduled Postgres functions (typically via pg_cron) that call FastAPI endpoints.
- Shift enquiry (riders):
  - SQL function: `ordelo_datamodels/dispatch/enquire_shift_availability.sql` (`enquire_shift_availability()`)
  - Webhook endpoint: `POST /delivery-hooks/shift-availability-enquiry`
  - Handler: `watomation/routers/delivery_hooks.shift_availability_enquiry_hook`
  - Action: sends the `shift_availability` template with Yes/No quick replies.
- Admin enquiry (restaurant admins):
  - SQL function: `ordelo_datamodels/restaurant_admin/enquire_admin_availability.sql` (`enquire_admin_availability(p_rest_ref_list VARCHAR[] DEFAULT NULL)`)
  - Webhook endpoint: `POST /delivery-hooks/admin-availability-enquiry`
  - Handler: `watomation/routers/delivery_hooks.admin_availability_enquiry_hook`
  - Action: sends the `alert_order_notification_resolve` template with a single quick reply.
- **Timeout behavior:** these endpoints respond success immediately and perform WhatsApp fan-out using FastAPI `BackgroundTasks` to avoid database-trigger HTTP timeouts.


## Runtime boundaries

The [glossary](GLOSSARY.md) owns business vocabulary. The [database capability index](ordelo_datamodels/README.md) identifies table and workflow owners.

- A database trigger reacts to a row change. A scheduled job selects work on a timer. A database RPC exposes an operation such as deciding an order or assigning a rider. The assignment job writes the winning dispatch and creates the inflight row. Its insert trigger calls the delivery webhook. [Assignment job](ordelo_datamodels/dispatch/job_assign_dispatch.sql) · [Inflight trigger](ordelo_datamodels/dispatch/delivery_inflight.sql)
- The delivery webhook schedules payment capture, the kitchen receipt and rider graph initialization as in-process background tasks. The rider messaging adapter handles transport. LangGraph checkpoints persist graph state under the rider thread ID. [Delivery hook](watomation/routers/delivery_hooks.py) · [Graph runner](ordelo/agents/agent_runner.py) · [Rider messaging interface](ordelo/rider_messaging/port.py)
- The customer outbox claims an outbound callback before making the request. The Telegram inbox claims selected inbound updates before running their handlers. Both track processing outcomes. [Customer notifier](utils_common/notify/customer_notifier.py) · [Telegram inbox](channels/telegram/inbox.py)
- Restaurant onboarding covers ordering configuration and can include WhatsApp Embedded Signup. Rider registration stores applications. Dashboard access and rider payout reports are separate operations capabilities. [Web-only onboarding](docs/onboarding-web-only-restaurant.md) · [Embedded Signup](watomation/routers/twilio_webhook.py) · [Rider registration](ordelo_datamodels/core/rider_registrations.sql) · [Dashboard sessions](ordelo_datamodels/admin_dashboard/auth_sessions.sql) · [Rider payout report](ordelo_datamodels/admin_dashboard/get_rider_payout_report.sql)
- Every schedule is a pg_cron job that POSTs a thin `*-hooks` route; the FastAPI app runs no timer or polling loop. [ADR 0019](docs/adr/0019-scheduled-work-is-owned-by-pg-cron.md) · [Sweep hooks](watomation/routers/sweep_hooks.py) · [Hook seam](ordelo_datamodels/platform/app_hook_post.sql)
- Menu configuration and delivery pricing sit alongside ordering. Byteloop is the general chat agent. Platform jobs handle deployment and infrastructure operations. [Menus](ordelo_datamodels/core/menus.sql) · [Delivery pricing](ordelo_datamodels/delivery/delivery_pricing_detail.sql) · [Byteloop agent](ordelo/agents/byteloop_agent.py) · [Platform SQL](ordelo_datamodels/platform/)

## WhatsApp Handlers and Commands

- `process_wa_msg` — main message path for riders; runs the rider graph only if an active delivery/thread exists.
- Test commands (from `watomation/fapp_ordelo_agent.py` and `on_message_wa_handler.py`):
  - `/test` → `test_delivery`: seeds a test order and triggers DB functions to walk through the workflow.
  - `/reset` → `reset_thread`: closes inflight dispatch if any, marks threads inactive, and notifies.
  - `/live` → `send_live_map_location`: sends the live map URL if inflight exists and location is present.
  - `/flow` → `test_flow`: example WA Flow (UI screen) button to demonstrate flows.
- Dashboard commands (portal links; ADR 0017):
  - `/login` → `handle_login_wa_msg`: one restaurant-dashboard link per restaurant this number admins.
  - `/sysadmin` → `handle_sysadmin_wa_msg`: a system-dashboard link for overwatch numbers.
  - Both call `ordelo/dashboard_links.py` `issue()`. The Telegram twins are the restaurant bot's `/manage` (plus the System dashboard button) and `/sysadmin`, and the rider bot's `/portal` / `/my_jobs` (see [telegram-layer.md](docs/telegram-layer.md)).


## Data and Persistence

- Postgres/Supabase tables (most used):
  - `delivery_detail` (per‑order detail), `delivery_summary` (joined status view), `delivery_dispatch` (rider offers), `delivery_inflight` (active jobs), `rider_location`, `rider_location_event`, `thread` (agent chat context).
- Supabase RPC/functions follow one pattern: the logic lives in the database function, defined next to its table in a capability folder of `ordelo_datamodels/` (`telegram/`, `restaurant_admin/`, ...; not `migrations/`), wrapped by one Python module, and both sides name each other (see "Add database-backed logic" under Extending the System). Telegram example: `t_invites` and `t_claim_invite` in `telegram/t_invites.sql`, called from `channels/telegram/invites.py`.
- Supabase RPC/functions (key ones referenced):
  - `dispatch_accept_func`, `dispatch_complete_func`, `dispatch_cancel_before_pickup` (pre‑pickup rollback), `process_delivery` (scheduled), `clear_dispatch` (testing), `init_delivery` (testing).
- Dispatch lifecycle data is stored per rider offer in `delivery_dispatch`:
  - Status progression includes `assigned` → `pickedup` → `completed`.
  - `reason_for_decline` (nullable) holds the LABEL of the rider's chosen cancel reason (NULL if none was given) per `dispatch_id`.
- LangGraph state checkpointing:
  - Postgres checkpointer (configured per‑message): `AsyncPostgresSaver` compiled into the rider graph. Current rider graph threads are opened and resolved per dispatch by [rider_threads.py](ordelo/agents/rider_threads.py). The wrapper also locates legacy active threads.

> **📖 For detailed delivery workflow documentation including all triggers, webhooks, and status transitions, see [`docs/delivery_process.md`](docs/delivery_process.md)**


## Configuration and Secrets

- All secrets/envs are loaded via `aws_setting.py` → `agent_env` (Secrets Manager); there is no local-file fallback. `upload_secrets.sh` builds the secret JSON from `.env_ordelo_agent`.
- Critical config modules:
  - `config/waba_setting.py` — WABA credentials, clients, catalog helpers.
  - `config/pg_setting.py` — `db_uri`, `rest_url`, `rest_key`, `service_key`, async pool.
  - `config/params.py` — `get_webhook_url(rest_ref, type)` maps to restaurant‑specific webhooks.
  - `config/llm_setting.py` — LLM model and OpenAI key.


## Environment Setup

### Quick Setup (Recommended)

Run the setup script once to create or sync the Python virtual environment. Run it, do not source it: its `set -euo pipefail` would change your shell.

```bash
./run_setup.sh
```

Then prepare each new shell as described in the [local testing runbook](docs/local-testing-runbook.md): activate the venv, set `PYTHONPATH`, run `envLoad`.

**What the script does:**
1. Verifies `uv` is installed (modern package manager, 10-100x faster than pip)
2. Creates `.venv` using `uv venv`
3. Activates the virtual environment
4. Installs dependencies from `pyproject.toml` with `uv sync`
5. Sets `PYTHONPATH` to the project root
6. Verifies AWS environment variables are configured

### Manual Setup

```bash
# Create virtual environment with uv
uv venv .venv

# Activate it
source .venv/bin/activate

# Install dependencies
uv pip install -r requirements.txt

# Set PYTHONPATH
export PYTHONPATH="$(pwd)"
```

**Note:** If `uv` is not installed, install it with:
```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### Environment Requirements

**AWS Secrets (required):**
- `AWS_SETTINGS_KEY_ID`
- `AWS_SETTINGS_ACCESS_KEY`
- `AWS_SETTINGS_REGION`
- `AWS_SETTINGS_SECRET_NAME`

These are used by `aws_setting.py` to fetch secrets from AWS Secrets Manager. They should be available in cloud sessions by default.

**Optional development dependencies:**
```bash
INSTALL_DEV=1 ./run_setup.sh
```

### Cloud Session Notes

- This project uses **`uv`** for package management (faster, better dependency resolution than pip)
- Virtual environment activation doesn't persist across tool invocations in Claude Code
- The `run_setup.sh` script is idempotent and safe to run multiple times
- Prefers `.venv` over `venv` directory naming

> **📖 For detailed cloud session setup instructions, see [`.claude/CLOUD_SESSION_SETUP.md`](.claude/CLOUD_SESSION_SETUP.md)**

## Live verification loop

When a change touches a Telegram bot, a dashboard magic link, checkout, order tracking or a frontend↔backend call, verify it live through the local services as well as offline. Follow the [verify-test-order-local-setup skill](.claude/skills/verify-test-order-local-setup/SKILL.md): it owns the routing facts, the server logs, placing TEST3100 orders, acting in Telegram, and the evidence rules. Agents never switch the shared URLs or bot webhooks, or restart the local servers, unless the owner asks.

## Running Locally

- Prepare the Python shell before any Python command: activate `venv` (or `.venv`), set `PYTHONPATH="$PWD"`, and load `.env` with `envLoad`, as shown in the [local testing runbook](docs/local-testing-runbook.md).
- Run the app: `uv run watomation/fapp_ordelo_agent.py` (port 3100; add `--active` when using `venv`).
- WhatsApp webhook endpoint is provided by pywa_async (configured with your Business token/phone); ensure Meta configuration points to your accessible URL.
- DB checkpointer tables: run once if needed via `utils_common/thread_management/initialize_db.py` (creates LangGraph checkpoints schema).


## Extending the System

- Add database-backed logic (RPC pattern; reference: `channels/telegram/invites.py` + `ordelo_datamodels/telegram/t_invites.sql`):
  1. Put the rule in a Postgres function that returns `jsonb` with a `result` string (atomic, race-safe). Define it **in the same SQL file as the table(s) it works on** (a workflow RPC gets its own file in the capability folder), with the grants (`REVOKE ... FROM PUBLIC, anon, authenticated`, RLS on) and the standard 13-section header (see "ordelo_datamodels SQL standard" below).
  2. Add one thin typed `async def` per RPC in a single Python module for that domain (`asyncio.to_thread`, `client_ordelo_service` for service-only objects, a small outcome dataclass). Handlers call the wrapper, never the table.
  3. **Cross-reference both ways in the same change:** the Python module docstring names the SQL file and maps each function to its RPC; the SQL header names the Python callers; the feature doc has a database-object ↔ code ↔ tests row.
  4. Mimic the RPC contract in the test fake and cover every `result` value. Apply the SQL before deploying the code that calls it, then run `scripts/datamodels/drift_check.py`.

- Add a new tool for the Rider Agent:
  1. Implement async function in `ordelo/agents/rider_agent.py` (use `RunnableConfig`, `InjectedState`, and return a `Command` with updates).
  2. Wrap in `@tool` and add to `_rider_agent_tools` list.
  3. If state keys are new, extend `AgentState` TypedDict accordingly.
  4. If it needs DB access, use `pg_settings.client` (Supabase) or `get_pool()` (psycopg_pool).

  **Tool Authoring Checklist**
  - If the tool sends any WhatsApp message itself, return `ToolMessage(...)` then `AIMessage("/dontRespond: ...")` to suppress `respond_node`.
  - Add the tool to `_rider_agent_tools` and document it in `ordelo/agents/rider_agent_prompt.md`.
  - Use/extend `AgentState` for any new state fields.
  - Keep DB writes idempotent where possible (dispatch/inflight webhooks may re‑fire).
  - Update the module docstring in the file you edit.

- Add a new webhook:
  - Create a route in `watomation/routers/...` and include router in `fapp_ordelo_agent.py`.
  - If it’s DB‑triggered, have the DB function call your FastAPI endpoint with the necessary payload.

- Add scheduled or retried work (alerts, reminders, sweeps, retries). **Postgres owns the schedule; FastAPI never does** ([ADR 0019](docs/adr/0019-scheduled-work-is-owned-by-pg-cron.md)).
  1. **Manage authorised pg_cron schedule changes with SQL.** Use `cron.schedule(...)` to register jobs and verify the exact name, cadence, command and active flag in `cron.job`. SQL-registered jobs also appear in the Supabase Dashboard Cron UI.
  2. **pg_cron runs a SQL `job_*()` function.** Use one `ordelo_datamodels/<capability>/job_*.sql` per job. Keep its runnable schedule and document the purpose, registration details and live status. A row change that needs an immediate reaction uses a database trigger. Retried work still needs its schedule.
  3. **The function calls `http_post` to `{ORDELO_APP_URL}/<area>-hooks/<name>`, and only when something is due** (the one exception is `job_env_watch`, which posts to the fixed `ORDELO_CONTROL_URL`, ADR 0027). It reads `ORDELO_APP_URL` from `ordelo_config`, so the database decides which server does the work. New or edited functions make that call through `app_hook_post(path, payload)` (`platform/app_hook_post.sql`), which owns the URL lookup, fallback and timeout; functions still building the URL inline are listed in `docs/to-do.md`. Nothing due means no HTTP call. Either the job marks rows only on a 2xx answer, or the hook claims rows itself through an RPC with `FOR UPDATE SKIP LOCKED` and a lease, and the job only wakes it. A failed POST changes no state, so the next tick retries.
  4. **A thin route replies 200 at once and does the work in `BackgroundTasks`.** Its docstring has a `Called by database:` line naming the job. It re-checks the database before every send, so a replayed or forged call cannot cause a wrong message. It returns non-2xx (for example 503 when a client is not configured) only when the job must keep the work pending.
  - **Never start a polling loop in the FastAPI `lifespan`** (`asyncio.create_task(... while True: ... sleep ...)`). Gunicorn runs up to 3 workers, so each loop runs 3 times. A local server pointed at the production database would also take production work. A suspended Fly machine stops the loop, while a cron POST wakes the machine. The schedule would also be invisible in `cron.job`. One exception to "only when something is due" remains: `job_customer_outbox_sweep` and `job_web_lifecycle_sweep` POST every minute even when idle, because their Python sweeps also seed and prune rows that no SQL count sees (option B; moving that work to SQL is tracked in `docs/to-do.md`). Do not copy it for new work. `job_web_price_audit` is **not** an exception: it runs hourly and POSTs only when `web_monitor_run` has no row for today's London date.
  - Examples: `dispatch/job_rider_offer_alerts.sql` → `watomation/routers/rider_offer_alerts.py`; `dispatch/job_rider_pickup_alerts.sql` → `/delivery-hooks/rider-pickup-alerts`; `telegram/t_order_alerts.sql` (`job_t_order_alerts`).

- New WA Flow (UI):
  - Register a `FlowRequestHandler` with endpoint and add DATA_EXCHANGE handlers as shown in `on_flow_request_postcode_search.py`.


## Quick Search Map (Common Tasks)

- Initialize graph after rider accepts: `init_ordelo_graph` in `ordelo/agents/agent_runner.py`
- Send delivery instructions: `send_delivery_instructions` in `ordelo/agents/rider_agent.py`
- Verify restaurant/customer confirmation codes: `verify_restaurant_confirmation_code`, `verify_customer_confirmation_code` in `ordelo/agents/rider_agent.py`
- Pre‑pickup cancel + reason: `ordelo/agents/rider_agent.py` tool `cancel_delivery_before_pickup` + `ordelo/cancel_reasons.py`
- Mark job complete: `verify_customer_confirmation_code` in `ordelo/agents/rider_agent.py`
- Rider location prompt (agent tool): `ordelo/agents/rider_agent.py` tool `request_rider_current_location`, invoked from `ordelo/wa_location.py`'s `WaLocation._prompt_rider_via_agent`
- Generate OwnTracks config link: `create_start_job_config` in `ordelo/agent_app_handlers.py`
- Live map URL (server URL to maps page): `live_location_map` in `watomation/routers/location_hooks.py`
- Rider zone event → restaurant webhook: `notify_rider_location_event` in `watomation/routers/location_hooks.py`
- Dispatch webhook entry: `watomation/routers/delivery_hooks.py` (see route definitions)
- WhatsApp message entrypoint: `process_wa_msg` in `watomation/on_message_wa_handler.py`
- Rider thread lookup and lifecycle: [rider_threads.py](ordelo/agents/rider_threads.py)
- Supabase REST call helpers: `utils_common/db_utils/sbase_rest_ops.py`
- Dashboard / portal links (rider, restaurant, system) for Telegram and WhatsApp: [dashboard_links.py](ordelo/dashboard_links.py); SQL mints and sessions in [auth_sessions.sql](ordelo_datamodels/admin_dashboard/auth_sessions.sql)
- Restaurant dashboard settings, closed dates, hidden items and reports (SQL owners): [restaurant_settings.sql](ordelo_datamodels/restaurant_admin/restaurant_settings.sql), [restaurant_service_hours.sql](ordelo_datamodels/restaurant_admin/restaurant_service_hours.sql), [rest_admin_dashboard_alerts.sql](ordelo_datamodels/restaurant_admin/rest_admin_dashboard_alerts.sql), [menu_item_visibility.sql](ordelo_datamodels/ordering/menu_item_visibility.sql), [order_intake_guard.sql](ordelo_datamodels/ordering/order_intake_guard.sql), [rest_admin_reports.sql](ordelo_datamodels/admin_dashboard/rest_admin_reports.sql)

## Pyrun Notes

Use pyrun for ad-hoc Python snippets, after preparing the shell as described in the local testing runbook.
If your pyrun attempt fails with an import error or missing module, run the setup script,
prepare the shell again and retry:

```bash
./run_setup.sh
```

Example (WABA webhook configuration via `config/waba_setting.py`):

```bash
python - <<'PY'
from config import waba_setting

business_phone_number = waba_setting._sync_wa_client.get_business_phone_number()
print(business_phone_number.webhook_configuration)
PY
```

Note: Ensure AWS secrets are loaded so `agent_env` can populate settings.


## Notable Details and Caveats

- **SQL execution preference (2026-10-02):** Write SQL intended for manual execution as standalone statements without explicit `BEGIN`, `END`, or `COMMIT` transaction wrappers. Avoid `DO ... BEGIN ... END` blocks for routine configuration switches; prefer ordinary SQL statements. The user reported that the R3 configuration update persisted in the Supabase web SQL editor but did not persist when run as a transaction block in the VS Code PostgreSQL extension. This is an observed workflow issue, not a confirmed PostgreSQL defect. Include `RETURNING` or a separate verification `SELECT` for changes. This does not require removing procedural syntax needed inside existing function definitions or changing application transaction handling.
- State and threads: Opening an assignment creates or resolves its rider thread. Use the [rider thread wrapper](ordelo/agents/rider_threads.py) to resolve active threads and retain historical checkpoints. See [ADR 0012](docs/adr/0012-rider-threads-follow-dispatch-assignments.md).
- Tool responses: Tool functions generally both send WA messages and return `Command` state updates; the agent node decides whether to call tools or respond.
- **/dontRespond convention:** If a tool already sends a WhatsApp message (via `wa_client.send_message` / `send_location` / templates), the tool’s returned `Command` must include a `ToolMessage(...)` followed by an `AIMessage("/dontRespond: ...")`. This suppresses `respond_node` from echoing a second, near‑duplicate text to the rider.
- Edge side effects: Some helper modules in `utils_common/waba_es` run example calls on import; avoid importing them in production flows unless needed.
- README mismatch: The top‑level `README.md` describes a generic main/services layout that doesn’t reflect this repo’s structure. Prefer this `agents.md` for accurate navigation.


## File Index (Selected)

- App and routers
  - `watomation/fapp_ordelo_agent.py` — App + WA client + handler wiring
  - `watomation/routers/delivery_hooks.py` — delivery webhooks
  - `watomation/routers/location_hooks.py` — location webhooks and live map
  - `watomation/routers/twilio_webhook.py` — onboarding/testing helpers
  - `watomation/on_message_wa_handler.py` — WA message handlers and test commands
  - `watomation/on_callback_wa_handler.py` — WA button callbacks (Accept/Decline, etc.)

- Agents
  - `ordelo/agents/rider_agent.py` — tools, nodes, graph
  - `ordelo/agents/agent_runner.py` — invoke/init
  - `ordelo/agents/byteloop_agent.py` — simple chat agent
  - `ordelo/agents/rider_agent_prompt.md` — system prompt

- Config
  - `config/waba_setting.py` — WA clients (sync/async), catalog helpers
  - `config/pg_setting.py` — Supabase + psycopg_pool settings
  - `config/params.py` — webhook URL mapping per restaurant
  - `aws_setting.py` — secret loading to `agent_env`

- DB and models
  - `utils_common/db_utils/sbase_rest_ops.py` — REST helpers
  - `utils_common/db_utils/sbase_pool_ops.py` — pool helpers
  - `utils_common/thread_management/thread_handler.py` — thread helpers
  - `ordelo_datamodels/delivery_pymodels.py`, `location_pymodels.py`

- Edge functions
  - `utils_common/edge_functions_sbase/edge_app_runner_manager.ts` — AWS App Runner control
  - `utils_common/edge_functions_sbase/edge_owntracks-webhook.ts` — OwnTracks → pgmq queue


## ordelo_datamodels SQL standard

Everything under `ordelo_datamodels/` follows this standard. Overview and how to find things: `ordelo_datamodels/README.md` and the generated guide `ordelo_datamodels/ordelo-database-guide.html` (Markdown twin: `.md`). `tests/test_datamodels_standard.py` enforces most of it.

1. **Layout.** One capability folder per business area (`core`, `ordering`, `payment`, `notifications`, `delivery`, `dispatch`, `takeaway`, `restaurant_admin`, `telegram`, `rider_location`, `availability`, `agent_threads`, `admin_dashboard`, `platform`, `byteloop_agent`, `test_support`). One file per primary table (its DDL, indexes, triggers, trigger functions, table-only rules, workflow columns). One file per workflow RPC. One `job_*.sql` per cron job, holding the runnable schedule and documenting its purpose, name, cadence, command and live status. Files are named after the owner object, with no `create_` prefix. A new feature adds a folder (and an entry in `ordelo_datamodels/guide_content.json`). `_orphans/` holds live objects nothing calls, `_archive/` superseded SQL (never run it), `migrations/` frozen history.
2. **Live is the truth, and the DDL must match it.** A change that alters the database also changes the owner file's DDL or function body in the same commit: the table file shows the current shape. A migration file may still be added for the one-off steps (ALTER, backfill, CONCURRENTLY) and then stays as history with the header `-- MIGRATION (history; do not edit the statements below)`, `Applied to live`, `Current definitions now live in`, `Purpose`. Before freezing or editing, read the live definition (read-only) and make the file match it; where file and live disagree, live wins unless the owner decides otherwise.
3. **Header.** Every file outside `_archive/` and `migrations/` starts with the same block: rule line, `ordelo_datamodels/<folder>/<file>.sql`, one-line title, rule line, then these 13 sections in this order, value starting at column 17: `LIVE CHECK`, `OBJECTS` (`fn` / `table` / `trg` / `view` / `alter`, each with a one-line description), `REQUIRES`, `HOW TO RUN`, `SIDE EFFECTS`, `HOW IT FITS`, `LIFECYCLE`, `CALLED BY`, `PYTHON MODEL`, `SECURITY`, `TESTS`, `GOTCHAS`, `SEE ALSO`. Write `none` rather than dropping a section. A file with no objects must at least schedule a cron job.
4. **Inside the file.** A `--` block above every object (what it does, arguments, return shape and `result` values, what it reads and writes, why it exists), a trailing comment on non-obvious columns, and `COMMENT ON` one-liners matching it. Statements are idempotent and have no `BEGIN` / `COMMIT` (see the SQL execution preference above).
5. **Cross-reference both ways, in the same change.** The SQL `CALLED BY` and `PYTHON MODEL` sections name the Python callers; the Python module docstring has a `Database objects (...)` ... `(end of database objects)` section, and a FastAPI route that a trigger or job calls has a `Called by database:` line. Renaming or changing an object updates all three plus the guide.
6. **Formatting.** pgFormatter 5.6 with `ordelo_datamodels/.pg_format.conf`, run only through `python scripts/datamodels/format_sql.py` (per statement, string literals byte-identical, `--check` for CI), and `sqlfluff lint` with `ordelo_datamodels/.sqlfluff`. Never run `pg_format` over a whole file directly.
7. **Generated files.** `ordelo_datamodels/catalog.json`, `ordelo-database-guide.md` and `.html` are produced by `python scripts/datamodels/build_guide.py`. Never edit them by hand; rebuild after any SQL header change (the test fails on a stale guide). Hand-written parts live in `ordelo_datamodels/guide_content.json` (capabilities and flows) and `ordelo_datamodels/external_objects.json` (objects owned by restaurant-agents or libraries).
8. **Objects owned by other repos** (`food_order`, `order_item`, `thread`, LangGraph checkpoints, ...) are referenced, never copied. What OrdeloAgent adds to them goes in `ordering/food_order_additions.sql`.
9. **Drift.** After any change to the live database run `python scripts/datamodels/drift_check.py` (needs `ORDELO_LIVE_DB_URI`, used read-only, and `ORDELO_TEST_DB_URI`, a LOCAL scratch Postgres that is reset). Exit 0 means the files match live.
10. **Safety.** Live access for documentation work is read-only. Writing to live (including `COMMENT ON`) needs the owner's approval. Never run a DELETE without explicit approval. Documentation work never drops an object; orphan candidates and production findings go to `docs/to-do.md` for the owner to decide.

