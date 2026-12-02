import numpy as np
from sklearn.linear_model import TweedieRegressor
from sklearn.metrics import mean_absolute_error, mean_tweedie_deviance
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from . import receipts

FEATURES = ("books", "spine_damage", "volunteer_hours")
POWER = 1.5
ALPHA = 0.06
MAX_ITER = 400

MIN_TRAIN = 40
MIN_HOLDOUT = 15


def matrix(rows):
    return [[row[key] for key in FEATURES] for row in rows]


def fit_tweedie(train):
    model = make_pipeline(
        StandardScaler(),
        TweedieRegressor(power=POWER, alpha=ALPHA, max_iter=MAX_ITER),
    )
    model.fit(matrix(train), np.array([row["cost"] for row in train], dtype=float))
    return model


def predict_values(model, rows):
    return np.asarray(model.predict(matrix(rows)), dtype=float)


def _require_historical_costs(train, holdout):
    if len(train) < MIN_TRAIN or len(holdout) < MIN_HOLDOUT:
        raise ValueError(
            f"拨备测算需要至少 {MIN_TRAIN} 个参考任务、{MIN_HOLDOUT} 个留出任务和待处理任务。"
        )
    if any(row["cost"] is None for row in train + holdout):
        raise ValueError("历史费用必须显式记录，未外请填 0 元；票内未知单请先按收据余款核算。")
    y_train = np.array([row["cost"] for row in train])
    if np.count_nonzero(y_train) < 8 or np.count_nonzero(y_train == 0) < 8:
        raise ValueError("参考任务需各有至少 8 个零外请和有费用记录。")
    return y_train


def predict_costs(rows):
    train = [row for row in rows if row["split"] == "参考"]
    holdout = [row for row in rows if row["split"] == "留出"]
    pending = [row for row in rows if row["split"] == "待处理"]
    if not pending:
        raise ValueError("拨备测算需要至少 40 个参考任务、15 个留出任务和待处理任务。")
    y_train = _require_historical_costs(train, holdout)
    y_test = np.array([row["cost"] for row in holdout])
    model = fit_tweedie(train)
    y_hat = predict_values(model, holdout)
    metrics = [
        ("参考零费用任务", int(np.count_nonzero(y_train == 0))),
        ("留出 Tweedie deviance", mean_tweedie_deviance(y_test, y_hat, power=POWER)),
        ("恒均值留出 deviance", mean_tweedie_deviance(y_test, np.full(len(y_test), y_train.mean()), power=POWER)),
        ("留出 MAE（元）", mean_absolute_error(y_test, y_hat)),
    ]
    return pending, model.predict(matrix(pending)), metrics


def tweedie_deviance_safe(y_true, y_pred, power=POWER):
    """Tweedie deviance；收据留一行预测可能因勾稽差为负或 0，
    计算 deviance 前把预测截断到严格正的小值（MAE 仍用原值）。"""
    y_true = np.asarray(y_true, dtype=float)
    y_pred = np.asarray(y_pred, dtype=float)
    y_pred_clipped = np.where(y_pred > 0, y_pred, 1e-6)
    return float(mean_tweedie_deviance(y_true, y_pred_clipped, power=power))


def receipt_method_metrics(holdout):
    """收据余款估法在留出收据上的留一行偏差与 MAE。"""
    loo = receipts.receipt_loo_predictions(holdout)
    pairs = [(float(row["cost"]), loo[str(row["sample_id"])])
             for row in holdout if str(row["sample_id"]) in loo and row["cost"] is not None]
    if not pairs:
        return None
    y_true = np.array([p[0] for p in pairs])
    y_pred = np.array([p[1] for p in pairs])
    return {
        "deviance": tweedie_deviance_safe(y_true, y_pred),
        "mae": float(mean_absolute_error(y_true, y_pred)),
        "count": len(pairs),
    }


def receipt_analysis_inputs(rows):
    """收据场景的统一测算输入：分组校验 + 模型 + 三种预测与指标。

    返回字典，供 ``algorithm.analyze_receipts`` 组装结果。
    """
    receipts.check_group_cohesion(rows)
    train = [row for row in rows if row["split"] == "参考"]
    holdout = [row for row in rows if row["split"] == "留出"]
    pending = [row for row in rows if row["split"] == "待处理"]
    if not pending:
        raise ValueError("拨备测算需要待处理任务。")
    y_train = _require_historical_costs(train, holdout)
    y_test = np.array([row["cost"] for row in holdout])

    model = fit_tweedie(train)
    glm_holdout = predict_values(model, holdout)
    glm_pending = predict_values(model, pending)
    mean_value = float(y_train.mean())
    mean_holdout = np.full(len(holdout), mean_value)
    mean_pending = np.full(len(pending), mean_value)

    glm_metrics = {
        "deviance": float(mean_tweedie_deviance(y_test, glm_holdout, power=POWER)),
        "mae": float(mean_absolute_error(y_test, glm_holdout)),
    }
    mean_metrics = {
        "deviance": float(mean_tweedie_deviance(y_test, mean_holdout, power=POWER)),
        "mae": float(mean_absolute_error(y_test, mean_holdout)),
    }
    receipt_metrics = receipt_method_metrics(holdout)

    # 票内余款核算：以模型原始预测作为未知单的分摊权重，得到官方候估。
    glm_by_sample = {str(row["sample_id"]): float(pred) for row, pred in zip(pending, glm_pending)}
    # 参考/留出中若存在 cost 为空的票内行，也用模型预测权重补算（本演示数据历史行均显式）。
    all_model_pred = {}
    all_model_pred.update({str(r["sample_id"]): float(p) for r, p in zip(train, predict_values(model, train))})
    all_model_pred.update({str(r["sample_id"]): float(p) for r, p in zip(holdout, glm_holdout)})
    all_model_pred.update(glm_by_sample)
    annotated, settlements = receipts.settle_dataset(rows, prediction_by_sample=all_model_pred)
    receipt_estimate_by_sample = {
        str(row["sample_id"]): row.get("receipt_estimate")
        for row in annotated if row.get("receipt_estimate") is not None
    }

    return {
        "train": train,
        "holdout": holdout,
        "pending": pending,
        "model": model,
        "mean_value": mean_value,
        "glm_pending": glm_pending,
        "mean_pending": mean_pending,
        "glm_metrics": glm_metrics,
        "mean_metrics": mean_metrics,
        "receipt_metrics": receipt_metrics,
        "settlements": settlements,
        "receipt_estimate_by_sample": receipt_estimate_by_sample,
        "zero_train": int(np.count_nonzero(y_train == 0)),
        "receipt_count": len(receipts.group_receipts(rows)),
        "holdout_receipt_count": len({receipts.receipt_id_of(r) for r in holdout if receipts.receipt_id_of(r)}),
        "train_receipt_count": len({receipts.receipt_id_of(r) for r in train if receipts.receipt_id_of(r)}),
    }
