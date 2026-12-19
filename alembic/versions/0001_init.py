"""init: sai_quote / sai_quote_item / sai_quote_calc / sai_quote_export_log

Revision ID: 0001_init
Revises:
Create Date: 2026-12-13
"""
import sqlalchemy as sa
from alembic import op

revision = "0001_init"
down_revision = None
branch_labels = None
depends_on = None

UNIFIED = [
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column("org_id", sa.String(36), nullable=False, index=True),
    sa.Column("site_id", sa.String(36), nullable=False, index=True),
    sa.Column("created_at", sa.DateTime(timezone=True)),
    sa.Column("created_by", sa.String(64)),
    sa.Column("updated_at", sa.DateTime(timezone=True)),
    sa.Column("deleted_at", sa.DateTime(timezone=True)),
]


def upgrade() -> None:
    op.create_table(
        "sai_quote",
        *UNIFIED,
        sa.Column("status", sa.String(24), nullable=False, index=True),
        sa.Column("customer_org_name", sa.String(200)),
        sa.Column("valid_until", sa.String(32)),
        sa.Column("notes", sa.Text()),
    )
    op.create_table(
        "sai_quote_item",
        *UNIFIED,
        sa.Column("quote_id", sa.String(36), sa.ForeignKey("sai_quote.id"), index=True),
        sa.Column("name", sa.String(200)),
        sa.Column("qty", sa.Integer),
        sa.Column("unit_price_cents", sa.BigInteger),
        sa.Column("amount_cents", sa.BigInteger),
    )
    op.create_table(
        "sai_quote_calc",
        *UNIFIED,
        sa.Column("quote_id", sa.String(36), sa.ForeignKey("sai_quote.id"), index=True),
        sa.Column("version", sa.Integer),
        sa.Column("checksum", sa.String(64), index=True),
        sa.Column("subtotal_cents", sa.BigInteger),
        sa.Column("tax_cents", sa.BigInteger),
        sa.Column("total_cents", sa.BigInteger),
        sa.Column("detail_json", sa.Text()),
    )
    op.create_table(
        "sai_quote_export_log",
        *UNIFIED,
        sa.Column("quote_id", sa.String(36), index=True),
        sa.Column("calc_id", sa.String(36), index=True),
        sa.Column("calc_checksum", sa.String(64)),
        sa.Column("format", sa.String(8)),
        sa.Column("file_sha256", sa.String(64), index=True),
        sa.Column("file_path", sa.String(400)),
        sa.Column("file_size", sa.BigInteger),
        sa.Column("exported_by", sa.String(64)),
        sa.Column("result", sa.String(16), nullable=False, server_default="ok", index=True),
        sa.Column("orphan_cents", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    for t in ("sai_quote_export_log", "sai_quote_calc", "sai_quote_item", "sai_quote"):
        op.drop_table(t)
