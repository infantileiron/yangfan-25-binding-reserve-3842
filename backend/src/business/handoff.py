from collections import defaultdict

from . import receipts


def allocate(pending, estimates, budget):
    priority = sorted(zip(pending, estimates), key=lambda pair: (
        -pair[0]["spine_damage"], -pair[1], pair[0]["sample_id"]))
    balance = int(budget)
    result = []
    for row, predicted in priority:
        forecast = round(float(predicted))
        if forecast < 80:
            decision, reserved = "站点统筹", 0
        elif forecast <= balance:
            decision, reserved = "已拨", forecast
        else:
            decision, reserved = "额度待议", 0
        balance -= reserved
        result.append({"sample_id": row["sample_id"], "receipt_id": receipts.receipt_id_of(row),
                       "station": row["station"],
                       "spine_damage": row["spine_damage"], "forecast": forecast,
                       "reserved": reserved, "decision": decision})
    return result, balance


def is_pending_decision(decision: str) -> bool:
    """待议族：预算不足的「额度待议」与双估法分歧的「待议」。"""
    return bool(decision) and "待议" in decision


def project_handoff(result):
    rows = result["rows"]
    grouped = defaultdict(lambda: {"reserved": 0, "to_discuss": [], "station_managed": [],
                                   "verified": [], "disputed": []})
    for row in rows:
        station = grouped[row["station"]]
        station["reserved"] += row["reserved"]
        decision = row["decision"]
        if is_pending_decision(decision):
            station["to_discuss"].append(row["sample_id"])
        if decision == receipts.DECISION_METHOD_PENDING:
            station["disputed"].append(row["sample_id"])
        if decision == "站点统筹":
            station["station_managed"].append(row["sample_id"])
        if decision == receipts.DECISION_VERIFIED:
            station["verified"].append(row["sample_id"])
    return {"rows": rows, "stations": dict(sorted(grouped.items())),
            "remaining": next(metric["value"] for metric in result["metrics"] if metric["label"] == "拨备余额（元）")}
