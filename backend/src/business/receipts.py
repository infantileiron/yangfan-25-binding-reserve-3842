"""收据（一张收据对应多张修书单）核算与双估法裁决。

任务口径（装订师收据场景）：

1. 一张收据开几张修书单。票内 ``cost`` 非空的行是「已知实付」，
   ``cost == 0`` 同样是已知实付（零元照算），必须先从票面金额扣掉；
2. 票面扣减已知实付后的余款，只用于估计同张收据内费用未知（``cost is None``）
   的单；候选金额取整到元，零元余款照算（未知单估 0 元）；
3. 留出评估按收据分组：同一张收据里的单必须一起进入参考拟合或留出评估，
   不能拆开；
4. 两种估法在留出收据上的精度分不出高下时，再对一张新单的「该不该拨钱」
   各自给出门槛判断；意见分歧的新单进入 ``待议``，意见一致的照常拨备；
5. 收据入账以收据号为业务键（辅以内容摘要），重试不重复登记；
6. 冲销后，收据内未核实（费用未知/仅有估费）的行恢复 ``未结``，
   旧估费失效，可重新核算。

本模块只包含不依赖数据库与 Web 框架的纯函数，便于在任意测试环境直接调用。
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from typing import Any, Iterable, Sequence

# ---- 业务常量 ---------------------------------------------------------------

RECEIPT_ID_KEY = "receipt_id"
RECEIPT_AMOUNT_KEY = "receipt_amount"

# 收据生命周期
RECEIPT_POSTED = "已入账"
RECEIPT_REVERSED = "已冲销"

# 票内行的费用核实状态
FEE_VERIFIED = "已核实"   # 有已知实付（含 0 元）
FEE_OPEN = "未结"        # 费用未知/未核实，等待估费与核销

# 测算结果处置（与 handoff / profile 词汇保持一致）
DECISION_FUNDED = "已拨"
DECISION_STATION = "站点统筹"
DECISION_BUDGET_PENDING = "额度待议"   # 预算不足
DECISION_METHOD_PENDING = "待议"       # 两种估法对是否拨钱有分歧
DECISION_VERIFIED = "已核实"           # 新批次票内已有已知实付，无需再拨

#: 低于该金额（元）的候估费用交站点统筹，不占中心拨备。
LOW_AMOUNT_THRESHOLD = 80.0

#: 留出两估法 deviance 相对差不超过该比例时，视为「分不出谁更准」。
TIE_REL_TOLERANCE = 0.10


class ReceiptError(ValueError):
    """收据口径不成立（数据不足、金额勾稽失败、分组被拆开等）。"""


# ---- 基础工具 ---------------------------------------------------------------

def receipt_id_of(row: dict[str, Any]) -> str | None:
    value = row.get(RECEIPT_ID_KEY)
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def receipt_face_of(row: dict[str, Any]) -> float | None:
    value = row.get(RECEIPT_AMOUNT_KEY)
    if value is None or value == "":
        return None
    return float(value)


def is_known_cost(row: dict[str, Any]) -> bool:
    """cost 非空即为已知实付；``0`` 是合法的已知金额（零元照算）。"""
    return row.get("cost") is not None


def round_yuan(value: float) -> int:
    """四舍五入到整元（0.5 向上），避免 Python 银行家舍入在金额上的歧义。"""
    return int(math.floor(float(value) + 0.5))


def receipt_checksum(payload: dict[str, Any]) -> str:
    """收据登记内容的稳定摘要（与数据集摘要同样的规范化口径）。"""
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


# ---- 规则 1/2：票内扣减与余款分摊 -------------------------------------------

def allocate_residual(pool: float | int, weights: Sequence[float] | None = None) -> list[int]:
    """把整数元余款按权重分摊给若干未知单，返回逐单整元估计。

    采用最大余数法（largest remainder），保证各单估计之和恰为 ``round(pool)``，
    不产生尾差；权重全为 0 或缺失时按稳定顺序均分；``pool`` 为 0 时全部估 0
    （零元照算）。
    """
    n = len(weights) if weights is not None else 0
    if n == 0:
        return []
    total = max(0, round_yuan(pool))
    if total <= 0:
        return [0] * n

    w = [max(0.0, float(x)) for x in (weights if weights is not None else [1.0] * n)]
    weight_sum = sum(w)
    if weight_sum <= 0:
        base, remainder = divmod(total, n)
        shares = [base] * n
        for i in range(remainder):  # 稳定顺序：编号/传入顺序靠前的先补 1 元
            shares[i] += 1
        return shares

    raw = [total * wi / weight_sum for wi in w]
    floors = [int(math.floor(x)) for x in raw]
    leftover = total - sum(floors)
    order = sorted(range(n), key=lambda i: (-(raw[i] - floors[i]), i))
    for k in range(leftover):
        floors[order[k % n]] += 1
    return floors


def settle_receipt(
    receipt_no: str,
    face_amount: float,
    lines: Sequence[dict[str, Any]],
    weights: Sequence[float] | None = None,
) -> dict[str, Any]:
    """核算单张收据。

    参数
    -----
    receipt_no: 收据号。
    face_amount: 票面金额（元）。
    lines: 票内修书单，每行至少含 ``sample_id`` 与 ``cost``（可空）。
    weights: 与 ``lines`` 等长的分摊权重（例如模型原始预测）；只对未知单生效，
             传 None 时未知单均分余款。

    返回
    -----
    结算快照：票面、已知实付合计（含 0 元行）、余款、已知/未知/零元行数，
    以及逐行 ``fee_status`` / ``estimate``（未知单的整元估费）。

    已知实付超过票面金额时抛 :class:`ReceiptError`（口径不成立）。
    """
    if face_amount is None or not math.isfinite(float(face_amount)) or float(face_amount) < 0:
        raise ReceiptError(f"收据 {receipt_no} 的票面金额不合法。")

    known_indexes, unknown_indexes = [], []
    known_total = 0.0
    zero_count = 0
    for idx, line in enumerate(lines):
        if is_known_cost(line):
            cost = float(line["cost"])
            if not math.isfinite(cost) or cost < 0:
                raise ReceiptError(f"收据 {receipt_no} 第 {idx + 1} 行实付金额不合法。")
            known_total += cost
            if cost == 0:
                zero_count += 1
            known_indexes.append(idx)
        else:
            unknown_indexes.append(idx)

    residual = float(face_amount) - known_total
    if residual < -1e-9:
        raise ReceiptError(
            f"收据 {receipt_no} 票内已知实付合计 {round_yuan(known_total)} 元，"
            f"超过票面金额 {round_yuan(face_amount)} 元，勾稽不成立。"
        )
    if residual < 0:  # 容忍浮点尾差
        residual = 0.0

    unknown_weights: Sequence[float]
    if weights is not None:
        if len(weights) != len(lines):
            raise ReceiptError("收据核算权重与票数不一致。")
        unknown_weights = [weights[i] for i in unknown_indexes]
    else:
        # 未提供模型权重时，未知单按稳定顺序均分余款。
        unknown_weights = [1.0] * len(unknown_indexes)

    shares = allocate_residual(residual, unknown_weights)

    settled_lines: list[dict[str, Any]] = []
    share_iter = iter(shares)
    for idx, line in enumerate(lines):
        item = dict(line)
        item["receipt_id"] = receipt_no
        if idx in known_indexes:
            item["fee_status"] = FEE_VERIFIED
            item["estimate"] = round_yuan(float(line["cost"]))
            item["estimate_valid"] = True
        else:
            estimate = next(share_iter)
            item["fee_status"] = FEE_OPEN
            item["estimate"] = estimate
            item["estimate_valid"] = True
        settled_lines.append(item)

    return {
        "receipt_id": receipt_no,
        "face_amount": round(float(face_amount), 2),
        "known_total": round(known_total, 2),
        "residual": round(residual, 2),
        "residual_yuan": round_yuan(residual),
        "known_count": len(known_indexes),
        "unknown_count": len(unknown_indexes),
        "zero_count": zero_count,
        "balanced": abs(residual) <= 1e-9 or not unknown_indexes,
        "lines": settled_lines,
    }


def group_receipts(rows: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """按收据号分组；没有收据号的行以样本号自成一组（不参与收据约束）。"""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        key = receipt_id_of(row) or f"__sample__:{row.get('sample_id')}"
        groups[key].append(row)
    return dict(groups)


def settle_dataset(
    rows: Sequence[dict[str, Any]],
    prediction_by_sample: dict[str, float] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """对整批行按收据核算，返回（带 ``receipt_estimate``/``fee_status`` 的行，
    收据结算快照）。

    ``prediction_by_sample`` 提供模型原始预测作为未知单的分摊权重；缺失时均分。
    每张收据的票面金额须在各行一致（缺票面则抛 :class:`ReceiptError`）。
    """
    groups = group_receipts(rows)
    annotated = [dict(row) for row in rows]
    by_sample = {str(row.get("sample_id")): item for row, item in zip(rows, annotated)}
    settlements: dict[str, dict[str, Any]] = {}

    for key, lines in groups.items():
        if key.startswith("__sample__:"):
            continue
        faces = {receipt_face_of(line) for line in lines if receipt_face_of(line) is not None}
        if not faces:
            raise ReceiptError(f"收据 {key} 缺少票面金额，无法按票核算余款。")
        if len(faces) > 1:
            raise ReceiptError(f"收据 {key} 各行票面金额不一致：{sorted(faces)}。")
        face = next(iter(faces))
        weights = None
        if prediction_by_sample is not None:
            # 与 lines 等长对齐；settle_receipt 只对未知行取用权重。
            weights = [float(prediction_by_sample.get(str(line.get("sample_id")), 0.0))
                       for line in lines]
        snapshot = settle_receipt(key, face, lines, weights=weights)
        settlements[key] = snapshot
        for settled in snapshot["lines"]:
            target = by_sample.get(str(settled["sample_id"]))
            if target is not None:
                target["receipt_estimate"] = settled["estimate"]
                target["fee_status"] = settled["fee_status"]

    return annotated, settlements


# ---- 规则 3：按收据分组的留出评估 -------------------------------------------

SPLIT_TRAIN = "参考"
SPLIT_HOLDOUT = "留出"
SPLIT_PENDING = "待处理"


def check_group_cohesion(rows: Sequence[dict[str, Any]]) -> dict[str, set[str]]:
    """校验同一张收据的行没有被拆到不同阶段。

    违反时抛 :class:`ReceiptError`。返回收据号 -> 出现过的 split 集合。
    没有收据号的行不约束。
    """
    splits_by_receipt: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        key = receipt_id_of(row)
        if key:
            splits_by_receipt[key].add(str(row.get("split")))
    broken = {key: splits for key, splits in splits_by_receipt.items() if len(splits) > 1}
    if broken:
        detail = "；".join(f"收据 {key} 横跨 {'/'.join(sorted(v))}" for key, v in sorted(broken.items()))
        raise ReceiptError(f"同一张收据里的单必须一起留出或一起拟合，不能拆开：{detail}。")
    return dict(splits_by_receipt)


def grouped_partition(
    receipt_ids: Sequence[str],
    holdout_ratio: float = 0.25,
    seed: int = 251129,
) -> tuple[list[str], list[str]]:
    """把收据号整体划分为拟合组与留出组（确定性，固定种子）。

    输入收据号去重、排序后用固定种子的随机数打散，再按比例切分；
    返回 ``(train_receipt_ids, holdout_receipt_ids)``。
    """
    ids = sorted(set(receipt_ids))
    if not ids:
        return [], []
    import random

    rng = random.Random(seed)
    shuffled = ids[:]
    rng.shuffle(shuffled)
    holdout_count = int(round(len(shuffled) * holdout_ratio))
    holdout_count = max(1, min(len(shuffled) - 1, holdout_count)) if len(shuffled) > 1 else 0
    return shuffled[holdout_count:], shuffled[:holdout_count]


def receipt_loo_predictions(rows: Sequence[dict[str, Any]]) -> dict[str, float]:
    """收据估法在留出收据上的留一行预测。

    对票内第 i 行，假定该行费用未知、其余行实付已知，则收据余款估出的
    该行费用为 ``票面金额 − Σ_{j≠i} 已知实付``。返回 sample_id -> 预测值。
    仅适用于带收据号与票面金额、且各行 cost 显式记录的历史收据。
    """
    predictions: dict[str, float] = {}
    groups = group_receipts(rows)
    for key, lines in groups.items():
        if key.startswith("__sample__:"):
            continue
        face_values = [receipt_face_of(line) for line in lines]
        if any(f is None for f in face_values):
            continue
        face = float(face_values[0])  # 口径校验在 settle 中；此处假设一致
        total_known = sum(float(line["cost"]) for line in lines if is_known_cost(line))
        for line in lines:
            if not is_known_cost(line):
                continue
            predictions[str(line["sample_id"])] = face - (total_known - float(line["cost"]))
    return predictions


# ---- 规则 4：双估法门槛裁决与拨备 -------------------------------------------

def funding_call(forecast: float | int | None, threshold: float = LOW_AMOUNT_THRESHOLD) -> bool:
    """两种估法各自的「该不该拨钱」门槛判断：整元候估 ≥ 阈值才占中心拨备。"""
    if forecast is None:
        return False
    return round_yuan(float(forecast)) >= threshold


def adjudicate_order(
    sample_id: str,
    forecast_a: float | int | None,
    forecast_b: float | int | None,
    threshold: float = LOW_AMOUNT_THRESHOLD,
) -> dict[str, Any]:
    """比较两种估法对一张新单的拨钱判断。

    返回 ``{sample_id, forecast_a, forecast_b, fund_a, fund_b, disputed, decision}``：
    门槛判断不一致即 ``disputed=True``、处置为 :data:`DECISION_METHOD_PENDING`；
    一致不拨（两法均低于门槛）为 :data:`DECISION_STATION`；
    一致拨钱为 ``consensus_fund``（交由预算逐单扣减）。
    """
    fund_a = funding_call(forecast_a, threshold)
    fund_b = funding_call(forecast_b, threshold)
    disputed = fund_a != fund_b
    if disputed:
        decision = DECISION_METHOD_PENDING
    elif fund_a and fund_b:
        decision = "consensus_fund"
    else:
        decision = DECISION_STATION
    return {
        "sample_id": sample_id,
        "forecast_a": round_yuan(forecast_a) if forecast_a is not None else None,
        "forecast_b": round_yuan(forecast_b) if forecast_b is not None else None,
        "fund_a": fund_a,
        "fund_b": fund_b,
        "disputed": disputed,
        "decision": decision,
    }


def reconcile_allocation(
    pending: Sequence[dict[str, Any]],
    primary_forecast: dict[str, float],
    secondary_forecast: dict[str, float],
    budget: float | int,
    threshold: float = LOW_AMOUNT_THRESHOLD,
) -> tuple[list[dict[str, Any]], int, list[dict[str, Any]]]:
    """双估法裁决 + 同一预算逐单扣减。

    - 票内已有已知实付（``cost`` 非空）的待处理行：直接记 ``已核实``，不占预算；
    - 两法门槛分歧的未知单：``待议``，不扣预算；
    - 两法一致低于门槛：``站点统筹``；
    - 两法一致应拨：按 ``(-裂脊率, -候估金额, 编号)`` 稳定排序后逐单扣减，
      预算不足记 ``额度待议``。

    ``primary_forecast`` 是用于入表与扣减的官方候估（收据余款估费或模型），
    ``secondary_forecast`` 仅用于第二意见门槛。返回 ``(结果行, 余额, 裁决明细)``。
    """
    balance = int(budget)
    rows: list[dict[str, Any]] = []
    adjudications: list[dict[str, Any]] = []
    fundable: list[tuple[dict[str, Any], int, dict[str, Any]]] = []

    for row in pending:
        sample_id = str(row["sample_id"])
        base = {
            "sample_id": sample_id,
            "station": row.get("station"),
            "spine_damage": row.get("spine_damage"),
            "receipt_id": receipt_id_of(row),
        }
        if is_known_cost(row):
            actual = round_yuan(float(row["cost"]))
            rows.append({**base, "forecast": actual, "reserved": 0,
                          "decision": DECISION_VERIFIED, "fee_status": FEE_VERIFIED})
            continue

        f_primary = primary_forecast.get(sample_id)
        f_secondary = secondary_forecast.get(sample_id)
        verdict = adjudicate_order(sample_id, f_primary, f_secondary, threshold)
        adjudications.append(verdict)
        forecast = verdict["forecast_a"] if verdict["forecast_a"] is not None else 0
        if verdict["disputed"]:
            rows.append({
                **base, "forecast": forecast, "reserved": 0,
                "decision": DECISION_METHOD_PENDING, "fee_status": FEE_OPEN,
                "method_forecast_primary": verdict["forecast_a"],
                "method_forecast_secondary": verdict["forecast_b"],
                "pending_reason": "两种估法对该单是否拨钱存在分歧，先待议。",
            })
        elif verdict["decision"] == DECISION_STATION:
            rows.append({
                **base, "forecast": forecast, "reserved": 0,
                "decision": DECISION_STATION, "fee_status": FEE_OPEN,
                "method_forecast_primary": verdict["forecast_a"],
                "method_forecast_secondary": verdict["forecast_b"],
            })
        else:
            fundable.append((row, forecast, verdict))

    fundable.sort(key=lambda item: (-float(item[0]["spine_damage"]), -item[1], str(item[0]["sample_id"])))
    for row, forecast, verdict in fundable:
        if forecast < threshold:  # 防御：裁决已保证不会发生
            decision, reserved = DECISION_STATION, 0
        elif forecast <= balance:
            decision, reserved = DECISION_FUNDED, forecast
        else:
            decision, reserved = DECISION_BUDGET_PENDING, 0
        balance -= reserved
        rows.append({
            "sample_id": str(row["sample_id"]), "station": row.get("station"),
            "spine_damage": row.get("spine_damage"), "receipt_id": receipt_id_of(row),
            "forecast": forecast, "reserved": reserved, "decision": decision,
            "fee_status": FEE_OPEN,
            "method_forecast_primary": verdict["forecast_a"],
            "method_forecast_secondary": verdict["forecast_b"],
        })

    # 结果行按编号稳定输出（排序只影响扣减顺序，不影响表序）
    rows.sort(key=lambda r: str(r["sample_id"]))
    return rows, balance, adjudications


def methods_indistinguishable(metrics_a: float, metrics_b: float,
                               tol: float = TIE_REL_TOLERANCE) -> bool:
    """留出指标上判断两种估法是否分不出高下（相对差在容差内）。"""
    a, b = float(metrics_a), float(metrics_b)
    if not math.isfinite(a) or not math.isfinite(b):
        return False
    denom = max(abs(a), abs(b), 1e-9)
    return abs(a - b) / denom <= tol


# ---- 规则 5/6：收据登记台账的纯状态机 ---------------------------------------

def normalize_receipt_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """校验并规范化收据入账载荷（JSON 或 CSV 分组后的统一形态）。"""
    receipt_no = str(payload.get("receipt_no") or payload.get(RECEIPT_ID_KEY) or "").strip()
    if not receipt_no:
        raise ReceiptError("收据号不能为空。")
    if len(receipt_no) > 80:
        raise ReceiptError("收据号最多 80 字符。")
    try:
        face = float(payload.get("face_amount") or payload.get(RECEIPT_AMOUNT_KEY))
    except (TypeError, ValueError) as exc:
        raise ReceiptError("票面金额应为数字。") from exc
    if not math.isfinite(face) or face < 0 or face > 1_000_000:
        raise ReceiptError("票面金额超出允许范围。")
    raw_lines = payload.get("lines")
    if not isinstance(raw_lines, list) or not raw_lines:
        raise ReceiptError("收据至少需要一张修书单。")
    lines: list[dict[str, Any]] = []
    seen = set()
    for idx, raw in enumerate(raw_lines, start=1):
        if not isinstance(raw, dict):
            raise ReceiptError(f"收据第 {idx} 行格式错误。")
        sample_id = str(raw.get("sample_id") or "").strip()
        if not sample_id:
            raise ReceiptError(f"收据第 {idx} 行缺少样本编号。")
        if sample_id in seen:
            raise ReceiptError(f"收据 {receipt_no} 内样本编号重复：{sample_id}")
        seen.add(sample_id)
        line = {"sample_id": sample_id}
        for key in ("station", "books", "spine_damage", "volunteer_hours"):
            if key in raw and raw[key] is not None:
                line[key] = raw[key]
        cost = raw.get("cost")
        if cost is not None and str(cost).strip() != "":
            cost = float(cost)
            if not math.isfinite(cost) or cost < 0 or cost > 10000:
                raise ReceiptError(f"收据 {receipt_no} 第 {idx} 行实付金额超出范围。")
            line["cost"] = cost
        else:
            line["cost"] = None
        lines.append(line)

    snapshot = settle_receipt(receipt_no, face, lines)
    normalized = {
        "receipt_no": receipt_no,
        "station": (str(payload["station"]).strip() if payload.get("station") else None),
        "face_amount": round(face, 2),
        "lines": snapshot["lines"],
        "settlement": {k: v for k, v in snapshot.items() if k != "lines"},
        "status": RECEIPT_POSTED,
    }
    normalized["checksum"] = receipt_checksum({
        "receipt_no": receipt_no, "station": normalized["station"],
        "face_amount": normalized["face_amount"],
        "lines": [{k: ln.get(k) for k in ("sample_id", "station", "books", "spine_damage",
                                          "volunteer_hours", "cost")} for ln in lines],
    })
    return normalized


def apply_receipt_reversal(record: dict[str, Any], actor: str, note: str = "") -> dict[str, Any]:
    """冲销一张已入账收据。

    - 状态置为 ``已冲销``；
    - 票内未核实费用（``fee_status == 未结``，即费用未知/只有估费的行）恢复
      ``未结`` 并清除旧估费（旧估费失效）；
    - 已核实实付行保留；
    - 记录冲销人与备注。返回新的记录字典（不改原对象）。
    """
    if record.get("status") == RECEIPT_REVERSED:
        raise ReceiptError(f"收据 {record.get('receipt_no')} 已冲销，不能重复冲销。")
    updated = json.loads(json.dumps(record, ensure_ascii=False, default=str))
    updated["status"] = RECEIPT_REVERSED
    updated["reversed_by"] = actor
    updated["reverse_note"] = note or ""
    for line in updated.get("lines", []):
        if line.get("fee_status") == FEE_OPEN or line.get("cost") is None:
            line["fee_status"] = FEE_OPEN
            line["estimate"] = None
            line["estimate_valid"] = False
    settlement = updated.get("settlement") or {}
    settlement["estimates_valid"] = False
    updated["settlement"] = settlement
    return updated


def recompute_receipt(record: dict[str, Any]) -> dict[str, Any]:
    """按当前票内已知实付重新核算未结行的估费（旧估费已失效后的重算）。"""
    if record.get("status") == RECEIPT_REVERSED:
        raise ReceiptError(f"收据 {record.get('receipt_no')} 已冲销，请重新入账后再核算。")
    lines = record.get("lines", [])
    base_lines = [{k: ln.get(k) for k in ("sample_id", "cost", "books", "spine_damage",
                                           "volunteer_hours", "station")} for ln in lines]
    snapshot = settle_receipt(str(record["receipt_no"]), float(record["face_amount"]), base_lines)
    updated = json.loads(json.dumps(record, ensure_ascii=False, default=str))
    updated["lines"] = snapshot["lines"]
    updated["settlement"] = {k: v for k, v in snapshot.items() if k != "lines"}
    return updated
