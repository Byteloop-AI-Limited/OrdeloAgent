"""In-memory mimic of the two cancel-reason RPCs (ordelo_datamodels/dispatch/rider_cancel_reason.sql).

Same six results and rules as the SQL (rider_cancel_reason_set: not_found, not_yours, not_cancelled, unknown_code,
already_set, recorded). Change this fake whenever the RPC changes. The pattern is FakeInviteDb
(tests/channels/telegram/conftest.py). It stands in for client_ordelo_service: `install(monkeypatch)` patches
ordelo.cancel_reasons, and `rpc(name, args).execute().data` answers like Supabase.
"""

from __future__ import annotations

DEFAULTS = [
    {"code": "vehicle", "label": "Vehicle problem"},
    {"code": "far", "label": "Too far / wrong area"},
    {"code": "personal", "label": "Personal emergency"},
    {"code": "restaurant", "label": "Restaurant delay"},
    {"code": "other", "label": "Something else"},
]


class _Resp:
    def __init__(self, data):
        self.data = data


class FakeCancelReasonDb:
    def __init__(self):
        self.reason_list: list[dict] = [dict(r) for r in DEFAULTS]
        self.dispatches: dict[int, dict] = {}
        self.rpc_names: list[str] = []
        self.calls: list[tuple[str, dict]] = []
        self.fail_reasons = False
        self.fail_record = False
        self.bad_shape = False  # answer without a "result"

    def install(self, monkeypatch):
        monkeypatch.setattr("ordelo.cancel_reasons.client_ordelo_service", self)
        return self

    def add(self, dispatch_id=1, rider_id="447700900001", status="declined", thread_id="ORDELO-dispatch-1",
            reason=None, order_number="STRK-TEST-1"):
        self.dispatches[dispatch_id] = dict(rider_id=rider_id, status=status, thread_id=thread_id, reason=reason,
                                            order_number=order_number)
        return dispatch_id

    def reason_of(self, dispatch_id):
        return self.dispatches[dispatch_id]["reason"]

    def _reasons(self, a):
        if self.fail_reasons:
            raise RuntimeError("reasons db down")
        return [dict(r) for r in self.reason_list]

    def _set(self, a):
        if self.fail_record:
            raise RuntimeError("reason db down")
        if self.bad_shape:
            return {"ok": True}
        did, rider, code = a["p_dispatch_id"], a["p_rider_id"], a["p_code"]
        d = self.dispatches.get(did)
        if d is None:
            return {"result": "not_found", "dispatch_id": did}
        if d["rider_id"] != rider:
            return {"result": "not_yours", "dispatch_id": did}
        base = {"dispatch_id": did, "order_number": d["order_number"]}
        if d["status"] != "declined" or d["thread_id"] is None:
            return {"result": "not_cancelled", **base}
        label = next((r["label"] for r in self.reason_list if r["code"] == code), None)
        if label is None:
            return {"result": "unknown_code", **base, "code": code}
        if d["reason"] is not None and not d["reason"].startswith("not given"):
            return {"result": "already_set", **base, "code": code, "label": d["reason"]}
        d["reason"] = label
        return {"result": "recorded", **base, "code": code, "label": label}

    def rpc(self, name, args=None):
        self.rpc_names.append(name)
        self.calls.append((name, args or {}))
        fn = {"rider_cancel_reasons": self._reasons, "rider_cancel_reason_set": self._set}[name]
        data = fn(args or {})
        return type("Q", (), {"execute": lambda self_: _Resp(data)})()
