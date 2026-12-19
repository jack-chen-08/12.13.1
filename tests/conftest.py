import os
import sys
import uuid
from datetime import datetime, timezone

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# 测试用独立文件库，避免污染默认 sai_quote.db
DB_FILE = os.path.join(ROOT, "test_sai.db")
os.environ.setdefault("SAI_DATABASE_URL", "sqlite:///" + DB_FILE)
os.environ.setdefault("SAI_STORAGE_DIR", os.path.join(ROOT, "test_storage"))
# PostgreSQL 16 走迁移建表（见 README「在 PostgreSQL 16 上跑」）；SQLite 仍用 create_all 零配置。
IS_PG = not os.environ["SAI_DATABASE_URL"].startswith("sqlite")

from app.db import Base, SessionLocal, engine  # noqa: E402
from app.models import SaiQuote, SaiQuoteCalc, SaiQuoteItem  # noqa: E402
from app.services import doc_stub  # noqa: E402
from app.services.export import canonical_checksum  # noqa: E402

ORG = "org-demo"


@pytest.fixture(scope="session", autouse=True)
def _schema():
    if IS_PG:
        # 表由 `alembic upgrade head` 建，测试不再 drop/create；先确认迁移已跑过并核对表在
        from sqlalchemy import inspect

        insp = inspect(engine)
        tables = set(insp.get_table_names())
        missing = {"alembic_version", "sai_quote", "sai_quote_item",
                   "sai_quote_calc", "sai_quote_export_log"} - tables
        assert not missing, "先对同一 SAI_DATABASE_URL 跑 alembic upgrade head，缺表: %s" % missing
        yield
        return
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture(autouse=True)
def _clean():
    doc_stub.reset()
    yield
    db = SessionLocal()
    for tbl in ("sai_quote_export_log", "sai_quote_calc", "sai_quote_item", "sai_quote"):
        db.execute(__import__("sqlalchemy").text("DELETE FROM %s" % tbl))
    db.commit()
    db.close()


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c


def make_quote(db, status="approved", org_id=ORG, lines=None, tax_cents=0):
    """造一张带 calc 的报价单；金额全部以分存整数。"""
    lines = lines or [
        {"name": "标准展位", "qty": 2, "unit_price_cents": 50000},
        {"name": "宣传位", "qty": 1, "unit_price_cents": 25000},
    ]
    quote = SaiQuote(org_id=org_id, site_id="site-1", status=status,
                     customer_org_name="东莞示例科技有限公司",
                     valid_until="2026-12-31", notes="虚构样例数据", created_by="sales-01")
    db.add(quote)
    db.flush()

    detail_lines, subtotal = [], 0
    for ln in lines:
        amount = ln["qty"] * ln["unit_price_cents"]
        subtotal += amount
        item = SaiQuoteItem(org_id=org_id, site_id="site-1", quote_id=quote.id,
                            name=ln["name"], qty=ln["qty"],
                            unit_price_cents=ln["unit_price_cents"], amount_cents=amount)
        db.add(item)
        detail_lines.append({**ln, "amount_cents": amount})

    total = subtotal + tax_cents
    detail = {"lines": detail_lines, "subtotal_cents": subtotal,
              "tax_cents": tax_cents, "total_cents": total}
    calc = SaiQuoteCalc(org_id=org_id, site_id="site-1", quote_id=quote.id, version=1,
                        checksum=canonical_checksum(detail), subtotal_cents=subtotal,
                        tax_cents=tax_cents, total_cents=total,
                        detail_json=__import__("json").dumps(detail, ensure_ascii=False))
    db.add(calc)
    db.commit()
    return quote, calc, detail
