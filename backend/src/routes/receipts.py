from fastapi import APIRouter, Depends

from src.routes.dependencies import analyst, current_account, finance
from src.schemas.requests import ReceiptAction, ReceiptImport, ReceiptPost
from src.services import receipts as receipt_service

router = APIRouter(dependencies=[Depends(current_account)])


@router.get("/receipts")
def list_receipts():
    return receipt_service.list_receipts()


@router.post("/receipts")
def post_receipt(body: ReceiptPost, account=Depends(analyst)):
    """收据入账；同一收据号与内容重试只返回既有登记（created=false）。"""
    return receipt_service.post_payload(body, account.email)


@router.post("/receipts/import")
def import_receipts(body: ReceiptImport, account=Depends(analyst)):
    """按任务册 CSV（含收据号、票面金额列）批量登记收据，同样幂等。"""
    return receipt_service.import_csv(body.name, body.csv, account.email)


@router.get("/receipts/{key}")
def get_receipt(key: str):
    return receipt_service.get_view(key)


@router.post("/receipts/{key}/reverse")
def reverse_receipt(key: str, body: ReceiptAction, account=Depends(finance)):
    """冲销：未核实费用恢复未结，旧估费失效。"""
    return receipt_service.reverse(key, body, account.email)


@router.post("/receipts/{key}/recompute")
def recompute_receipt(key: str, account=Depends(analyst)):
    """按票内已知实付重新核算未知单估费。"""
    return receipt_service.recompute(key, account.email)
