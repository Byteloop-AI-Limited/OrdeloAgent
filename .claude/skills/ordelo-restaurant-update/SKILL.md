---
name: ordelo-restaurant-update
description: Change an existing Ordelo restaurant's settings safely - add or remove a restaurant admin (phone + name) for a rest_ref and hand back the Telegram link-up message, rename an admin, change their alert channels, unlink their Telegram, reorder admins, add or remove a restaurant's test admins (testers, seed 754), change the city, regular weekly hours, closed dates or special hours, and auto-accept or default pickup minutes. Use it whenever the owner says things like "add 07... as admin for CRDO", "make Priya an admin at Strikers", "remove this number from STRK", "we're closed on the 25th", "close early on Christmas Eve", "open 12-10 on Tuesdays" or "set pickup to 25 minutes", even without saying database or restaurant_master. Writes go only through the audited database functions the portals use, one exact rest_ref at a time, never a raw UPDATE or DELETE on restaurant_master or ordelo_config. New restaurants go to ordelo-restaurant-onboarding and live/test/closed switches to python -m ordelo_env.
---

# Ordelo restaurant update

This skill changes one existing restaurant's settings for the owner: its admins first of all, then city, hours,
closed dates and order acceptance. All writes go through `scripts/rest_update.py`, which calls the same database
functions the restaurant portal and the sys-admin page use.

`restaurant_master` and `ordelo_config` hold live data for every restaurant on one shared production database. A
single unfiltered statement can rewrite every restaurant, and ADR 0023 already makes the database refuse hand edits of
`admins`, `service_hours_json` and `city`. That is why this skill writes only through database functions that take one
`rest_ref`, and why the script has no way to write a table directly.

Design and decisions: [original plan](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/restaurant-update-skill-plan.md) (git history).
Function contracts and code map: [references/rpc-contracts.md](references/rpc-contracts.md).

## The rules, and why

1. **Write only through `rest_update.py`.** Never `UPDATE`/`INSERT`/`UPSERT`/`DELETE` `restaurant_master`,
   `ordelo_config`, `restaurant_admin`, `restaurant_admin_membership` or `restaurant_settings_audit`, whether by SQL,
   `ordelo_update.py`, `ordelo_delete.py` or `client.table(...)`. The functions it calls lock the restaurant row, write
   the audit trail and keep the derived roster correct; a hand edit skips all of that or is refused outright. If the
   owner asks for a change no command covers, say so and stop rather than writing SQL.
2. **One exact `rest_ref` per write.** The script upper-cases it, checks it is 2-10 letters or digits and reads the
   restaurant back by equality. It never matches by pattern (`like`/`ilike`) and never loops over restaurants. "Add
   them to all our restaurants" means one command per named restaurant, each shown in the report.
3. **No deletes.** Removing an admin is a soft remove (history kept). The database-operations delete ban applies.
4. **Mask phone numbers.** The script prints `4477•••••123`. Use `--reveal` only for local debugging, never in a
   report.
5. **No gates of its own.** The script reads no `ordelo_config` switch and sets no environment variable. Things worth
   knowing (test mode, no riders in a new town, a phone shared with another restaurant) come back as `notes`; report
   them and carry on. The database's own answers, such as `last_member`, are final and are reported as they are.
6. **Record who asked.** Every write takes `--by operator:<name>`, the person who asked (for example
   `operator:lohith`). Ask once if you do not know. Audited settings are stored with `via = 'operator'`.
7. **Mode changes are not this skill's job.** Moving a restaurant between `live`, `test` and `closed` is
   `python -m ordelo_env plan|apply` ([docs/restaurant-mode.md §5.2](../../../docs/restaurant-mode.md)) and needs the
   owner's approval.

An explicit request (it names the restaurant and the values) is enough to run: preflight, write, read back, report.
Ask only when something needed is missing (the restaurant, the phone, the name, the requester).

## Setup

From the OrdeloAgent repo root, in a prepared shell ([docs/local-testing-runbook.md](../../../docs/local-testing-runbook.md)):

```bash
source .venv/bin/activate && export PYTHONPATH="$PWD" && envLoad
RU=.claude/skills/ordelo-restaurant-update/scripts/rest_update.py
python $RU show --rest-ref CRDO        # read-only snapshot: mode, city, hours, acceptance, admins, roster
```

The script prints one JSON object per line: `preflight`, then `planned` (with `--dry-run`) or `called`, then
`report` with `notes`. Exit code 0 means done or nothing to change, 2 means bad input (nothing was written), 3 means
the database answered with something other than `ok` (read the `result`). `--dry-run` on any write runs the preflight
and prints the exact call without sending it.

How it reaches the database: admin and roster functions go through `ordelo/admin_roster.py` (the same wrappers the
bots use). If that module cannot be loaded, the script calls the same function through the database-operations
bootstrap (`.claude/skills/database-operations/scripts/_bootstrap.py`) and says so in `path`. Everything else uses that
bootstrap with the service-role key, because every function here is granted to `service_role` only; the
database-operations "anon first" rule does not apply, so mention the service role in the report.

## Add an admin (the main job)

The owner gives a phone number, a name and a restaurant. Resolve known names using the shared
[rider and restaurant-admin phone mapping](../database-operations/SKILL.md#known-rider-and-restaurant-admin-names).

```bash
python $RU admin-add --rest-ref CRDO --phone "07700 900123" --name "Asha" --by operator:lohith
```

1. **Phone.** The script strips spaces, `+`, `-`, brackets and a leading `00`. An 11-digit number starting `0` is
   taken as UK and becomes `44…`. Anything else must already carry a country code. This matters because the database
   only strips non-digits (`admin_phone_digits`): `07…` would be stored as is and would never match the `44…` number
   Telegram shares, so the admin could never link.
2. **Preflight** reads the restaurant, its members, other restaurants this phone already admins, the person's name,
   tester restaurants, Telegram link and overwatch membership. Read the `notes`:
   - *test mode*: the membership is saved now; the roster in force is this restaurant's testers until it goes live.
     The admin can still link to Telegram and open the dashboard with `/manage` (the bot says the restaurant is in test
     mode); order cards and alerts start when it goes live (`python -m ordelo_env`), unless they are also added as a
     tester (`admin-tester`). Their dashboard hours edits change the real hours, kept for go-live. `link-status` then
     also lists `regular_members` with link state.
   - *name changes from X to Y*: names are per person, so the new name shows for every restaurant they admin. The
     owner decided the new name wins.
   - *already an active admin*: nothing is written; go straight to the handoff.
3. **Write**: `admin_membership_add(rest_ref, phone, name, by, position)`. Results: `ok` (with `position`),
   `already_member`, `bad_phone`, `not_found`.
4. **Read back**: the report shows the members and `on_roster_in_force` (true once the projection trigger has added the
   phone to `restaurant_master.admins`, which happens immediately in `live` and `closed`).
5. **Handoff**: the report carries `handoff.link` (`https://t.me/<bot>?start=admin`, from
   `ordelo_config.TGRAM_REST_ADMIN_BOT_USERNAME`) and `handoff.message`, ready to send to the admin: open the link,
   press Start, tap **Share my phone number**, then **/manage** for the restaurant dashboard and **/demo** for a practice
   order. Give the owner the message as the script built it. Details, variations and what each link result means:
   [references/admin-handoff.md](references/admin-handoff.md).
6. **Later**: `python $RU link-status --rest-ref CRDO --phone "07700 900123"` shows whether they linked, their channels
   and whether alerts are paused.

## Remove an admin

```bash
python $RU admin-remove --rest-ref CRDO --phone 447700900123 --by operator:lohith
```

`admin_membership_remove` soft-removes the membership. In `live` and `closed` the database refuses to remove the last
admin (`last_member`, exit 3): report it; the owner adds a replacement first. The report's `leftovers` lists other
restaurants the phone still admins, tester and overwatch status, and whether Telegram is still linked. Tell the owner
that portal sessions end at the admin's next click, and that WhatsApp code can hold the old admin list for up to an
hour (cached `RestaurantMaster`) until the queued cache reset lands. If the phone has no access left but is still
linked, offer `admin-unlink`.

## Name, channels, unlink, order

These database functions work per person, not per restaurant, so the script still takes `--rest-ref` and only acts on
a phone that is (or, for unlink, was) an admin of that restaurant. The report names every other restaurant the change
also reaches.

```bash
python $RU admin-name     --rest-ref CRDO --phone 447700900123 --name "Asha K" --by operator:lohith
python $RU admin-channels --rest-ref CRDO --phone 447700900123 --channels telegram,whatsapp --by operator:lohith
python $RU admin-unlink   --rest-ref CRDO --phone 447700900123 --by operator:lohith
python $RU admin-reorder  --rest-ref CRDO --phones 447700900123,447700900456 --by operator:lohith
```

- Channels: `telegram`, `whatsapp` or both, never none. `not_linked` means Telegram was chosen before they linked.
- Unlink clears the Telegram link, sets channels back to WhatsApp and ends their portal sessions; use it to let someone
  re-link a new Telegram account. It affects every restaurant they admin.
- Reorder takes every active admin once. The first admin is the one some WhatsApp messages treat as primary.

## Tester pool

```bash
python $RU admin-tester --rest-ref CRDO --phone 447700900123 --name "Asha" --set on --by operator:lohith
python $RU admin-tester --rest-ref CRDO --phone 447700900123 --set off --by operator:lohith
```

`restaurant_tester_membership` is per restaurant (ADR 0024, pending rollout). While that restaurant is in `test`, its active testers are its roster. The command requires `--rest-ref`, lists the current testers and mode, and skips an already-satisfied change. `admin_tester_add` creates a WhatsApp-only person if needed; `admin_tester_remove` returns `last_tester` when removal would empty a test roster. Regular memberships are untouched. Entering test with no tester returns `no_testers`.

**Seed tester:** `447448440754` (ending 754) is the standard test admin for every `rest_ref`. Every restaurant, including a newly onboarded one, gets it as a tester; add other testers only when the owner names them, and do not remove 754 unless the owner asks.

## City

```bash
python $RU city --rest-ref CRDO --city Orpington --by operator:lohith
```

Calls `restaurant_setting_change(rest_ref, 'city', …)`. In `live`/`closed` it saves the regular city, which the
database copies into `city`; in `test` it changes only the temporary `dummy` value. Two notes to pass on:
dispatch finds riders by `lower(rider_master.town) = lower(city)`, so the report counts active riders in that town
(zero means no rider will be found); and the storefront town comes from `RESTAURANTS` in
`utils_common/web_ordering/common.py`, not the database, so the web URL does not change.

## Weekly hours

Hours are a list of `["HH:MM","HH:MM"]` windows per day (`mon`…`sun`), at most six, no overlaps, ending up to `48:00`
for past-midnight closing; `[]` is closed all day. Each day is checked with the database's own
`service_hours_valid_day` before writing.

```bash
python $RU hours-day  --rest-ref STRK --day tue --intervals '[["11:30","14:00"],["16:00","23:00"]]' --by operator:lohith
python $RU hours-week --rest-ref STRK --json-file /path/to/week.json --by operator:lohith   # exactly mon..sun
```

A whole-week change keeps any closed dates already saved. In `test` only the temporary 24/7 hours change.

## Closed dates and special hours

Same limits as the portal's Closed dates card: the date is today to 90 days ahead (London time).

```bash
python $RU date-close   --rest-ref STRK --date 2026-12-25 --by operator:lohith               # closed all day
python $RU date-close   --rest-ref STRK --date 2026-12-24 --from 18:00 --by operator:lohith  # close early
python $RU date-special --rest-ref STRK --date 2026-12-31 --intervals '[["12:00","25:00"]]' --by operator:lohith
python $RU date-clear   --rest-ref STRK --date 2026-12-25 --by operator:lohith
```

Closed all day is stored as `[["00:00","00:01"]]`. An early close takes that day's hours from the database
(`service_hours_day`) and cuts them exactly as the portal does. Orders on a closed date are refused at order creation.
The report carries a standing note: older restaurant-agents builds cannot read date overrides, so a WhatsApp-agent
restaurant needs the newer build deployed (`docs/to-do.md`, "Closed dates gate"). Pass that on; it is not a check.

## Auto-accept and pickup minutes

```bash
python $RU acceptance --rest-ref CRDO --auto-accept on --by operator:lohith
python $RU acceptance --rest-ref CRDO --delivery-min 25 --collection-min default --by operator:lohith
```

Reads `restaurant_acceptance_state` (its `version` guards against a concurrent edit), keeps every field you did not
mention at the restaurant's own value (an inherited default stays inherited), then calls
`restaurant_acceptance_apply`. Minutes are 1-180 or `default` (inherit the global default). Results: `ok`, `stale`
(re-read and retried once automatically), `bad_minutes`, `needs_defaults` (auto-accept needs both pickup defaults),
`not_found`. Changes apply to new orders only.

## Reporting back

Keep it short and concrete:

```
CRDO (live) - added Asha, 4477•••••123, as admin #2 (operator:lohith, service-role client via admin_roster).
Notes: already an admin of STRK.
Send this to Asha:
<handoff.message>
```

For settings changes give before → after, the restaurant's mode, and every note. Never paste unmasked numbers.

## Related skills

| Need | Skill or tool |
|---|---|
| Read-only lookups, other tables, delete approvals, client rules | [database-operations](../database-operations/SKILL.md) (this skill uses its `_bootstrap.py`) |
| A restaurant that does not exist yet | [ordelo-restaurant-onboarding](../ordelo-restaurant-onboarding/SKILL.md) |
| Switch live / test / closed (needed before new admins can link in a test restaurant) | `python -m ordelo_env` - [docs/restaurant-mode.md §5.2](../../../docs/restaurant-mode.md). Once released, the owner can also do this, and most changes in this skill, on the System dashboard's Restaurants page; agents keep using the commands. |
| See how admins did on `/demo` | [rider-survey](../rider-survey/SKILL.md) (restaurant demo report) |
| Prove a change end to end with a test order or a Telegram link | [verify-test-order-local-setup](../verify-test-order-local-setup/SKILL.md), [telegram-vertification-loop](../telegram-vertification-loop/SKILL.md) |
| Add an audited admin function later (SQL change) | [ordelo-sql-test-db](../ordelo-sql-test-db/SKILL.md) |

Tests for the script: `pytest tests/scripts/test_rest_update_skill.py`.
