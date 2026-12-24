"""learning_outbox_and_context_version

Revision ID: learning_0002
Revises: learning_0001
Create Date: 2026-12-24 20:45:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from migrations_domains.migration_helpers import (
    create_outbox_and_inbox_tables,
    drop_outbox_and_inbox_tables,
)

revision: str = "learning_0002"
down_revision: Union[str, None] = "learning_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("user_profiles") as batch_op:
        batch_op.add_column(
            sa.Column(
                "context_version",
                sa.Integer(),
                nullable=False,
                server_default="1",
            )
        )
        batch_op.add_column(
            sa.Column(
                "account_status",
                sa.String(length=20),
                nullable=False,
                server_default="active",
            )
        )

    create_outbox_and_inbox_tables(runtime_role="edunova_learning_runtime")


def downgrade() -> None:
    drop_outbox_and_inbox_tables()
    with op.batch_alter_table("user_profiles") as batch_op:
        batch_op.drop_column("account_status")
        batch_op.drop_column("context_version")
