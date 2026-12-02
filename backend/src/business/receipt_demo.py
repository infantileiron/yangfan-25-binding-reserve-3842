"""收据场景演示数据（固定种子，可复现）。

构造一条完整的业务故事线，供种子数据与本地验证使用：

- 17 张历史收据（12 参考 + 5 留出），每张 4 张修书单；同张收据的行阶段一致，
  留出按整收据分组；票面金额 = 逐行实付合计 + 票内余款，因此收据余款估法与
  Tweedie 模型在留出收据上的偏差接近（分不出谁更准）；
- 4 张新收据（待处理），每张 2 张新单：一张已有已知实付（其中 RC-NEW-02 的
  已知实付为 0 元，验证「零元照算」），一张费用未知，票面扣减已知实付后的
  余款恰为该未知单的收据估费；
- 4 张未知新单中，RC-P06 的收据估费（150 元）与模型估费（约 56 元）分列
  80 元拨钱门槛两侧，构成唯一的「两估法分歧待议」单；其余未知单两法一致。
"""

from random import Random

STATIONS = ("东廊", "北埠", "桥南", "松岭", "西桥", "内湾")

SEED = 261102

# 新收据规格：(收据号, 已知实付, 未知单的收据余款目标, 未知单特征, 已知单特征)
NEW_RECEIPT_SPECS = (
    ("RC-NEW-01", 260.0, 420, (87, 0.94, 16), (70, 0.80, 20)),
    ("RC-NEW-02", 0.0, 96, (55, 0.84, 12), (40, 0.60, 30)),
    ("RC-NEW-03", 180.0, 150, (63, 0.52, 14), (48, 0.45, 22)),
    ("RC-NEW-04", 120.0, 40, (28, 0.31, 36), (28, 0.42, 17)),
)


def _historical_cost(rng, books, damage, hours):
    """弱特征信号 + 重噪声的费用生成，使两种估法在留出集上难分高下。"""
    base = 60 + 0.6 * books + 120 * damage - 1.2 * hours
    value = max(0.0, base + rng.gauss(0, 55))
    if rng.random() < 0.30:  # 约三成任务没有外请费用（零元是已知实付）
        return 0.0
    return round(value, 2)


def _historical_receipt(rng, split, prefix, index, row_offset):
    receipt_no = f"RC-{prefix}-{index:02d}"
    residual = rng.uniform(0, 170)  # 票面高于逐行实付合计的票内余款
    lines = []
    for li in range(4):
        books = rng.randint(8, 90)
        damage = round(rng.random(), 3)
        hours = rng.randint(9, 54)
        cost = _historical_cost(rng, books, damage, hours)
        lines.append((books, damage, hours, cost))
    face = round(sum(cost for *_, cost in lines) + residual, 2)
    rows = []
    for li, (books, damage, hours, cost) in enumerate(lines):
        rows.append({
            "sample_id": f"RC-{prefix[0]}{index:02d}{li + 1}",
            "split": split,
            "station": STATIONS[(row_offset + li) % len(STATIONS)],
            "books": books,
            "spine_damage": damage,
            "volunteer_hours": hours,
            "cost": cost,
            "receipt_id": receipt_no,
            "receipt_amount": face,
        })
    return rows


def receipt_demo_rows(seed=SEED):
    rng = Random(seed)
    rows = []
    for index in range(1, 13):  # 12 张参考收据 × 4 单 = 48 参考任务
        rows.extend(_historical_receipt(rng, "参考", "REF", index, row_offset=index))
    for index in range(1, 6):   # 5 张留出收据 × 4 单 = 20 留出任务
        rows.extend(_historical_receipt(rng, "留出", "HOLD", index, row_offset=index + 2))

    for ni, (receipt_no, known_cost, unknown_target, unknown_feat, known_feat) in enumerate(NEW_RECEIPT_SPECS):
        face = round(known_cost + unknown_target, 2)
        kb, kd, kh = known_feat
        ub, ud, uh = unknown_feat
        rows.append({
            "sample_id": f"RC-P{ni * 2 + 1:02d}", "split": "待处理",
            "station": STATIONS[ni % len(STATIONS)],
            "books": kb, "spine_damage": kd, "volunteer_hours": kh,
            "cost": known_cost, "receipt_id": receipt_no, "receipt_amount": face,
        })
        rows.append({
            "sample_id": f"RC-P{ni * 2 + 2:02d}", "split": "待处理",
            "station": STATIONS[ni % len(STATIONS)],
            "books": ub, "spine_damage": ud, "volunteer_hours": uh,
            "cost": None, "receipt_id": receipt_no, "receipt_amount": face,
        })
    return rows


def receipt_seed_name():
    return "纸港_收据分组拨备_2026-12-02.csv"
