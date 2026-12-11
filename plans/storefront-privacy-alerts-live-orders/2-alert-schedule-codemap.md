# Requirement 2 code map: web-storefront Telegram reminder schedule

From a read-only GPT-6.1 Terra worker (section c2), 2026-12-10. Overrides in [README](README.md#overrides-to-the-code-maps) win: no CRMS DELETE in rollback, and the implementer may apply the config SQL.


---

## Section c2

### 1. Code map

All paths are relative to `/Users/basavaraj/bloop/OrdeloAgent`.

| File:line | Current behaviour | Change |
|---|---|---|
| `ordelo_datamodels/core/ordelo_config.sql:95` | `parse_alert_offsets` parses, sorts and deduplicates absolute integer offsets. | None; nine offsets are supported. |
| `ordelo_datamodels/telegram/t_order_alerts.sql:585` | Every sweep seeds checkpoints for eligible unconfirmed delivery and takeaway orders, with ordinal `n` and `of_n = cardinality(offsets)`. | None. **Important:** existing orders are re-seeded on every sweep; a configuration change can add new offsets while retaining old rows. |
| `ordelo_datamodels/telegram/t_order_alerts.sql:632` | Decided orders cancel pending checkpoints; when several are due, the highest offset wins and the others are superseded after a successful POST. | None; arrange a quiet window so existing orders do not get mixed schedules. |
| `ordelo_datamodels/telegram/t_order_alerts.sql:746` | Alert job is documented as every five seconds; registration is an operator step. | None. Verify the actual `cron.job` row. |
| `channels/telegram/rest_admin/order_cards/model.py:286` | First card has no suffix; later cards render `reminder n of of_n`, without a four-card limit. | None; add a nine-card regression test. |
| `ordelo_datamodels/restaurant_admin/process_restaurant_confirmation.sql:87` | Unanswered orders become `auto_decline` / `declined` when age is **greater than** the configured timeout; documented cron cadence is ten seconds. | None; verify effective policy and live cron before rollout. |
| `notebooks/db_queries/restaurant_queries/config_updates_restaurant.sql:31` | An executable STRK operator script still sets a three-minute timeout and the old seven-offset schedule. | Correct those values so rerunning it does not undo the agreed policy. |
| `notebooks/db_queries/restaurant_queries/onboarding_crdo/02_ordelo_config_crdo_keys.sql:19` | CRDO onboarding insert contains a three-minute timeout and old four-offset schedule. | Correct the values; this insert intentionally fails on existing keys. |
| `notebooks/db_queries/restaurant_queries/web_storefront_confirmation_policy.sql:1` | Current policy rollout previews offsets and sets two-minute decline for the three restaurants, but does not set offsets. | Point operators to the separate schedule rollout; do not rerun the policy transaction merely to change offsets. |
| `notebooks/db_queries/restaurant_queries/confirmation_timeout_action_rollout.sql:1` | Explicitly historical script contains an executable obsolete four-restaurant rollout, including BNAT. | Strengthen the warning; do not alter historical statements. |
| `docs/telegram-layer.md:436` | Describes STRK’s old seven offsets and incorrectly says existing orders retain their schedule. | Document the new targets and mixed-schedule risk. |
| `docs/live-order-test-harness.md:46` | Lists alert and timeout stages but not a fresh-order nine-checkpoint silence check. | Add the check and distinguish stage 9’s already-aged order. |
| `.claude/skills/verify-test-order-local-setup/SKILL.md` “Silence” row | Expects seven alerts. | Expect up to nine checkpoints, not guaranteed deliveries. |
| `tests/sql/test_order_cards_sql.py:326` | Four-offset assertions exercise the unchanged global fixture; other tests cover collapse and cancellation. | Retain those tests; add a nine-offset per-restaurant case. |
| `tests/channels/telegram/test_order_card_model.py:142` | Tests first and second reminder labels using four as a fixture. | Add nine-checkpoint labels; do not replace global-default tests. |
| **New:** `notebooks/db_queries/restaurant_queries/telegram_order_alert_offsets_rollout.sql` | No dedicated three-restaurant rollout exists. | Add before/after checks, idempotent upsert and explicit rollback instructions. |

No frontend or restaurant-agents file requires a change. The per-restaurant configuration applies to **all eligible orders for those restaurant references**, including any created through a WhatsApp ordering agent; it changes Telegram admin cards, not WhatsApp reminder transport. Confirm that scope is acceptable before applying.

The earlier research’s speculation that the requested numbers are gaps is superseded by the decision: they are **absolute offsets**.

### 2. Diffs

These are proposed changes only. No live state was read or modified in this mapping exercise. The old values below are the values supplied in the request; the operator must stop if the before-check differs.

#### New operator script

```diff
--- /dev/null
+++ b/notebooks/db_queries/restaurant_queries/telegram_order_alert_offsets_rollout.sql
@@
+-- Telegram admin-card offsets for CRDO, CRMS and STRK. Owner-approved execution only.
+-- Run each statement separately in a quiet window, after saving the before result.
+-- STOP if the prior values differ from CRDO=0,15,30,35, STRK=0,15,30,45,60,75,85,
+-- CRMS absent, or if any target order is awaiting confirmation.
+-- This changes no timeout, restaurant setting, global key, BNAT key or WhatsApp transport.
+
+-- BEFORE: absence is shown as NULL. Preserve values AND descriptions for rollback.
+SELECT k.config_key, c.config_value, c.description
+FROM (VALUES
+    ('CRDO_TGRAM_ORDER_ALERT_OFFSETS_SECS'),
+    ('CRMS_TGRAM_ORDER_ALERT_OFFSETS_SECS'),
+    ('STRK_TGRAM_ORDER_ALERT_OFFSETS_SECS'),
+    ('TGRAM_ORDER_ALERT_OFFSETS_SECS'),
+    ('BNAT_TGRAM_ORDER_ALERT_OFFSETS_SECS')
+) AS k(config_key)
+LEFT JOIN public.ordelo_config AS c USING (config_key)
+ORDER BY k.config_key;
+
+-- STOP unless this returns no rows: the job re-seeds while an order is unconfirmed.
+SELECT 'delivery' AS order_type, order_number, rest_ref, dtts
+FROM public.delivery_summary
+WHERE rest_ref IN ('CRDO', 'CRMS', 'STRK')
+  AND restaurant_confirmation_status = 'restaurant_unconfirmed'
+UNION ALL
+SELECT 'takeaway', order_number, rest_ref, dtts
+FROM public.takeaway_summary
+WHERE rest_ref IN ('CRDO', 'CRMS', 'STRK')
+  AND restaurant_confirmation_status = 'restaurant_unconfirmed'
+ORDER BY dtts;
+
+-- Independently verify the effective policy and auto-accept settings before switching.
+SELECT r.rest_ref, r.auto_accept, p.timeout_minutes, p.timeout_action
+FROM public.restaurant_master AS r
+CROSS JOIN LATERAL public.restaurant_confirmation_policy(r.rest_ref::text) AS p
+WHERE r.rest_ref IN ('BNAT', 'CRDO', 'CRMS', 'STRK')
+ORDER BY r.rest_ref;
+-- Expected: CRDO, CRMS, STRK auto_accept=false, timeout_minutes=2, action=decline;
+-- BNAT auto_accept=true. Stop and resolve any discrepancy; do not change policy here.
+
+-- SWITCH. Repeating this statement leaves the desired values in place.
+INSERT INTO public.ordelo_config AS c (config_key, config_value, description)
+VALUES
+    ('CRDO_TGRAM_ORDER_ALERT_OFFSETS_SECS', '0,10,25,40,60,80,95,105,115',
+     'CRDO Telegram admin order-card checkpoints in seconds after order creation'),
+    ('CRMS_TGRAM_ORDER_ALERT_OFFSETS_SECS', '0,10,25,40,60,80,95,105,115',
+     'CRMS Telegram admin order-card checkpoints in seconds after order creation'),
+    ('STRK_TGRAM_ORDER_ALERT_OFFSETS_SECS', '0,10,25,40,60,80,95,105,115',
+     'STRK Telegram admin order-card checkpoints in seconds after order creation')
+ON CONFLICT (config_key) DO UPDATE
+SET config_value = EXCLUDED.config_value, updated_at = CURRENT_TIMESTAMP
+WHERE c.config_value IS DISTINCT FROM EXCLUDED.config_value
+RETURNING config_key, config_value, description;
+-- An empty RETURNING result is normal on a repeat run.
+
+-- AFTER: compare global and BNAT with BEFORE as well as the three target values.
+SELECT k.config_key, c.config_value, c.description
+FROM (VALUES
+    ('CRDO_TGRAM_ORDER_ALERT_OFFSETS_SECS'),
+    ('CRMS_TGRAM_ORDER_ALERT_OFFSETS_SECS'),
+    ('STRK_TGRAM_ORDER_ALERT_OFFSETS_SECS'),
+    ('TGRAM_ORDER_ALERT_OFFSETS_SECS'),
+    ('BNAT_TGRAM_ORDER_ALERT_OFFSETS_SECS')
+) AS k(config_key)
+LEFT JOIN public.ordelo_config AS c USING (config_key)
+ORDER BY k.config_key;
+
+-- ROLLBACK, only after explicit approval and in another quiet window.
+-- First confirm the BEFORE snapshot matches the values below and that the current
+-- values are still the values installed above. Preserve existing descriptions.
+-- UPDATE public.ordelo_config
+-- SET config_value = CASE config_key
+--     WHEN 'CRDO_TGRAM_ORDER_ALERT_OFFSETS_SECS' THEN '0,15,30,35'
+--     WHEN 'STRK_TGRAM_ORDER_ALERT_OFFSETS_SECS' THEN '0,15,30,45,60,75,85'
+-- END, updated_at = CURRENT_TIMESTAMP
+-- WHERE config_key IN ('CRDO_TGRAM_ORDER_ALERT_OFFSETS_SECS',
+--                      'STRK_TGRAM_ORDER_ALERT_OFFSETS_SECS')
+--   AND config_value = '0,10,25,40,60,80,95,105,115'
+-- RETURNING config_key, config_value;
+--
+-- CRMS was absent before rollout. Restoring absence requires separately approved
+-- DELETE; do not replace it with a blank value or silently leave the override.
+-- DELETE FROM public.ordelo_config
+-- WHERE config_key = 'CRMS_TGRAM_ORDER_ALERT_OFFSETS_SECS'
+--   AND config_value = '0,10,25,40,60,80,95,105,115'
+-- RETURNING config_key, config_value;
+-- Re-run BEFORE and compare every row to the saved snapshot.
```

The preflight and switch are separate statements, not an atomic guard. The owner must keep the maintenance window quiet through the switch. A concurrent new order can otherwise be seeded with a mixed schedule.

#### Existing operator scripts

```diff
--- a/notebooks/db_queries/restaurant_queries/config_updates_restaurant.sql
+++ b/notebooks/db_queries/restaurant_queries/config_updates_restaurant.sql
@@
-VALUES ('STRK_RESTAURANT_CONFIRMATION_TIMEOUT_TIME', '3', 'Minutes since order creation before unanswered delivery or collection confirmation (including accepted orders without a pickup time) is marked restaurant_timedout; checked every 10 seconds') ON CONFLICT (config_key) DO
+VALUES ('STRK_RESTAURANT_CONFIRMATION_TIMEOUT_TIME', '2', 'Minutes since order creation before unanswered delivery or collection confirmation becomes eligible for the timeout sweep; checked every 10 seconds') ON CONFLICT (config_key) DO
@@
-VALUES ('STRK_TGRAM_ORDER_ALERT_OFFSETS_SECS', '0,15,30,45,60,75,85', 'Seconds after order creation to send or refresh the Telegram admin order card while restaurant confirmation is unanswered; stops on decision or timeout; checked every 5 seconds')
+VALUES ('STRK_TGRAM_ORDER_ALERT_OFFSETS_SECS', '0,10,25,40,60,80,95,105,115', 'Seconds after order creation to send or refresh the Telegram admin order card while restaurant confirmation is unanswered; stops on decision or timeout; checked every 5 seconds')
```

```diff
--- a/notebooks/db_queries/restaurant_queries/onboarding_crdo/02_ordelo_config_crdo_keys.sql
+++ b/notebooks/db_queries/restaurant_queries/onboarding_crdo/02_ordelo_config_crdo_keys.sql
@@
-('CRDO_RESTAURANT_CONFIRMATION_TIMEOUT_TIME', '3', 'Crispy Dosa admin confirmation timeout'),
+('CRDO_RESTAURANT_CONFIRMATION_TIMEOUT_TIME', '2', 'Crispy Dosa admin confirmation timeout'),
 ('CRDO_WEB_MAX_DISCOUNT_PERCENT', '5', 'Crispy Dosa maximum web discount (matches the 5% Ordelo web offer)'),
-('CRDO_TGRAM_ORDER_ALERT_OFFSETS_SECS', '0,15,30,35', 'CRDO override: seconds after a new order at which the Telegram order card is (re)sent.')
+('CRDO_TGRAM_ORDER_ALERT_OFFSETS_SECS', '0,10,25,40,60,80,95,105,115', 'CRDO override: seconds after a new order at which the Telegram order card is (re)sent.')
 RETURNING config_key, config_value;
```

```diff
--- a/notebooks/db_queries/restaurant_queries/web_storefront_confirmation_policy.sql
+++ b/notebooks/db_queries/restaurant_queries/web_storefront_confirmation_policy.sql
@@
 -- Operator rollout. Run the preview SELECT first and keep its output for rollback.
 -- Run the transaction only in the agreed quiet window after checking staff coverage
 -- and effective Telegram reminder offsets (all should be below 120 seconds).
+-- The separate telegram_order_alert_offsets_rollout.sql sets the agreed CRDO, CRMS
+-- and STRK offsets. Do not rerun this policy rollout just to change those offsets.
 SELECT r.rest_ref, r.auto_accept, p.timeout_minutes, p.timeout_action,
```

```diff
--- a/notebooks/db_queries/restaurant_queries/confirmation_timeout_action_rollout.sql
+++ b/notebooks/db_queries/restaurant_queries/confirmation_timeout_action_rollout.sql
@@
 -- Historical rollout. For the current policy use web_storefront_confirmation_policy.sql.
+-- DO NOT RUN block B: it overwrites the current two-minute policy and Telegram offsets,
+-- including BNAT. For the current offsets use telegram_order_alert_offsets_rollout.sql.
 -- Web-only restaurants (STRK, CRDO, CRMS, BNAT): silence means DECLINE, a longer answer time, more admin reminders.
```

#### Documentation and live-verification skill

Record the schedule as **prepared**, not applied, until the owner has run and verified it.

```diff
--- a/docs/telegram-layer.md
+++ b/docs/telegram-layer.md
@@
 The offsets are due times relative to the order's `dtts`, not intervals between
 cards; the job sweeps every 5 seconds, so sends can be later than their due
-times. STRK's `0,15,30,45,60,75,85` schedules up to seven cards in the first
-85 seconds. An admin's decision cancels remaining reminders immediately; if
-still undecided after the 2-minute restaurant confirmation timeout, that
-timeout also cancels them. Neither event is extended by the card offsets.
+times. The prepared CRDO, CRMS and STRK overrides are
+`0,10,25,40,60,80,95,105,115`: nine checkpoints before the two-minute
+decline threshold. Application to live must be verified separately. A decision
+or timeout causes the next alert sweep to cancel pending checkpoints. Neither
+event is extended by the offsets. A 2xx hook response marks a checkpoint sent;
+it does not prove Telegram delivered a message.
@@
-Only a blank or unparseable **global** value turns reminders off, for every restaurant without its own override. There is no per-restaurant "off"; use `0`. Changes apply to new orders; orders already scheduled keep their reminders. Example (STRK):
+Only a blank or unparseable **global** value turns reminders off, for every restaurant without its own override. There is no per-restaurant "off"; use `0`. The sweep re-seeds unconfirmed orders on every run: changing offsets can add rows to an already seeded order while old rows remain, with mixed `n`/`of_n` values. Switch in a quiet window. Example (STRK):
@@
 ## Change log
 
+- Prepared, not yet verified live: nine Telegram admin-card checkpoints for CRDO, CRMS and STRK; operator rollout and rollback are in `notebooks/db_queries/restaurant_queries/telegram_order_alert_offsets_rollout.sql`. Global and BNAT schedules are unchanged.
 - 2026-12-10: The rider practice delivery displays £10.43 for the 2-mile trip.
```

```diff
--- a/docs/live-order-test-harness.md
+++ b/docs/live-order-test-harness.md
@@
 | 9b | Same, but already accepted by an admin with no pickup time | wait for the sweep | always auto-accepted (notice and card include the delivery hold), whatever the action key says |
 | 10 | Restaurant feedback | run the `curl` in the script | feedback notice, no reply target |
 
+For the nine-checkpoint STRK schedule, use a **fresh** unanswered stage 1 order
+or a storefront TEST3100 order, not stage 9: stage 9 starts older than the
+timeout. Confirm STRK's effective policy is two minutes / decline and its
+override is `0,10,25,40,60,80,95,105,115`. Tap nothing and inspect
+`t_order_alerts` by the exact order number. Nine rows should have those offsets
+and `n=1..9`, `of_n=9`; due times are relative to order `dtts`. The five-second
+alert sweep and ten-second timeout sweep introduce jitter. Missed checkpoints
+can be superseded; a decision cancels pending rows on the next alert sweep.
+`sent` records successful hook acceptance, not confirmed Telegram delivery.
+
 The script's bottom section (**WATCH IT**) has ready-made queries for Ready bookkeeping, every Telegram copy
```

```diff
--- a/.claude/skills/verify-test-order-local-setup/SKILL.md
+++ b/.claude/skills/verify-test-order-local-setup/SKILL.md
@@
-| Silence | Tap nothing; `watch-page $STORE 110` (repeat) | Countdown, "Checking with…" at zero, then `auto_decline` within one sweep; seven alerts sent |
+| Silence | Tap nothing; `watch-page $STORE 110` (repeat) | With the nine-offset STRK override applied: nine checkpoints are seeded; observe Telegram cards where possible, then `auto_decline` after the two-minute threshold plus sweep jitter. Checkpoint `sent` is hook acceptance, not confirmed delivery. |
```

**Generated database guide:** no `ordelo_datamodels/` SQL owner or 13-section header changes are proposed, so `python scripts/datamodels/build_guide.py` is **not required**. The new notebook is an operator script, not an `ordelo_datamodels` owner file.

### 3. Tests

The existing four-offset tests correctly exercise the unchanged global default; they should remain.

```diff
--- a/tests/sql/test_order_cards_sql.py
+++ b/tests/sql/test_order_cards_sql.py
@@
 def test_sweep_takeaway_orders_and_per_restaurant_offsets(db):
     link(db)
     db.execute("INSERT INTO public.ordelo_config (config_key, config_value) VALUES ('ELAS_TGRAM_ORDER_ALERT_OFFSETS_SECS', '0, 60')")
     order(db, "ELAS-TK-9", "takeaway", age="1 second")
     sweep(db)
     assert [(x[1], x[3]) for x in alerts(db)] == [(0, 2), (60, 2)]
     assert calls(db)[0][1]["reminders"][0]["order_type"] == "takeaway"
 
 
+def test_sweep_nine_restaurant_checkpoints_and_cancellation(db):
+    link(db)
+    db.execute(
+        "INSERT INTO public.ordelo_config (config_key, config_value) "
+        "VALUES ('ELAS_TGRAM_ORDER_ALERT_OFFSETS_SECS', "
+        "'0,10,25,40,60,80,95,105,115')"
+    )
+    order(db, age="2 seconds")
+    assert sweep(db) is True
+    offsets = [0, 10, 25, 40, 60, 80, 95, 105, 115]
+    assert [(x[1], x[2], x[3]) for x in alerts(db)] == [
+        (offset, n, 9) for n, offset in enumerate(offsets, 1)
+    ]
+    assert calls(db)[0][1]["reminders"] == [
+        {"order_number": ORDER, "order_type": "delivery", "n": 1, "of": 9}
+    ]
+    db.execute(
+        "UPDATE public.delivery_summary "
+        "SET restaurant_confirmation_status = 'restaurant_accept', restaurant_admin = %s",
+        (ADA,),
+    )
+    sweep(db)
+    assert [x[4] for x in alerts(db)] == ["sent"] + ["cancelled"] * 8
+
+
 def test_sweep_blank_offsets_turns_reminders_off(db):
```

```diff
--- a/tests/channels/telegram/test_order_card_model.py
+++ b/tests/channels/telegram/test_order_card_model.py
@@
 def test_reminder_suffix_only_after_first():
     assert "reminder" not in card(reminder=(1, 4)).view(ADA_V).text
     assert "· reminder 2 of 4" in card(reminder=(2, 4)).view(ADA_V).text
+    assert "reminder" not in card(reminder=(1, 9)).view(ADA_V).text
+    assert "· reminder 3 of 9" in card(reminder=(3, 9)).view(ADA_V).text
+    assert "· reminder 9 of 9" in card(reminder=(9, 9)).view(ADA_V).text
```

Also add a nine-offset outage case to `tests/sql/test_order_cards_sql.py`: seed an order aged 42 seconds and assert offsets `0,10,25` are `superseded`, `40` is `sent`, later offsets are `pending`, and the POST contains `n=4, of=9`. Existing non-2xx coverage confirms pending rows are not marked on hook failure.

Run after preparing the shell per the local runbook:

```sh
pytest -q tests/sql/test_order_cards_sql.py tests/channels/telegram/test_order_card_model.py
```

The SQL suite requires its configured **isolated scratch database**; do not point its reset fixtures at production.

### 4. Work packages

| Order | Ownership | Acceptance check |
|---|---|---|
| 1. Operator SQL | `notebooks/db_queries/restaurant_queries/telegram_order_alert_offsets_rollout.sql`, `config_updates_restaurant.sql`, `onboarding_crdo/02_ordelo_config_crdo_keys.sql`, `web_storefront_confirmation_policy.sql`, `confirmation_timeout_action_rollout.sql` | Review exact key scope, saved before state, quiet-window preflight, idempotent upsert and separately approved deletion for CRMS rollback. No live execution by implementer without approval. |
| 2. Regression tests | `tests/sql/test_order_cards_sql.py`, `tests/channels/telegram/test_order_card_model.py` | Isolated SQL and model tests pass; global four-offset tests remain valid. |
| 3. Documentation | `docs/telegram-layer.md`, `docs/live-order-test-harness.md`, `.claude/skills/verify-test-order-local-setup/SKILL.md` | Documents prepared versus applied state, nine best-effort checkpoints, re-seeding risk and correct timeout expectations. |
| 4. Owner rollout and verification | No repo-file ownership; depends on 1–3 | Owner approves and runs operator statements in quiet window; after-check, cron checks and one fresh STRK silence test produce evidence below. Update the log to “applied” only after evidence exists. |

### 5. Live verification

**Do not run this during mapping.** Owner approval is needed for the configuration write, the test order and any harness writes. The local services and live Supabase are shared; never switch URLs, webhooks or restart services without the owner.

1. Use the verification skill’s preflight. Confirm local test routing, running checkout, test payment, an eligible unpaused linked STRK Telegram admin, effective STRK policy `2 / decline`, and the new STRK override. Confirm BNAT and the global schedule match the saved before snapshot.
2. Read actual cron configuration:

   ```sql
   SELECT jobname, schedule, command, active
   FROM cron.job
   WHERE jobname IN ('job_t_order_alerts', 'process_restaurant_confirmation')
   ORDER BY jobname;
   ```

   Expected active schedules: `5 seconds` and `10 seconds`, respectively. If different, report actual values; do not change them without approval.

3. Prefer a fresh **collection** order at `https://restaurant-test.ordelo.app/town/orpington/strk`: exact `TEST3100` × 2, simulate test payment, record the exact order number and tap nothing. Alternatively, with approval use a fresh stage 1 `STRK-TEST-*` harness order; **stage 9 is already older than the timeout** and cannot prove all nine offsets.
4. Observe the existing `OrdeloRestaurantBot` chat. First card has no reminder suffix; later observed cards can show e.g. `reminder 3 of 9` through `reminder 9 of 9`. Observe the final auto-declined card and tracking/dashboard status where accessible. Do not expect repeated WhatsApp prompts from these offsets; observe WhatsApp only if the admin’s configured channel includes it.
5. Read evidence for the exact order, replacing the literal safely:

   ```sql
   WITH o AS (
       SELECT order_number::text, 'delivery'::text AS order_type, dtts,
              status::text, restaurant_confirmation_status::text,
              restaurant_update_dtts
       FROM public.delivery_summary
       WHERE order_number = 'REPLACE_ORDER_NUMBER'
       UNION ALL
       SELECT order_number::text, 'takeaway'::text, dtts,
              status::text, restaurant_confirmation_status::text,
              restaurant_update_dtts
       FROM public.takeaway_summary
       WHERE order_number = 'REPLACE_ORDER_NUMBER'
   )
   SELECT a.order_number, a.order_type, a.offset_secs, a.n, a.of_n,
          a.status, a.due_at, a.swept_at,
          EXTRACT(EPOCH FROM (a.due_at - o.dtts)) AS due_delta_seconds,
          EXTRACT(EPOCH FROM (a.swept_at - o.dtts)) AS swept_delta_seconds
   FROM public.t_order_alerts AS a
   JOIN o ON o.order_number = a.order_number AND o.order_type = a.order_type
   ORDER BY a.offset_secs;
   ```

   Expect nine rows with offsets and due deltas `0,10,25,40,60,80,95,105,115`, `n=1..9`, `of_n=9`. In a healthy run each may be `sent`; `superseded` means a later overdue checkpoint won, and `cancelled` means it was still pending after the decision. Record actual statuses rather than requiring all three kinds.

   ```sql
   SELECT 'delivery' AS order_type, order_number, dtts, status,
          restaurant_confirmation_status, restaurant_update_dtts,
          EXTRACT(EPOCH FROM (restaurant_update_dtts - dtts)) AS decision_seconds
   FROM public.delivery_summary WHERE order_number = 'REPLACE_ORDER_NUMBER'
   UNION ALL
   SELECT 'takeaway', order_number, dtts, status,
          restaurant_confirmation_status, restaurant_update_dtts,
          EXTRACT(EPOCH FROM (restaurant_update_dtts - dtts))
   FROM public.takeaway_summary WHERE order_number = 'REPLACE_ORDER_NUMBER';
   ```

   Expect `status='declined'`, `restaurant_confirmation_status='auto_decline'`, decision after 120 seconds. Normally allow up to the next ten-second sweep, plus operational delay; the strict `>` comparison and independent five-second alert sweep make exact timing non-guaranteed. Check logs and the Telegram screen separately: database `sent` means the hook returned 2xx, **not** confirmed message delivery.

### 6. Open risks

- **Mixed existing schedules:** the job inserts missing offsets on every sweep and never removes prior rows. A preflight alone is not atomic; keep the window quiet through the switch.
- The 115-second checkpoint has only five seconds before timeout eligibility. Cron phase, hook latency or outage can delay or supersede it; nine actual Telegram deliveries are not guaranteed.
- CRMS rollback to its prior **absence** requires an explicitly approved `DELETE`; a blank row is not the same database state, even though it currently falls back to global.
- Current live configuration and cron status were supplied or documented, not independently verified here. Stop if the before snapshot differs.
- The proposed nine-offset outage test is specified above but its full diff has not been supplied; the implementing agent must add it using the adjacent existing collapse test as context.
