"""auth_display_name_and_outbox

Revision ID: auth_0002
Revises: auth_0001
Create Date: 2026-12-24 20:45:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

from migrations_domains.migration_helpers import (
    create_outbox_and_inbox_tables,
    drop_outbox_and_inbox_tables,
)

revision: str = "auth_0002"
down_revision: Union[str, None] = "auth_0001"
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

    create_outbox_and_inbox_tables(runtime_role="edunova_auth_runtime")


def downgrade() -> None:
    drop_outbox_and_inbox_tables()
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_column("display_name")
