"""ordelo_surveys/demo/restaurant/guard.py: argument name sent to the RPC and every result shape."""

from __future__ import annotations

import pytest

from ordelo_surveys.demo.restaurant import guard


async def test_awaiting_passes_the_tuid_and_reads_the_count(guard_db):
    guard_db.awaiting(3)
    assert await guard.awaiting_order(111) == guard.AwaitingOutcome("awaiting", 3)
    assert guard_db.calls == [{"p_tuid": 111}]


@pytest.mark.parametrize("result", ["none", "not_linked"])
async def test_none_and_not_linked_have_count_zero(guard_db, result):
    guard_db.answer = {"result": result, "count": 0}
    assert await guard.awaiting_order(5) == guard.AwaitingOutcome(result, 0)


@pytest.mark.parametrize("data", [None, {}, {"result": "maybe"}, {"result": None}, {"result": ["none"]}, {"count": 1}, [{"result": "none"}]])
async def test_an_unknown_answer_raises(guard_db, data):
    guard_db.answer = data
    with pytest.raises(RuntimeError, match="unexpected t_admin_awaiting_order"):
        await guard.awaiting_order(5)


async def test_a_database_error_is_not_swallowed(guard_db):
    guard_db.fail = True
    with pytest.raises(RuntimeError, match="guard db down"):
        await guard.awaiting_order(5)


def test_the_result_vocabulary_is_the_contract():
    assert guard.AWAITING_RESULTS == {"awaiting", "none", "not_linked"}
