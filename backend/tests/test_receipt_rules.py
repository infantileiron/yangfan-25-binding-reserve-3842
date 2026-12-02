"""收据六条业务口径的纯函数测试（不依赖数据库 / Redis / 网络）。"""

import pytest

from src.business import receipts as r


# ---- 规则 1/2：已知实付扣票面、余款估未知单、零元照算 -----------------------

def test_settle_deducts_known_including_zero_and_splits_residual():
    lines = [
        {"sample_id": "A", "cost": 300},
        {"sample_id": "B", "cost": 0},          # 零元是已知实付，必须参与扣减
        {"sample_id": "C", "cost": None},
        {"sample_id": "D", "cost": None},
    ]
    snap = r.settle_receipt("R1", 1000, lines)
    assert snap["known_total"] == 300
    assert snap["zero_count"] == 1
    assert snap["residual"] == 700
    estimates = {ln["sample_id"]: ln["estimate"] for ln in snap["lines"]}
    assert estimates["A"] == 300 and estimates["B"] == 0
    assert estimates["C"] == 350 and estimates["D"] == 350  # 均分
    assert sum(estimates[c] for c in ("C", "D")) == 700
    assert {ln["sample_id"]: ln["fee_status"] for ln in snap["lines"]} == {
        "A": r.FEE_VERIFIED, "B": r.FEE_VERIFIED, "C": r.FEE_OPEN, "D": r.FEE_OPEN}


def test_residual_allocation_largest_remainder_sums_exactly():
    shares = r.allocate_residual(10, [1, 1, 1])
    assert sum(shares) == 10 and shares == [4, 3, 3]  # 最大余数、稳定顺序
    shares_w = r.allocate_residual(100, [1, 2, 3])
    assert sum(shares_w) == 100
    assert shares_w == [17, 33, 50]


def test_zero_residual_estimates_all_zero():
    snap = r.settle_receipt("R0", 500, [
        {"sample_id": "A", "cost": 500},
        {"sample_id": "B", "cost": None},
    ])
    assert snap["residual"] == 0
    assert {ln["sample_id"]: ln["estimate"] for ln in snap["lines"]}["B"] == 0


def test_known_exceeding_face_is_rejected():
    with pytest.raises(r.ReceiptError):
        r.settle_receipt("RBAD", 100, [{"sample_id": "A", "cost": 120}])


def test_weighted_residual_uses_model_weights_for_unknown_only():
    lines = [{"sample_id": "K", "cost": 100}, {"sample_id": "U1", "cost": None},
             {"sample_id": "U2", "cost": None}]
    # 与 lines 等长的权重；已知行权重被忽略
    snap = r.settle_receipt("RW", 500, lines, weights=[999, 1, 3])
    est = {ln["sample_id"]: ln["estimate"] for ln in snap["lines"]}
    assert est["U1"] == 100 and est["U2"] == 300  # 余款 400 按 1:3
    assert est["K"] == 100


def test_settle_dataset_requires_consistent_face():
    rows = [
        {"sample_id": "A", "receipt_id": "R1", "receipt_amount": 100, "cost": 60},
        {"sample_id": "B", "receipt_id": "R1", "receipt_amount": 120, "cost": None},
    ]
    with pytest.raises(r.ReceiptError):
        r.settle_dataset(rows)


# ---- 规则 3：同收据整组留出 ---------------------------------------------------

def test_group_cohesion_rejects_receipt_split_across_stages():
    rows = [
        {"sample_id": "A", "receipt_id": "R1", "split": "参考", "cost": 1},
        {"sample_id": "B", "receipt_id": "R1", "split": "留出", "cost": 2},
    ]
    with pytest.raises(r.ReceiptError, match="R1"):
        r.check_group_cohesion(rows)
    ok = [
        {"sample_id": "A", "receipt_id": "R1", "split": "参考"},
        {"sample_id": "B", "receipt_id": "R1", "split": "参考"},
        {"sample_id": "C", "receipt_id": "R2", "split": "留出"},
    ]
    splits = r.check_group_cohesion(ok)
    assert splits["R1"] == {"参考"} and splits["R2"] == {"留出"}


def test_grouped_partition_keeps_receipts_whole():
    ids = [f"R{i:02d}" for i in range(1, 13)]
    train, holdout = r.grouped_partition(ids, holdout_ratio=0.25, seed=7)
    assert not (set(train) & set(holdout))
    assert set(train) | set(holdout) == set(ids)
    # 确定性
    assert r.grouped_partition(ids, 0.25, seed=7) == (train, holdout)


def test_receipt_loo_prediction_is_face_minus_other_knowns():
    rows = [
        {"sample_id": "A", "receipt_id": "R1", "receipt_amount": 1000, "cost": 300},
        {"sample_id": "B", "receipt_id": "R1", "receipt_amount": 1000, "cost": 700},
    ]
    pred = r.receipt_loo_predictions(rows)
    assert pred["A"] == 300 and pred["B"] == 700


# ---- 规则 4：双估法分歧待议、一致照常拨备 -------------------------------------

def test_adjudicate_straddle_threshold_is_disputed():
    verdict = r.adjudicate_order("X", forecast_a=150, forecast_b=56, threshold=80)
    assert verdict["disputed"] is True
    assert verdict["decision"] == r.DECISION_METHOD_PENDING


def test_adjudicate_consensus_low_and_fund():
    low = r.adjudicate_order("X", 40, 52)
    assert low["disputed"] is False and low["decision"] == r.DECISION_STATION
    fund = r.adjudicate_order("Y", 96, 116)
    assert fund["disputed"] is False and fund["decision"] == "consensus_fund"
    # 恰好 80 元视为应拨
    edge = r.adjudicate_order("Z", 80, 80)
    assert edge["decision"] == "consensus_fund"


def test_reconcile_allocation_disputed_excluded_and_budget_deducted_in_order():
    pending = [
        {"sample_id": "P1", "station": "东廊", "spine_damage": 0.94},  # 高脊损
        {"sample_id": "P2", "station": "北埠", "spine_damage": 0.84},
        {"sample_id": "P3", "station": "桥南", "spine_damage": 0.73},  # 分歧单
        {"sample_id": "P4", "station": "松岭", "spine_damage": 0.31},  # 低额一致
        {"sample_id": "P5", "station": "西桥", "spine_damage": 0.90, "cost": 200},  # 票内已知
    ]
    primary = {"P1": 420, "P2": 100, "P3": 150, "P4": 40}
    secondary = {"P1": 410, "P2": 120, "P3": 56, "P4": 52}
    rows, balance, verdicts = r.reconcile_allocation(pending, primary, secondary, budget=600)
    by_id = {row["sample_id"]: row for row in rows}
    assert by_id["P3"]["decision"] == "待议" and by_id["P3"]["reserved"] == 0
    assert by_id["P5"]["decision"] == "已核实" and by_id["P5"]["forecast"] == 200
    assert by_id["P4"]["decision"] == "站点统筹"
    # 扣减顺序按脊损：P1(420) 先拨，余额 180；P2(100) 再拨，余额 80
    assert by_id["P1"]["decision"] == "已拨" and by_id["P1"]["reserved"] == 420
    assert by_id["P2"]["decision"] == "已拨" and by_id["P2"]["reserved"] == 100
    assert balance == 80
    assert {v["sample_id"] for v in verdicts if v["disputed"]} == {"P3"}


def test_reconcile_budget_shortfall_marks_budget_pending():
    pending = [{"sample_id": "P1", "station": "东廊", "spine_damage": 0.9}]
    rows, balance, _ = r.reconcile_allocation(
        pending, {"P1": 500}, {"P1": 600}, budget=300)
    assert rows[0]["decision"] == "额度待议" and rows[0]["reserved"] == 0 and balance == 300


def test_tie_criterion():
    assert r.methods_indistinguishable(12.57, 12.81) is True   # 相对差 ~1.9%
    assert r.methods_indistinguishable(10.0, 20.0) is False


# ---- 规则 5/6：入账幂等载荷与冲销状态机 ---------------------------------------

def test_normalize_payload_checksum_stable_and_settles():
    payload = {
        "receipt_no": "R-1", "station": "东廊", "face_amount": 1000,
        "lines": [{"sample_id": "A", "cost": 300}, {"sample_id": "B", "cost": None}],
    }
    norm = r.normalize_receipt_payload(payload)
    assert norm["checksum"] == r.receipt_checksum({
        "receipt_no": "R-1", "station": "东廊", "face_amount": 1000.0,
        "lines": [{"sample_id": "A", "station": None, "books": None, "spine_damage": None,
                   "volunteer_hours": None, "cost": 300.0},
                  {"sample_id": "B", "station": None, "books": None, "spine_damage": None,
                   "volunteer_hours": None, "cost": None}]})
    again = r.normalize_receipt_payload(payload)
    assert again["checksum"] == norm["checksum"]
    assert norm["lines"][1]["estimate"] == 700


def test_normalize_rejects_duplicate_lines_and_missing_no():
    with pytest.raises(r.ReceiptError):
        r.normalize_receipt_payload({"receipt_no": "", "face_amount": 10, "lines": [{"sample_id": "A"}]})
    with pytest.raises(r.ReceiptError):
        r.normalize_receipt_payload({
            "receipt_no": "R", "face_amount": 10,
            "lines": [{"sample_id": "A"}, {"sample_id": "A"}]})


def test_reversal_resets_open_fees_and_invalidates_estimates():
    norm = r.normalize_receipt_payload({
        "receipt_no": "R-REV", "face_amount": 800,
        "lines": [{"sample_id": "K", "cost": 200}, {"sample_id": "U", "cost": None}],
    })
    record = {"receipt_no": norm["receipt_no"], "face_amount": norm["face_amount"],
              "status": norm["status"], "lines": norm["lines"], "settlement": norm["settlement"]}
    assert record["lines"][1]["estimate"] == 600
    reversed_rec = r.apply_receipt_reversal(record, actor="reviewer@demo.local", note="冲销")
    assert reversed_rec["status"] == r.RECEIPT_REVERSED
    open_line = next(ln for ln in reversed_rec["lines"] if ln["sample_id"] == "U")
    assert open_line["fee_status"] == r.FEE_OPEN and open_line["estimate"] is None
    kept = next(ln for ln in reversed_rec["lines"] if ln["sample_id"] == "K")
    assert kept["fee_status"] == r.FEE_VERIFIED and kept["estimate"] == 200
    assert reversed_rec["reversed_by"] == "reviewer@demo.local"
    with pytest.raises(r.ReceiptError):
        r.apply_receipt_reversal(reversed_rec, "x")
    with pytest.raises(r.ReceiptError):
        r.recompute_receipt(reversed_rec)
    # 重算在已入账记录上恢复估费
    recomputed = r.recompute_receipt(record)
    assert next(ln for ln in recomputed["lines"] if ln["sample_id"] == "U")["estimate"] == 600
