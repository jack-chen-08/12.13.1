"""文档自动化模块的接口桩（S5-DOC 报价单部分）。

真实系统里这层是独立服务，本单先用桩：用固定模板把交接载荷渲染成 docx / pdf。
桩刻意做成「可注入异常」：测试能让它吐出含计算结果以外金额的文件，用来验证
导出侧的金额来源比对确实会拦。

对接点（README 有同步说明）：
    render(handoff: dict, fmt: str) -> bytes
生产替换时保持签名与「只吃 handoff 里的金额」这一约束即可。
"""
from __future__ import annotations

import io
import zipfile
from typing import Any

from .amounts import cents_to_yuan

# 测试注入钩子：让桩渲染出一个 calc 里没有的金额（AC2 用）
_TAMPER_EXTRA_CENTS: int | None = None
# 测试注入钩子：让桩原样多印一行文本（测「888 元 / ¥888」这类整数金额用）
_TAMPER_RAW: str | None = None
# 最近一次收到的载荷（测试断言 AC3 用）
LAST_HANDOFF: dict[str, Any] | None = None
CALL_COUNT = 0


def set_tamper_extra(cents: int | None) -> None:
    """让桩在文件末尾多印一行「备注金额：X」，模拟文档侧引用了外部金额。"""
    global _TAMPER_EXTRA_CENTS
    _TAMPER_EXTRA_CENTS = cents


def set_tamper_raw(text: str | None) -> None:
    """让桩在文件末尾原样多印一行文本（如 '备注金额：888 元'）。"""
    global _TAMPER_RAW
    _TAMPER_RAW = text


def reset() -> None:
    global _TAMPER_EXTRA_CENTS, _TAMPER_RAW, LAST_HANDOFF, CALL_COUNT
    _TAMPER_EXTRA_CENTS = None
    _TAMPER_RAW = None
    LAST_HANDOFF = None
    CALL_COUNT = 0


def _lines(handoff: dict) -> list[tuple[str, str]]:
    """把载荷摊平成 (标签, 值) 行；金额一律由 cents 现算，不从调用方拿字符串。"""
    rows: list[tuple[str, str]] = [
        ("Quotation / 报价单", handoff.get("quote_id", "")),
        ("Customer / 客户", handoff.get("customer_org_name", "")),
        ("Valid until / 有效期", handoff.get("valid_until", "")),
    ]
    for it in handoff.get("items", []):
        rows.append((
            f"{it['name']} x{it['qty']} @ {cents_to_yuan(it['unit_price_cents'])}",
            cents_to_yuan(it["amount_cents"]),
        ))
    calc = handoff.get("calc", {})
    rows.append(("Subtotal / 小计", cents_to_yuan(calc.get("subtotal_cents", 0))))
    rows.append(("Tax / 税额", cents_to_yuan(calc.get("tax_cents", 0))))
    rows.append(("Total / 合计", cents_to_yuan(calc.get("total_cents", 0))))
    rows.append(("Calc checksum", handoff.get("calc", {}).get("checksum", "")))
    if handoff.get("notes"):
        rows.append(("Notes / 说明", handoff["notes"]))
    if _TAMPER_EXTRA_CENTS is not None:
        rows.append(("Remark / 备注金额", cents_to_yuan(_TAMPER_EXTRA_CENTS)))
    if _TAMPER_RAW is not None:
        rows.append(("Raw remark", _TAMPER_RAW))
    return rows


def render(handoff: dict, fmt: str) -> bytes:
    global LAST_HANDOFF, CALL_COUNT
    LAST_HANDOFF = handoff
    CALL_COUNT += 1
    if fmt == "docx":
        return _render_docx(handoff)
    if fmt == "pdf":
        return _render_pdf(handoff)
    raise ValueError("unsupported format: %s" % fmt)


def _render_docx(handoff: dict) -> bytes:
    from docx import Document
    from docx.shared import Pt

    doc = Document()
    doc.add_heading("Quotation / 报价单", level=1)
    t = doc.add_table(rows=1, cols=2)
    t.style = "Light Grid Accent 1"
    hdr = t.rows[0].cells
    hdr[0].text, hdr[1].text = "Item / 项目", "Amount / 金额"
    for label, value in _lines(handoff)[3:]:
        row = t.add_row().cells
        row[0].text, row[1].text = label, value
    for label, value in _lines(handoff)[:3]:
        p = doc.add_paragraph()
        p.add_run(f"{label}: {value}").font.size = Pt(10)
    for label, value in _lines(handoff)[-2:]:
        doc.add_paragraph(f"{label}: {value}")
    # 固定文档属性，保证同一载荷渲染出的字节完全一致（AC4 的前提）
    cp = doc.core_properties
    cp.created = cp.modified = __import__("datetime").datetime(2026, 1, 1, 0, 0, 0)
    cp.author = "doc-automation-stub"
    cp.last_modified_by = "doc-automation-stub"
    cp.revision = 1
    buf = io.BytesIO()
    doc.save(buf)
    return _normalize_zip(buf.getvalue())


def _normalize_zip(raw: bytes) -> bytes:
    """抹掉 zip 条目时间戳 —— docx 是 zip，时间戳不同会让同内容的 sha256 不同。"""
    src = zipfile.ZipFile(io.BytesIO(raw))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            zi = zipfile.ZipInfo(info.filename, date_time=(1980, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = info.external_attr
            dst.writestr(zi, data)
    src.close()
    return out.getvalue()


def _render_pdf(handoff: dict) -> bytes:
    """最小单页 PDF（ASCII 文本）。桩不做字体嵌入，中文走 docx 分支。"""
    def esc(s: str) -> str:
        s = str(s).encode("ascii", "ignore").decode() or "-"
        return s.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")

    lines = []
    for label, value in _lines(handoff):
        if any(ord(ch) > 127 for ch in str(label)):
            label = "Item"
        lines.append(f"{esc(label)}: {esc(value)}")

    y = 800
    body = []
    for ln in lines:
        body.append("BT /F1 11 Tf 50 %d Td (%s) Tj ET" % (y, ln))
        y -= 18
    stream = "\n".join(body).encode("latin-1", "replace")

    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, body_obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body_obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n" % (len(objs) + 1)
    out += b"0000000000 65535 f \n"
    for off in offsets[1:]:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)
