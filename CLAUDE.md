# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

OrdeloAgent is an AI-powered on-demand food delivery orchestration system. It uses WhatsApp Business API as the primary interface for riders, restaurants, and customers, with a FastAPI backend, LangGraph agents for stateful rider workflow management, and PostgreSQL (via Supabase) for persistence and business logic.

## Commands

Follow the [local testing runbook](docs/local-testing-runbook.md) to start the local services and prepare the Python shell (venv, `PYTHONPATH`, `envLoad`). Use `python -m ordelo_env` to inspect, plan and apply service routing (`test` / `prod`) and restaurant mode (`live` / `test` / `closed`). Its rules live in one module, `ordelo_env/switchboard.py`; the CLI (`ordelo_env/cli.py`) and the web route `watomation/routers/sys_admin_env.py` (`/sys-admin/env`, sys-admin session) are thin callers of it, and the environment watch (`watomation/routers/env_hooks.py`, written, not deployed) is the third. The System dashboard's Environment page (More tab, built, not deployed, test host only) switches the seven `ordelo_stack` services and any restaurant, one switch at a time; `elas_agent`, `elas_waba`, `sfcs_agent`, `bnat_agent` and `wren_agent` stay command line only. `ordelo_api` is `ORDELO_APP_URL` (web checkout, portal data, triggers, jobs, hooks); `restaurant_frontend` is `RESTAURANT_MENU_APP_URL` (the base of links sent out, including payment return and portal sign-in). The watch SQL (`ordelo_datamodels/platform/ordelo_env_watch.sql`, `job_env_watch.sql`) was applied to live on 23 Dec 2026; the job is not scheduled; see [docs/restaurant-mode.md](docs/restaurant-mode.md) section 5.4. Before switching a service back to `prod` after a code change, check that the prod hosts already run that code with `.claude/skills/verify-test-order-local-setup/scripts/deploy_probe.py` (the deployed-code gate in that skill, section 8). How restaurant mode, admins, hours and city are applied: [docs/restaurant-mode.md](docs/restaurant-mode.md) (interactive: [docs/restaurant-mode-playground.html](docs/restaurant-mode-playground.html)).

To verify a change live by placing TEST3100 orders and acting in Telegram, use the project [verify-test-order-local-setup skill](.claude/skills/verify-test-order-local-setup/SKILL.md).

To add or remove a restaurant admin (and get the Telegram link-up message), or change an existing restaurant's city, weekly hours, closed dates, auto-accept or pickup minutes, use the project [ordelo-restaurant-update skill](.claude/skills/ordelo-restaurant-update/SKILL.md). It writes only through the audited database functions, one `rest_ref` at a time.

To refresh search and food discovery pages after a confirmed menu change (classify dishes, check copy, delivery-coverage audit, dry-run sync, Google Business Profile links, Search Console report), use the project [ordelo-seo skill](.claude/skills/ordelo-seo/SKILL.md). It only reads by default; the first release and any live write need the owner's go.

To send a Telegram survey or readiness check to riders, report on it, remind non-responders or close it, or to invite riders to the `/demo` practice delivery (rider bot) or practice order (restaurant bot) and report on demo results, use the project [rider-survey skill](.claude/skills/rider-survey/SKILL.md) (reference: [docs/telegram-surveys.md](docs/telegram-surveys.md)).

For aiogram bot changes, use the project [Telegram Vertification Loop skill](.claude/skills/telegram-vertification-loop/SKILL.md) to verify dispatcher, webhook, database, and live Telegram evidence.

```bash
# Dev server
uv run watomation/fapp_ordelo_agent.py  # port 3100; use --active with venv

# Production (Docker)
./start.sh  # gunicorn + uvicorn worker

# Tests
pytest                          # all tests
pytest tests/watomation/        # specific module
pytest tests/watomation/routers/test_delivery_hooks.py  # single file
pytest -k "test_name"           # single test by name

# Linting (ruff, F-rules only, F704 ignored)
ruff check .

# Dependencies (uses UV package manager)
uv sync
```

## Architecture

### Entry Point & Routing

The FastAPI app lives in `watomation/fapp_ordelo_agent.py`. It initializes the WhatsApp async client, registers message/callback/flow handlers, and includes routers:

- `watomation/routers/delivery_hooks.py` — delivery webhook endpoints (triggered by DB events)
- `watomation/routers/customer_support_hooks.py` — one-time database tickets for Overwatch alerts, rider-instruction updates and the chat's rider-location prompts
- `watomation/routers/location_hooks.py` — live location tracking
- `watomation/routers/wa_location_hooks.py` — open on-demand rider-location requests
- `watomation/routers/takeaway_hooks.py` — takeaway restaurant flow
- `watomation/routers/order_hooks.py` — order management
- `watomation/routers/payment_hooks.py` — payment integration
- `watomation/routers/thread_hooks.py` — thread lifecycle

### Event-Driven Flow

PostgreSQL triggers fire webhook calls to FastAPI endpoints. Example: a `delivery_dispatch` INSERT trigger calls `/delivery-hooks/delivery-dispatch`. Handlers respond immediately and perform async work via FastAPI `BackgroundTasks`. Scheduled jobs run via `pg_cron`.

### LangGraph Rider Agent

The core agent is in `ordelo/agents/rider_agent.py`. It manages the inflight delivery workflow using a `StateGraph` with:

- **State** (`AgentState`): messages, dispatch_id, rider_name, confirmation-code verified flags, cancel state
- **Tools**: `send_delivery_instructions`, `verify_restaurant_confirmation_code`, `verify_customer_confirmation_code`, `cancel_delivery_before_pickup`, `terminate_delivery_job`
- **Nodes**: `agent_node` → `ToolNode` → `respond_node`
- **Persistence**: `AsyncPostgresSaver` (PostgreSQL checkpointer), one thread per dispatch assignment (`ordelo/agents/rider_threads.py`, ADR 0012)

`ordelo/agents/agent_runner.py` contains helpers to invoke the graph (`run_rider_agent`, `run_rider_agent_w_custom_msg`), initialize state for new deliveries (`init_ordelo_graph`), and debug state (`debug_state`).

### WhatsApp Message Flow

```
WhatsApp current location → on_wa_location_handler.handle_wa_location_message()
  → WaLocation correlation and routing (only for a pending authorised request)

Other WhatsApp Message → on_message_wa_handler.process_wa_msg()
  → rider_threads.active_for_rider() (the rider's open LangGraph thread)
  → run_rider_agent_w_custom_msg(recipient, human_msg, thread_id=...)
  → rider_agent graph invocation
  → WhatsApp response
```

- **Messages**: `watomation/on_message_wa_handler.py` — routes to rider agent or utility commands (`/test`, `/reset`, `/live`, `/flow`)
- **Callbacks**: `watomation/on_callback_wa_handler.py` — Accept/Decline dispatch, pickup time selection
- **Flows**: `watomation/on_flow_request_wa_handler.py` (customer address), `watomation/on_flow_request_postcode_search.py` (postcode)

### Delivery Lifecycle (6 Phases)

1. **Order Creation**: `init_delivery()` → status `restaurant_unconfirmed`
2. **Restaurant Confirmation**: Accept/Decline/Timeout → pickup time selection
3. **Dispatch Creation**: `process_delivery()` + `job_create_dispatch()` → riders notified
4. **Rider Assignment**: Accept/Decline → `job_assign_dispatch()` → status `assigned`
5. **Delivery Execution**: Inflight agent (instructions → tracking → verification codes)
6. **Completion**: `dispatch_complete_func()` → status `completed`

Full details in `docs/delivery_process.md`.

### Key Packages

| Directory | Purpose |
|---|---|
| `ordelo/agents/` | LangGraph agent definitions and runner |
| `ordelo/agent_app_handlers.py` | Glue between agent tools, WhatsApp, and DB/webhooks |
| `watomation/` | FastAPI app, routers, WhatsApp handlers |
| `ordelo_datamodels/` | Pydantic models and SQL schema definitions |
| `channels/telegram/` | Telegram bots (aiogram): registry, routers, DB wrappers over RPCs. See `docs/telegram-layer.md` |
| `utils_common/ordelo_wa/` | Ordelo WhatsApp (ORDELO_WA peer in restaurant-agents) backend wrappers: progress (invitations, peer wake-ups, order details), saved details (`profile.py`), postcode hints (`hint.py`), the one-order-at-a-time check (`entry.py`, peer `/entry-status`), Overwatch cases (`support.py`), rider-instruction updates (`instructions.py`) and the chat's rider-location prompts and pin wakes (`rider_location.py`). SQL in `ordelo_datamodels/{ordering,notifications,admin_dashboard}/ordelo_wa_*.sql` (including `notifications/ordelo_wa_support_case.sql`), `ordelo_datamodels/ordering/rider_instruction_update.sql` and `ordelo_datamodels/rider_location/ordelo_wa_rider_location.sql`. Stop, rollback, retention and worker fencing: `docs/ordelo-wa-operations.md` |
| `utils_common/order_management/customer_contact.py` | Customer contact of Ordelo web orders (ADR 0025, ADR 0026): the rider's Contact Customer (`rider_customer_contact`) and the restaurant's audited Telegram Contact customer reveal (`t_contact_reveal`). The rules live in `ordelo_datamodels/ordering/customer_contact.sql` and `restaurant_admin/customer_contact_reveal.sql`; never read `customer_master.cust_phone` directly. Checkout validation is `utils_common/web_ordering/contact.py` |
| `utils_common/web_ordering/discovery.py` | Search discovery for the website: `published()` wraps the `discovery_public` RPC behind `POST /web/discovery` (switch `DISCOVERY_ENABLED`). SQL in `ordelo_datamodels/ordering/search_discovery.sql`; reference `docs/search-discovery.md` |
| `utils_common/db_utils/` | Supabase REST + psycopg async pool operations |
| `utils_common/thread_management/` | LangGraph thread CRUD (ThreadHandler) |
| `utils_common/waba_utils/` | WhatsApp message senders |
| `utils_common/lg_utils.py` | LLM instance, prompt builders, agent factory |
| `config/` | Settings loaded from AWS Secrets Manager / env files |

### Database & Data Access

- **PostgreSQL via Supabase** — primary data store
- **Async pool**: `AsyncConnectionPool` (1–5 connections) via `pg_settings`
- **REST clients**: `client_ordelo` (`pg_settings.client`) for CRUD operations and `client_ordelo_service` only for server-only objects such as the `t_invites` RPCs. Both use the service-role key and bypass RLS; for an anonymous client see the database-operations skill. Both are **synchronous/blocking**; always wrap in `asyncio.to_thread()` when calling from an `async def`. The codebase has existing violations of this rule, but all new or changed code must follow it.
- **Pydantic models** in `ordelo_datamodels/` with class methods like `.from_rest_ref()`, `.from_customer_id()`
- **No full ORM** — mix of Pydantic + raw SQL + Supabase REST

### Database-backed logic: RPC pattern and cross-references (good practice)

When a feature needs rules or multi-step changes in the database, put that logic in a **Postgres function (RPC)** and keep the Python thin. Reference example: `channels/telegram/invites.py` wraps `t_invite_preview`, `t_claim_invite` and `t_linked_restaurants`, all defined in `ordelo_datamodels/telegram/t_invites.sql` (see [`docs/telegram-layer.md`](docs/telegram-layer.md)).

1. **RPC owns the logic.** Atomic, race-safe rules (claims, status changes, uniqueness) are one SQL function returning `jsonb` with a `result` string, not a read-modify-write sequence in Python.
2. **Define RPCs where the tables are defined.** The table(s), view(s), RPCs, grants and operator SQL live in the same capability folder of `ordelo_datamodels/` (a workflow RPC gets its own file; `telegram/` for the `t_` layer, `restaurant_admin/` for the kitchen actions; add a folder for a new feature). That file is the authoritative description of how the feature works in the database and always shows the current live shape; `migrations/` is only history for one-off schema changes. It carries the standard 13-section header and stays idempotent. The full rules are the "ordelo_datamodels SQL standard" in `agents.md`.
3. **One Python wrapper module per domain.** A typed `async def` per RPC, `asyncio.to_thread` around the Supabase call, a small outcome dataclass. Handlers call the wrapper; they never query the table or repeat the rule.
4. **Cross-reference both ways, in the same change.**
   - The wrapper's **module docstring** names the SQL file that defines the RPCs and maps each Python function to the RPC it calls.
   - The SQL file's **header** names the Python module and functions that call each RPC.
   - The feature's doc (for Telegram: `docs/telegram-layer.md` section 6, and its HTML companion) has a row per database object with its defining file, Python caller and tests.
   - When you add, rename or change an RPC or table, update all of these together. Never leave a docstring pointing at an old name.
5. **Lock server-only objects.** Enable RLS on the table, `REVOKE ALL ... FROM PUBLIC, anon, authenticated` on its functions and views, and call them with `client_ordelo_service`. An anon-key client is denied by design; `client_ordelo` is a service-role client, so it does not test that denial.
6. **Tests fake the RPC contract.** Mimic the RPC's return shapes in a fake (see `FakeInviteDb`), cover every `result` value, and change the fake whenever the RPC changes.
7. **Apply the SQL before deploying** the code that calls it, run `python scripts/datamodels/drift_check.py` afterwards, and provide a drop/cleanup script when you rename database objects. After changing any SQL header run `python scripts/datamodels/build_guide.py` (never hand-edit the generated guide and `catalog.json`).

**Database to-dos.** Known production findings and owner decisions about the database (security, unscheduled jobs, orphan objects) are listed in `docs/to-do.md`; read it before changing the objects concerned and add to it rather than fixing live silently.

### Configuration

All secrets loaded via the root `aws_setting.py` (`agent_env`) from AWS Secrets Manager, using the `AWS_SETTINGS_*` variables; it raises if the secret cannot be read, with no local-file fallback. Key config modules:

- `config/pg_setting.py` — DB URI, Supabase client, async pool
- `config/waba_setting.py` — WhatsApp Business Account credentials
- `config/llm_setting.py` — ChatOpenAI instance
- `config/params.py` — Dynamic webhook URL building per restaurant
- `config/microservices_setting.py` — Payment/pricing/maps endpoints

Runtime configuration stored in `ordelo_config` DB table, keyed by restaurant (e.g., `{REST_REF}_DELIVERY_TIMEOUT_TIME`).

## Conventions

- **Python >=3.11** required (`pyproject.toml`)
- **UV** for dependency management
- **Hatchling** build backend
- **Async-first**: handlers use `async/await` throughout
- **Linting**: Ruff with `F` rules only (`F704` ignored)
- **Testing**: pytest + pytest-asyncio, tests in `tests/`, mocks for external deps (psycopg, langgraph, pywa, config)
- **Live testing**: `ordelo_datamodels/test_support/test_restaurant_notices.sql` (fake `STRK-TEST-*` orders, stages 0-10) is the reusable harness for restaurant-admin flows on WhatsApp and Telegram; read `docs/live-order-test-harness.md` first and change the script and `tests/sql/test_restaurant_notices_script_sql.py` together
