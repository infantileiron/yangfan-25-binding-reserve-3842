"""收据演示场景端到端口径 + 旧版基线回归 + CSV 表头兼容。"""

import pytest

from src.business.algorithm import analyze
from src.business.demo import demo_rows
from src.business.profile import PROFILE
from src.business.receipt_demo import receipt_demo_rows
from src.utils.csv_data import parse_csv, render_csv

COLUMNS = PROFILE["columns"]
KEYS = [c["key"] for c in COLUMNS]


def _parse(rows, keys=KEYS):
    return parse_csv(render_csv(rows, keys), COLUMNS)


def test_receipt_scenario_story_outcome_is_deterministic():
    parsed = _parse(receipt_demo_rows())
    result = analyze(parsed, 1600)
    by_id = {row["sample_id"]: row for row in result["rows"]}

    # 唯一的两估法分歧单：RC-P06（收据余款 150 ≥ 80，模型约 56 < 80）
    assert by_id["RC-P06"]["decision"] == "待议"
    assert by_id["RC-P06"]["reserved"] == 0
    assert result["comparison"]["disputed_sample_ids"] == ["RC-P06"]
    assert result["comparison"]["indistinguishable"] is True

    # 意见一致的未知单照常拨备 / 统筹
    assert by_id["RC-P02"]["decision"] == "已拨" and by_id["RC-P02"]["reserved"] == 420
    assert by_id["RC-P04"]["decision"] == "已拨" and by_id["RC-P04"]["reserved"] == 96
    assert by_id["RC-P08"]["decision"] == "站点统筹" and by_id["RC-P08"]["reserved"] == 0

    # 票内已知实付（含 0 元的 RC-P03）记已核实，不占预算
    assert by_id["RC-P01"]["decision"] == "已核实" and by_id["RC-P01"]["forecast"] == 260
    assert by_id["RC-P03"]["decision"] == "已核实" and by_id["RC-P03"]["forecast"] == 0

    balance = next(m["value"] for m in result["metrics"] if m["label"] == "拨备余额（元）")
    assert balance == 1084
    tie_metric = next(m for m in result["metrics"] if m["label"] == "留出收据两估法是否可区分")
    assert tie_metric["value"] == 0


def test_receipt_scenario_grouping_covers_all_receipts_whole():
    parsed = _parse(receipt_demo_rows())
    from src.business import receipts as r
    splits = r.check_group_cohesion(parsed)
    assert len(splits) == 21  # 12 参考 + 5 留出 + 4 新收据
    assert all(len(v) == 1 for v in splits.values())


def test_legacy_seed_baseline_unchanged():
    legacy_keys = [k for k in KEYS if k not in ("receipt_id", "receipt_amount")]
    parsed = parse_csv(render_csv(demo_rows(), legacy_keys), COLUMNS)
    assert all(row["receipt_id"] is None for row in parsed)
    result = analyze(parsed, 1600)
    by_id = {row["sample_id"]: row for row in result["rows"]}
    assert (by_id["PG-P01"]["forecast"], by_id["PG-P01"]["decision"],
            by_id["PG-P01"]["reserved"]) == (735, "已拨", 735)
    assert (by_id["PG-P08"]["forecast"], by_id["PG-P08"]["decision"]) == (7, "站点统筹")
    assert (by_id["PG-P07"]["forecast"], by_id["PG-P07"]["decision"]) == (40, "站点统筹")
    balance = next(m["value"] for m in result["metrics"] if m["label"] == "拨备余额（元）")
    assert balance == 47


def test_new_nine_column_header_on_legacy_rows_keeps_legacy_path():
    parsed = _parse(demo_rows())
    result = analyze(parsed, 1600)
    by_id = {row["sample_id"]: row for row in result["rows"]}
    assert by_id["PG-P01"]["decision"] == "已拨" and by_id["PG-P01"]["receipt_id"] is None


def test_parse_rejects_unknown_header_shape():
    bad = "sample_id,split,station,books,spine_damage,volunteer_hours,cost,extra\n"
    with pytest.raises(ValueError, match="CSV 表头"):
        parse_csv(bad + "X1,参考,东廊,1,0.1,1,0,x\n", COLUMNS)


def test_parse_still_enforces_duplicate_sample_ids():
    csv_text = (
        "sample_id,split,station,books,spine_damage,volunteer_hours,cost\n"
        "X1,参考,东廊,10,0.5,20,100\n"
        "X1,参考,北埠,10,0.5,20,100\n"
    )
    with pytest.raises(ValueError, match="样本编号重复"):
        parse_csv(csv_text, COLUMNS)
