"""Alembic environment for the AI domain."""

from pathlib import Path
import sys

BACKEND_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND_ROOT))

from app.domains.ai.models import AIBase  # noqa: E402
from migrations_domains.common_env import run_domain_env  # noqa: E402

run_domain_env("ai", AIBase.metadata)
