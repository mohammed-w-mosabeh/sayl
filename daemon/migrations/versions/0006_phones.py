"""paired phones and the links they sent

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "phone",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("certificate", sa.LargeBinary(), nullable=False),
        sa.Column("auto_start", sa.Boolean(), nullable=False),
        sa.Column("paired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "phonelink",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("phone_id", sa.String(), nullable=False),
        sa.Column("ref", sa.String(), nullable=False),
        sa.Column("url", sa.String(), nullable=False),
        sa.Column(
            "status",
            sa.Enum("WAITING", "ADDED", "DISMISSED", name="phonelinkstatus"),
            nullable=False,
        ),
        sa.Column("download_id", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["phone_id"], ["phone.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("phone_id", "ref"),
    )
    op.create_index("ix_phonelink_phone_id", "phonelink", ["phone_id"])
    op.create_index("ix_phonelink_download_id", "phonelink", ["download_id"])


def downgrade() -> None:
    op.drop_table("phonelink")
    op.drop_table("phone")
