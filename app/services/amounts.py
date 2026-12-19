"""金额抽取与来源比对。

口径（本单硬约束）：
- 金额在库里一律「分」整数，文档里渲染成「元.两位小数」（千分位逗号可有可无）。
- 导出后把文件全文抽出来，正则找出所有金额，逐个转分去 sai_quote_calc 里找来源；
  任一找不到即拒绝，error_code=AMOUNT_SOURCE_MISSING。
"""
from __future__ import annotations

import re
from typing import Iterable

# 金额形态：
#   ¥1,234.56 / ¥888 / ￥12.30 / 1,234.56 / 1234.56 / 888 元 / 1,234元 / 1,234（千分位整数）
# 不匹配 13%（百分数）或 §1.2 之类单小数
MONEY_RE = re.compile(
    r"(?<![\d.])"
    r"(?:"
    r"[¥￥]\s*(?P<cur>\d{1,3}(?:,\d{3})*|\d+)(?:\.(?P<cur_frac>\d{2}))?(?![\d%])"
    r"|(?P<num>\d{1,3}(?:,\d{3})*|\d+)\.(?P<frac>\d{2})(?![\d%])"
    r"|(?P<yuan>\d{1,3}(?:,\d{3})*|\d+)\s*[元圆]"
    r"|(?P<thou>\d{1,3}(?:,\d{3})+)(?![\d.])"
    r")"
)


def cents_to_yuan(cents: int) -> str:
    """125000 -> '1,250.00'"""
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    return f"{sign}{cents // 100:,}.{cents % 100:02d}"


def extract_amount_cents(text: str) -> list[int]:
    """抽出正文里出现的所有金额（分），保持出现顺序，含重复。

    覆盖：带两位小数（可带千分位/¥前缀）、¥ 前缀整数、以「元/圆」结尾的整数、
    千分位整数（1,234）。不带任何标记的裸整数（如年份、编号）不算金额。
    """
    out = []
    for m in MONEY_RE.finditer(text):
        g = m.groupdict()
        if g.get("cur") is not None:
            whole = int(g["cur"].replace(",", ""))
            frac = int(g.get("cur_frac") or 0)
        elif g.get("num") is not None:
            whole = int(g["num"].replace(",", ""))
            frac = int(g["frac"])
        elif g.get("yuan") is not None:
            whole = int(g["yuan"].replace(",", ""))
            frac = 0
        elif g.get("thou") is not None:
            whole = int(g["thou"].replace(",", ""))
            frac = 0
        else:
            continue
        out.append(whole * 100 + frac)
    return out


def allowed_cents(calc_detail: dict) -> set[int]:
    """calc 明细能解释的全部金额集合。

    calc_detail 结构：
      {"lines":[{"qty":2,"unit_price_cents":12000,"amount_cents":24000}, ...],
       "subtotal_cents":..,"tax_cents":..,"total_cents":..}
    """
    allowed: set[int] = {0}
    for ln in calc_detail.get("lines", []):
        qty = int(ln.get("qty", 0))
        unit = int(ln.get("unit_price_cents", 0))
        amt = int(ln.get("amount_cents", 0))
        allowed.update({unit, amt, qty * unit})
    for k in ("subtotal_cents", "tax_cents", "total_cents"):
        if k in calc_detail:
            allowed.add(int(calc_detail[k]))
    return allowed


def check_amounts(text: str, calc_detail: dict) -> list[int]:
    """返回「无来源」的金额（分）。空列表 = 全部有来源。"""
    allowed = allowed_cents(calc_detail)
    return [c for c in extract_amount_cents(text) if c not in allowed]


def iter_docx_text(path: str) -> Iterable[str]:
    from docx import Document

    doc = Document(path)
    for p in doc.paragraphs:
        if p.text:
            yield p.text
    for t in doc.tables:
        for row in t.rows:
            for cell in row.cells:
                if cell.text:
                    yield cell.text


def iter_pdf_text(path: str) -> Iterable[str]:
    from pypdf import PdfReader

    reader = PdfReader(path)
    for page in reader.pages:
        txt = page.extract_text() or ""
        if txt:
            yield txt


def extract_file_text(path: str) -> str:
    if path.lower().endswith(".pdf"):
        return "\n".join(iter_pdf_text(path))
    return "\n".join(iter_docx_text(path))
