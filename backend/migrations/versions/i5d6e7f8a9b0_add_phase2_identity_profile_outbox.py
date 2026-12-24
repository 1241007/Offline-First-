"""add_phase2_identity_profile_outbox

Revision ID: i5d6e7f8a9b0
Revises: h4c5d6e7f8a9
Create Date: 2026-12-24 20:50:00.000000

Adds:
  - `users.display_name` backfilled from `user_profiles.full_name` (or email prefix)
  - `user_profiles.context_version` and `user_profiles.account_status`
  - `outbox_events` and `inbox_events` for transactional eventing
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

from migrations_domains.migration_helpers import (
    create_outbox_and_inbox_tables,
    drop_outbox_and_inbox_tables,
)

revision: str = "i5d6e7f8a9b0"
down_revision: Union[str, None] = "h4c5d6e7f8a9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.add_column(
            sa.Column(
                "display_name",
                sa.String(length=255),
                nullable=False,
                server_default="",
            )
        )

    bind = op.get_bind()
    bind.execute(
        text(
            "UPDATE users SET display_name = ("
            "  SELECT full_name FROM user_profiles WHERE user_profiles.user_id = users.id"
            ") WHERE EXISTS ("
            "  SELECT 1 FROM user_profiles WHERE user_profiles.user_id = users.id"
            ")"
        )
    )
    if bind.dialect.name == "postgresql":
        bind.execute(
            text(
                "UPDATE users SET display_name = split_part(email, '@', 1) "
                "WHERE display_name = '' OR display_name IS NULL"
            )
        )
    else:
        bind.execute(
            text(
                "UPDATE users SET display_name = substr(email, 1, instr(email, '@') - 1) "
                "WHERE (display_name = '' OR display_name IS NULL) AND instr(email, '@') > 1"
            )
        )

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

    create_outbox_and_inbox_tables()


def downgrade() -> None:
    drop_outbox_and_inbox_tables()
    with op.batch_alter_table("user_profiles") as batch_op:
        batch_op.drop_column("account_status")
        batch_op.drop_column("context_version")
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_column("display_name")
