"""Persist real network-test runs separately from monitoring inventory.

Revision ID: 0006_network_tests
Revises: 0005_sample_provenance
"""
from alembic import op
import sqlalchemy as sa

revision = "0006_network_tests"
down_revision = "0005_sample_provenance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "network_test_runs" not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(
            "network_test_runs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("status", sa.String(16), nullable=False),
            sa.Column("created_at", sa.String(40), nullable=False),
            sa.Column("payload", sa.JSON(), nullable=False),
        )


def downgrade() -> None:
    if "network_test_runs" in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table("network_test_runs")
