"""Full read-only report for one order: customer, channel, items, price breakdown, payment,
restaurant confirmation, rider offers/responses/reminders, assignment and profit.

Usage (repo root, venv active, PYTHONPATH=$PWD, envLoad done):
    python .claude/skills/order-details/scripts/order_details.py CHAI-WNYB-33
    python .claude/skills/order-details/scripts/order_details.py CHAI-WNYB-33 --json
    python .claude/skills/order-details/scripts/order_details.py CHAI-WNYB-33 --service

Tables read: food_order, order_item, payment_event, delivery_summary, delivery_detail,
delivery_dispatch, delivery_option, rider_offer_alert, customer_master, restaurant_master,
rider_master, takeaway_summary. Anon client first, service role on a permission error
(same helper as the database-operations skill).
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "database-operations" / "scripts"))
from _bootstrap import execute_with_fallback  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("order_number", help="e.g. CHAI-WNYB-33 (or just WNYB-33)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--service", action="store_true", help="skip the anon attempt")
    a = ap.parse_args()
    svc = a.service

    def q(table, col, val, cols="*", many=True):
        r = execute_with_fallback(lambda c: c.table(table).select(cols).eq(col, val).execute(), service=svc).data
        return r if many else (r[0] if r else None)

    on = a.order_number
    fo = q("food_order", "order_number", on, many=False)
    if not fo and on.count("-") == 1:  # bare order_id given
        fo = q("food_order", "order_id", on, many=False)
        on = fo["order_number"] if fo else on
    ds = q("delivery_summary", "order_number", on, many=False)
    ts = q("takeaway_summary", "order_number", on, many=False)
    if not (fo or ds or ts):
        print(f"No order found for {a.order_number} (typo, or RLS hid it: retry with --service).")
        return 1
    oid = (fo or {}).get("order_id")
    rest_ref = (ds or ts or {}).get("rest_ref") or on.split("-")[0]
    cust_id = (fo or {}).get("recipient") or (ds or {}).get("customer_id")

    items = q("order_item", "order_id", oid) if oid else []
    pay = q("payment_event", "order_id", oid) if oid else []
    detail = q("delivery_detail", "order_number", on)
    disp = sorted(q("delivery_dispatch", "order_number", on), key=lambda d: d["dtts"])
    opts = q("delivery_option", "order_number", on)
    alerts = [x for x in q("rider_offer_alert", "order_number", on) if x["kind"] == "reminder"]
    cust = q("customer_master", "cust_id", cust_id, many=False) if cust_id else None
    rest = q("restaurant_master", "rest_ref", rest_ref, "rest_ref,rest_name,mode,public_phone", many=False)
    riders = {}
    for d in disp:
        r = q("rider_master", "rider_id", d["rider_id"], "rider_id,rider_name", many=False)
        riders[d["rider_id"]] = (r or {}).get("rider_name", "?")

    sent = {}
    for x in alerts:
        if x["status"] == "sent":
            sent[x["dispatch_id"]] = sent.get(x["dispatch_id"], 0) + 1

    def outcome(d):
        return {"assigned": "ACCEPTED", "declined": "DECLINED", "unassigned": "no response"}.get(d["status"], d["status"])

    rider_rows = [{
        "rider": riders[d["rider_id"]], "rider_id": d["rider_id"], "dispatch_id": d["dispatch_id"],
        "vehicle": d["vehicle_type"], "channel": d["channel"], "offered_at": d["dtts"],
        "response": outcome(d), "responded_at": d["status_update_dtts"],
        "decline_reason": d["reason_for_decline"], "reminders_sent": sent.get(d["dispatch_id"], 0),
    } for d in disp]

    winner = next((d for d in detail if d.get("rider_id")), None)
    chosen_opt = next((o for o in opts if winner and o["vehicle_type"] == winner["vehicle_type"]), None)
    report = {
        "order": {"order_number": on, "type": (fo or {}).get("action"), "placed_at": (fo or {}).get("order_dtts"),
                  "channel": (fo or {}).get("origin_channel"), "storefront": (fo or {}).get("storefront"),
                  "payment_mode": (fo or {}).get("payment_mode"), "notes": (fo or {}).get("notes"),
                  "kitchen_note": (fo or {}).get("kitchen_note"),
                  "status": (ds or ts or {}).get("status"), "pickup_time": (ds or {}).get("pickup_time"),
                  "restaurant_confirmation": (ds or {}).get("restaurant_confirmation_status")},
        "restaurant": rest, "customer": cust and {k: cust.get(k) for k in
                  ("cust_id", "cust_name", "cust_email", "building_name", "house_number", "street_name", "city", "postcode")},
        "items": [{k: i.get(k) for k in ("product_name", "quantity", "price", "modifications")} for i in items],
        "price": {k: (fo or {}).get(k) for k in ("total_price", "service_charge", "delivery_fee", "small_order_fee",
                  "final_order_value", "rest_cost", "commission_rate", "payment_status")},
        "payments": [{k: p.get(k) for k in ("kind", "amount_pence", "payment_intent_id", "received_at")} for p in pay],
        "delivery_address": (ds or {}).get("customer_address"),
        "assigned": winner and {"rider": riders.get(winner["rider_id"]), "vehicle": winner["vehicle_type"],
                                "status": winner["status"], "payout": winner["rider_payout"], "distance": winner["distance"]},
        "profit_breakdown": chosen_opt and chosen_opt["breakdown"],
        "vehicle_rounds": [{"vehicle": d["vehicle_type"], "status": d["status"]} for d in detail],
        "rider_offers": rider_rows,
    }
    if a.json:
        print(json.dumps(report, indent=2, default=str))
        return 0

    o = report["order"]
    print(f"\n=== {on} · {(rest or {}).get('rest_name')} · {o['type']} · {o['status']} ===")
    print(f"Placed {o['placed_at']} via {o['channel']} ({o['storefront']}), payment mode {o['payment_mode']}")
    print(f"Restaurant confirmation: {o['restaurant_confirmation']}   Pickup: {o['pickup_time']}")
    c = report["customer"]
    if c:
        print(f"Customer: {c['cust_name']} ({c['cust_id']}) {c['cust_email'] or ''} | "
              f"{c['building_name'] or c['house_number'] or ''} {c['street_name']}, {c['city']} {c['postcode']}")
    if o["notes"] or o["kitchen_note"]:
        print(f"Notes: {o['notes']} / kitchen: {o['kitchen_note']}")
    print("\nItems:")
    for i in report["items"]:
        print(f"  {i['quantity']} x {i['product_name']:<30} £{i['price']}  {i['modifications'] or ''}")
    p = report["price"]
    print(f"\nPrice: items £{p['total_price']} + service £{p['service_charge']} + delivery £{p['delivery_fee']} "
          f"+ small-order £{p['small_order_fee']} = customer paid £{p['final_order_value']}  [{p['payment_status']}]")
    for x in report["payments"]:
        print(f"  payment {x['kind']}: £{(x['amount_pence'] or 0) / 100:.2f} at {x['received_at']}")
    b = report["profit_breakdown"]
    if b:
        print(f"Split ({winner['vehicle_type']}): restaurant £{p['rest_cost']}, commission £{b['commission']}, "
              f"rider payout £{b['driver_payout']}, card fee £{b['payment_processing_fee']}, PROFIT £{b['profit']}")
    if winner:
        w = report["assigned"]
        print(f"\nDelivered/assigned to: {w['rider']} ({w['vehicle']}, {w['status']}), payout £{w['payout']}, {w['distance']} mi")
    print("Vehicle rounds: " + ", ".join(f"{v['vehicle']}={v['status']}" for v in report["vehicle_rounds"]))
    print(f"\nRider offers ({len(rider_rows)}): {sum(r['response']=='ACCEPTED' for r in rider_rows)} accepted, "
          f"{sum(r['response']=='DECLINED' for r in rider_rows)} declined, "
          f"{sum(r['response']=='no response' for r in rider_rows)} no response")
    for r in rider_rows:
        print(f"  {r['rider']:<16} {r['vehicle']:<9} {r['channel']:<9} {r['response']:<12} reminders={r['reminders_sent']}"
              + (f"  at {r['responded_at']}" if r['responded_at'] else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
