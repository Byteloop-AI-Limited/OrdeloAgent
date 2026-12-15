# Plan: `ordelo-restaurant-update` skill ("restUpdate")

Status: **built 15 Dec 2026** (not committed) on `feature/wa-support`: `.claude/skills/ordelo-restaurant-update/` and
`tests/scripts/test_rest_update_skill.py`. Written 15 Dec 2026.

The skill changes one existing restaurant's settings for the owner, using the same audited database functions the
portals use. Its primary job: **add a regular restaurant admin (phone + name) to one `rest_ref`, then hand back the
Telegram link-up instructions.** It also covers removing admins, admin name/channels/unlink/reorder, city, regular
weekly hours, one-date overrides, and auto-accept with pickup minutes.

`restaurant_master` and `ordelo_config` are sensitive. The skill never writes them with a raw UPDATE, INSERT or
DELETE. Every write is one RPC whose first argument is an exact, preflighted `rest_ref`.

---

## 1. Decisions from the interview (15 Dec 2026)

| # | Question | Decision |
|---|---|---|
| D1 | Which path is "the same path" as the portal? | **Per-item RPCs.** Admins use `admin_membership_add/remove/reorder`. City, weekly hours and dates use `restaurant_setting_change`. Auto-accept and pickup minutes use `restaurant_acceptance_apply`. |
| D2 | Adding an admin while the restaurant is in `test` | **Add, then warn clearly.** The membership is saved but does not take effect until the mode is `live` or `closed`. The skill still hands back the bot link and message, with a note that linking works only after the restaurant goes live through `python -m ordelo_env` ([docs/restaurant-mode.md §5.2](../docs/restaurant-mode.md)). |
| D3 | Phone input | **A leading UK `0` becomes `44`, otherwise a country code is required.** Strip spaces, `+`, `-`, `()` and a leading `00`. An 11-digit `0…` becomes `44…`. Anything else must already start with a country code (not `0`) and be 10–15 digits. The masked result is shown. |
| D4 | Handoff after an add | **Bot link plus a ready-to-send message**, including `/manage` for the portal and **`/demo` for the practice order**. A later `link-status` check is included. |
| D5 | v1 scope | Admin add/remove, admin name/channels/unlink/reorder, city, weekly hours, one-date overrides, auto-accept and pickup minutes. **Out:** menu hide/show. |
| D6 | Membership changes leave no `restaurant_settings_audit` row | **Accept for now.** Use `p_by` and the skill's before/after report. Add the gap to `docs/to-do.md`. No SQL change. |
| D7 | Removing an admin | **Remove only, then report what remains:** other restaurants, tester, overwatch, Telegram link. Offer `admin_unlink_telegram` only when the phone is on no other restaurant. |
| D8 | Name and location | `.claude/skills/ordelo-restaurant-update/`, with this plan at `plans/restaurant-update-skill-plan.md`. |
| D9 | Confirmation gate | **An explicit request is enough.** If the request names the `rest_ref` and the values, the skill runs straight after preflight. Warnings are reported, not stops (D16). |
| D10 | `p_by` / `added_by` | `operator:<name of the person asking>`, for example `operator:lohith`. Audited settings also get `via = 'operator'`, an allowed value (`restaurant_settings.sql:100-101`). |
| D11 | Tooling | **A small helper script** `scripts/rest_update.py` with tests. It makes raw table writes impossible by construction. |
| D12 | Date overrides | **Same limits as the dashboard:** today to today + 90 (Europe/London), intervals checked with `service_hours_valid_day`, and `[]` stored as `[["00:00","00:01"]]`. The skill does not read `REST_DASHBOARD_HOURS_EDITS` (D16). |
| D13 | Script approach | **`ordelo/admin_roster.py` wrappers** for admin and roster calls; the **database-operations** bootstrap (`service=True`) for everything else (§5.1). |
| D14 | Restaurant modes | The owner will switch **CRDO and STRK to `live`** before the skill is first used. The skill still reads `mode` on every run and reports it. |
| D15 | A different name for an existing person | **Overwrite.** Pass the given name to `admin_membership_add` / `admin_set_name`, and report the old name, the new name and the other restaurants affected. |
| D16 | Gates, guards and switches | **None in the skill** (owner, 15 Dec 2026). It reads no `ordelo_config` switch such as `REST_DASHBOARD_HOURS_EDITS`, adds no environment variables, and has no refusal or override flags of its own. Conditions the skill notices (test mode, no riders in the new town, phone shared with other restaurants) are **reported as notes**, never stops. What stays: the owner's own rules (one exact `rest_ref`, RPCs only, no deletes, D3 phone handling) and the database's own results (for example `last_member`), which the skill reports and cannot override. |
| D17 | Tester flag | Added 15 Dec 2026 at the owner's request: `admin-tester --phone P --set on\|off`, calling `admin_set_tester` through `ordelo/admin_roster.set_tester`. The flag is global, so the command has no `--rest-ref`; the report lists every test-mode restaurant whose roster the trigger changes and notes removal of the last tester. |

How this was researched: the owner asked for Sonnet-High workers via `/pi-rex`. The `rex` CLI is not on PATH and
the session was not in a Rex pane, so three native Claude subagents ran instead (Sonnet, high effort, read-only). Every
`file:line` below was re-checked with `grep -n` on 15 Dec 2026.

---

## 2. Corrections to the starting assumptions

1. **The portal Actions page cannot add admins, and its write functions need a portal session.**
   - The page has four cards: Accepting orders, Closed dates and hours, My alerts, Menu visibility
     (`restaurant-frontend/app/rest-admin/actions/page.tsx`).
   - Each card calls a `rest_admin_*` RPC. That RPC resolves the restaurant and phone from a signed-in session id
     through `rest_admin_session_actor` (`ordelo_datamodels/admin_dashboard/auth_sessions.sql:534`), so an operator
     cannot call it.
   - The skill therefore calls the functions those RPCs delegate to, which take an explicit `rest_ref`:
     `restaurant_acceptance_apply` and `restaurant_setting_change`.
   - Admin add/remove exists only on the **sys-admin** page (`sysadmin_restaurant_save`) and as the membership RPCs.
2. **Direct writes are already refused (ADR 0023).**
   - The BEFORE trigger raises on any UPDATE of `restaurant_master.admins`, `service_hours_json`, `city`, `mode` or
     `mode_since` (`ordelo_datamodels/restaurant_admin/restaurant_mode.sql:142-178`, messages `:161-167`,
     [docs/restaurant-mode.md §4.4](../docs/restaurant-mode.md)).
   - `regular_hours_json` and `regular_city` *can* still be updated by hand, but that skips the audit. The skill must
     never do it.
3. **Admins no longer use invite links.**
   - `t_invites` is retired for admins (`ordelo_datamodels/telegram/t_invites.sql:3-5`). `/start <code>` replies
     `INVITE_RETIRED` (`channels/telegram/rest_admin/router.py:69`).
   - The admin opens `t.me/<bot>?start=admin`, sends `/start`, taps **Share my phone number**, and `t_admin_link`
     decides the result.
4. **In test mode, the roster in force is the tester pool.**
   - In `test`, `restaurant_master.admins` holds every `restaurant_admin.is_tester` phone
     (`restaurant_mode.sql:102`), not the restaurant's memberships (`:105`).
   - A new member is therefore **not on the roster**. `t_admin_link` checks the roster
     (`ordelo_datamodels/restaurant_admin/admin_roster.sql:286-287`), so the new admin gets `not_on_roster`, no
     `/manage` link and no alerts.
5. **No country code is added for you.**
   - `admin_phone_digits` only strips non-digits and checks for 8–15 digits (`admin_roster.sql:109`).
   - `07…` is accepted but never matches the `44…` number that Telegram or WhatsApp sends.
6. **Linking moves alerts to Telegram.** A `linked` result sets `channels = {telegram}`, so WhatsApp alerts stop
   (`admin_roster.sql:270-330`). The handoff message says so.

---

## 3. Skill layout

```
.claude/skills/ordelo-restaurant-update/
  SKILL.md                         # workflow, hard rules, code map summary, dependent skills
  scripts/rest_update.py           # the only way the skill writes; RPC-only, rest_ref-scoped
  references/rpc-contracts.md      # every RPC: signature, file:line, result values, what it writes
  references/admin-handoff.md      # bot link + message template + link-status troubleshooting
  agents/openai.yaml               # display_name / short_description / default_prompt (same shape as onboarding)
tests/scripts/test_rest_update_skill.py
```

**Frontmatter description.** Follows the style of `database-operations` and `ordelo-restaurant-onboarding`.

- **Triggers:** add or remove a restaurant admin, admin phone, make someone an admin, rest_ref, change city, opening
  hours, weekly hours, close a date, holiday closure, special hours, auto-accept, pickup time, collection time, unlink
  an admin's Telegram, admin channels.
- **Safety statement:** RPC-only, exact `rest_ref`, never a raw write to `restaurant_master` or `ordelo_config`, never a
  delete.
- **Redirects:** new restaurants go to `ordelo-restaurant-onboarding`. Mode switches go to `python -m ordelo_env`.

---

## 4. Hard rules (copied verbatim into SKILL.md)

1. **RPCs only.**
   - Never `UPDATE`, `INSERT`, `UPSERT` or `DELETE` on `restaurant_master`, `ordelo_config`, `restaurant_admin`,
     `restaurant_admin_membership` or `restaurant_settings_audit`, by any route: SQL, `ordelo_update.py`,
     `ordelo_delete.py` or `client.table(...)`.
   - All writes go through `rest_update.py`.
   - If a change is not covered by a subcommand, stop and tell the owner. Do not improvise SQL.
2. **One exact `rest_ref` per write.**
   - It must match `^[A-Z0-9]{2,10}$` and exist: `select rest_ref ... eq("rest_ref", X)` returns exactly 1 row.
   - Never `like` / `ilike`. Never several restaurants in one call. Never a loop over restaurants.
3. **`ordelo_config` keys are exact.**
   - The keys are `<REF>_DEFAULT_DELIVERY_PICKUP_TIME` and `<REF>_DEFAULT_COLLECTION_PICKUP_TIME`, and they are written
     only by `restaurant_acceptance_apply`.
   - Reads use `eq("config_key", f"{REF}_…")`, never a substring match. The sys-admin config GET uses
     `ilike('%REF%')` and can pick up other restaurants' keys.
4. **Preflight before every write.**
   - Show the restaurant's `mode`, the current value, the planned RPC and its JSON arguments (phones masked).
   - Then call the RPC once and read back the result.
5. **Use the service role directly.** Every RPC here is `REVOKE … FROM PUBLIC, anon, authenticated` and granted only
   to `service_role`, so the database-operations "anon first" rule does not apply. Say so in the report.
6. **Never delete.** Removing an admin is a soft remove (`removed_at`). The database-operations delete ban applies
   unchanged.
7. **Mask phones in output.** Show `4474••••754`: the first 4 digits, then `•`, then the last 3.
8. **Mode changes are out of scope.** Point to `python -m ordelo_env plan|apply` and run it only with owner approval
   ([database-operations](../.claude/skills/database-operations/SKILL.md) "Switching" section).
9. **No gates of its own (D16).** The skill reads no config switch, sets no environment variable and has no refusal
   or override flags. Anything worth knowing goes in the report as a note.

---

## 5. Helper script `scripts/rest_update.py`

Run it from the repo root after the shell setup in the [local testing runbook](../docs/local-testing-runbook.md):
`source .venv/bin/activate && export PYTHONPATH="$PWD" && envLoad`.

### 5.1 How it is built

**Owner decision D13: use the `ordelo/admin_roster.py` wrappers, with database-operations as the fallback.**

- **Admin and roster calls use the existing wrappers**, run with `asyncio.run(...)`. That keeps result parsing in one
  place, shared with the bots. The wrappers use `client_ordelo_service` through `asyncio.to_thread` (`ordelo/admin_roster.py:103`).

  | Subcommand need | Wrapper (`ordelo/admin_roster.py`) | Returns |
  |---|---|---|
  | add | `membership_add(rest_ref, phone, name, by, position)` `:170` | `MembershipOutcome(result, position)` |
  | remove | `membership_remove(rest_ref, phone, by)` `:178` | `MembershipOutcome` |
  | reorder | `membership_reorder(rest_ref, phones, by)` `:182` | `MembershipOutcome` |
  | name | `set_name(phone, name, by)` `:188` | `MembershipOutcome` |
  | channels | `set_channels(phone, channels, by)` `:141` | `ChannelsOutcome` |
  | unlink | `unlink_telegram(phone, by)` `:146` | `ChannelsOutcome` |
  | members, read | `memberships(rest_ref)` `:196` | `MembershipsOutcome(result, members, history)` |
  | roster in force, read | `roster_status(rest_ref)` `:151` | `list[dict]` |

- **Everything without a wrapper uses the database-operations bootstrap.** It imports `execute_with_fallback` from
  `.claude/skills/database-operations/scripts/_bootstrap.py` (`:36-54`), the same path `ordelo_rpc.py` uses, always with
  `service=True`. It covers:
  - `restaurant_setting_change`, `restaurant_acceptance_state` and `restaurant_acceptance_apply`
  - `service_hours_valid_day` and `is_overwatch`
  - the read-only `select(...).eq(...)` preflights on `restaurant_master`, `ordelo_config`, `admin_roster` and
    `rider_master`
- **No new wrapper module.** Settings and acceptance wrappers would need their own module, docstring cross-references
  and SQL `CALLED BY` updates (CLAUDE.md RPC pattern). If they are wanted later, add
  `ordelo/restaurant_settings.py` in a separate change.
- **No raw writes, by construction.** The script calls only wrapper functions, `client.rpc(name, args)` and read-only
  `client.table(t).select(...).eq(...)`.
  - A test fails if the source contains `.update(`, `.insert(`, `.upsert(`, `.delete(`, `ilike` or `.like(`.
- **Shell setup is the same as for the wrappers.** They import `config`, so the script needs the repo on `PYTHONPATH`
  and `envLoad`. `_bootstrap.ensure_repo_on_path()` handles the path.
- `--by operator:<name>` is required on every write and must match `^operator:[a-z0-9._-]{2,32}$`.
- `--dry-run` on every write runs the preflight, prints the plan and stops.
- **Output** is JSON lines with the preflight, the call, the result and the read-back. Phones are masked unless
  `--reveal` is passed for a local debug run.
- **Exit codes:** 0 means ok or no change, 2 means bad input (unknown `rest_ref`, unreadable phone or hours), 3 means
  an RPC result other than ok.

### 5.2 Subcommands

| Subcommand | RPC(s) | Preflight reads |
|---|---|---|
| `show --rest-ref R` | none (read only) | `restaurant_master` (`rest_ref, rest_name, mode, city, regular_city, service_hours_json, regular_hours_json, auto_accept`), `restaurant_acceptance_state(R)`, `admin_memberships(R)`, `admin_roster_status(R)` |
| `admin-add --rest-ref R --phone P --name N --by B [--position K]` | `admin_membership_add(R, P*, N, B, K)` | the restaurant row and mode; `admin_memberships(R)`; `admin_roster` rows for P* (other restaurants); `is_overwatch(P*)`; the `restaurant_admin` row for P* (name, tester, `tuid` linked?) |
| `admin-remove --rest-ref R --phone P --by B` | `admin_membership_remove(R, P*, B)` | the same as add, plus a count of other active members |
| `admin-name --rest-ref R --phone P --name N --by B` | `admin_set_name(P*, N, B)` | P* must be an active member of R; lists **every other** restaurant affected, because the name is per person |
| `admin-channels --rest-ref R --phone P --channels telegram,whatsapp --by B` | `admin_set_channels(P*, ARRAY, B)` | P* must be an active member of R; `tuid` must be set when `telegram` is chosen; lists every other restaurant affected |
| `admin-unlink --rest-ref R --phone P --by B` | `admin_unlink_telegram(P*, B)` | P* must be (or have been) a member of R. Notes, in the report, every other restaurant, tester or overwatch access that loses its Telegram link, because the link is per person (D7). |
| `admin-reorder --rest-ref R --phones P1,P2,… --by B` | `admin_membership_reorder(R, ARRAY, B)` | the list must be exactly the current active members |
| `link-status --rest-ref R [--phone P]` | none (read only) | `admin_roster_status(R)`: linked?, channels, paused? |
| `city --rest-ref R --city C --by B` | `restaurant_setting_change(R,'city',NULL,to_jsonb(C),B,'operator',NULL)` | mode; a rider count where `lower(town) = lower(C)` (read-only select on `rider_master`) |
| `hours-day --rest-ref R --day mon --intervals '[["12:00","22:00"]]' --by B` | `service_hours_valid_day(intervals)` then `restaurant_setting_change(R,'hours_weekly','mon',intervals,B,'operator',NULL)` | mode; the current value for that day |
| `hours-week --rest-ref R --json-file week.json --by B` | each day through `service_hours_valid_day`, then `restaurant_setting_change(R,'hours_weekly',NULL,week,…)` | the keys must be exactly `mon..sun`; stored `dates` are kept by the writer |
| `date-close --rest-ref R --date D [--from HH:MM] --by B` | `restaurant_setting_change(R,'hours_date',D,intervals,…)` | D in today to today+90 (London); the early-close intervals are computed as in `rest_admin_hours_close_date` |
| `date-special --rest-ref R --date D --intervals J --by B` | `service_hours_valid_day(J)` then `restaurant_setting_change(R,'hours_date',D,J,…)` | as above |
| `date-clear --rest-ref R --date D --by B` | `restaurant_setting_change(R,'hours_date',D,NULL,…)` | the date must have an override |
| `acceptance --rest-ref R [--auto-accept on\|off] [--delivery-min N\|default] [--collection-min N\|default] --by B` | `restaurant_acceptance_state(R)`, which gives `version` and the current values (unchanged values are filled in); then `restaurant_acceptance_apply(R, auto, del, col, version, B, 'operator', NULL)` | minutes must be 1–180 or `default` (NULL = inherit the global value) |

`P*` is the phone after the D3 normaliser. The normaliser is pure Python, unit-tested, and checked against
`admin_phone_digits` as the database's final word.

---

## 6. Workflows

### 6.1 Add a regular admin (primary flow)

1. **Parse the request.** Get the rest_ref, phone, name and requester. Ask once for anything missing. Normalise the
   phone (D3).
2. **Preflight:** `rest_update.py admin-add … --dry-run`.
   - Restaurant row exists (exact rest_ref) → otherwise refuse.
   - Already an active member → report `already_member` and go to step 5, the handoff.
   - The phone admins other restaurants, is a tester, or is in overwatch → note it. This is allowed, because a person
     can admin several restaurants.
   - `restaurant_admin.tuid` is already set → note that they are already linked to Telegram. They can use `/manage`
     straight away once the roster includes them.
   - **`mode = 'test'` → warning (D2).** The add will be saved but will not reach the roster in force until the mode is
     `live` or `closed`.
3. **Write:** `admin_membership_add(R, P*, N, 'operator:<name>', NULL)`.
   - Results: `ok {position}`, `already_member`, `bad_phone`, `not_found`.
   - A non-null name also updates the existing person's name for every restaurant they admin
     (`admin_membership.sql:86-88`). **D15: the skill overwrites it.** Report the old name and the new name, and list
     the other restaurants that will show the new name.
4. **Read back.**
   - `admin_memberships(R)` lists the phone.
   - In `live` or `closed`, `restaurant_master.admins` contains it. The projection trigger
     `restaurant_mode_membership_changed_fn` (`restaurant_mode.sql:213`) re-projects the list and queues a cache reset
     (`restaurant_mode_queue_reset_fn`, `:249`).
5. **Handoff** (D4, `references/admin-handoff.md`).
   - Always printed. In `test` it carries a note that linking works only after going live:
     - Run `python -m ordelo_env status` / `plan --to live R`, then `apply`. This needs owner approval and the
       restaurant listed in `config/environments.yaml` (STRK, CRDO, CHAI and INDI are listed at `:66-87`).
       `restaurant_set_mode` refuses `no_members` / `no_regular_city`.
   - Link: `https://t.me/<ordelo_config.TGRAM_REST_ADMIN_BOT_USERNAME>?start=admin`, read with an exact `eq` on the
     key. It is the same link for every admin and is not a secret.
   - Message template:
     > Hi {name}, you're now an admin for {rest_name} on Ordelo.
     > 1. Open {link} in Telegram and press **Start**.
     > 2. Tap **Share my phone number**. Use the Telegram account on {masked phone}.
     > 3. Send **/manage** any time for a one-time link to your restaurant dashboard (it expires in 30 minutes).
     > 4. Send **/demo** for a short practice order, so you know how Accept, Decline and pickup times work.
     > New-order alerts will come to Telegram once you're linked (instead of WhatsApp).
   - The `/demo` guard refuses while a real order awaits a decision, which is intended. `/demo` is for admins on a
     roster only (`docs/telegram-surveys.md` §10, `channels/telegram/rest_admin/router.py:74,263`).
6. **Later check:** `rest_update.py link-status --rest-ref R --phone P`. Results from `t_admin_link` and how to fix
   each:

| Result | Fix |
|---|---|
| `linked` / `relinked` / `already_linked` | Nothing to do. |
| `not_on_roster` | The restaurant is in test, or the wrong number was given. |
| `tuid_taken` | That Telegram account is already linked to another phone. Run `admin-unlink` on the other phone with care. |
| `bad_phone` | The shared number was invalid. |

   The demo report itself is the [rider-survey skill](../.claude/skills/rider-survey/SKILL.md)'s job.

### 6.2 Remove an admin (D7)

1. Preflight.
   - The phone is an active member (otherwise `not_member`).
   - Count the other members. In `live` or `closed`, the last member gives `last_member` and is **not** overridden; the
     owner must add a replacement first.
2. Write: `admin_membership_remove(R, P*, B)`. Results: `ok`, `not_found`, `not_member`, `last_member`.
3. Read back, then report what remains:
   - Other restaurants this phone still admins.
   - Tester status and overwatch membership, either of which still gives Telegram access.
   - The Telegram link and the person row are kept.
   - Portal sessions are revoked **on the next click** (ADR 0017), not straight away.
   - WhatsApp readers can keep the old list until the cache reset arrives: up to 1 h in OrdeloAgent
     (`ordelo_datamodels/restaurant_master_pymodel.py:28-29`) and 5 min in restaurant-agents. Resets go to whatever
     `ORDELO_APP_URL` names ([docs/restaurant-mode.md §6](../docs/restaurant-mode.md)).
4. Offer `admin-unlink` only when the phone is on no other restaurant's roster and is not a tester or in overwatch.

### 6.3 Admin name, channels, unlink, reorder

These RPCs are keyed by person, not restaurant. To keep the "always filter by rest_ref" rule, every subcommand
still requires `--rest-ref R` and works only on a phone that is (or for unlink, was) a member of R. That is the
owner's rest_ref rule, not a gate. The report lists every other restaurant the change touches.


- **Name:** `admin_set_name` (`admin_membership.sql:176`). The name is per person, so list every restaurant it
  affects.
- **Channels:** `admin_set_channels` (`admin_roster.sql:372`). Results: `ok`, `not_found`, `bad_channels`,
  `not_linked`. Never set an empty list.
- **Unlink:** `admin_unlink_telegram` (`admin_roster.sql:405`). It clears the Telegram fields, sets channels back to
  `{whatsapp}` and revokes sessions. Results: `ok`, `not_found`, `not_linked`.
- **Reorder:** `admin_membership_reorder` (`admin_membership.sql:145`). The order sets the order of
  `restaurant_master.admins`, which some WhatsApp readers treat as the primary admin.

### 6.4 City

- Notes in the report (D16, none of them stops the write):
  - **No riders.** Dispatch matches `lower(rider_master.town) = lower(city)`
    (`ordelo_datamodels/dispatch/job_create_dispatch.sql:209`). A town with zero riders means no rider is found. Noted
    in the report with the rider count.
  - **Storefront town is hard-coded.** It comes from `RESTAURANTS[...]["town"]` in
    `utils_common/web_ordering/common.py:10-17`, not from the database. Changing the city does not change the storefront
    URL; that needs a code change.
  - **`mode = 'test'`.** The edit changes only the current city (normally `dummy`) and is lost when the restaurant goes
    live (`restaurant_settings.sql:270`). Noted in the report.
- Input: the script trims the city and refuses an empty value, mirroring `sysadmin_restaurant_save`
  (`restaurant_settings.sql:559-564`), because `restaurant_setting_change` does not check it.
- Write: `restaurant_setting_change(R,'city',NULL,"<city>",B,'operator',NULL)`, which returns a boolean (false means no
  change).
  - In `live` or `closed` it writes `regular_city`, which the trigger copies to `city`.
  - It adds a `restaurant_settings_audit` row with `target = 'regular'`.
- Readers that change behaviour with the city:
  - `init_delivery` builds the town and restaurant address from it (`ordelo_datamodels/delivery/init_delivery.sql`).
  - Customer rows get it (`watomation/routers/customer_hooks.py:76-79`).

### 6.5 Weekly hours

- **Shape.**
  - Keys `mon..sun`, each a list of `["HH:MM","HH:MM"]` windows. A window may end up to `48:00` for past-midnight
    closing.
  - At most 6 windows a day, no overlaps.
  - `[]` means closed that day.
  - Example: `ordelo_datamodels/restaurant_admin/restaurant_service_hours.sql:38-40`.
- **Validation.** Every day is checked with `service_hours_valid_day` (`restaurant_service_hours.sql:156`, granted to
  `service_role` at `:397-402`) before the write. That is stricter than `sysadmin_restaurant_save`, which only checks
  structure (`restaurant_settings.sql:537-558`).
- **Write.**
  - One day: `restaurant_setting_change(R,'hours_weekly','<day>',intervals,…)`.
  - Whole week: key `NULL`. The writer keeps any stored `dates` (`restaurant_settings.sql:209-212`).
- **Test mode.** Noted as for city: in `test` only the current 24/7 hours change.

### 6.6 One-date overrides

The skill writes the override directly with `restaurant_setting_change`. It does **not** read the
`REST_DASHBOARD_HOURS_EDITS` switch (D16). That switch only controls whether restaurant admins may edit hours on the
portal Actions page.

Background, kept as a known risk rather than a check: the old restaurant-agents `parse_week()` raises on a `dates` key,
so a date override on a restaurant still served by an old restaurant-agents build (ELAS/CHKS, BNAT, SFCS per
`docs/to-do.md:145`) can stop its WhatsApp ordering until restaurant-agents is redeployed
(`restaurant_service_hours.sql:68-72`).

The other rules match the dashboard:

- `D` is between today and today + 90 days, Europe/London (`rest_admin_hours_check`, `restaurant_service_hours.sql:252`).
- Closed all day is stored as `[["00:00","00:01"]]` (`:278`).
- An early close uses the same calculation as `rest_admin_hours_close_date` (`:298-339`). `tests/sql` holds the
  reference cases to copy.
- Write: `restaurant_setting_change(R,'hours_date','YYYY-MM-DD',value|NULL,…)`.
- The order guard `restaurant_closed_by_override` (`:133`) enforces the override at order creation.

### 6.7 Auto-accept and pickup minutes

1. `restaurant_acceptance_state(R)` (`restaurant_settings.sql:317`) returns the `version` (an md5 token) and the
   current values.
2. `restaurant_acceptance_apply(R, auto, del, col, version, B, 'operator', NULL)` (`:349`). Results:
   - `ok`
   - `stale`: re-read the state and retry once (`:366`).
   - `bad_minutes`: minutes outside 1–180 (`:370`).
   - `needs_defaults`: auto-accept needs both effective defaults (`:377-384`, ADR 0001).
   - `not_found`.
3. Pickup minutes are stored in `ordelo_config`:
   - `<REF>_DEFAULT_DELIVERY_PICKUP_TIME` and `<REF>_DEFAULT_COLLECTION_PICKUP_TIME`.
   - Writing NULL leaves the row in place as `''` (`restaurant_settings.sql:178-185`).
   - The fallback is `restaurant_default_pickup_minutes`.
4. Changes apply to new orders only.

---

## 7. Code map

All paths are in `/Users/basavaraj/bloop/OrdeloAgent` unless they are prefixed `restaurant-frontend/`.

### 7.1 Storage

| Object | Defined at | Notes |
|---|---|---|
| `restaurant_master` (`admins text[]`, `city`, `regular_city`, `service_hours_json`, `regular_hours_json`, `auto_accept`, `mode`) | `ordelo_datamodels/core/restaurant_master.sql:97,103,120,129` | `admins`, `city` and `service_hours_json` are derived (ADR 0023). |
| `restaurant_admin` (one row per phone: `name`, `channels`, `tuid`, `tcid`, `is_tester`) | `ordelo_datamodels/restaurant_admin/admin_roster.sql:149` | Phone is checked against `^[0-9]{8,15}$`. Never written by hand. |
| `restaurant_admin_membership` (the authority on who admins what: `rest_ref`, `phone`, `ord`, `added_by`, `removed_at`, `removed_by`) | `ordelo_datamodels/restaurant_admin/admin_membership.sql:42` | Partial unique index on the active pair. Removes are soft. |
| `admin_roster` view (the roster in force) | `admin_roster.sql:181` | Every authority check reads this view. |
| `restaurant_settings_audit` | `ordelo_datamodels/restaurant_admin/restaurant_settings.sql:93-116` | `by_who` / `via` values are documented at `:100-101`. |
| `ordelo_config` `TGRAM_REST_ADMIN_BOT_USERNAME`, `<REF>_DEFAULT_*_PICKUP_TIME`, `overwatch_list` | read at `admin_roster.sql:464-466`, `restaurant_settings.sql:178-185`, `admin_roster.sql:127` | n/a |

### 7.2 Write RPCs the skill calls

| RPC | File:line | Results / returns | Writes |
|---|---|---|---|
| `admin_phone_digits(p_phone)` | `admin_roster.sql:109` | digits or NULL | none |
| `admin_membership_add(p_rest_ref, p_phone, p_name, p_by, p_position)` | `admin_membership.sql:64` (grant `:101`) | `ok{position}`, `bad_phone`, `not_found`, `already_member` | upserts the person, inserts a membership, the trigger re-projects `admins` |
| `admin_membership_remove(p_rest_ref, p_phone, p_by)` | `admin_membership.sql:107` | `ok`, `not_found`, `not_member`, `last_member` | soft remove, closes the gap in `ord` |
| `admin_membership_reorder(p_rest_ref, p_phones[], p_by)` | `admin_membership.sql:145` | jsonb result | `ord` |
| `admin_set_name(p_phone, p_name, p_by)` | `admin_membership.sql:176` | `ok`, `not_found` | `restaurant_admin.name` |
| `admin_set_channels(p_phone, p_channels[], p_by)` | `admin_roster.sql:372` | `ok`, `not_found`, `bad_channels`, `not_linked` | `restaurant_admin.channels` |
| `admin_unlink_telegram(p_phone, p_by)` | `admin_roster.sql:405` | `ok`, `not_found`, `not_linked` | clears the Telegram fields, sets channels to `{whatsapp}`, revokes sessions |
| `restaurant_setting_change(p_rest_ref, p_setting, p_key, p_new, p_by, p_via, p_session)` | `restaurant_settings.sql:250` (grant `:684-690`) | boolean; raises 22023 for an unknown restaurant | through `restaurant_setting_write` (`:162-247`), plus an audit row |
| `restaurant_acceptance_state(p_rest_ref)` | `restaurant_settings.sql:317` | state with `version` | none |
| `restaurant_acceptance_apply(…)` | `restaurant_settings.sql:349` | `ok`, `stale`, `bad_minutes`, `needs_defaults`, `not_found` | `auto_accept` and the two `ordelo_config` keys, audited |
| `service_hours_valid_day(p_intervals)` | `restaurant_service_hours.sql:156` | boolean | none |

### 7.3 Read RPCs

| RPC | File:line |
|---|---|
| `admin_memberships(p_rest_ref)` | `admin_membership.sql:209` (grant `:236`) |
| `admin_roster_status(p_rest_ref)` | `admin_roster.sql:435` |
| `is_overwatch(p_phone)` | `admin_roster.sql:127` (grant `:143`) |
| `restaurant_settings_changes(p_rest_ref, p_limit)` (recent audited changes) | `restaurant_settings.sql:431` |
| `restaurant_setting_revert(p_audit_id, p_by)` (undo; documented, not a subcommand in v1) | `restaurant_settings.sql:453` |

### 7.4 Projection and triggers (why direct writes fail)

| Function | File:line |
|---|---|
| `restaurant_mode_hours` (test is 24/7, closed is empty) | `restaurant_mode.sql:60` |
| `restaurant_mode_apply_projection` (in test the roster is testers, otherwise members) | `restaurant_mode.sql:75` (`:102`, `:105`) |
| `restaurant_mode_master_before_fn` (refuses direct writes) | `restaurant_mode.sql:142` |
| `restaurant_mode_membership_changed_fn` / `_tester_changed_fn` | `restaurant_mode.sql:213`, `:232` |
| `restaurant_mode_queue_reset_fn` (pg_net cache resets) | `restaurant_mode.sql:249` |
| `restaurant_set_mode` (used by `ordelo_env`, out of scope) | `restaurant_mode.sql:303` |

### 7.5 Telegram linking and portal

| Step | Code |
|---|---|
| `/start` | `channels/telegram/rest_admin/router.py:90` (`cmd_start`) |
| contact share | `router.py:121` (`on_contact`, user id must equal sender), then `:132` (`_link_contact`), then `channels/telegram/admin_links.py`, then `t_admin_link` (`admin_roster.sql:270`; roster check `:286-287`) |
| profile / "no longer admin" | `t_admin_profile` (`admin_roster.sql:341`); `NO_LONGER_ADMIN` (`router.py:64`) |
| `/manage` dashboard link | `channels/telegram/rest_admin/manage.py:65`, then `ordelo/dashboard_links.py`, then `portal_access` / `rest_admin_dashboard_mint` (`admin_dashboard/auth_sessions.sql`) |
| WhatsApp `/login` | `watomation/on_message_wa_handler.py:336-340` |
| `/demo` practice order | `router.py:74` (hint), `:263` (router include); `docs/telegram-surveys.md` §10 |
| per-request portal check | `admin_session_authorised` (`auth_sessions.sql:351`), `rest_admin_session_actor` (`:534`) |

### 7.6 The portal's own paths (mirrored, not called)

| Card | Frontend | RPC, then the shared writer |
|---|---|---|
| Accepting orders | `restaurant-frontend/app/rest-admin/actions/_components/AcceptanceCard.tsx`, `app/api/rest-admin/settings/acceptance/route.ts` | `rest_admin_acceptance_set`, then `restaurant_acceptance_apply` |
| Closed dates and hours | `.../HoursCard.tsx`, `.../settings/hours/route.ts` | `rest_admin_hours_set_date/close_date/clear_date/set_weekly` (`restaurant_service_hours.sql:270-389`), then `restaurant_setting_change` |
| My alerts | `.../AlertsCard.tsx` | `rest_admin_alerts_*` (`restaurant_admin/rest_admin_dashboard_alerts.sql`), then `admin_set_channels` and `pause_start` |
| Menu visibility (out of scope) | `.../MenuCard.tsx` | `rest_admin_menu_set_hidden` (`ordering/menu_item_visibility.sql:125`) |
| sys-admin restaurant save | `restaurant-frontend/app/api/sys-admin/restaurants/[rest_ref]/route.ts` (PATCH) | `sysadmin_restaurant_save` (`restaurant_settings.sql:509`; keys `:534`) |
| Shared Supabase client | `restaurant-frontend/lib/rest-admin-rpc.ts` | service-role key, server only |

### 7.7 Python wrappers the script calls (D13)

`ordelo/admin_roster.py`:

- `membership_add` `:170`
- `membership_remove` `:178`
- `membership_reorder` `:182`
- `set_name` `:188`
- `set_tester` `:192`
- `memberships` `:196`
- `set_channels` `:141`
- `unlink_telegram` `:146`
- `roster_status` `:151`

These are async and use `client_ordelo_service`. The script runs them with `asyncio.run`. RPCs without a wrapper go
through the database-operations bootstrap (§5.1).

### 7.8 Decisions and docs

- [ADR 0023](../docs/adr/0023-restaurant-mode-derives-roster-hours-and-city.md): derived roster, hours and city; no
  direct edits.
- [ADR 0018](../docs/adr/0018-restaurant-dashboard-settings-are-audited-and-enforced-at-order-creation.md): audited
  settings and the hours gate.
- ADR 0017: portal access is decided per request in SQL.
- ADR 0001: auto-accept needs defaults.
- [docs/restaurant-mode.md](../docs/restaurant-mode.md): §4.1–4.4 (how settings are applied), §5.2 (`ordelo_env`),
  §6 (caches), §13 (troubleshooting).
- [docs/telegram-layer.md](../docs/telegram-layer.md):383, "Onboarding a restaurant admin (operator SOP)".
- `notebooks/db_queries/restaurant_queries/how-to-onboard-restaurant-admin.sql`: older SQL steps for the same SOP.

---

## 8. Overlaps and skills this one depends on

| Skill / plan | Relationship |
|---|---|
| **database-operations** (`.claude/skills/database-operations/SKILL.md`) | **Required.** Provides shell setup (`:53-57`), the bootstrap and service-role client (`scripts/_bootstrap.py`), the delete ban (`:14-23`), write rules (`:187-193`) and the roster SOP (`:218-263`). Its roster section gets a one-line pointer to this skill. Its "anon first" rule is explicitly set aside here (§4 rule 5). |
| **ordelo-restaurant-onboarding** | **Boundary.** New restaurants (the first `restaurant_master` INSERT, which seeds admins, hours and city) belong there. Its `SKILL.md:44-50` already says "for an existing restaurant use the membership RPCs and settings writers"; point that line here. |
| `python -m ordelo_env` ([docs/restaurant-mode.md §5.2](../docs/restaurant-mode.md)) | **Required for D2.** Switches test to live so new admins take effect. Owner approval is needed. Not run by this skill. |
| **rider-survey** | Reports on restaurant admins' `/demo` runs after the handoff. |
| **verify-test-order-local-setup** / **telegram-vertification-loop** | Optional live checks after a change, such as a TEST3100 order after an acceptance or hours change, or a Telegram link test with a test admin. |
| **ordelo-sql-test-db** | Only if a later change adds an audited membership RPC (D6 follow-up). |
| **agent-chrome** | Only for driving Telegram Web during a live link test (memory: reuse the existing tabs). |
| `plans/restaurant-admin-roster-onboarding-plan.md` | The P1 roster is built and this skill uses it. P2 (`WHATSAPP_FOLLOWS_CHANNELS`) and P3 (retire `t_invites`) are still open (`docs/to-do.md:80-81`). The skill notes that the WhatsApp fallback in `ordelo/admin_roster.py:121-138` ignores channels and pauses. |
| `plans/restaurant-mode/PLAN.md` | Defines the RPC contracts used here. No conflict. |
| `plans/ordelo-wa-conversation/restaurant-menu-link-plan.md` (commit `01f06ae`) | No overlap: WhatsApp menu links only. |
| `plans/web-storefront-controls-and-audit.md` | The acceptance defaults per restaurant, for context on §6.7. |

---

## 9. Build steps (when approved)

1. **Script.** Write `scripts/rest_update.py` (§5).
   - The normaliser and masker are pure functions.
   - The subcommands are thin: preflight, one RPC, then read-back.
2. **Tests.** Write `tests/scripts/test_rest_update_skill.py`.
   - Monkeypatch `ordelo.admin_roster._rpc` for the wrapper path, and give `execute_with_fallback` a fake client for
     the bootstrap path. Both fakes record calls and returns every `result` value per RPC, mirroring the SQL
     contracts (§7.2), like `FakeInviteDb`.
   - Cases:
     - **Phone normaliser:** `07…` becomes `447…`; `+44 7…`, `0044…` and `(44) 7…` are handled; reject `12345`, a
       16-digit number and a local number that is not UK.
     - **Masking.**
     - **Input:** `rest_ref` regex; unknown rest_ref; `--by` format; `last_member` from the database is reported.
     - **Notes, not stops:** test mode, zero riders in a new town and a shared phone each produce a note and the
       write still runs.
     - **Dates:** the date window; the script never reads `REST_DASHBOARD_HOURS_EDITS` (a test asserts the string is
       absent from the source).
     - **Hours:** weekly key set exactly `mon..sun`; `service_hours_valid_day` false is reported as bad input.
     - **Acceptance:** `stale` retries once.
     - **Source scan:** no `.update(`, `.insert(`, `.upsert(`, `.delete(`, `ilike` or `.like(` in the script.
     - **Early close:** parity cases with `rest_admin_hours_close_date`.
3. **Skill documents.**
   - `SKILL.md`: frontmatter; hard rules (§4); setup; one section per workflow (§6) with the exact command; a reporting
     template with masked before/after; a short code map with links to `references/rpc-contracts.md`; dependent skills
     (§8).
   - `references/rpc-contracts.md`: §7.2–7.4 in full.
   - `references/admin-handoff.md`: §6.1 steps 5–6.
4. **Cross-links in the same change.**
   - The database-operations roster section points to this skill.
   - The ordelo-restaurant-onboarding `SKILL.md:44-50` points to this skill.
   - `CLAUDE.md` gets a "Commands" line next to the other project skills.
   - `docs/restaurant-mode.md` §4.2 gets an "operator skill" pointer.
   - `docs/to-do.md` gets the D6 audit gap: membership writes leave no `restaurant_settings_audit` row.
5. **Verify.**
   - Run `pytest tests/scripts/test_rest_update_skill.py` and `ruff check`.
   - Then, after the owner has switched CRDO and STRK to `live` (D14), run `show` and an `admin-add --dry-run` on STRK.
     Run no real write until the owner approves one.
   - Then run a real `admin-add` / `admin-remove` of a test number **only on a `closed` restaurant** the owner names
     (on a `live` one the number would receive real order alerts), following the temporary-member pattern in
     `docs/live-order-test-harness.md` (rider pause harness section). The `restaurant_admin` person row stays for
     good: no SQL function deletes it.
   - Check `link-status` before and after a Telegram link from a test account.

No SQL changes, no migrations and no drift check are needed: every object used is already live (`docs/restaurant-mode.md` §11).

---

## 10. Open items

Settled on 15 Dec 2026: script approach (D13), live modes (D14, CRDO and STRK go live first) and name overwrite (D15).

Settled on 15 Dec 2026 as well: no gates, guards, switches or environment variables in the skill (D16). The hours
switch and the unlink refusal were removed.

Nothing is open.
