# Agent threads: list recent, read messages

Two read-only scripts in `scripts/`. Use them in order: pick the thread, then read it. Prepare the shell first (`source .venv/bin/activate && export PYTHONPATH="$PWD" && envLoad`, see `docs/local-testing-runbook.md`).

## 1. Find the thread: `recent_threads.py`

Lists the `thread` table, newest `last_access_dtts` first, joined to `delivery_dispatch` (order, dispatch status, channel) and `rider_master` (name).

```bash
python .claude/skills/database-operations/scripts/recent_threads.py                       # last 15
python .claude/skills/database-operations/scripts/recent_threads.py -n 30 --active        # only open threads
python .claude/skills/database-operations/scripts/recent_threads.py --agent ORDELO        # rider delivery threads only
python .claude/skills/database-operations/scripts/recent_threads.py --rider <rider_id>
python .claude/skills/database-operations/scripts/recent_threads.py --order STRK-PWYG-20  # thread of one order
python .claude/skills/database-operations/scripts/recent_threads.py --json
```

- The id prefix is the agent. `ORDELO-dispatch-<dispatch_id>` is a rider's delivery thread (one per assignment, [ADR 0012](../../../../docs/adr/0012-rider-threads-follow-dispatch-assignments.md)); only these carry an order and dispatch. `ELAS-…`, `WEB-…` and `ORDELO_WA-…` are customer or restaurant chats (order shows `-`). Chat threads crowd the default list, so use `--agent ORDELO` for deliveries.
- `open` is `is_active`; a closed thread is never run again. `rider` is `?` when the recipient is not a rider (web customers).
- Show the owner a short table (last access, open, agent, rider, order, thread id) and ask which one they want.
- Same client rule as the rest of this skill: anon first, service role on a permission error (`--service` skips the anon attempt; say when you fell back). RLS can silently return nothing, so retry with `--service` before saying there are no threads.

## 2. Read it: `thread_messages.py <thread_id>`

Wraps `debug_thread` in `ordelo/agents/agent_runner.py` (thread lookup, then the LangGraph checkpoint via `AsyncPostgresSaver`). It never touches, runs or re-opens the thread, and works for rider and chat threads alike. It supersedes the older `scripts/debug_thread_messages.py`, which prints newest-first and drops tool calls.

```bash
python .claude/skills/database-operations/scripts/thread_messages.py ORDELO-dispatch-1675
python .claude/skills/database-operations/scripts/thread_messages.py <thread_id> --last 10
python .claude/skills/database-operations/scripts/thread_messages.py <thread_id> --no-tools   # only human / AI text
python .claude/skills/database-operations/scripts/thread_messages.py <thread_id> --json
python .claude/skills/database-operations/scripts/thread_messages.py <thread_id> --state      # also non-message state values
```

Output is chronological: `[n] role` (`human`, `ai`, `tool:<name>`, `system`), the content, and `-> tool(args)` for each tool call.

- Content starting `/dontRespond` or `/DoNotRespond` is a note or tool result the agent must not send on; the rider or customer never saw it.
- An `ai` turn with a tool call and empty content is the agent acting, not replying; the next `tool:` entry is the result. `--no-tools` hides these, so use the full view when asked "why did it do X".
- `Thread not found`: typo or wrong environment (`python -m ordelo_env status`). "No messages": the thread never ran or its checkpoint was pruned.
- Messages carry rider and customer phone numbers and confirmation codes. Quote only what the question needs; leave phone numbers and codes out unless asked.
