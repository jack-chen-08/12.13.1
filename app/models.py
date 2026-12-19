"""数据模型：统一字段 id/org_id/site_id/created_at/created_by/updated_at/deleted_at，
金额一律「分」存整数。"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import BigInteger, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class UnifiedFields:
    """全业务表统一字段（软删除 + 组织/站点隔离）。"""

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    org_id: Mapped[str] = mapped_column(String(36), index=True)
    site_id: Mapped[str] = mapped_column(String(36), index=True, default="site-default")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    created_by: Mapped[str] = mapped_column(String(64), default="system")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SaiQuote(UnifiedFields, Base):
    """报价单主表。status: draft / pending_review / approved / rejected / exported"""

    __tablename__ = "sai_quote"

    status: Mapped[str] = mapped_column(String(24), default="draft", index=True)
    customer_org_name: Mapped[str] = mapped_column(String(200), default="")
    valid_until: Mapped[str] = mapped_column(String(32), default="")
    notes: Mapped[str] = mapped_column(Text, default="")

    items: Mapped[list["SaiQuoteItem"]] = relationship(back_populates="quote", lazy="selectin")
    calcs: Mapped[list["SaiQuoteCalc"]] = relationship(back_populates="quote", lazy="selectin")


class SaiQuoteItem(UnifiedFields, Base):
    """报价明细行。金额全部以分存整数。"""

    __tablename__ = "sai_quote_item"

    quote_id: Mapped[str] = mapped_column(String(36), ForeignKey("sai_quote.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    qty: Mapped[int] = mapped_column(Integer, default=1)
    unit_price_cents: Mapped[int] = mapped_column(BigInteger, default=0)
    amount_cents: Mapped[int] = mapped_column(BigInteger, default=0)

    quote: Mapped[SaiQuote] = relationship(back_populates="items")


class SaiQuoteCalc(UnifiedFields, Base):
    """计算结果快照 —— 全系统唯一的金额来源。

    checksum = sha256(规范化 calc 明细)，导出时比对，防止「导出前被改价」。
    """

    __tablename__ = "sai_quote_calc"

    quote_id: Mapped[str] = mapped_column(String(36), ForeignKey("sai_quote.id"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    checksum: Mapped[str] = mapped_column(String(64), index=True)
    subtotal_cents: Mapped[int] = mapped_column(BigInteger, default=0)
    tax_cents: Mapped[int] = mapped_column(BigInteger, default=0)
    total_cents: Mapped[int] = mapped_column(BigInteger, default=0)
    detail_json: Mapped[str] = mapped_column(Text, default="{}")

    quote: Mapped[SaiQuote] = relationship(back_populates="calcs")


class SaiQuoteExportLog(UnifiedFields, Base):
    """导出审计日志：一次尝试一行（成功与被拒都留痕），含文件指纹与 calc 指纹，可回溯。"""

    __tablename__ = "sai_quote_export_log"

    quote_id: Mapped[str] = mapped_column(String(36), index=True)
    calc_id: Mapped[str] = mapped_column(String(36), index=True)
    calc_checksum: Mapped[str] = mapped_column(String(64))
    format: Mapped[str] = mapped_column(String(8))
    file_sha256: Mapped[str] = mapped_column(String(64), index=True)
    file_path: Mapped[str] = mapped_column(String(400))
    file_size: Mapped[int] = mapped_column(BigInteger, default=0)
    exported_by: Mapped[str] = mapped_column(String(64), default="")
    # ok / rejected；被拒时 file_sha256 记当时生成并已删除的文件指纹，orphan_cents 记无来源金额（JSON 数组，分）
    result: Mapped[str] = mapped_column(String(16), default="ok", index=True)
    orphan_cents: Mapped[str | None] = mapped_column(Text, nullable=True)
