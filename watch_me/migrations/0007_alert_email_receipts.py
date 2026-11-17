"""Record Mailpit acceptance of each critical alert episode."""

from alembic import op
import sqlalchemy as sa

revision = "0007_alert_email_receipts"
down_revision = "0006_network_tests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("alert_email_receipts"):
        op.create_table(
            "alert_email_receipts",
            sa.Column("alert_id", sa.String(260), primary_key=True),
            sa.Column("opened_at", sa.String(80), primary_key=True),
            sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("alert_email_receipts"):
        op.drop_table("alert_email_receipts")
