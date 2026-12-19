"""报价单导出：审批闸门 → 交接载荷 → 文档桩渲染 → 金额来源比对 → 落地存证。

硬口径（对应本单 4 条 AC）：
1. status != approved → 409 REVIEW_REQUIRED（幂等复用分支除外）
2. 文件里出现 calc 解释不了的金额 → 拒绝，error_code=AMOUNT_SOURCE_MISSING
3. 交接载荷中的金额只取 sai_quote_calc 与明细行，请求体里的金额一律不采信
4. 同一 calc 重复导出复用同一文件（同一 file_sha256），不重复渲染
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import SaiQuote, SaiQuoteCalc, SaiQuoteExportLog
from . import doc_stub, storage
from .amounts import check_amounts, extract_file_text


class ExportError(Exception):
    def __init__(self, status: int, code: str, message: str, extra: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra or {}

    def as_dict(self) -> dict:
        d = {"error_code": self.code, "message": self.message}
        d.update(self.extra)
        return d


@dataclass
class ExportResult:
    file_sha256: str
    download_url: str
    expires_at: str
    reused: bool
    calc_id: str
    calc_checksum: str


def canonical_checksum(detail: dict) -> str:
    """calc 指纹：规范化 JSON 后取 sha256，导出前后比对，防「导出途中被改价」。"""
    raw = json.dumps(detail, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def latest_calc(db: Session, quote_id: str) -> SaiQuoteCalc | None:
    stmt = (
        select(SaiQuoteCalc)
        .where(SaiQuoteCalc.quote_id == quote_id, SaiQuoteCalc.deleted_at.is_(None))
        .order_by(SaiQuoteCalc.version.desc())
        .limit(1)
    )
    return db.execute(stmt).scalar_one_or_none()


def ensure_approved(quote: SaiQuote) -> None:
    if quote.status != "approved":
        raise ExportError(
            409, "REVIEW_REQUIRED",
            "quote is not approved; export is only allowed after review approval",
            {"quote_status": quote.status},
        )


def build_handoff(quote: SaiQuote, calc: SaiQuoteCalc) -> dict:
    """组装交接载荷。金额唯一来源 = calc.detail_json 与明细行，调用方无法注入。"""
    detail = json.loads(calc.detail_json or "{}")
    lines = detail.get("lines") or []
    items = []
    for idx, ln in enumerate(lines):
        items.append({
            "name": ln.get("name") or (quote.items[idx].name if idx < len(quote.items) else f"item-{idx + 1}"),
            "qty": int(ln.get("qty", 0)),
            "unit_price_cents": int(ln.get("unit_price_cents", 0)),
            "amount_cents": int(ln.get("amount_cents", 0)),
        })
    return {
        "quote_id": quote.id,
        "calc_id": calc.id,
        "customer_org_name": quote.customer_org_name,
        "valid_until": quote.valid_until,
        "notes": quote.notes,
        "currency": "CNY",
        "items": items,
        "calc": {
            "subtotal_cents": int(calc.subtotal_cents),
            "tax_cents": int(calc.tax_cents),
            "total_cents": int(calc.total_cents),
            "checksum": calc.checksum,
        },
    }


def find_reusable(db: Session, quote_id: str, calc: SaiQuoteCalc, fmt: str) -> SaiQuoteExportLog | None:
    stmt = (
        select(SaiQuoteExportLog)
        .where(
            SaiQuoteExportLog.quote_id == quote_id,
            SaiQuoteExportLog.calc_checksum == calc.checksum,
            SaiQuoteExportLog.format == fmt,
            SaiQuoteExportLog.result == "ok",
            SaiQuoteExportLog.deleted_at.is_(None),
        )
        .order_by(SaiQuoteExportLog.created_at.desc())
        .limit(1)
    )
    return db.execute(stmt).scalar_one_or_none()


def export_quote(db: Session, quote_id: str, fmt: str, actor: str, org_id: str) -> ExportResult:
    quote = db.get(SaiQuote, quote_id)
    if quote is None or quote.deleted_at is not None or quote.org_id != org_id:
        raise ExportError(404, "QUOTE_NOT_FOUND", "quote not found")

    calc = latest_calc(db, quote_id)
    if calc is None:
        raise ExportError(409, "CALC_MISSING", "no calculation snapshot for this quote")

    # AC4：同一 calc 重复导出，直接复用已有文件（即便状态已翻成 exported）
    reuse = find_reusable(db, quote_id, calc, fmt)
    if reuse is not None:
        token, exp = storage.presign(reuse.file_path)
        return ExportResult(reuse.file_sha256, "/api/sai/files/" + token,
                            datetime.fromtimestamp(exp, timezone.utc).isoformat(),
                            True, calc.id, calc.checksum)

    # AC1：审批闸门
    ensure_approved(quote)

    detail = json.loads(calc.detail_json or "{}")
    if canonical_checksum(detail) != calc.checksum:
        raise ExportError(409, "CALC_CHECKSUM_MISMATCH",
                          "calculation snapshot changed after approval",
                          {"expected": calc.checksum, "actual": canonical_checksum(detail)})

    handoff = build_handoff(quote, calc)
    data = doc_stub.render(handoff, fmt)

    sha, path, size = storage.save_bytes(data, f"quote_{quote.id}_{calc.id}.{fmt}")

    # AC2：落盘后回读全文，逐金额找来源
    text = extract_file_text(path)
    orphans = check_amounts(text, detail)
    if orphans:
        try:
            import os
            os.remove(path)
        except OSError:
            pass
        # 被拒也要留审计记录：结果 rejected + 无来源金额（分），文件已删不再留 path
        db.add(SaiQuoteExportLog(
            org_id=quote.org_id,
            site_id=quote.site_id,
            created_by=actor,
            quote_id=quote.id,
            calc_id=calc.id,
            calc_checksum=calc.checksum,
            format=fmt,
            file_sha256=sha,
            file_path="",
            file_size=size,
            exported_by=actor,
            result="rejected",
            orphan_cents=json.dumps(orphans),
        ))
        db.commit()
        raise ExportError(
            422, "AMOUNT_SOURCE_MISSING",
            "exported document contains amounts that cannot be traced to sai_quote_calc",
            {"orphan_cents": orphans, "orphan_yuan": [c / 100 for c in orphans]},
        )

    log = SaiQuoteExportLog(
        org_id=quote.org_id,
        site_id=quote.site_id,
        created_by=actor,
        quote_id=quote.id,
        calc_id=calc.id,
        calc_checksum=calc.checksum,
        format=fmt,
        file_sha256=sha,
        file_path=path,
        file_size=size,
        exported_by=actor,
        result="ok",
        orphan_cents="[]",
    )
    db.add(log)
    quote.status = "exported"
    quote.updated_at = datetime.now(timezone.utc)
    db.commit()

    token, exp = storage.presign(path)
    return ExportResult(sha, "/api/sai/files/" + token,
                        datetime.fromtimestamp(exp, timezone.utc).isoformat(), False, calc.id, calc.checksum)


def presign_ttl_minutes() -> int:
    return storage.TTL_SECONDS // 60


def now_plus_ttl() -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=storage.TTL_SECONDS)).isoformat()
