# Local setup and testing runbook

> New orders use Stripe test only with an exact `TEST3100` item. The normalised item is £50; after the pending rollout test offers require otherwise eligible riders in `dummy`, not Overwatch. Until then, production still uses its prior selector. See [test-orders.md](test-orders.md) for payment routing and rollout status.

Run OrdeloAgent and restaurant-frontend locally, expose them through the existing Cloudflare Tunnel, and route shared services to these local instances during a maintenance window.

## Payment endpoint selection

Local versus deployed application routing is independent of Stripe mode. For every new web/WhatsApp order, only an exact `TEST3100` product name selects Wren: `ms_settings.stripe_url_test` → `wrenPayment`. Other new baskets use `ms_settings.stripe_url` → `payment`, including overwatch customers. Capture and cancellation reuse the stored mode. No browser toggle, restaurant list or test application hostname selects it. Keep the priced marker on the receipt; test delivery requires a rider who satisfies the deployed dispatch rule. See [the endpoint and lifecycle table](test-orders.md#retained-payment-and-wren-services).

## Projects and ports

| Project / service | Local address | Test hostname |
| --- | --- | --- |
| `/Users/basavaraj/bloop/OrdeloAgent` — rider FastAPI service | `http://localhost:3100` | `https://rider-agent-test.ordelo.app` |
| `/Users/basavaraj/bloop/restaurant-frontend` — Next.js frontend | `http://localhost:3000` | `https://restaurant-test.ordelo.app` |
| `/Users/basavaraj/bloop/restaurant-agents` — ordelo-wa-agent (`apps/ordelo_agg`) | `http://localhost:3101` | `https://rest-agent-test.ordelo.app`, `https://elas-agg-test.ordelo.app` |

**Port clarification:** `uv run watomation/fapp_ordelo_agent.py` starts OrdeloAgent on **3100**, as defined in that file's `__main__` block. Port **3101** is **ordelo-wa-agent**, one of the apps in the restaurant-agents project. All three run in the Rex pane `RunServices`. Start 3101 from `/Users/basavaraj/bloop/restaurant-agents`:

```bash
uv run --package ordelo-wa-agent uvicorn ordelo_wa_agent.main:app \
  --host 127.0.0.1 --port 3101 --reload
```

Its app (`apps/ordelo_agg/src/ordelo_wa_agent/app.py`, `create_ordelo_wa_app`) has no `/internal/cache/reset` route; that route belongs to the per-restaurant apps built by `restaurant_agent_runtime/web/app_factory.py`.

### Inspect a saved thread

In [OrdeloAgent's local Swagger](http://localhost:3100/docs), execute `GET /thread-hooks/debug-thread`
or `GET /thread-hooks/debug-state-by-thread` with the full `thread_id`. Both routes read saved checkpoints
for active and closed threads. OrdeloAgent forwards `ORDELO_WA` lookups to the local WhatsApp agent on
port 3101. The public OrdeloAgent tunnel returns `403` and points to local Swagger.

## 1. Prepare the Python shell

Use **zsh**. Before running any Python script or Python-based command, change to its project root, activate its virtual environment, set `PYTHONPATH`, and load its `.env`. Repeat this in each new terminal; environment changes do not carry between terminals.

`envLoad` should already be available from `~/.zsh_functions`, preloaded by `~/.zshrc`. Check with:

```zsh
type envLoad
```

If unavailable, define it in the current shell using this function:

```zsh
envLoad() {
    local env_file="${1:-.env}"
    local line key value line_number=0

    if [[ ! -f "$env_file" ]]; then
        printf 'envLoad: environment file not found: %s\n' "$env_file" >&2
        return 1
    fi

    while IFS= read -r line || [ -n "$line" ]; do
        line_number=$((line_number + 1))
        line=${line%$'\r'}
        [[ -z "${line//[[:space:]]/}" || "$line" == \#* || "$line" == [[:space:]]#* ]] && continue
        [[ "$line" == export[[:space:]]* ]] && line=${line#export }

        if [[ "$line" != *=* ]]; then
            printf 'envLoad: invalid entry at %s:%s (expected KEY=VALUE)\n' "$env_file" "$line_number" >&2
            return 1
        fi

        key=${line%%=*}
        value=${line#*=}
        if [[ ! "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
            printf 'envLoad: invalid variable name at %s:%s\n' "$env_file" "$line_number" >&2
            return 1
        fi

        if [[ ${#value} -ge 2 && "$value" == \"*\" ]]; then
            value=${value:1:${#value}-2}
        elif [[ ${#value} -ge 2 && "$value" == \'*\' ]]; then
            value=${value:1:${#value}-2}
        fi

        export "$key=$value"
    done < "$env_file"
}
```

Then prepare the OrdeloAgent terminal:

```zsh
cd /Users/basavaraj/bloop/OrdeloAgent

if [[ -d "venv" ]]; then
    source venv/bin/activate
elif [[ -d ".venv" ]]; then
    source .venv/bin/activate
else
    echo "No virtual env found"
fi

export PYTHONPATH="$PWD"
[[ -f ".env" ]] && envLoad
```

If the block prints `No virtual env found`, stop before running Python. For a fresh checkout, create the environment with `uv venv .venv --python 3.11` (the project requires Python 3.11 or newer), then repeat the preparation block. Install dependencies after activation and environment loading:

```zsh
uv sync --active
```

The activation block deliberately prefers `venv` over `.venv`. UV normally uses the project's `.venv`; when using `venv`, pass `--active` to UV so dependency installation and execution use the activated environment.

The local `.env` supplies the AWS settings used to retrieve application secrets from AWS Secrets Manager:

- `AWS_SETTINGS_KEY_ID`
- `AWS_SETTINGS_ACCESS_KEY`
- `AWS_SETTINGS_REGION`
- `AWS_SETTINGS_SECRET_NAME`

Loading `.env` prepares the process environment; application imports retrieve the application secrets. Use the existing authorized credentials and database configuration. Keep secret values out of documentation and terminal output. `envLoad` preserves spaces and strips matching surrounding quotes; use one `KEY=VALUE` entry per line and separate comment lines.

## 2. Start OrdeloAgent — terminal A

After completing section 1 in this terminal:

```zsh
uv run watomation/fapp_ordelo_agent.py
```

If the activated environment is `venv` rather than `.venv`, use:

```zsh
uv run --active watomation/fapp_ordelo_agent.py
```

Leave the process running. It starts Uvicorn with reload enabled on `0.0.0.0:3100`. Open `http://localhost:3100/docs` to check that FastAPI is serving.

## 3. Start restaurant-frontend — terminal B

```zsh
cd /Users/basavaraj/bloop/restaurant-frontend
# On first setup, or when dependencies change:
npm ci

npm run dev
```

Leave the process running on **3000**. If Next.js selects another port because 3000 is occupied, resolve the conflict and restart: the tunnel still forwards to 3000.

Configure the project's existing `.env.local` with its authorized values. Next.js loads it automatically. Current code uses:

- `NEXT_PUBLIC_SUPABASE_URL`
- `SUPABASE_SECRET_KEY` (server only)
- `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY`
- `RIDER_AGENT_URL` (fallback when the `ORDELO_APP_URL` database lookup fails)
- `MENU_API_URL` (menu upstream URL)

For local testing, set the fallback `RIDER_AGENT_URL=https://rider-agent-test.ordelo.app`. A successful database lookup takes precedence over this fallback. `MENU_API_URL` is configured separately; the two SQL updates below do not switch it. Restart Next.js after changing environment files.

Open `http://localhost:3000/restaurant/elas` or the restaurant under test.

## 4. Expose the services — terminal C

The existing `~/.cloudflared/config.yml` contains these ingress mappings:

```yaml
ingress:
  - hostname: rest-agent-test.ordelo.app
    service: http://localhost:3101
  - hostname: elas-agg-test.ordelo.app
    service: http://localhost:3101
  - hostname: rider-agent-test.ordelo.app
    service: http://localhost:3100
  - hostname: restaurant-test.ordelo.app
    service: http://localhost:3000
```

This is the relevant excerpt, not a replacement configuration. Preserve the existing tunnel identity, credentials, other ingress entries, and final catch-all rule.

If the configured tunnel is already running, reuse it. Otherwise, with the existing tunnel credentials available:

```zsh
cloudflared tunnel --config "$HOME/.cloudflared/config.yml" ingress validate
cloudflared tunnel --config "$HOME/.cloudflared/config.yml" run
```

The `run` command uses the tunnel defined in the configuration. Keep it running and check:

- `https://rider-agent-test.ordelo.app/docs`
- `https://restaurant-test.ordelo.app/restaurant/elas`

These checks confirm reachability. Exercise the actual menu/API flow to verify service-to-service routing.

### Telegram restaurant-admin bot (required)

OrdeloAgent also serves the restaurant-admin Telegram bot at
`POST /telegram/rest-admin/webhook` (the service **refuses to start** unless `tgram_rest_admin_bot_token` and
`tgram_rest_admin_webhook_secret` are in the AWS secret or exported as
`TGRAM_REST_ADMIN_*` environment variables). A bot has **one** webhook: the test bot is shared
with `tgram_starter`, so whichever URL was set last receives every update. The app never sets
the webhook itself.

- Use `ordelo_env` (section 5) for the configured restaurant-admin and rider bot routes.
- The Telegram starter is not managed by the tool. When the owner needs to restore it, use cell 8 of
  `notebooks/telegram/tgram_setup_bot.py` with the starter's URL and secret.
- Check the webhook state with `ordelo_env status`; cell 3 of the notebook also shows pending updates and the last error.
- After adding handlers that use new update types (the invite buttons use `callback_query`), **re-run cell 4**
  so Telegram's `allowed_updates` includes them.
- Restaurant admins now share their phone to link. See the [operator SOP](telegram-layer.md#onboarding-a-restaurant-admin-operator-sop); do not issue new invites.

## 5. Switch shared routing to local testing

Use the prepared shell from section 1. **Switch only in an owner-approved maintenance window.** Local and production processes share the database and may both follow the new routing. Record the starting state, make sure the local hosts are reachable, and preview the exact targets before applying:

```bash
python -m ordelo_env status
python -m ordelo_env plan --to test ordelo_api restaurant_frontend
python -m ordelo_env apply --to test ordelo_api restaurant_frontend
python -m ordelo_env status
```

Target names and values come from [config/environments.yaml](../config/environments.yaml). Name additional services only if needed (`ordelo_wa_api` for 3101, `telegram` for both bots). `all` expands to services, never restaurants. The tool does switch the Meta WhatsApp webhooks (`ordelo-backend`, `ordelo_agg_waba`, `elas_waba`) and the two Telegram bot webhooks; they move only when you name them or an alias that contains them (`ordelo_stack` has the first two and both bots). `elas_waba` is in no alias, because it is the live ELAS number. It does not switch the Telegram starter. `wren_agent` uses the ELAS hosts.

Apply plans again just before it writes. If anything moved since the plan was shown it writes nothing and says "The plan changed since it was shown"; read the new plan and apply again. Restaurant names (below) are read from the database, so they need `restaurant_mode_options` applied there; service names do not. The System dashboard has the same switching: the route `/sys-admin/env` and the Environment page (More tab) for the seven `ordelo_stack` services and any restaurant, one switch at a time (`docs/restaurant-mode.md` section 5.3). It is built but not deployed, so it is reachable only on the test host and the CLI is the way to switch on production. `elas_agent`, `elas_waba`, `sfcs_agent`, `bnat_agent` and `wren_agent` stay command line only.

**Restaurant mode is separate from URL routing.** A restaurant is `live`, `test` or `closed`, not `prod`. To switch one restaurant (any `rest_ref` in the database; one per command; ELAS and CHKS share one WhatsApp number and app, so switch both for an ELAS run), for example STRK:

```bash
python -m ordelo_env plan --to test STRK
python -m ordelo_env apply --to test STRK
```

Live and closed use regular admin memberships. After the pending rollout test uses the restaurant's tester memberships and accepts only baskets containing exact `TEST3100`; closed refuses all new orders. A mode change does not reroute a service or switch Stripe. The tool calls `restaurant_set_mode`; the pool lives in `ordelo_config.test_riders`, not YAML. Every test entry moves it to dummy/car/in-shift; every exit moves it to that restaurant's regular city on the configured vehicle or bicycle, preserving shift even if another restaurant is in test. Direct UPDATEs of `restaurant_master.admins`, `service_hours_json`, `city`, `mode` and `mode_since` are refused. Full guide: [restaurant-mode.md](restaurant-mode.md).

**Fallback only if the tool is unavailable:** record and verify one `ordelo_config` row per key below. Update only those URL rows, never `restaurant_master`. For example, set the backend test URL and check the returned row; repeat for the frontend key if needed:

```sql
UPDATE ordelo_config
SET config_value = 'https://rider-agent-test.ordelo.app'
WHERE config_key = 'ORDELO_APP_URL'
RETURNING config_key, config_value;
```

| Key | Consumer / purpose | Test value | Production value |
| --- | --- | --- | --- |
| `ORDELO_APP_URL` (`ordelo_api`) | The backend: web checkout, portal data, database triggers, scheduled jobs and hooks; the frontend reads it via `lib/config.ts` | `https://rider-agent-test.ordelo.app` | `https://rider-agent.ordelo.app` |
| `RESTAURANT_MENU_APP_URL` (`restaurant_frontend`) | The base of every link sent out (order pages, payment return, portal sign-in), via `config/params.py` | `https://restaurant-test.ordelo.app` | `https://restaurant.ordelo.app` |

`ORDELO_CONTROL_URL` and `ORDELO_CONTROL_PORTAL_URL` (prod backend and prod frontend) are in no switch: the Environment page and the environment watch use them so the way back to prod never goes through a moved host.

**Cache timing:** the database update commits immediately, but consumers may retain old URLs. The frontend caches `ORDELO_APP_URL` for **60 seconds**; OrdeloAgent caches dashboard URLs for **one hour**. Restart the affected local processes to use fresh values immediately. Production consumers can retain their cached values too; allow the relevant expiry or restart affected production processes through their established operating procedure. Running a cache-reset function in a separate Python process does not clear a running server's memory.

Restaurant-specific backend URLs such as `ELAS_APP_URL` are separate lookups in `config/params.py` (also cached for one hour). Switching only `ordelo_api` and `restaurant_frontend` does not switch 3101, per-restaurant routes, or webhooks.

## 6. Verify the local flow

1. Confirm the intended targets show `test` in `python -m ordelo_env status`.
2. Allow cached routes to expire, or have the owner restart affected local processes if needed.
3. Open the frontend through `restaurant-test.ordelo.app` and load the restaurant menu.
4. Exercise the intended API flow and check both terminal logs: calls to OrdeloAgent should reach the local process on 3100. Frontend config logs show the fetched or cached `ORDELO_APP_URL`.
5. Verify any generated dashboard links use `restaurant-test.ordelo.app`.

Menu rendering alone does not prove backend routing; a menu can come from the separate `MENU_API_URL` upstream.

## 7. Restore production before ending the maintenance window

Plan and restore the services that should return to production. Use the same explicitly named targets you switched, for example:

```bash
python -m ordelo_env plan --to prod ordelo_api restaurant_frontend
python -m ordelo_env apply --to prod ordelo_api restaurant_frontend
python -m ordelo_env status
```

Restore any changed restaurant separately to its recorded mode (for example `plan --to live STRK` then `apply --to live STRK` only if it started in live). Do not make a test restaurant live just because services are going back to prod. Reconcile any pre-test routes that differ from the configured prod targets. If the tool is unavailable, use the URL-row fallback in section 5 with the recorded production values and verify the returned rows.

The cache resets of a restore run once, after all the URL writes, so they reach the production hosts; if one fails the row shows `reset_failed` and the same `apply` retries only the resets. Account for the same cache expiry/restart behavior on restoration. Verify production frontend calls and dashboard links use production URLs before stopping local services; otherwise cached consumers may still call the local tunnel. Then stop the local servers with `Ctrl+C`. Stop the tunnel only if you started it for this session and its other mappings are no longer needed.

## Troubleshooting

| Symptom | Check / action |
| --- | --- |
| `envLoad` unavailable | Use zsh; check `.zshrc` loads `.zsh_functions`, or paste the fallback function above. |
| `No virtual env found` | Create the environment, then repeat activation, `PYTHONPATH`, and `.env` loading before Python commands. |
| Missing imports | After shell preparation, run `uv sync --active`; confirm UV is using the activated environment. |
| AWS secret retrieval fails | Check required variable names are set, credentials are valid, and Secrets Manager is reachable. |
| Tunnel returns an origin connection error | Confirm the corresponding local server is running on the mapped port. |
| Frontend uses the wrong backend | Check the shared database value, 60-second cache, server logs, and `RIDER_AGENT_URL` fallback. |
| Dashboard links still use an old hostname | Allow the one-hour cache to expire or restart the affected OrdeloAgent process. |
| Menu fetch fails | Check `MENU_API_URL` and its upstream independently of `ORDELO_APP_URL`. |

Source references: [`fapp_ordelo_agent.py`](../watomation/fapp_ordelo_agent.py), [`config/params.py`](../config/params.py), and the sibling frontend's `package.json`, `lib/config.ts`, `lib/supabase.ts`, and `app/api/menu/route.ts`. Tunnel mappings were checked against the local Cloudflare configuration when this guide was written.

## Automatic test orders through Chrome and Telegram

To verify a change by placing your own orders, use the
[verify-test-order-local-setup skill](../.claude/skills/verify-test-order-local-setup/SKILL.md): it places a TEST3100 order on
the Strikers storefront, simulates payment, accepts or declines it in the restaurant bot, completes the rider job in the
rider bot, and checks the tracking page, logs and database. Switching only the URL targets in section 5 does not move the bot webhooks; name the bot targets separately if approved. The skill explains what that means for the evidence.

## Reusable order-testing skill and configuration SQL

For restaurant-admin journeys (order card, kitchen receipt, Ready / +10 / +20, rider alerts, notices) use the fake-row script described in [live-order-test-harness.md](live-order-test-harness.md).

Invoke `$ordelo-local-automatic-orders` for browser/Swagger order tests with
database and Stripe test evidence. The repository source is
[Ordelo Local Automatic Orders](../.claude/skills/ordelo-local-automatic-orders/SKILL.md).
Its [configuration guide](../.claude/skills/ordelo-local-automatic-orders/references/configuration.md)
explains the flags and the separate frontend, Meta and Stripe restoration steps.

- [Restore production routing before R1b rollout](../.claude/skills/ordelo-local-automatic-orders/references/production-restore.sql)
- [Enable local ELAS/BNAT R1b/R2 testing](../.claude/skills/ordelo-local-automatic-orders/references/test-enable.sql)
- [Inspect one order and its notification/payment records](../.claude/skills/ordelo-local-automatic-orders/references/inspect-order.sql)

These profiles retain deployed R1a flags. The production profile disables the
local R1b pilot pending an approved deployment/rollout; future tests should
restore their own before snapshot if production settings have advanced.
