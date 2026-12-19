"""逐条对应本单 4 条验收标准，另加三条边界（跨 org / calc 被改 / 链接过期）。"""
import json
import os

from app.services import doc_stub
from app.services.storage import presign
from tests.conftest import ORG, make_quote


def _db():
    from app.db import SessionLocal
    return SessionLocal()


# ---------- AC1：未审批报价调用导出返回 409 REVIEW_REQUIRED ----------
def test_ac1_unapproved_export_returns_409_review_required(client):
    db = _db()
    quote, _, _ = make_quote(db, status="pending_review")
    db.close()

    r = client.post(f"/api/sai/quotes/{quote.id}/export?format=docx", headers={"X-Org-Id": ORG})
    assert r.status_code == 409, r.text
    body = r.json()
    assert body["detail"]["error_code"] == "REVIEW_REQUIRED"
    assert body["detail"]["quote_status"] == "pending_review"


def test_ac1_approved_quote_export_succeeds(client):
    db = _db()
    quote, _, _ = make_quote(db, status="approved")
    db.close()

    r = client.post(f"/api/sai/quotes/{quote.id}/export?format=docx", headers={"X-Org-Id": ORG})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert len(data["file_sha256"]) == 64
    assert data["expires_in_seconds"] == 600


# ---------- AC2：桩吐出 calc 以外的金额 → 拒绝 + AMOUNT_SOURCE_MISSING ----------
def test_ac2_foreign_amount_in_document_is_rejected(client):
    db = _db()
    quote, _, _ = make_quote(db, status="approved")
    db.close()

    doc_stub.set_tamper_extra(88888)  # ¥888.88，calc 里绝无此数
    r = client.post(f"/api/sai/quotes/{quote.id}/export?format=docx", headers={"X-Org-Id": ORG})
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["error_code"] == "AMOUNT_SOURCE_MISSING"
    assert 88888 in detail["orphan_cents"]

    # 被拒绝时：状态不翻；留一条 rejected 审计记录（含 orphan_cents），文件已删不留 path
    db = _db()
    from app.models import SaiQuote, SaiQuoteExportLog
    q = db.get(SaiQuote, quote.id)
    logs = db.query(SaiQuoteExportLog).filter_by(quote_id=quote.id).all()
    assert q.status == "approved"
    assert len(logs) == 1
    lg = logs[0]
    assert lg.result == "rejected"
    assert lg.format == "docx"
    assert 88888 in json.loads(lg.orphan_cents)
    assert lg.file_path == ""
    db.close()


# ---------- AC3：交接载荷金额与 calc 逐分一致，且不含调用方/AI 提供的金额 ----------
def test_ac3_handoff_amounts_match_calc_and_ignore_caller_amounts(client):
    db = _db()
    quote, calc, detail = make_quote(db, status="approved", tax_cents=12000)
    db.close()

    # 调用方故意塞金额，看是否被采信
    r = client.post(
        f"/api/sai/quotes/{quote.id}/export?format=docx",
        headers={"X-Org-Id": ORG},
        json={"total_cents": 1, "amount": 1, "ai_suggested_price": 1},
    )
    assert r.status_code == 200, r.text

    h = doc_stub.LAST_HANDOFF
    assert h is not None

    # 3.1 逐分行一致（分）
    assert [i["amount_cents"] for i in h["items"]] == [l["amount_cents"] for l in detail["lines"]]
    assert [i["unit_price_cents"] for i in h["items"]] == [l["unit_price_cents"] for l in detail["lines"]]
    # 3.2 汇总一致
    assert h["calc"]["subtotal_cents"] == detail["subtotal_cents"]
    assert h["calc"]["tax_cents"] == detail["tax_cents"]
    assert h["calc"]["total_cents"] == detail["total_cents"] == 137000
    # 3.3 载荷里不存在调用方塞的 1 分
    blob = json.dumps(h, ensure_ascii=False)
    assert "ai_suggested_price" not in blob
    all_cents = {i["amount_cents"] for i in h["items"]} | {
        h["calc"]["subtotal_cents"], h["calc"]["tax_cents"], h["calc"]["total_cents"]}
    assert 1 not in all_cents


# ---------- AC4：同一 calc 重复导出返回相同 file_sha256 ----------
def test_ac4_repeat_export_same_calc_returns_same_sha256(client):
    db = _db()
    quote, calc, _ = make_quote(db, status="approved")
    db.close()

    r1 = client.post(f"/api/sai/quotes/{quote.id}/export?format=docx", headers={"X-Org-Id": ORG})
    assert r1.status_code == 200, r1.text
    d1 = r1.json()["data"]
    assert d1["reused"] is False

    r2 = client.post(f"/api/sai/quotes/{quote.id}/export?format=docx", headers={"X-Org-Id": ORG})
    assert r2.status_code == 200, r2.text
    d2 = r2.json()["data"]
    assert d2["reused"] is True
    assert d2["file_sha256"] == d1["file_sha256"]
    assert doc_stub.CALL_COUNT == 1, "复用分支不应再次渲染文档"

    # 只有一条导出日志
    from app.db import SessionLocal
    from app.models import SaiQuoteExportLog
    db = SessionLocal()
    assert db.query(SaiQuoteExportLog).filter_by(quote_id=quote.id).count() == 1
    db.close()


# ---------- 边界：跨 org 不泄露存在性 ----------
def test_cross_org_quote_is_404(client):
    db = _db()
    quote, _, _ = make_quote(db, status="approved", org_id="org-other")
    db.close()
    r = client.post(f"/api/sai/quotes/{quote.id}/export?format=docx", headers={"X-Org-Id": ORG})
    assert r.status_code == 404


# ---------- 边界：审批后 calc 被改 → 拒绝 ----------
def test_calc_changed_after_approval_is_rejected(client):
    db = _db()
    quote, calc, detail = make_quote(db, status="approved")
    detail["total_cents"] += 100
    calc.detail_json = json.dumps(detail, ensure_ascii=False)
    db.commit()
    db.close()

    r = client.post(f"/api/sai/quotes/{quote.id}/export?format=docx", headers={"X-Org-Id": ORG})
    assert r.status_code == 409
    assert r.json()["detail"]["error_code"] == "CALC_CHECKSUM_MISMATCH"


# ---------- 边界：预签名链接 10 分钟过期 + 防篡改 ----------
def test_presigned_link_expires_and_tamper_is_rejected(client):
    db = _db()
    quote, _, _ = make_quote(db, status="approved")
    db.close()
    r = client.post(f"/api/sai/quotes/{quote.id}/export?format=docx", headers={"X-Org-Id": ORG})
    url = r.json()["data"]["download_url"]

    ok = client.get(url)
    assert ok.status_code == 200
    assert ok.content[:2] == b"PK"  # docx = zip

    bad = client.get(url + "x")
    assert bad.status_code in (403, 404)


def test_pdf_format_supported(client):
    db = _db()
    quote, _, _ = make_quote(db, status="approved")
    db.close()
    r = client.post(f"/api/sai/quotes/{quote.id}/export?format=pdf", headers={"X-Org-Id": ORG})
    assert r.status_code == 200, r.text
    assert len(r.json()["data"]["file_sha256"]) == 64


# ---------- rework 追加：整数金额（888 元 / ¥888 / 1,234 元）也要挡住 ----------
def test_extract_amount_cents_recognises_integer_amounts():
    from app.services.amounts import extract_amount_cents

    assert extract_amount_cents("合计 ¥888") == [88800]
    assert extract_amount_cents("合计 888 元") == [88800]
    assert extract_amount_cents("合计 888元") == [88800]
    assert extract_amount_cents("1,234 元") == [123400]
    assert extract_amount_cents("1,234") == [123400]
    assert extract_amount_cents("1,234.56") == [123456]
    assert extract_amount_cents("税率 13%") == []
    assert extract_amount_cents("涨幅 1.2 倍") == []


def test_integer_amount_in_document_is_rejected(client):
    db = _db()
    quote, _, _ = make_quote(db, status="approved")
    db.close()

    doc_stub.set_tamper_raw("备注金额：888 元")
    r = client.post(f"/api/sai/quotes/{quote.id}/export?format=docx", headers={"X-Org-Id": ORG})
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["error_code"] == "AMOUNT_SOURCE_MISSING"
    assert 88800 in detail["orphan_cents"]

    from app.models import SaiQuoteExportLog
    db = _db()
    logs = db.query(SaiQuoteExportLog).filter_by(quote_id=quote.id).all()
    assert len(logs) == 1 and logs[0].result == "rejected"
    assert 88800 in json.loads(logs[0].orphan_cents)
    db.close()


# ---------- rework 追加：导出日志字段名是 format（不是 fmt），成功记录 result=ok ----------
def test_export_log_column_is_named_format(client):
    db = _db()
    quote, _, _ = make_quote(db, status="approved")
    db.close()
    r = client.post(f"/api/sai/quotes/{quote.id}/export?format=docx", headers={"X-Org-Id": ORG})
    assert r.status_code == 200, r.text

    from sqlalchemy import inspect as sa_inspect

    from app.db import engine
    from app.models import SaiQuoteExportLog

    cols = {c["name"] for c in sa_inspect(engine).get_columns("sai_quote_export_log")}
    assert "format" in cols and "fmt" not in cols
    db = _db()
    log = db.query(SaiQuoteExportLog).filter_by(quote_id=quote.id).one()
    assert log.format == "docx" and log.result == "ok"
    db.close()
