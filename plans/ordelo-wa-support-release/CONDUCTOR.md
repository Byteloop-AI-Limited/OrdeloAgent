# Conductor • Pi workers in Rex

Use the installed [Pi Rex skill](/Users/basavaraj/.codex/plugins/cache/10hith-skills/pi-rex/0.2.1/skills/pi-rex/SKILL.md). The implementing agent owns planning, discovery, dependency order, integration, review, browser control, fixes, verification and final evidence. Workers implement bounded slices. Never substitute a different provider, model, effort or delegation mechanism. The earlier research workers are finished. Start fresh implementation sessions.

## Shared brief

Read all applicable AGENTS.md files before work and restaurant-agents/CONSTITUTION.md before planning changes there. Read PLAN, CODE, VERIFY and decisions 1–43. Use the decision register over earlier recommendations. Keep SQL capability ownership, ADR 0011/0012/0019/0020/0022, peer ADR 0026/0027/0029/0030 and storefront privacy. Use Code Mode for independent reads. No recursive delegation, secrets in prompts, routing or webhook changes, live DB writes, service restarts, test messages, commits, pushes or deployments by workers. Work exclusively in allocated files. Return DONE, PARTIAL or BLOCKED with files and lines, exact checks and counts, untested behaviours, assumptions and integration handoffs.

## Allocation

Use an isolated prepared workspace with the same sibling layout and relevant uncommitted plan files. Record actual refs and working directory for each worker. Never edit a live-reloading checkout in parallel. Cap at three concurrent implementation workers to avoid shared-file churn. Dispatch all independent members of a batch before waiting. Dependency batches are part of the same release.

| Worker | Exclusive allocation | Required handback |
|---|---|---|
| facts | OA notifications/order_progress.sql, ordelo_wa_progress.sql in ordelo_datamodels, P progress.py and timing.py, associated timing and progress tests | Scoped payment, real pickup, public contact projection, false lateness and milestone invariance. Identify food_collected producer at ordelo/agent_app_handlers.py:496. |
| dialogue | New P support_tools.py and support_policy.py if needed, P messages.py, new peer tests/test_support_conversation.py. Supply graph prompt and registration diff as report for conductor | D1–16, 24–28, 34–42 including conditional transfer, language, multiple outcomes, read-only browsing and failure recovery. No invented actions. |
| rider | OA ordelo/agents/rider_agent.py and prompt, rider_job_card.py, rider_messaging/, channels/telegram/rider/jobs.py, new rider instruction tests | D17–23, 28–30. Tool, card, channel, acknowledgement, consent and race coverage. Use contract fixtures until database owner lands guards. |
| support | New OA ordelo/customer_support.py, channels/telegram/support_alerts.py, watomation/routers/customer_support_hooks.py, OA tests for these files | Authenticated effect calls, active Overwatch recipients, idempotent incident and reminder results, safe send handling. |
| location | OA ordelo/wa_location.py, channels/telegram/rider/location.py, utils_common/maps_service/address_resolver.py if necessary, new P location result module and corresponding location tests | D31–33, verified return path and late-result rejection. No new polling. |
| persistence | OA new workflow SQL in appropriate capability folders, existing ordering/food_order_additions.sql, dispatch/delivery_dispatch.sql, selected agent_threads SQL, new isolated SQL tests. No edits to facts-owned files | Design smallest atomic guards with no new tables. Integrate subscription-field requirements through facts owner. Verify real schema and old callers. |
| review | Read-only on the merged candidate, independent fresh session | Run the decision matrix against diffs. Find wrong-recipient, repeated-action, security, state-loss and regression defects. Cite actual failures, no edits. |

**Conductor-owned files**: P graph.py, inbound.py, runner.py, send.py and app.py, OA watomation/fapp_ordelo_agent.py, shared agent wiring, integration tests, docs and approval manifest. No two workers edit the same file. Put proposed patches for another owner in the private worker report. Establish the verified turn context, outcome vocabulary, SQL signatures, tests and fake responses before fan-out. Run facts, dialogue and rider first, then support, location and persistence against those results. Reconcile SQL ownership before dispatching the second group. One reviewer after integration. For each defect, assign only the relevant owner and re-run the failing test.

## Rex launch recipe

Run on the worker host. Read `rex __internal skill`, inspect sessions and choose a dedicated new session if no explicit project anchor is confirmed. Inspect project trust without accepting untrusted resources. Check the exact model in the current inventory, not just the earlier research run. The shell below is a template for future use. Prepare a private brief for each worker containing the shared brief, ownership, exact paths and expected handback. Do not paste customer data into arguments.

```zsh
R=$(command -v rex || printf '%s' '/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex')
S="$HOME/.codex/plugins/cache/10hith-skills/pi-rex/0.2.1/skills/pi-rex"
PI=$(command -v pi)
"$R" __internal skill
"$R" whoami --json
"$R" session list --json
"$PI" --help
"$PI" --list-models sonnet
# Stop if anthropic/claude-sonnet-5-5 or medium is unavailable.
umask 077
RUN=$(mktemp -d "${TMPDIR:-/tmp}/ordelo-support.XXXXXXXX")
: "${OA:?Set OA to the verified isolated OrdeloAgent checkout}"
"$R" session new "wa-support-$(date +%s)" --cwd "$OA" --json > "$RUN/session.json"
SESSION=$(jq -er '.session_id' "$RUN/session.json")
ordelo_launch_pi_worker() {
  local task="$1" cwd="$2" id
  test -s "$RUN/$task.brief" || return 1
  test ! -e "$RUN/$task.json" || return 1
  id=$(uuidgen | tr '[:upper:]' '[:lower:]')
  printf '%s\n' "$id" > "$RUN/$task.id"
  "$R" run -s "$SESSION" --focus=false --keep-open --json --cwd "$cwd" \
    --label "support-$task" -- sh "$S/scripts/run_worker.sh" "$task" "$RUN/$task" -- \
    "$PI" --session-id "$id" --model anthropic/claude-sonnet-5-5 \
    --thinking medium --tools +codemode --print -- \
    "Read $RUN/$task.brief and follow it. Report on stdout." > "$RUN/$task.json"
  jq -er '.block_ids[0]' "$RUN/$task.json" > "$RUN/$task.block"
}
# Populate the brief files before launch, using paths visible on the worker host.
for task in facts dialogue rider; do
  ordelo_launch_pi_worker "$task" "$OA" || break
done
# After all independent launches, inspect each by exact block ID.
for task in facts dialogue rider; do
  block=$(cat "$RUN/$task.block") || continue
  "$R" capture -b "$block" --trim --unwrap | tail -12
  "$R" wait --for 10m "$block" || true
  if test -f "$RUN/$task/exit"; then
    cat "$RUN/$task/exit" "$RUN/$task/stdout.txt"
  else
    printf '%s\n' "Inspect $block before any retry"
  fi
done
```

Repeat for support, location, persistence and then review using unique task names. Track task, block, Pi session, actual model and thinking level, cwd, permitted files, report, exit code and integration verdict. A timeout or blank stdout is inconclusive. Inspect bounded stderr, exact session events and pane state. For repairs resume the exact Pi UUID only after the prior run exits, using a new output directory and block. Leave panes open. Do not paste raw logs into the shared report.

## Integration checklist

- Review every diff independently, including new files ignored by git diff. Verify the existing tool lists and event-only restrictions from source. Check direct provider sends, model-visible secrets, role checks, quoting, non-idempotent retries and conflicting schema changes.
- Use the project telegram-api and telegram-vertification-loop skills for new Telegram interactions, database-operations and ordelo-sql-test-db skills for SQL, rex-cli-verification for compact local log evidence and verify-test-order-local-setup for the final browser run. Read current instructions from disk.
- Keep P and OA importable. Collect all SQL dependencies and grants in order. Resolve shared schema approval and check for already installed definitions before applying. An implementation request is not a blanket production migration or deployment approval.
- Before live testing, verify the candidate served at 3100, 3101 and 3000 against the integrated files. The conductor alone operates Chrome, monitors logs and correlates DB evidence. Finish with a fresh review after material repairs.
