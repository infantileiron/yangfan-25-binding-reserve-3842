"""收据台账服务：入账幂等、查询、冲销与重算。

入账重试（同一收据号 + 同一内容摘要）只返回已登记记录与 ``created=False``，
不新增收据、不重复写审计；收据号相同但内容不同按冲突处理。
"""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.business import receipts as biz
from src.config.settings import Session
from src.models.audit import Event  # noqa: F401  (确保模型已注册)
from src.models.receipt import Receipt
from src.models.base import utcnow
from src.schemas.resources import receipt_view
from src.services.audit import record
from src.utils.csv_data import parse_csv


#: 收据台账导入 CSV 的表头契约（不需要任务阶段 split；收据列紧随样本号）。
RECEIPT_CSV_COLUMNS = [
    {"key": "sample_id", "label": "样本编号", "type": "text"},
    {"key": biz.RECEIPT_ID_KEY, "label": "收据号", "type": "text"},
    {"key": biz.RECEIPT_AMOUNT_KEY, "label": "票面金额（元）", "type": "number", "min": 0, "max": 100000},
    {"key": "station", "label": "站点", "type": "text"},
    {"key": "books", "label": "册数", "type": "number", "min": 1, "max": 150},
    {"key": "spine_damage", "label": "裂脊率", "type": "number", "min": 0, "max": 1},
    {"key": "volunteer_hours", "label": "可用志愿时长", "type": "number", "min": 0, "max": 60},
    {"key": "cost", "label": "已知实付（元）", "type": "number", "min": 0, "max": 10000, "optional": True},
]


def require(db, key):
    receipt = db.get(Receipt, key)
    if receipt is None:
        receipt = db.scalar(select(Receipt).where(Receipt.receipt_no == key))
    if receipt is None:
        raise HTTPException(404, "收据不存在。")
    return receipt


def list_receipts():
    with Session() as db:
        return [receipt_view(row, include_lines=False)
                for row in db.scalars(select(Receipt).order_by(Receipt.created_at.desc(), Receipt.id.desc()))]


def get_view(key):
    with Session() as db:
        return receipt_view(require(db, key))


def upsert_receipt(db, normalized, actor, source="api", audit=True):
    """在已有事务内按收据号幂等登记。返回 ``(Receipt, created)``。"""
    existing = db.scalar(select(Receipt).where(Receipt.receipt_no == normalized["receipt_no"]))
    if existing is not None:
        if existing.checksum != normalized["checksum"]:
            raise HTTPException(409, f"收据号 {normalized['receipt_no']} 已登记，但入账内容不一致。")
        return existing, False

    item = Receipt(
        receipt_no=normalized["receipt_no"],
        station=normalized.get("station"),
        face_amount=normalized["face_amount"],
        status=normalized["status"],
        lines=normalized["lines"],
        settlement=normalized["settlement"],
        checksum=normalized["checksum"],
        source=source,
        actor=actor,
    )
    db.add(item)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        existing = db.scalar(select(Receipt).where(Receipt.receipt_no == normalized["receipt_no"]).with_for_update())
        if existing is None:
            raise
        if existing.checksum != normalized["checksum"]:
            raise HTTPException(409, f"收据号 {normalized['receipt_no']} 已登记，但入账内容不一致。")
        return existing, False
    if audit:
        record(db, actor, "receipt_posted", item.id)
    return item, True


def _normalize_or_422(payload):
    try:
        return biz.normalize_receipt_payload(payload)
    except biz.ReceiptError as exc:
        raise HTTPException(422, str(exc)) from exc


def post_payload(body, actor):
    normalized = _normalize_or_422(body.model_dump())
    with Session.begin() as db:
        item, created = upsert_receipt(db, normalized, actor, source="json", audit=True)
        view = receipt_view(item)
    view["created"] = created
    return view


def import_csv(name, contents, actor):
    try:
        rows = parse_csv(contents, RECEIPT_CSV_COLUMNS)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    grouped = {}
    order = []
    for row in rows:
        key = biz.receipt_id_of(row)
        if key is None:
            raise HTTPException(422, "收据导入 CSV 的每一行都必须填写收据号。")
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(row)

    views = []
    created_count = 0
    with Session.begin() as db:
        for key in order:
            lines = grouped[key]
            faces = {biz.receipt_face_of(line) for line in lines
                     if biz.receipt_face_of(line) is not None}
            if not faces:
                raise HTTPException(422, f"收据 {key} 缺少票面金额。")
            if len(faces) > 1:
                raise HTTPException(422, f"收据 {key} 各行票面金额不一致。")
            payload = {
                "receipt_no": key,
                "station": next((line.get("station") for line in lines if line.get("station")), None),
                "face_amount": next(iter(faces)),
                "lines": [{
                    "sample_id": line["sample_id"],
                    "station": line.get("station"),
                    "books": line.get("books"),
                    "spine_damage": line.get("spine_damage"),
                    "volunteer_hours": line.get("volunteer_hours"),
                    "cost": line.get("cost"),
                } for line in lines],
            }
            normalized = _normalize_or_422(payload)
            item, created = upsert_receipt(db, normalized, actor, source="csv", audit=True)
            created_count += int(created)
            views.append(receipt_view(item))
    return {"name": name, "receipts": views, "registered": len(views), "created": created_count}


def reverse(key, body, actor):
    note = getattr(body, "note", "") or ""
    with Session.begin() as db:
        receipt = require(db, key)
        if receipt.status == biz.RECEIPT_REVERSED:
            raise HTTPException(409, f"收据 {receipt.receipt_no} 已冲销，不能重复冲销。")
        record_state = {
            "receipt_no": receipt.receipt_no,
            "face_amount": receipt.face_amount,
            "status": receipt.status,
            "lines": receipt.lines,
            "settlement": receipt.settlement or {},
        }
        try:
            updated = biz.apply_receipt_reversal(record_state, actor, note)
        except biz.ReceiptError as exc:
            raise HTTPException(409, str(exc)) from exc
        receipt.status = updated["status"]
        receipt.lines = updated["lines"]
        receipt.settlement = updated["settlement"]
        receipt.reversed_by = actor
        receipt.reverse_note = note
        receipt.reversed_at = utcnow()
        receipt.updated_at = utcnow()
        record(db, actor, "receipt_reversed", receipt.id)
        return receipt_view(receipt)


def recompute(key, actor):
    with Session.begin() as db:
        receipt = require(db, key)
        if receipt.status == biz.RECEIPT_REVERSED:
            raise HTTPException(409, "收据已冲销，旧估费已失效；请更正后重新入账再核算。")
        record_state = {
            "receipt_no": receipt.receipt_no,
            "face_amount": receipt.face_amount,
            "status": receipt.status,
            "lines": receipt.lines,
            "settlement": receipt.settlement or {},
        }
        try:
            updated = biz.recompute_receipt(record_state)
        except biz.ReceiptError as exc:
            raise HTTPException(422, str(exc)) from exc
        receipt.lines = updated["lines"]
        receipt.settlement = updated["settlement"]
        receipt.updated_at = utcnow()
        record(db, actor, "receipt_recomputed", receipt.id)
        return receipt_view(receipt)


def seed_demo_receipts(db, rows, actor="seed"):
    """供启动种子复用：把收据场景 CSV 行按收据号幂等登记进台账（不写审计）。"""
    grouped = {}
    order = []
    for row in rows:
        key = biz.receipt_id_of(row)
        if key is None:
            continue
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(row)
    registered = 0
    for key in order:
        lines = grouped[key]
        faces = {biz.receipt_face_of(line) for line in lines
                 if biz.receipt_face_of(line) is not None}
        if len(faces) != 1:
            continue
        payload = {
            "receipt_no": key,
            "station": next((line.get("station") for line in lines if line.get("station")), None),
            "face_amount": next(iter(faces)),
            "lines": [{
                "sample_id": line["sample_id"],
                "station": line.get("station"),
                "books": line.get("books"),
                "spine_damage": line.get("spine_damage"),
                "volunteer_hours": line.get("volunteer_hours"),
                "cost": line.get("cost"),
            } for line in lines],
        }
        normalized = biz.normalize_receipt_payload(payload)
        _item, created = upsert_receipt(db, normalized, actor, source="seed", audit=False)
        registered += int(created)
    return registered
