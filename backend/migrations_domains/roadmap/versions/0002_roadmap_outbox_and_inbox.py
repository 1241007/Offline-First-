"""roadmap_outbox_and_inbox

Revision ID: roadmap_0002
Revises: roadmap_0001
Create Date: 2026-12-24 20:45:00.000000
"""

from typing import Sequence, Union

from migrations_domains.migration_helpers import (
    create_outbox_and_inbox_tables,
    drop_outbox_and_inbox_tables,
)

revision: str = "roadmap_0002"
down_revision: Union[str, None] = "roadmap_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    create_outbox_and_inbox_tables(runtime_role="edunova_roadmap_runtime")


def downgrade() -> None:
    drop_outbox_and_inbox_tables()
