"""elas_run.py (verify-test-order skill, section 9): the thread close is all-or-nothing and output holds no phone number."""

import importlib.util
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / ".claude/skills/verify-test-order-local-setup/scripts/elas_run.py"
)
spec = importlib.util.spec_from_file_location("elas_run", SCRIPT)
elas_run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(elas_run)


class FakeConn:
    def __init__(self, rows):
        self.rows, self.rolled_back = rows, False

    def execute(self, _sql, _params=None):
        return self

    def fetchall(self):
        return self.rows

    def rollback(self):
        self.rolled_back = True


def test_close_threads_refuses_and_rolls_back_when_the_count_changed(capsys):
    conn = FakeConn([{"thread_id": "a"}, {"thread_id": "b"}])
    assert elas_run.close_threads(conn, expect=1) == 1
    assert conn.rolled_back
    assert "Nothing changed" in capsys.readouterr().out


def test_close_threads_keeps_the_approved_count():
    conn = FakeConn([{"thread_id": "a"}])
    assert elas_run.close_threads(conn, expect=1) == 0
    assert not conn.rolled_back


def test_only_recent_orders_block_the_run(capsys):
    old = {"order_number": "ELAS-OLDX-20", "kind": "delivery", "status": "assigned", "recent": False, "created": "2026-02-03 10:50:50"}
    new = {**old, "order_number": "CHKS-NEWX-20", "recent": True}
    assert elas_run.open_work(FakeConn([old]), 24) == 0
    assert elas_run.open_work(FakeConn([new, old]), 24) == 1
    out = capsys.readouterr().out
    assert "CHKS-NEWX-20" in out and "ELAS-OLDX-20" not in out


def test_thread_listing_masks_phone_numbers(capsys):
    elas_run.threads(FakeConn([{"thread_id": "ELAS-447700900123-1", "last_access": "2026-12-20 19:38:00"}]))
    assert "447700900123" not in capsys.readouterr().out
