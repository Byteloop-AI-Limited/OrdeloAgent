# Conductor • workers, worktrees and the phase loop

Use the installed [Pi Rex skill](/Users/basavaraj/.codex/plugins/cache/10hith-skills/pi-rex/0.2.1/skills/pi-rex/SKILL.md). The implementing agent (the conductor) owns planning, discovery, integration, review, browser control, fixes, verification and evidence. Workers implement bounded slices in isolated worktrees. The earlier research workers are finished. Start fresh implementation sessions.

**Models.** Implementation workers run on `anthropic/claude-sonnet-5-5` with `--thinking medium`, through Pi Rex. If Pi or that model is unavailable (check `pi --list-models sonnet`; do not guess), use the native Claude Code Agent tool with `model: "sonnet"` and `effort: "medium"`. Do not use any other model or effort. The reviewer is read-only: Pi with `--exclude-tools edit,write`, or the Agent tool with a read-only agent type, and a brief that forbids writing outside its report directory.

**Chat hygiene.** The conductor stays in its main chat and keeps it clean. Every worker writes its full report, test output and logs to files under `$RUN/p<N>/<task>/` and returns only a short verdict: DONE, PARTIAL or BLOCKED, files changed, test counts, open issues (at most five lines). Read a report file only when the verdict is not DONE, when you integrate, or when you need a detail. Never paste raw logs, diffs or pane captures into the chat. Cap any capture with `tail -3` or `head -c 600`.

## Shared brief (put it in every worker's brief file)

Read all applicable `AGENTS.md` files before work, and `restaurant-agents/CONSTITUTION.md` before changing anything there. Read PLAN, CODE, VERIFY and decisions 1–43. The decision register and the owner decisions in PLAN.md beat earlier recommendations. Keep SQL capability ownership, ADR 0011/0012/0019/0020/0022, peer ADR 0026/0027/0029/0030 and storefront privacy. Rules for workers:

- Work only in your own worktree, only in the files allocated to you, and start in the repository you own (`$OA_WT` or `$P_WT`). Never edit the live checkouts. Set `PYTHONPATH` to your own worktree so you test your code, not the live code.
- No recursive delegation, secrets in prompts, routing or webhook changes, live database access, service restarts, test messages, commits, pushes or deployments.
- Write SQL as idempotent capability files, test it only on the disposable cluster on port 5544 (`ordelo-sql-test-db` skill), and never run a bare session `SET`.
- Write the failing test first where a defect is being fixed.
- Write the full report to `$RUN/p<N>/<task>/report.md`: files and lines, exact commands and counts, behaviours not tested, assumptions, handoffs to the conductor. Return only the short verdict.

## Run setup (once)

```zsh
OA=/Users/basavaraj/bloop/OrdeloAgent
P_REPO=/Users/basavaraj/bloop/restaurant-agents
git -C "$OA" status --short            # note the owner's unrelated changes; never commit them
git -C "$P_REPO" status --short
git -C "$OA" switch -c feature/wa-support            # from dev
git -C "$P_REPO" switch -c feature/wa-support        # from the current HEAD (feature/switch-mode, 9449418)
umask 077
RUN=$(mktemp -d "${TMPDIR:-/tmp}/ordelo-support.XXXXXXXX")
```

Then run the preflight in VERIFY.md (routes, baseline tests on untouched code). Record the actual refs and working directory of every worker in `$RUN/ledger.md`.

## The phase loop (run for N = 0, 1, 2, 3, 4, with no stop between phases)

There are no interim releases, no safe checkpoints and no rollback. Any failure is diagnosed, fixed and verified again. A passing re-run does not erase the original defect, so note it in the ledger.

1. **Contract.** Write `$RUN/p<N>/contract.md` before fan-out when two workers depend on each other (JSON shapes, RPC signatures, result vocabulary, fake responses). Workers code to the contract and to fixtures.
2. **Worktrees.** From `feature/wa-support` (so each phase starts on the previous phase's commit):
   ```zsh
   OA_WT="$RUN/wt/oa-p$N"; P_WT="$RUN/wt/peer-p$N"
   git -C "$OA" worktree add -b "wa-support-p$N" "$OA_WT" feature/wa-support
   git -C "$P_REPO" worktree add -b "wa-support-p$N" "$P_WT" feature/wa-support
   ```
   Create only the worktrees the phase needs. Workers read the plan pack from the live checkout path, read-only.
3. **Fan out.** Launch every worker of the phase before waiting (recipe below). Each worker has exclusive files (allocation below). No two workers edit the same file. A patch for someone else's file goes in the report, not the file.
4. **Integrate.** Per repository: stage everything in the worktree and take the patch and the path list.
   ```zsh
   git -C "$OA_WT" add -A
   git -C "$OA_WT" diff --cached --binary > "$RUN/p$N/oa.patch"
   git -C "$OA_WT" diff --cached --name-only > "$RUN/p$N/oa.paths"
   git -C "$OA" apply "$RUN/p$N/oa.patch"        # same for the peer with $P_WT and $P_REPO
   ```
   Review every diff, including new files. If a patch does not apply because of an unrelated local change, stop and look, never overwrite. Add your own conductor-owned edits to the path list. The live checkouts are served by the local servers on 3100, 3101 and 3000 through the Cloudflare tunnels, so check the reload in the logs. A fresh read-only reviewer runs on the integrated diff in parallel with the tests.
5. **Tests.** Unit and SQL tests green: `ruff check`, `pytest` for OrdeloAgent and the peer, and `tests/sql` on 5544 (commands in VERIFY.md). New SQL files go in `tests/sql/conftest.py` `MIGRATION_FILES` first. Send no test traffic until step 6 is done.
6. **Apply this phase's SQL to the live shared database** (the owner authorised it). Phases 0, 2, 3 and 4 have SQL. Rules: read the live definition of every object you replace, read-only, and compare it with the file's current shape; apply the idempotent file in one transaction (`psql -v ON_ERROR_STOP=1 --single-transaction -f`); **no bare session `SET`**, use `BEGIN READ ONLY` or `SET LOCAL`; verify the object, grants and RLS afterwards; run `python scripts/datamodels/build_guide.py` and test that the guide is not stale; save the pre-change definition in `$RUN` for the diff (this is not a rollback step). `drift_check.py` cannot run against the 5544 cluster, which has no pgvector or PostGIS, so compare each touched object read-only against live and say in the report that `drift_check` was not run. Python that reads a new SQL field or function must fail closed when it is missing, so a reload before the apply is safe.
7. **Chrome smoke run** for this phase's scenarios (VERIFY.md) with the `verify-test-order-local-setup` skill. The conductor alone operates Chrome.
8. **On any failure:** capture a redacted reproduction, find the first wrong layer (selection, authorisation, projection, graph, provider or UI), send the exact case to the owning worker (resume its Pi session after it has exited) or fix it yourself, add the failing regression test, fix, re-run the targeted tests and the adjacent cases, then repeat the smoke run with a fresh order for any irreversible step. Never repeat an uncertain send before checking its outcome.
9. **Commit**, one commit per repository touched, only the phase's paths:
   ```zsh
   git -C "$OA" add -- $(cat "$RUN/p$N/oa.paths")
   git -C "$OA" commit --only -m "wa-support phase $N: <summary>" -- $(cat "$RUN/p$N/oa.paths")
   ```
   Add the attribution trailer your session requires. Never `git add -A` in a live checkout. No push and no pull request. Remove the phase's worktrees afterwards (`git worktree remove`), keeping the branches.
10. **Continue straight to phase N+1.** Stop to ask the owner only when input or clarification is genuinely needed, for example PLAN.md open item 2 if the order-event path cannot carry the acknowledgement.

After phase 4 run the final end-to-end pass (VERIFY.md), then the run report.

## Worker allocation per phase

**Conductor-owned in every phase:** `tests/sql/conftest.py` (`MIGRATION_FILES` and the port guard), the `build_guide.py` output (`ordelo-database-guide.md` and `.html`), `catalog.json`, `guide_content.json`, `external_objects.json`, `docs/to-do.md`, `watomation/fapp_ordelo_agg.py` (router registration), `plans/` and the run report. Nobody else edits them. Each peer file in the table below belongs to exactly one worker per phase, including `graph.py`.

| Phase | Worker | Exclusive allocation | Required handback |
|---|---|---|---|
| 0 | `peer-core` (`$P_WT`) | P `send.py`, `graph.py`, `runner.py`, `progress.py` (quote calls only), peer tests for the routing, quote and fallback fixes | B5 per-send quote, B4 routing rule (a) with the three-call test that fails on today's code, runner fallback reply |
| 0 | `rider-taps` (`$OA_WT`) | `ordelo_datamodels/agent_threads/rider_threads.sql`, `ordelo/agents/rider_threads.py`, `channels/telegram/rider/jobs.py`, `watomation/on_callback_wa_handler.py`, `ordelo/dispatch_actions.py`, their tests, SQL test for the new field | `inflight` field and check on `rj1`, `rc1`, `/riderLocationRequest`, `/riderCancelConfirm`; sender and offer-owner checks; offer taps untouched |
| 1 | `conversation` (`$P_WT`) | P `graph.py` (prompt diff, `order_status` result shape), `messages.py`, `progress.py` (phone exposure), new `tests/test_support_conversation.py` | D1, 2, 5–8, 12–13, 24–27 (advice), 34, 41, 42 with a scripted model; no invented actions; no `set_reply_language`; every existing tool still bound |
| 2 | `facts-sql` (`$OA_WT`) | `ordelo_datamodels/notifications/order_progress.sql`, `ordelo_wa_progress.sql`, `tests/sql/` progress tests | `rider_picked_up_at` (delivery timing only), `payment_state` in the per-order projection, milestone JSON byte-identical, restaurant phone projection only if the owner chose option (b) |
| 2 | `facts-peer` (`$P_WT`) | P `progress.py`, `timing.py`, `graph.py` (`order_status` result and prompt lines for payment and elapsed time), peer timing and payment tests | Early, late, missing, out-of-order and DST cases; payment wording fixtures (authorised → captured → released, refund states) |
| 3 | `support-sql` (`$OA_WT`) | New `ordelo_datamodels/notifications/ordelo_wa_support_case.sql` and RPC files (raise, remind, close, recipients), `tests/sql/` support test | Table, partial unique index, grants, RLS, every `result` value, two-session race on the reminder |
| 3 | `support-oa` (`$OA_WT`) | New `utils_common/ordelo_wa/support.py` (typed wrapper), `channels/telegram/support_alerts.py`, `watomation/routers/customer_support_hooks.py`, `docs/telegram-layer.md` row per object, OA tests with a fake RPC and a fake bot | Per-recipient result, restaurant-admin bot, no link in the alert, fresh membership, honest `unavailable` |
| 3 | `support-peer` (`$P_WT`) | New P `support_tools.py`, P `graph.py` (registration, prompt additions), peer tests | `escalate_to_overwatch(category, summary=None)`, case reuse, one reply, fallback wording |
| 4 | `instr-sql` (`$OA_WT`) | New `ordelo_datamodels/ordering/rider_instruction_update.sql` and RPC files (save, mark notified, acknowledge), SQL tests | Row lock, kitchen-note compare, one acknowledgement, A→B→A staleness, survives dispatch deletion |
| 4 | `instr-oa` (`$OA_WT`) | New `utils_common/web_ordering/delivery_notes.py` (rebuild), `utils_common/ordelo_wa/instructions.py` (wrapper), the instruction route in `customer_support_hooks.py`, tests | Deterministic rebuild, pin line kept, 300-character cut on the instruction only, legacy order returns `unclear` |
| 4 | `instr-rider` (`$OA_WT`) | `ordelo/agents/rider_agent.py` and `rider_agent_prompt.md`, `ordelo/rider_messaging/` (card and button), `rider_job_card.py`, `channels/telegram/rider/callbacks.py` and the acknowledgement handler, tests | Tool resends the card, one optional tap, `inflight` and revision checks, existing WhatsApp rider behaviour unchanged |
| 4 | `instr-peer` (`$P_WT`) | P `support_tools.py` additions, `graph.py` (registration, prompt line), the acknowledgement receipt reply, peer tests | `update_delivery_instructions` outcomes, saved versus sent, one quoted reply after a first tap |

Dependency inside a phase: run SQL workers and the contract first only if a consumer cannot code to the contract; otherwise run all workers of the phase together. D28 belongs to `instr-peer` only.

## Pi Rex launch recipe

Run on the worker host. Read `rex __internal skill`, inspect sessions and choose a dedicated new session if no explicit project anchor is confirmed. Inspect project trust without accepting untrusted resources. Check the exact model in the current inventory. Prepare a private brief per worker (shared brief, ownership, exact paths, handback). Do not paste customer data into arguments.

```zsh
R=$(command -v rex || printf '%s' '/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex')
S="$HOME/.codex/plugins/cache/10hith-skills/pi-rex/0.2.1/skills/pi-rex"
PI=$(command -v pi)
"$R" __internal skill >/dev/null && "$R" whoami --json >/dev/null && "$PI" --list-models sonnet | head -5
# Stop and use the Agent-tool fallback if anthropic/claude-sonnet-5-5 or medium is unavailable.
"$R" session new "wa-support-$(date +%s)" --cwd "$OA" --json > "$RUN/session.json"
SESSION=$(jq -er '.session_id' "$RUN/session.json")
ordelo_launch_pi_worker() {   # task, cwd (the worktree the worker owns), phase, optional extra pi flags
  local task="$1" cwd="$2" n="$3" extra="${4:-}" id
  test -s "$RUN/p$n/$task.brief" || return 1
  test ! -e "$RUN/p$n/$task.json" || return 1
  id=$(uuidgen | tr '[:upper:]' '[:lower:]'); printf '%s\n' "$id" > "$RUN/p$n/$task.id"
  mkdir -p "$RUN/p$n/$task"
  "$R" run -s "$SESSION" --focus=false --keep-open --json --cwd "$cwd" \
    --label "support-p$n-$task" -- sh "$S/scripts/run_worker.sh" "$task" "$RUN/p$n/$task" -- \
    "$PI" --session-id "$id" --model anthropic/claude-sonnet-5-5 \
    --thinking medium --tools +codemode $extra --print -- \
    "Read $RUN/p$n/$task.brief and follow it. Write the full report to $RUN/p$n/$task/report.md. Reply with the verdict only." \
    > "$RUN/p$n/$task.json"
  jq -er '.block_ids[0]' "$RUN/p$n/$task.json" > "$RUN/p$n/$task.block"
}
# Example, phase 0:
ordelo_launch_pi_worker peer-core  "$P_WT"  0
ordelo_launch_pi_worker rider-taps "$OA_WT" 0
# Reviewer, read-only, after integration:
ordelo_launch_pi_worker review "$OA" 0 "--exclude-tools edit,write"
# Wait, then read only the verdict:
for task in peer-core rider-taps; do
  "$R" wait --for 10m "$(cat "$RUN/p0/$task.block")" || true
  head -c 600 "$RUN/p0/$task/stdout.txt" 2>/dev/null || echo "inspect $task before any retry"
done
```

A timeout or blank stdout is inconclusive: inspect bounded stderr, the exact session events and the pane state before retrying. To repair, resume the exact Pi UUID only after the prior run exited, with a new output directory and block. Leave panes open. Track task, block, Pi session, model and thinking level, cwd, permitted files, report path, exit code and integration verdict in `$RUN/ledger.md`.

**Agent-tool fallback.** Spawn each worker with the Agent tool: `subagent_type: "general-purpose"`, `model: "sonnet"`, `effort: "medium"`, background on, and the same brief text, which names the worktree to `cd` into. Do not use the tool's own `isolation: "worktree"`, because it covers one repository only and the worktrees above cover both. The reviewer uses a read-only agent type with the same model and effort. The same chat-hygiene rule applies: the report goes to a file and the reply is a verdict.

## Integration checklist

- Review every diff independently, including new files that `git diff` hides. Verify the existing tool lists and event-only restrictions from source. Check direct provider sends, model-visible secrets, role checks, quoting, non-idempotent retries and conflicting schema changes.
- Use the project `telegram-api` and `telegram-vertification-loop` skills for new Telegram interactions, `database-operations` and `ordelo-sql-test-db` for SQL, `rex-cli-verification` for compact local log evidence and `verify-test-order-local-setup` for each Chrome run. Read the current instructions from disk.
- Keep the peer and OrdeloAgent importable. Apply SQL in dependency order: new database objects first, compatible OrdeloAgent handlers next, peer callers last.
- Before live testing, check from the logs that the servers on 3100, 3101 and 3000 reloaded the integrated files. No owner server restarts or route changes unless the owner asks.
- A fresh review after material repairs, and the final review after phase 4 on the whole branch (`feature/wa-support` against its starting commit in each repository).
