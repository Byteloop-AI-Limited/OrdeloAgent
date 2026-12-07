import re
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
JOB_SQL_PATH = (
    REPOSITORY_ROOT
    / "ordelo_datamodels"
    / "agent_threads"
    / "job_terminate_stale_active_threads.sql"
)
INDEX_SQL_PATH = (
    REPOSITORY_ROOT
    / "ordelo_datamodels"
    / "migrations"
    / "add_stale_thread_dispatch_index.sql"
)


def _new_job_definition() -> str:
    """Only the active job's definition: the file also keeps the old, unscheduled job_terminate_stale_active_threads()."""
    text = JOB_SQL_PATH.read_text()
    start = re.search(r"CREATE OR REPLACE FUNCTION (public\.)?job_terminate_stale_active_threads_new\b", text).start()
    nxt = re.search(r"CREATE OR REPLACE FUNCTION", text[start + 10 :])
    return text[start : start + 10 + nxt.start()] if nxt else text[start:]


def _squash(text: str) -> str:
    """Layout-independent SQL text (pg_format owns the layout): lower case, no whitespace, no ``public.``."""
    return re.sub(r"\s+", "", text.lower()).replace("public.", "")


def test_stale_thread_job_owns_selection_and_dispatch_contract():
    sql = _squash(_new_job_definition())

    assert _squash("RETURNS JSONB") in sql
    assert _squash("upper(split_part(t.thread_id, '-', 1))") in sql
    assert _squash("rm.rest_stale_active_threads_minutes") in sql
    assert _squash("c.checkpoint_ns = ''") in sql
    assert _squash("ORDER BY c.checkpoint_id DESC") in sql
    assert _squash("w.retain_thread_value = 'true'::jsonb") in sql
    assert _squash("oc.config_key = s.rest_ref || '_APP_URL'") in sql
    assert _squash("'observed_last_access_dtts'") not in sql
    assert _squash("'observed_checkpoint_id'") not in sql
    assert _squash("|| '/thread-hooks/'") in sql
    assert _squash("|| '/terminate-stale-active-threads'") in sql
    assert _squash("ORDELO_APP_URL") not in sql


def test_stale_thread_job_is_not_invoked_while_loading_definition():
    executable_lines = [
        line.strip().lower()
        for line in JOB_SQL_PATH.read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("--")
    ]

    for name in ("job_terminate_stale_active_threads", "job_terminate_stale_active_threads_new"):
        assert f"select {name}();" not in executable_lines
        assert f"select * from {name}();" not in executable_lines


def test_stale_thread_dispatch_index_supports_prefix_and_age_lookup():
    sql = INDEX_SQL_PATH.read_text()

    assert "CREATE INDEX CONCURRENTLY IF NOT EXISTS" in sql
    assert "upper(split_part(thread_id, '-', 1))" in sql
    assert "last_access_dtts" in sql
    assert "WHERE is_active IS TRUE" in sql


def test_peer_branch_posts_idle_peer_threads_directly_and_independently():
    raw = _new_job_definition()
    sql = _squash(raw)
    # restaurant batches keep the peer fence
    assert _squash("AND t.agent IS DISTINCT FROM 'ORDELO_WA'") in sql
    assert _squash("AND upper(split_part(t.thread_id, '-', 1)) <> 'ORDELO_WA'") in sql
    # the peer branch: its own config, selector, hook, result and exception handler
    assert _squash("oc.config_key = 'ORDELO_WA_APP_URL'") in sql
    assert _squash("public.ordelo_wa_idle_threads (50)") in sql
    assert _squash("|| '/conversation-idle-wake'") in sql
    assert _squash("'ordelo_wa_result', v_peer_result") in sql
    branch = raw[raw.index("ORDELO_WA peer branch"):]
    assert "EXCEPTION" in branch and "WHEN OTHERS THEN" in branch
    assert raw.index("ORDELO_WA peer branch") > raw.index("END LOOP;")  # after, and outside, the restaurant loop
