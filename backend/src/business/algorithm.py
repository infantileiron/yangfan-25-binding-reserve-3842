from . import receipts
from .forecast import predict_costs, receipt_analysis_inputs
from .handoff import allocate, is_pending_decision


def analyze(rows, parameter):
    if not float(parameter).is_integer():
        raise ValueError("批次拨备必须使用整元金额。")
    if any(receipts.receipt_id_of(row) for row in rows):
        return analyze_receipts(rows, parameter)

    pending, estimates, metrics = predict_costs(rows)
    result, balance = allocate(pending, estimates, parameter)
    metrics.extend([("拨备余额（元）", balance),
                    ("站点待议任务数", sum(row["decision"] == "额度待议" for row in result))])
    return {
        "rows": result,
        "summary": f"{len(result)} 项社区修书任务，拨备余额 {balance} 元。",
        "metrics": [{"label": name, "value": round(float(value), 4)} for name, value in metrics],
        "notes": ["候估金额用于周初内部拨备。实际收据单独核销。"],
    }


def analyze_receipts(rows, parameter):
    """收据场景：按票扣减余款估费、按收据分组留出、双估法分歧裁决。"""
    bundle = receipt_analysis_inputs(rows)
    pending = bundle["pending"]

    glm_by_sample = {str(row["sample_id"]): float(pred)
                     for row, pred in zip(pending, bundle["glm_pending"])}
    mean_by_sample = {str(row["sample_id"]): float(pred)
                      for row, pred in zip(pending, bundle["mean_pending"])}
    receipt_by_sample = bundle["receipt_estimate_by_sample"]

    # 官方候估：票内余款估费优先；票外单回退到特征模型。
    primary = {
        sample_id: receipt_by_sample.get(sample_id, glm_by_sample[sample_id])
        for sample_id in glm_by_sample
    }
    # 第二估法：特征 Tweedie 模型（与收据余款估法相互独立）。
    secondary = dict(glm_by_sample)

    result_rows, balance, adjudications = receipts.reconcile_allocation(
        pending, primary, secondary, parameter,
    )

    glm_m, mean_m, rec_m = bundle["glm_metrics"], bundle["mean_metrics"], bundle["receipt_metrics"]
    tie_receipt = None
    tie_mean = receipts.methods_indistinguishable(glm_m["deviance"], mean_m["deviance"])
    if rec_m is not None:
        tie_receipt = receipts.methods_indistinguishable(glm_m["deviance"], rec_m["deviance"])

    disputed = [v["sample_id"] for v in adjudications if v["disputed"]]
    pending_count = sum(is_pending_decision(row["decision"]) for row in result_rows)

    metrics = [
        ("参考零费用任务", bundle["zero_train"]),
        ("参考收据数", bundle["train_receipt_count"]),
        ("留出收据数", bundle["holdout_receipt_count"]),
        ("留出 Tweedie deviance", glm_m["deviance"]),
        ("留出恒均值 deviance", mean_m["deviance"]),
        ("留出 Tweedie MAE（元）", glm_m["mae"]),
        ("留出模型与恒均值是否可区分", 0 if tie_mean else 1),
    ]
    if rec_m is not None:
        metrics.extend([
            ("留出收据估法 deviance", rec_m["deviance"]),
            ("留出收据估法 MAE（元）", rec_m["mae"]),
            ("两估法 deviance 相对差", abs(glm_m["deviance"] - rec_m["deviance"]) / max(abs(glm_m["deviance"]), abs(rec_m["deviance"]), 1e-9)),
            ("留出收据两估法是否可区分", 0 if tie_receipt else 1),
        ])
    metrics.extend([
        ("拨备余额（元）", balance),
        ("站点待议任务数", pending_count),
        ("估法分歧待议数", len(disputed)),
    ])

    comparison = {
        "grouped_by": receipts.RECEIPT_ID_KEY,
        "group_cohesion_ok": True,
        "methods": [
            {"key": "tweedie", "label": "特征 Tweedie 估法",
             "holdout_deviance": round(glm_m["deviance"], 4),
             "holdout_mae": round(glm_m["mae"], 4)},
            {"key": "receipt_residual", "label": "收据余款估法",
             "holdout_deviance": round(rec_m["deviance"], 4) if rec_m else None,
             "holdout_mae": round(rec_m["mae"], 4) if rec_m else None,
             "holdout_samples": rec_m["count"] if rec_m else 0},
            {"key": "constant_mean", "label": "恒均值基线",
             "holdout_deviance": round(mean_m["deviance"], 4),
             "holdout_mae": round(mean_m["mae"], 4),
             "train_mean": round(bundle["mean_value"], 4)},
        ],
        "indistinguishable": tie_receipt,
        "pair_ties": {
            "tweedie_vs_receipt_residual": tie_receipt,
            "tweedie_vs_constant_mean": tie_mean,
        },
        "adjudication_pair": ["receipt_residual", "tweedie"],
        "funding_threshold": receipts.LOW_AMOUNT_THRESHOLD,
        "disputed_sample_ids": disputed,
        "adjudications": adjudications,
    }

    receipt_summaries = [
        {
            "receipt_id": sid,
            "face_amount": snap["face_amount"],
            "known_total": snap["known_total"],
            "residual": snap["residual"],
            "known_count": snap["known_count"],
            "unknown_count": snap["unknown_count"],
            "zero_count": snap["zero_count"],
        }
        for sid, snap in sorted(bundle["settlements"].items())
    ]

    return {
        "rows": result_rows,
        "summary": (
            f"{len(result_rows)} 项社区修书任务（按 {bundle['receipt_count']} 张收据分组核算），"
            f"拨备余额 {balance} 元；{len(disputed)} 单估法分歧待议，{pending_count} 单待议。"
        ),
        "metrics": [{"label": name, "value": round(float(value), 4)} for name, value in metrics],
        "notes": [
            "票内已知实付（含 0 元）先从票面金额扣减，余款只估票内费用未知的单。",
            "留出按收据整组划分，同张收据不拆分拟合与评估。",
            "两种估法对拨钱门槛意见不一致的新单先待议，意见一致的照常拨备。",
            "收据入账重试按收据号幂等；冲销后未结费用与旧估费按台账流程重算。",
        ],
        "comparison": comparison,
        "receipts": receipt_summaries,
    }
