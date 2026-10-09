"""Preserve traffic sample quality, source and shared-port binding.

Revision ID: 0005_sample_provenance
Revises: 0004_encrypt_seed_credentials
"""
from alembic import op
import sqlalchemy as sa

revision = "0005_sample_provenance"
down_revision = "0004_encrypt_seed_credentials"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "interface_sample_details" not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(
            "interface_sample_details",
            sa.Column("device_id", sa.String(200), primary_key=True),
            sa.Column("interface_id", sa.String(240), primary_key=True),
            sa.Column("ts", sa.Float(), primary_key=True),
            sa.Column("payload", sa.JSON(), nullable=False),
        )


def downgrade() -> None:
    if "interface_sample_details" in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table("interface_sample_details")
