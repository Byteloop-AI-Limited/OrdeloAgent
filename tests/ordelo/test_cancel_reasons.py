"""ordelo/cancel_reasons.py: the typed wrapper over rider_cancel_reasons / rider_cancel_reason_set.

The rules are proven against Postgres in tests/sql/test_rider_cancel_reason_sql.py; here: argument names, every result,
the fallback list, a malformed response failing loudly, and the overwatch alert on RECORDED only.
"""

from __future__ import annotations

import pytest

from ordelo import cancel_reasons as cr

from .fake_cancel_reasons import FakeCancelReasonDb

RIDER = "447700900001"


@pytest.fixture
def db(monkeypatch):
    return FakeCancelReasonDb().install(monkeypatch)


class Alerts:
    def __init__(self, fail=False):
        self.lines: list[str] = []
        self.fail = fail

    async def __call__(self, text):
        self.lines.append(text)
        if self.fail:
            raise RuntimeError("whatsapp down")


async def test_reasons_come_from_the_rpc_in_order(db):
    db.reason_list = [{"code": "zeta", "label": "Z"}, {"code": "alpha", "label": "A"}]
    assert await cr.reasons() == [cr.CancelReason("zeta", "Z"), cr.CancelReason("alpha", "A")]
    assert db.calls == [("rider_cancel_reasons", {})]


async def test_reasons_fall_back_to_the_defaults_when_the_rpc_fails(db):
    db.fail_reasons = True
    assert await cr.reasons() == list(cr.DEFAULT_REASONS)
    assert [r.code for r in cr.DEFAULT_REASONS] == ["vehicle", "far", "personal", "restaurant", "other"]


async def test_reasons_fall_back_when_the_list_is_empty_or_malformed(db):
    db.reason_list = []
    assert await cr.reasons() == list(cr.DEFAULT_REASONS)


async def test_the_default_list_matches_the_fake_and_so_the_sql_default(db):
    assert await cr.reasons() == list(cr.DEFAULT_REASONS)


async def test_recorded_sends_the_rpc_arguments_and_one_alert(db):
    did = db.add(5, RIDER, order_number="STRK-9")
    alerts = Alerts()
    out = await cr.record(did, RIDER, "far", alert=alerts)
    assert out == cr.ReasonOutcome(cr.RECORDED, 5, "STRK-9", "far", "Too far / wrong area")
    assert db.calls == [("rider_cancel_reason_set", {"p_dispatch_id": 5, "p_rider_id": RIDER, "p_code": "far"})]
    assert db.reason_of(5) == "Too far / wrong area"
    assert alerts.lines == ["📝 Cancel reason · order STRK-9 · dispatch 5 · …0001: Too far / wrong area"]


async def test_already_set_keeps_the_first_reason_and_sends_no_alert(db):
    did = db.add(reason="Vehicle problem")
    alerts = Alerts()
    out = await cr.record(did, RIDER, "far", alert=alerts)
    assert (out.result, out.label) == (cr.ALREADY_SET, "Vehicle problem")
    assert db.reason_of(did) == "Vehicle problem"
    assert alerts.lines == []


async def test_a_legacy_not_given_value_is_overwritten(db):
    did = db.add(reason="not given (next job started)")
    assert (await cr.record(did, RIDER, "other", alert=Alerts())).result == cr.RECORDED
    assert db.reason_of(did) == "Something else"


@pytest.mark.parametrize("case, expected", [
    ("not_found", cr.NOT_FOUND),
    ("not_yours", cr.NOT_YOURS),
    ("not_cancelled_status", cr.NOT_CANCELLED),
    ("not_cancelled_no_thread", cr.NOT_CANCELLED),
    ("unknown_code", cr.UNKNOWN_CODE),
])
async def test_every_other_result_sends_no_alert_and_stores_nothing(db, case, expected):
    alerts = Alerts()
    did, rider, code = 1, RIDER, "vehicle"
    if case == "not_found":
        did = 404
    elif case == "not_yours":
        db.add(1, "447700900002")
    elif case == "not_cancelled_status":
        db.add(1, RIDER, status="assigned")
    elif case == "not_cancelled_no_thread":
        db.add(1, RIDER, thread_id=None)
    else:
        db.add(1, RIDER)
        code = "nope"
    out = await cr.record(did, rider, code, alert=alerts)
    assert out.result == expected and out.dispatch_id == did
    assert alerts.lines == []
    if did in db.dispatches:
        assert db.reason_of(did) is None


async def test_a_failing_alert_does_not_break_record(db):
    did = db.add()
    out = await cr.record(did, RIDER, "vehicle", alert=Alerts(fail=True))
    assert out.result == cr.RECORDED


async def test_an_rpc_error_propagates(db):
    db.add()
    db.fail_record = True
    with pytest.raises(RuntimeError, match="down"):
        await cr.record(1, RIDER, "vehicle", alert=Alerts())


async def test_a_response_without_result_fails_loudly(db):
    db.add()
    db.bad_shape = True
    with pytest.raises(RuntimeError, match="unexpected rider_cancel_reason_set response"):
        await cr.record(1, RIDER, "vehicle", alert=Alerts())


async def test_a_custom_store_is_used_and_the_default_alert_is_alert_ops(monkeypatch):
    sent: list[str] = []

    async def fake_alert(text):
        sent.append(text)

    monkeypatch.setattr(cr, "alert_ops", fake_alert)

    class Store:
        async def reasons(self):
            return [cr.CancelReason("x", "X")]

        async def record(self, dispatch_id, rider_id, code):
            return cr.ReasonOutcome(cr.RECORDED, dispatch_id, "O-1", code, "X")

    assert await cr.reasons(Store()) == [cr.CancelReason("x", "X")]
    assert (await cr.record(7, RIDER, "x", store=Store())).label == "X"
    assert sent == ["📝 Cancel reason · order O-1 · dispatch 7 · …0001: X"]
