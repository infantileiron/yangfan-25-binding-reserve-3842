from datetime import datetime

from sqlalchemy import String, Text
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base, new_id, utcnow
from src.models.dataset import DatasetRows


class Receipt(Base):
    """收据登记台账：一张收据聚合若干修书单，支持入账幂等与冲销重算。"""

    __tablename__ = "receipts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    receipt_no: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    station: Mapped[str | None] = mapped_column(String(40), nullable=True)
    face_amount: Mapped[float] = mapped_column()
    status: Mapped[str] = mapped_column(String(20), default="已入账", index=True)
    # 规范化后的票内行（含 cost / fee_status / estimate）与结算快照
    lines: Mapped[list] = mapped_column(DatasetRows())
    settlement: Mapped[dict] = mapped_column(DatasetRows())
    checksum: Mapped[str] = mapped_column(String(64), unique=True)
    source: Mapped[str] = mapped_column(String(40), default="api")
    actor: Mapped[str] = mapped_column(String(160))
    reversed_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    reverse_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reversed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
