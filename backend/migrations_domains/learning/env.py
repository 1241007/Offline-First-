"""Alembic environment for the Learning domain."""

from pathlib import Path
import sys

BACKEND_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND_ROOT))

from app.domains.learning.models import LearningBase  # noqa: E402
from migrations_domains.common_env import run_domain_env  # noqa: E402

run_domain_env("learning", LearningBase.metadata)
