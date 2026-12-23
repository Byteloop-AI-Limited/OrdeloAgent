---
name: database-operations
description: Query and operate on the Ordelo Supabase/Postgres database — select, insert, update, delete rows, call RPC/stored procedures, and switch between test/prod configurations. Use this skill whenever the user asks to change, query, or inspect any database table (especially rider_master, ordelo_config, restaurant_master, customer_master, delivery_summary, delivery_dispatch, or cust_rest_map), check table data, look up records by ID/order_number/rider_id/cust_id, run SQL queries, switch between test/prod environments, update admin phones, toggle rider shifts, change app URLs, update the WABA webhook, or create/list/revoke Telegram invites (t_invites), or list recent agent threads and read a thread's messages. Even if the user doesn't explicitly say "database" or "Supabase", if they mention table names, column values, rest_ref, rider_id, cust_id, config_key, prod/test mode, deployment, WABA webhook, or Telegram invite links — this skill applies. ALWAYS use this for database work, not pyrun. Use the anon client first and the service-role key only after a permission error. NEVER run a delete without explicit user approval.
---

# Database Operations

Perform reads, writes, and environment switches against the Ordelo Supabase/Postgres database
using an explicit anonymous Supabase client first. Since the rider dashboard access cutover,
`client_ordelo` and `pg_settings.client` are **server-role runtime clients**, not anonymous clients.
For ad-hoc operations construct the anonymous client with `create_client(pg_settings.rest_url, pg_settings.rest_key)`;
the existing permission-error/service-role and write-approval rules below still apply unchanged.

> ## 🛑 NEVER RUN A DELETE WITHOUT EXPLICIT APPROVAL 🛑
> **Do not run any `DELETE` / `.delete()` / `TRUNCATE` / `DROP` / `ordelo_delete.py` statement, on any table, in any
> environment, unless the user has approved THAT exact delete in this conversation.**
> - Approval for an insert, update, revoke or switch is **not** approval to delete. A task that "needs" a delete
>   (cleanup, retry, test data, "start fresh") is not approval either. Ask first.
> - Before asking: run the equivalent `select`, show the user the rows and the count that would be deleted.
> - Then wait for a clear yes. Do not infer approval from silence, from earlier messages, or from your own plan.
> - `scripts/ordelo_delete.py` refuses to run without `--approved-by` and `--confirm`. Never fill `--approved-by`
>   with anything the user did not actually say. Never bypass the script with raw SQL or another client.
> - Prefer reversible alternatives (status flags such as `revoked`, soft-delete) and offer them in the same message.

## Which client to use (anon first, service role only on error)

1. **Start with an explicit anonymous client** (`create_client(pg_settings.rest_url, pg_settings.rest_key)`) for every query.
   Never infer the runtime `client_ordelo` is anonymous; it now uses server credentials for private application data.
2. **Switch to `client_ordelo_service`** (`from config import client_ordelo_service`, service-role key, bypasses RLS)
   only when the anon query **returns an error**: Postgres `42501` (permission denied / row-level security
   violation) or PostgREST `PGRST301`/`PGRST302`. Say in your reply that you fell back and why.
3. **RLS can also hide rows silently**: a select can return `[]` instead of an error. If an empty result is
   unexpected, repeat the same read with the service role before concluding the data is missing.
   `t_invites`, `t_invites_shareable` and the `tgram_*` functions are service-role only, so use
   `client_ordelo_service` for those straight away.
4. Writes with the service role bypass RLS entirely: keep filters tight and follow the write rules below.

The helper scripts in `scripts/` do steps 1-2 automatically (anon first, retry with service on a permission
error) and take `--service` to skip the anon attempt (step 3). In the examples below, `client` means whichever
client the rules above select.

## Setup Priority (follow in order)

### Step 1 — Full venv via run_setup.sh (preferred)

`run_setup.sh` creates `.venv`, syncs all deps, and validates AWS credentials in one shot.
`pyproject.toml` requires `>=3.11`, so it works with whatever Python is on the system:

```sh
./run_setup.sh               # creates .venv, runs uv sync, validates AWS vars
```

Then prepare each new shell (see `docs/local-testing-runbook.md`):

```sh
source .venv/bin/activate && export PYTHONPATH="$PWD" && envLoad
```

After activation, all imports work normally:

```sh
REPO_ROOT=$(git rev-parse --show-toplevel)
PYTHONPATH=$REPO_ROOT python3 - <<'PY'
from config.pg_setting import pg_settings
from supabase import create_client
client = create_client(pg_settings.rest_url, pg_settings.rest_key)  # anon first; see 'Which client to use'
resp = client.table("delivery_summary").select("*").eq("order_number", "ELAS-CEKT-22").execute()
print(resp.data)
PY
```

### Step 2 — Lightweight bootstrap (no venv, quicker for one-off queries)

Use when you need a fast one-off query without creating the venv.
Installs packages into system Python, then loads secrets from AWS Secrets Manager:

```sh
uv pip install \
  pydantic-settings boto3 loguru supabase "pywa==3.6.1" \
  "pandas==2.2.3" gspread "duckdb==1.4.3" \
  "psycopg[binary]" psycopg-pool \
  "langchain==1.2.15" "langchain-openai==1.1.14" \
  "langgraph==1.1.5" "langgraph-checkpoint-postgres==3.0.5" \
  -q
```

Then query using the AWS-backed config:

```sh
PYTHONPATH=$(git rev-parse --show-toplevel) python3 - <<'PY'
import sys; sys.path.insert(0, ".")
from aws_setting import agent_env          # fetches secrets from AWS Secrets Manager
from supabase import create_client
client = create_client(agent_env["sbase_ordelo_rest_url"], agent_env["sbase_ordelo_rest_key"])  # anon key; use sbase_ordelo_service_key only after a permission error
resp = client.table("delivery_summary").select("*").eq("order_number", "ELAS-CEKT-22").execute()
print(resp.data)
PY
```

> **Note:** `env.json` does not exist locally — credentials always come from AWS Secrets Manager
> via `aws_setting.agent_env`. Never attempt to open `env.json`.

## Query Patterns

### SELECT

```python
resp = (
    client.table("restaurant_master")
    .select("rest_ref, rest_name, admins, city")
    .eq("rest_ref", "SFCS")
    .execute()
)
print(resp.data)
```

### UPDATE (always filter tightly)

```python
client.table("rider_master").update(
    {"is_in_shift": True, "town": "Salisbury"}
).eq("rider_name", "Lohith").execute()
```

### INSERT

```python
client.table("food_order").insert(
    {"order_number": "ORD123", "item": "Biryani"}
).execute()
```

### UPSERT

```python
client.table("cust_rest_map").upsert(
    {"cust_id": "447000000001", "rest_ref": "ELAI", "has_consent": True},
    on_conflict="cust_id,rest_ref"
).execute()
```

### DELETE (⚠️ REQUIRES EXPLICIT USER APPROVAL FIRST, see the warning at the top)

Do not run this without the user approving this exact delete. Always filter tightly.

```python
client.table("delivery_option").delete().like(
    "order_number", "WREN-TEST-%"
).execute()
```

### RPC / Stored Procedures

```python
client.rpc("dispatch_cancel_before_pickup", {"p_dispatch_id": 432}).execute()

# Schema-specific RPC
client.schema("pgmq_public").rpc(
    "send", {"queue_name": "owntracks", "message": {"key": "val"}}
).execute()
```

### Raw SQL (joins, catalog queries)

```python
from utils_common.db_utils.sbase_pool_ops import execute_sql_query

rows = await execute_sql_query(
    "select * from pg_trigger where tgrelid = %s::regclass",
    ("delivery_summary",),
)
```

## Using DataModels (preferred for lookups)

The `ordelo_datamodels` package has Pydantic models with classmethods for common lookups:

```python
from ordelo_datamodels.restaurant_master_pymodel import RestaurantMaster
from ordelo_datamodels.delivery_pymodels import DeliverySummary, DeliveryDispatch

restaurant = RestaurantMaster.from_rest_ref("SFCS")
summary = DeliverySummary.from_order_number("ELAS-CEKT-22")
dispatch = DeliveryDispatch.from_dispatch_id(432)
```

## Safety Rules for Writes

- Confirm the target environment and exact filter keys (IDs, order_number, dispatch_id)
- For `update`/`delete`, run an equivalent `select` first and confirm rowset size
- **Never run any `delete` without the user's explicit approval of that exact delete** (see the warning at the top)
- Never run unfiltered `update`/`delete`; always use `.eq()` or `.in_()` with tight `.like()` filters
- Capture the "before" state in output so changes are reversible

## Tables Reference

| Table | Primary Key | Key Columns | DataModel |
|---|---|---|---|
| `restaurant_master` | `rest_ref` | `rest_id`, `rest_name`, `admins`, `lat`, `lon`, `city`, `postcode` | `RestaurantMaster` |
| `rider_master` | `rider_id` | `rider_name`, `vehicle_type`, `is_in_shift`, `town` | — |
| `customer_master` | `cust_id` | `cust_name`, `house_number`, `street_name`, `city`, `postcode`, `lat`, `lon` | `CustomerMaster` |
| `ordelo_config` | `config_key` | `config_value`, `rest_ref` | — |
| `delivery_summary` | `order_number` | `rest_ref`, `customer_id`, `status`, `pickup_time`, `dt` | `DeliverySummary` |
| `delivery_detail` | `order_number` | `rest_id`, `customer_id`, `rider_id`, `dispatch_id`, `status` | `DeliveryDetail` |
| `delivery_dispatch` | `dispatch_id` | `order_number`, `rider_id`, `status`, `vehicle_type` | `DeliveryDispatch` |
| `delivery_option` | — | `order_number`, `vehicle_type`, `final_order_value` | — |
| `cust_rest_map` | `cust_id, rest_ref` | `has_consent`, `consent_dtts` | `CustRestMap` |
| `food_order` | `order_number` | `item`, `qty`, `price` | — |
| `thread` | `thread_id` | `rider_id`, `dispatch_id` | — |
| `t_invites` | `invite_code` | `rest_ref`, `phone_number`, `status`, `expires_at`, `telegram_user_id`, `telegram_chat_id` (see Telegram Invites) | — |
| `t_invites_shareable` (view) | `invite_code` | everything in `t_invites` plus `invite_link` | — |
| `delivery_summary` / `takeaway_summary` decisions | — | Accept/Decline/pickup go through the RPCs `restaurant_order_decide` / `restaurant_order_set_pickup` (service role; Telegram taps reach them through `t_order_decide` / `t_order_set_pickup`, which check the tapper is a linked admin); do not hand-edit `restaurant_confirmation_status`. `delivery_summary.status` may now be `declined` | — |
| `t_inbox` | `bot_key, update_id` | `kind`, `tuid`, `status` (`processing`/`done`/`failed`), `error`, `received_at` — Telegram updates handled; service-role only; purged by `t_housekeeping()` (`ordelo_datamodels/telegram/t_housekeeping.sql`; not scheduled on live, see docs/to-do.md) | — |
| `t_order_alerts` | `id` | `bot_key, order_number, order_type, rest_ref, offset_secs, n, of_n, due_at, status` (`pending`/`sent`/`superseded`/`cancelled`) — Telegram order-alert schedule written by `job_t_order_alerts()`; service-role only | — |
| `t_sent_messages` | `id` (unique `bot_key, tcid, message_id`) | `tcid`, `tuid` (NULL = group), `subject_ref`, `order_type`, `card_status`, `state` (`live`/`taken`/`closed`), `taken_for`, `close_reason` — where each Telegram order-card copy lives; cleanup only; service-role only | — |
| `restaurant_admin` | `phone` (digits only) | `channels` (`whatsapp`/`telegram`, never empty), `channels_set_by`, `tuid`, `tcid`, `t_username`, `t_first_name`, `t_linked_at` — one row per admin phone, created by `t_admin_link`; `tuid` authorises, `tcid` addresses; service-role only (see Restaurant-admin roster) | — |

## Restaurant-admin roster (`restaurant_admin`)

For adding or removing an admin, renaming, channels, unlink, city, hours, closed dates or acceptance on an existing
restaurant, prefer the `ordelo-restaurant-update` skill (`.claude/skills/ordelo-restaurant-update/scripts/rest_update.py`):
it runs these functions one `rest_ref` at a time, masks phones and builds the link-up message.

Day-to-day SOP for onboarding restaurant admins onto the Telegram restaurant-admin bot (P1 of
`plans/restaurant-admin-roster-onboarding-plan.md`; full detail in `docs/telegram-layer.md` under
"Admin roster"). The invites below are the legacy path — do not create new ones.

1. Add the admin's phone in the sys-admin page or with `admin_membership_add`. Memberships
   supply the roster in `live` and `closed`; in `test` it is that restaurant's tester list.
   Telegram linking checks the roster in force (or overwatch), not membership alone.
2. Send them the fixed bot link `t.me/<bot>?start=admin`, built from
   `ordelo_config.TGRAM_REST_ADMIN_BOT_USERNAME` (`OrdeloRestaurantBot` on live). Same link for
   every admin; not a secret.
3. They `/start` in a private chat and tap "Share my phone number" (verified share:
   `contact.user_id` must equal the sender). `t_admin_link` decides
   `linked | relinked | already_linked | not_on_roster | tuid_taken | bad_phone`; an active regular or
   tester member links whatever the restaurant's mode (`pending` until it is on the roster in force). On `linked`,
   channels become `{telegram}` and WhatsApp alerts stop.

Operator SQL (service role; all roster objects are service-role only):

```sql
-- Inspect and maintain regular memberships (remove keeps history):
SELECT admin_memberships('ELAS');
SELECT admin_membership_add('ELAS', '447700900123', 'Example name', 'operator');
-- SELECT admin_membership_remove('ELAS', '447700900123', 'operator');

-- Who is on a restaurant's roster, linked or not, and their channels:
SELECT admin_roster_status('ELAS');

-- Reset a number to re-run onboarding: clears tuid/tcid/t_username/t_first_name/t_linked_at
-- and sets channels back to {whatsapp}. The sys-admin "Unlink Telegram" button calls this.
SELECT admin_unlink_telegram('447700900123', 'test-reset');
-- {result: ok | not_found | not_linked}  (not_found = no restaurant_admin row at all)

-- Change an admin's channels by hand (whatsapp, telegram or both, never none):
SELECT admin_set_channels('447700900123', ARRAY['telegram','whatsapp'], 'operator');
-- {result: ok | not_found | bad_channels | not_linked}
```

Rules for agents:
- Never insert or update `restaurant_admin` rows by hand. Membership add can create the person
  record. `t_admin_link` writes Telegram link fields, `admin_unlink_telegram` clears the link,
  and `admin_set_channels` changes channels.
- Do not delete person or membership rows. Unlink to reset Telegram only. Use `admin_membership_remove`
  to end regular access for a restaurant, and check tester or overwatch access separately.
- Same phone + same Telegram account without an unlink returns `already_linked` (channels not
  reset) — unlink first to re-test the fresh-link path.

## Known rider and restaurant-admin names

Use these phone numbers when the operator refers to these people by name in either workflow. Use the international digits for database lookups and roster commands.

| Name | Phone |
| --- | --- |
| Lohith | `447448440754` |
| lohithnwg | `447929843965` |
| Rahul | `447446933210` |

Check rider registration, restaurant membership and Telegram linkage in the relevant records.

## Rider invites (create a link from a phone number)

When the user gives a rider phone number and asks for an invite link, run (venv active, `PYTHONPATH="$PWD"`):
`python scripts/create_rider_invite.py <phone>` (international format, e.g. 447929843965). It prints one
`https://t.me/ByteloopRidersBot?start=ri_...` URL, reuses the pending code if one exists, and creates a
placeholder `rider_master` row (`TBD`, inactive) if the phone is new. Give the URL back as-is, say it is
personal (send it only to that rider), and note the common link `https://t.me/ByteloopRidersBot?start=join`
still asks for the phone number. Check the result in `t_invites` (`bot_key='rider'`, status `pending` then
`claimed`) and `rider_master.tuid`. Never print or log a code beyond what the user asked for. Invites only work
once the deployed image contains the rider invite code (see `build_push_deploy_dimage.sh`).

## Telegram Invites (`t_invites`) — legacy

> Retired by the roster flow above (TRANSITION, removed in P3): the bot answers an old "Link this
> chat?" tap with "Invite links aren't used any more." Claimed invites still count as linked admins
> until P3. Do not create new invites; keep this only to inspect or revoke existing ones.

Prerequisite: the
migration `ordelo_datamodels/telegram/t_invites.sql` has been run and
`ordelo_config.TGRAM_REST_ADMIN_BOT_USERNAME` is set (otherwise `invite_link` comes back NULL). The migration
file's header explains how the table, view and functions fit together.

```sql
-- Create an invite (code and 48h expiry are generated):
--   INSERT INTO t_invites (rest_ref, phone_number) VALUES ('ELAS', '+44 7700 900123')
--   RETURNING invite_code;
-- Get the link to send privately:
--   SELECT invite_code, rest_ref, phone_number, status, invite_link FROM t_invites_shareable
--   WHERE status = 'pending' ORDER BY created_at DESC;
-- See who claimed what (check the Telegram name is the person you expected):
--   SELECT rest_ref, phone_number, telegram_username, telegram_first_name, telegram_user_id, claimed_at
--   FROM t_invites WHERE status = 'claimed';
-- Revoke (works on pending AND claimed invites; takes effect on the person's next action):
--   UPDATE t_invites SET status = 'revoked' WHERE invite_code = '<code>';
```

Same operations through the service-role client (`from config import client_ordelo_service`; these objects are service-role only, so no anon attempt):

```python
client_ordelo_service.table("t_invites").insert({"rest_ref": "ELAS", "phone_number": "+44 7700 900123"}).execute()  # data[0]["invite_code"]
client_ordelo_service.table("t_invites_shareable").select("invite_code,rest_ref,phone_number,status,invite_link") \
    .eq("status", "pending").order("created_at", desc=True).execute()
client_ordelo_service.table("t_invites").select("rest_ref,phone_number,telegram_username,telegram_first_name,telegram_user_id,claimed_at") \
    .eq("status", "claimed").execute()
client_ordelo_service.table("t_invites").update({"status": "revoked"}).eq("invite_code", "<code>").execute()
```

Rules for agents:
- Invite links are secrets: deliver each one only to the intended person over a private channel, never in a shared
  chat, log, ticket or commit.
- Only the operator-supplied `rest_ref` and `phone_number` go into an insert; never set `status`, `invite_code`,
  `telegram_*` or `phone_verified` by hand (the bot fills those in when the person confirms).
- Before a revoke, `select` the row by `invite_code` and confirm the restaurant and the claimer's Telegram name
  with the operator. Revoking a claimed invite cuts that person off; there is no un-revoke, so issue a new invite.
- **Never delete rows without the user's explicit approval** (see the warning at the top): claimed rows are the
  audit trail of who was onboarded where. Revoke instead.

## Switching Test/Production Environments

Resolve service names to exact `ordelo_env` targets using the [shared service vocabulary](../../../GLOSSARY.md#service-identities-and-routing).

Use `python -m ordelo_env` with the prepared shell in the [local testing runbook](../../../docs/local-testing-runbook.md). Preview and apply only owner-approved changes:

```bash
python -m ordelo_env status
python -m ordelo_env plan --to test ordelo_api restaurant_frontend
python -m ordelo_env apply --to test ordelo_api restaurant_frontend
```

Service routing uses `test` / `prod`; restaurant mode uses `live` / `test` / `closed`. Name one restaurant (any `rest_ref` in the database, for example `STRK`) per command to switch its mode; restaurants are read from `restaurant_mode_options`, not from `config/environments.yaml`, so a new restaurant needs no registry entry. `all` means services only. ELAS and CHKS share one WhatsApp number and app: switch both for an ELAS run. Apply plans again before writing and refuses with "The plan changed since it was shown" if something moved; read the new plan and apply again. The old switch files are retired. The database refuses direct UPDATEs of `restaurant_master.admins`, `service_hours_json`, `city`, `mode` and `mode_since`. Use membership RPCs, settings writers and `restaurant_set_mode`, respectively. The first restaurant INSERT still seeds the regular values and memberships. Full guide: [docs/restaurant-mode.md](../../../docs/restaurant-mode.md).

Before any `--to prod` of a service that was on `test` for a code change, run the deployed-code gate: `python .claude/skills/verify-test-order-local-setup/scripts/deploy_probe.py check <markers>` (see that skill, section 8). If a prod sender already has a contract its prod receiver lacks (for example the prod storefront sends a field the prod backend's model forbids), do not switch: name the service to deploy first.

After applying a switch, run `python -m ordelo_env status <target> --json` and report the observed mode and any cache reset failures or skips. Cache resets run once after all writes; a failed one adds a second `reset_failed` audit row, and the same `apply` retries only the resets.

**After every change, give the owner a table** of the services (and restaurants) concerned, with each one's status and values: name, actual and expected state (`test`/`prod`, or the restaurant mode), destination host, health, drift and since. Take it from `python -m ordelo_env status` read after the apply, not from the apply output. The owner's usual full switch is the alias `ordelo_stack` (`ordelo-backend`, `ordelo_agg_waba`, `telegram_rider`, `telegram_rest_admin`, `ordelo_api`, `restaurant_frontend`, `ordelo_wa_api`): `plan|apply --to prod ordelo_stack`, one service per `apply` call.

- **Restaurant test mode.** On every entry, the database upserts exact `TEST3100` at £50 in category `Test`, opens hours 24/7 and sets the city to `dummy`. The live storefront hides it, but live intake still accepts a crafted TEST3100 basket with test payment (owner Q6). Returning live restores regular admins, hours and city.
- **Test admins.** `restaurant_tester_membership` holds the active testers per `rest_ref`, whose roster is in force in test. Entry refuses `no_testers`; removing the last while in test returns `last_tester`. Use the [restaurant update skill](../ordelo-restaurant-update/SKILL.md), e.g. `admin-tester --rest-ref CRDO --phone PHONE --set on --by operator:NAME`. The seed tester for every `rest_ref` is `447448440754` (ending 754); a new restaurant gets it at onboarding.
- **Shared test riders.** The approved pool is numbers ending **210, 754 and 965**, in `ordelo_config.test_riders`. Every test entry moves them to `dummy` as cars in shift. Every exit sends them to that restaurant's regular city using configured vehicle or bicycle, preserving shift, even if another restaurant remains in test. In-shift riders can then receive live offers. Test offers require normal eligibility and town `dummy`, not Overwatch. Missing, empty, invalid or unknown pool riders refuse the switch (`bad_riders`).
- **Rollout verification.** The per-restaurant testers, normalised item, rider pool and dummy-town SQL selector were applied to the production database on 16 December 2026. The live order verification and removal of the legacy tester column and retired trigger are pending.

## Reference Scripts

| Script | Usage |
|---|---|
| `rider_payout.py` | Rider payout report for date range |

**Order profit check** (read-only): when asked for the profit, margin or revenue split on an order, run
`scripts/order_profit.py`. It reads `delivery_option.breakdown` (`profit`, `commission`, `driver_payout`,
`payment_processing_fee`, ...) for the vehicle type that completed the order (from `delivery_detail`), and lists the
profit of every other vehicle option for comparison. `delivery_option` has one row per vehicle type, so always
filter by the assigned vehicle; the stored `profit` is used as-is, not recalculated. Pass `--vehicle` to force a
type (e.g. before a rider is assigned) and `--service` if RLS returns no rows.

```bash
source .venv/bin/activate && python .claude/skills/database-operations/scripts/order_profit.py --order ELAS-XSRQ-21
```

**Run rider payout:**
```bash
PYTHONPATH=$(git rev-parse --show-toplevel) python3 \
  .claude/skills/database-operations/references/rider_payout.py \
  --start 2026-03-27
```

**Agent threads** (read-only): to list recent threads (rider, order, open/closed) run `scripts/recent_threads.py`; once the owner picks one, `scripts/thread_messages.py <thread_id>` prints its messages and tool calls. Options, how to read thread ids and the privacy rules: [references/threads.md](references/threads.md).

## Repo Pointers

- Table/function SQL definitions: `ordelo_datamodels/`
- Ad-hoc SQL examples: `notebooks/db_queries/CommonQueries.sql`
- Supabase client + async pool: `config/pg_setting.py`
- Raw SQL helpers: `utils_common/db_utils/sbase_pool_ops.py`
- REST helper wrappers: `utils_common/db_utils/sbase_rest_ops.py`

## Admin roster (replaces Telegram invites for restaurant admins)

`restaurant_admin_membership` is the source of truth for regular membership; `restaurant_master.admins` is the roster in force. Link state and channels live in `restaurant_admin` (view `admin_roster`). Inspect with `SELECT * FROM admin_roster WHERE rest_ref = 'STRK'`; change channels with `admin_set_channels(...)`, remove a Telegram link with `admin_unlink_telegram(...)` (or the sys-admin page). Do not create new `t_invites` for admins; existing claimed invites keep working until P3. Never apply `ordelo_datamodels/migrations/admin_roster_p1.sql` without the owner's approval.
