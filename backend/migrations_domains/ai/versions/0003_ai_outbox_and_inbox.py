"""ai_outbox_and_inbox

Revision ID: ai_0003
Revises: ai_0002
Create Date: 2026-12-24 20:45:00.000000
"""

from typing import Sequence, Union

from migrations_domains.migration_helpers import (
    create_outbox_and_inbox_tables,
    drop_outbox_and_inbox_tables,
)

revision: str = "ai_0003"
down_revision: Union[str, None] = "ai_0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    create_outbox_and_inbox_tables(runtime_role="edunova_ai_runtime")


def downgrade() -> None:
    drop_outbox_and_inbox_tables()
