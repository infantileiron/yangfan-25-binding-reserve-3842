import json

from sqlalchemy import func, select

from migrations.bootstrap import migrate
from src.business.demo import demo_rows
from src.business.profile import PROFILE
from src.business.receipt_demo import receipt_demo_rows, receipt_seed_name
from src.config.settings import Session, engine
from src.constants.workflow import Role
from src.models.account import Account
from src.models.dataset import Dataset
from src.services.datasets import save_in
from src.services.receipts import seed_demo_receipts
from src.utils.csv_data import parse_csv, render_csv
from src.utils.passwords import hash_password

PASSWORD = "Yangfan-demo-2026"


def seed():
    columns = PROFILE["columns"]
    rows = parse_csv(render_csv(demo_rows(), [column["key"] for column in columns]), columns)
    receipt_rows = parse_csv(
        render_csv(receipt_demo_rows(), [column["key"] for column in columns]), columns)
    with Session.begin() as db:
        for role in Role:
            email = f"{role.value}@demo.local"
            if db.get(Account, email) is None:
                db.add(Account(email=email, role=role.value, password_hash=hash_password(PASSWORD)))
        db.flush()
        item, created = save_in(db, PROFILE["seed_name"], rows, "seed", audit=False)
        receipt_item, receipt_created = save_in(db, receipt_seed_name(), receipt_rows, "seed", audit=False)
        receipt_registered = seed_demo_receipts(db, receipt_rows, actor="seed")
        return {
            "accounts": db.scalar(select(func.count()).select_from(Account)),
            "datasets": db.scalar(select(func.count()).select_from(Dataset)),
            "rows": len(item.rows), "checksum": item.checksum, "created": created,
            "receipt_dataset_rows": len(receipt_item.rows),
            "receipt_dataset_created": receipt_created,
            "receipts_registered_new": receipt_registered,
        }


if __name__ == "__main__":
    migrate(engine)
    print(json.dumps(seed(), ensure_ascii=False))
