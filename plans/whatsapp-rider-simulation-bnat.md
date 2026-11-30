# Burger Nation WhatsApp simulation and Telegram rider invite

Implementation plan with confirmed template and invite fallback decisions.

## Rider journey

An operator chooses one WhatsApp rider and sends the approved English marketing template `wa_order_sim` from the [Burger Nation notebook](../notebooks/db_queries/fake_dispatch_bnat.py). The sender uses the approved template as supplied. Either quick-reply tap sends the same WhatsApp reply. The rider selects **Open Telegram** and then taps **Start** in Byteloop Riders.

Proposed reply

> Ordelo rider orders have moved to Telegram. Tap **Open Telegram**, then tap **Start** to join Byteloop Riders and accept new delivery orders there.

Use a WhatsApp URL button labelled **Open Telegram** with the rider’s personal invite URL as its destination when one is pending. Use fictional drop-off details and the approved template copy as supplied. Accept and Decline acknowledge the simulation through the same reply. Neither action claims a delivery, changes shift status, or creates an order.

## Notebook sender

- Add [`notebooks/db_queries/fake_dispatch_bnat.py` next to the existing SQL](../notebooks/db_queries/fake_dispatch_bnat.sql). Use `# %%` cells for setup, editable inputs, a masked preview and a separate explicit send using top-level `await`. Follow the [existing notebook format](../notebooks/wa_adhoc_run.py) and [local Python setup](../docs/local-testing-runbook.md). Leave the recipient blank in committed examples.
- Implement `send_simulated_order(wa, recipient, ...)` and call it with [`_async_wa_client`](../config/waba_setting.py#L117). Use the [shift-enquiry webhook](../watomation/routers/delivery_hooks.py#L1020) and [its sender](../utils_common/waba_utils/wa_senders.py#L609) as references for `send_template` and quick-reply indices. Use the [dispatch-template notebook](../notebooks/wa_adhoc_scripts/create_dispatch_template.py#L112) as a reference for supplying both header and body.
- Pass one positional header value such as `1.45 miles, £6.55, @9:41 PM` via `HeaderText.params(summary)`. Pass five positional values via `BodyText.params(pickup_time, dropoff_name, street, postcode, order_suffix)`. The approved body adds `PM`, the pickup address, `BNAT-`, the fixed order ending `-07`, and `Vehicle type - car`. Use a London pickup time from noon to midnight. [London time helpers](../utils_common/tz_utils.py#L30)
- Use `TemplateLanguage.ENGLISH` (`en`). Serialize `/simOrderAccept` and `/simOrderDecline` separately with the shared [`CallbackButtonData`](../utils_common/waba_utils/wa_senders.py#L82). Keep each payload to the action and bind it with `QuickReplyButton.params` at the approved indices, **Accept** at 0 and **Decline** at 1.
- Keep sends manual and single-recipient. Preview displays the proposed content and a masked phone. Show the WhatsApp message ID after a successful submission. Treat API acceptance and observed delivery as separate evidence.

## WhatsApp callback and invite lookup

1. Add one handler in [`watomation/on_callback_wa_handler.py`](../watomation/on_callback_wa_handler.py#L141). Match the parsed `CallbackButtonData.action` against the two exact actions. Invalid payloads and unrelated actions leave this handler idle. Register it alongside the [existing callback imports](../watomation/fapp_ordelo_agent.py#L85) and [handler registrations](../watomation/fapp_ordelo_agent.py#L227). Use the sender from the [authenticated WhatsApp update](../watomation/fapp_ordelo_agent.py#L180) to identify the rider. Use `await callback.reply(..., buttons=URLButton(title="Open Telegram", url=link))` to reply to that sender.
2. Add a thin async `get_pending_link(phone)` wrapper to [`channels/telegram/rider_invites.py`](../channels/telegram/rider_invites.py#L60). Reuse phone normalization and invite code validation. Follow the [repository RPC pattern](../AGENTS.md) with a proposed service-role-only `t_rider_invite_pending_link(p_phone)` in [`t_rider_invites.sql`](../ordelo_datamodels/telegram/t_rider_invites.sql#L73). The read selects `invite_code` from `t_invites` where `bot_key = 'rider'`, `phone_number` is the normalized WhatsApp sender and `status = 'pending'`. The [partial unique index](../ordelo_datamodels/telegram/t_invites.sql#L188) already guarantees at most one matching row. Return a typed outcome for found, missing and invalid phone. Use the existing service-role client and `asyncio.to_thread` pattern.
3. Build `https://t.me/ByteloopRidersBot?start=<code>` inside the invite wrapper and return it only to the authenticated WhatsApp sender. Keep the code and full URL out of callback payloads, notebooks, logs and test artifacts. The [RidersBot start handler](../channels/telegram/rider/router.py#L93) already serves the personal and common join paths. The [operator invite script](../scripts/create_rider_invite.py) remains the manual way to prepare personal links. The existing issuer can insert a rider and create an invite.
4. When the sender has no pending invite, including when their personal invite was already claimed, use the common `https://t.me/ByteloopRidersBot?start=join` link. Unlinked riders are prompted to share their phone and linked riders can reopen the bot. A temporary lookup failure gets a short retry reply and a log entry without personal data. Each tap rechecks the current pending row. Repeated taps can send another reply, with no order or rider mutation.
5. Document the WhatsApp-to-Telegram handoff in both [Telegram guides](../docs/telegram-layer.md#change-log) and [their interactive companion](../docs/telegram-layer.html#L202). Cross-reference the SQL function, caller and tests as the repo requires.

## Verification and release

Use the [local verification skill](../.claude/skills/verify-test-order-local-setup/SKILL.md) sequence of offline checks, isolated SQL, and live evidence from the recipient client, local logs and a read-only database check. This simulation exercises the WhatsApp template and Telegram link handoff without a storefront checkout, `TEST3100` order, payment or dispatch.

### 1. Offline checks before the first marketing send

- With a fake WhatsApp client, verify that setup and preview make zero sends. An explicit send must use `wa_order_sim`, locale `en`, one positional header value, five ordered body values and the correct quick-reply indices. Assert that each index carries its own serialized action. Check the approved button order before going live.
- Extend [WhatsApp callback tests](../tests/watomation/test_on_callback_wa_handler.py). Exercise both actions against a pending invite and against the common-link fallback. Cover claimed and missing invites, malformed and unrelated payloads, sender identity, lookup errors and repeated taps. Verify normal dispatch routing and assert no order, shift, rider or invite writes on the simulation callback path.
- Run the focused WhatsApp tests with `pytest tests/watomation/test_on_callback_wa_handler.py tests/watomation/test_fake_dispatch_bnat.py -q`. Extend [rider-invite SQL tests](../tests/sql/test_rider_invites_sql.py) and use the [isolated SQL test skill](../.claude/skills/ordelo-sql-test-db/SKILL.md) to run them on throwaway Postgres. Cover pending, claimed, revoked, wrong-phone and wrong-bot rows and service-role permissions.
- The read-only RPC requires a database function deployment ahead of the callback code. It requires no new columns or backfill. Confirm the function and grant on the shared database before testing the local process, and follow the repo’s [schema drift check](../scripts/datamodels/drift_check.py) after the SQL is applied. [Database operations skill](../.claude/skills/database-operations/SKILL.md)

### 2. Preflight the running local services

1. Reuse the owner’s running services and tunnel. Use the [Rex verification skill](../.claude/skills/rex-cli-verification/SKILL.md) to find `RunServices` with `rex ls --json` and identify the OrdeloAgent Uvicorn block using `rex block ls -s "$services_session" --json`. Keep the actual session and block IDs for log reads. Check the working directory for the port 3100 listener and confirm the process has reloaded the checkout containing the new handler.
2. Check `http://localhost:3100/docs` and `https://rider-agent-test.ordelo.app/docs`. The owner reports the WhatsApp callback already targets the local tunnel. Confirm the existing WhatsApp webhook destination read-only when visible. The first real quick-reply event in the `RunServices` backend log proves which build received it. Reuse the current callback and routing, and leave the services running. [Tunnel runbook](../docs/local-testing-runbook.md#4-expose-the-services--terminal-c) · [WhatsApp app registration](../watomation/fapp_ordelo_agent.py#L179)
3. Set the notebook recipient to **`447448440754` only**. Check the matched rider and pending invite status read-only for that exact number. For `t_invites`, filter by `bot_key = 'rider'` and `phone_number = '447448440754'`. Record whether a pending row exists without selecting or printing its code in the verification output. Use the rider’s current state for the live path and cover the other branch offline. Keep the rider’s existing Telegram link and invite state intact.

### 3. Send, tap and check the evidence

1. In the notebook, preview fictional offer data with a unique order suffix for this attempt. Check the recipient and rendered inputs, then run the send cell once. Record the attempt number, timestamp, suffix, and WhatsApp message ID or API error. API acceptance and receipt are separate observations. Confirm the rendered template and buttons in the test rider’s WhatsApp chat.
2. Tap **Accept** or **Decline** in the test rider’s chat. Match the action and time to the callback in the `RunServices` Uvicorn block. Capture a short, filtered excerpt using `rex capture -s "$services_session" -b "$backend_block" --trim --unwrap`. The callback should log its action and result without logging the full phone number, invite code or URL. Verify the **Open Telegram** reply appears in the same chat.
3. Verify the CTA destination privately. Expect a personal link to `ByteloopRidersBot` if the rider has a pending invite, or `https://t.me/ByteloopRidersBot?start=join` when none is pending. Check the target without starting a personal invite claim. Some clients can submit the start payload when opening a deep link, so inspect the target privately if opening it would claim the invite. Confirm the same rider’s invite state still matches the preflight read.
4. Use the existing marketing message for the other quick reply if the client permits it. If the client allows only one response, a second template submission can cover the other button and counts toward the same attempt limit. The expected local handler result and WhatsApp reply are identical for both actions.

### 4. Retry limit and completion criteria

**Maximum three live marketing template submissions total, including the first.** Use the limit across both button paths and all retries. Count every call that reaches the send API, including a timeout, an ambiguous response or a provider rejection. Keep all sends manual and stop as soon as the required live evidence is in hand.

| Failure | Next check |
| --- | --- |
| API rejection | Capture the error code, fix the cause, and run the offline check again before using another attempt. |
| Timeout or acceptance with no visible message | Check the recipient chat and any available provider status for that attempt. Keep an unresolved submission as ambiguous and pause rather than risk a duplicate. |
| Message received, callback or CTA failed | Inspect the existing message and local logs, correct the failure, and reuse the existing quick reply if the client permits. Use another paid submission only when a fresh message is required. |
| Third submission reached | Stop all marketing sends. Finish diagnosis with existing logs, messages and offline checks. |

Report the submission count, API outcomes, observed receipt, button paths exercised, local callback evidence, CTA result and the rider’s invite status before and after. Mask personal data and mark any branch that was verified offline only or remains unverified.

### 2026-11-30 verification results

- **Offline and isolated database.** 101 targeted tests passed, including 33 rider-invite SQL tests. The live RPC definition and grants matched the isolated database. The full schema drift check stopped at scratch setup because pgvector was unavailable.
- **Live local.** One of three allowed marketing submissions was used. Meta accepted `BNAT-VK7A-07` and the test rider’s WhatsApp chat showed it. Both buttons worked on that message. Uvicorn in `RunServices` logged `/simOrderAccept` and `/simOrderDecline` with `result=no_pending reply=accepted`. Both replies were visible in WhatsApp. **Open Telegram** opened ByteloopRidersBot with `start=join`.
- **Invite state.** Read-only checks before and after showed an active Telegram rider and four claimed invites, with none pending. The personal-link branch passed offline and in isolated SQL.
