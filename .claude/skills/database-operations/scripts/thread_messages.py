"""Print the messages of one agent thread in chronological order (read-only).

Built on `debug_thread` in ordelo/agents/agent_runner.py: it looks the thread up in `thread`, then reads the
LangGraph checkpoint state with the Postgres checkpointer. Nothing is written, no thread is touched or run.

Usage (repo root, venv active, PYTHONPATH=$PWD, envLoad done):
    python .claude/skills/database-operations/scripts/thread_messages.py ELAS-6d8f5f95-c12b-41fe-a2b3-0d913b5a0cb7
    python .claude/skills/database-operations/scripts/thread_messages.py <thread_id> --last 10
    python .claude/skills/database-operations/scripts/thread_messages.py <thread_id> --no-tools     # only human / AI text
    python .claude/skills/database-operations/scripts/thread_messages.py <thread_id> --json
    python .claude/skills/database-operations/scripts/thread_messages.py <thread_id> --state        # also the non-message state

Find the thread id with recent_threads.py.
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bootstrap import ensure_repo_on_path  # noqa: E402

ensure_repo_on_path()

ROLES = {"HumanMessage": "human", "AIMessage": "ai", "ToolMessage": "tool", "SystemMessage": "system"}


def normalise(msg) -> dict:
    """One LangChain message -> plain dict (role, content, tool_calls, tool name)."""
    kind = type(msg).__name__
    out = {"role": ROLES.get(kind, kind), "content": getattr(msg, "content", None)}
    calls = getattr(msg, "tool_calls", None)
    if calls:
        out["tool_calls"] = [{"name": c.get("name"), "args": c.get("args")} for c in calls]
    if kind == "ToolMessage":
        out["tool"] = getattr(msg, "name", None)
    return out


def text(content) -> str:
    if isinstance(content, str):
        return content
    return json.dumps(content, ensure_ascii=False, default=str)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("thread_id")
    ap.add_argument("--last", type=int, help="only the last N messages")
    ap.add_argument("--no-tools", action="store_true", help="hide tool results and tool-call-only AI turns")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--state", action="store_true", help="also print the non-message state values")
    a = ap.parse_args()

    from ordelo.agents.agent_runner import debug_thread

    try:
        state = await debug_thread(a.thread_id, full_state=True)
    except ValueError as exc:
        print(f"{exc}. List threads with recent_threads.py.", file=sys.stderr)
        return 1

    msgs = [normalise(m) for m in state.get("messages", [])]  # full_state: chronological
    if a.no_tools:
        msgs = [m for m in msgs if m["role"] in ("human", "ai", "system") and text(m["content"]).strip()]
    if a.last:
        msgs = msgs[-a.last:]
    other = {k: v for k, v in state.items() if k != "messages"}

    if a.json:
        print(json.dumps({"thread_id": a.thread_id, "messages": msgs, **({"state": other} if a.state else {})},
                         indent=2, ensure_ascii=False, default=str))
        return 0
    if not msgs:
        print(f"{a.thread_id}: no messages in the checkpoint (never ran, or the checkpoint was pruned).")
    for i, m in enumerate(msgs, 1):
        label = m["role"] + (f":{m['tool']}" if m.get("tool") else "")
        print(f"[{i}] {label}")
        body = text(m["content"]).strip()
        if body:
            print("    " + body.replace("\n", "\n    "))
        for c in m.get("tool_calls", []):
            print(f"    -> {c['name']}({json.dumps(c['args'], ensure_ascii=False, default=str)})")
    if a.state and other:
        print("\nstate:")
        print(json.dumps(other, indent=2, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
