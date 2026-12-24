"""Run Alembic migrations for one or all split EduNova domain databases."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Iterable, Optional

from alembic import command
from alembic.config import Config

DOMAINS = ("auth", "learning", "ai", "roadmap")
BACKEND_ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS_ROOT = BACKEND_ROOT / "migrations_domains"

DEFAULT_DOCKER_DIRECT_URLS = {
    "auth": "postgresql+asyncpg://edunova_auth_migrator:edunova_auth_migrator_dev@localhost:5433/edunova_auth",
    "learning": "postgresql+asyncpg://edunova_learning_migrator:edunova_learning_migrator_dev@localhost:5434/edunova_learning",
    "ai": "postgresql+asyncpg://edunova_ai_migrator:edunova_ai_migrator_dev@localhost:5435/edunova_ai",
    "roadmap": "postgresql+asyncpg://edunova_roadmap_migrator:edunova_roadmap_migrator_dev@localhost:5436/edunova_roadmap",
}


def build_alembic_config(domain: str, url: Optional[str] = None) -> Config:
    if domain not in DOMAINS:
        raise ValueError(f"Unsupported domain {domain!r}; expected one of {DOMAINS}")
    domain_dir = MIGRATIONS_ROOT / domain
    cfg = Config(str(domain_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(domain_dir))
    if url:
        cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def run_domain_command(
    domain: str,
    action: str,
    target: str = "head",
    url: Optional[str] = None,
) -> None:
    cfg = build_alembic_config(domain, url=url)
    if action == "upgrade":
        command.upgrade(cfg, target)
    elif action == "downgrade":
        command.downgrade(cfg, target)
    elif action == "current":
        command.current(cfg)
    else:
        raise ValueError(f"Unsupported Alembic action: {action}")


def run_for_domains(
    domains: Iterable[str],
    action: str,
    target: str = "head",
    use_docker_defaults: bool = False,
) -> None:
    for domain in domains:
        url = DEFAULT_DOCKER_DIRECT_URLS[domain] if use_docker_defaults else None
        print(f"[{domain}] running alembic {action} {target}...")
        run_domain_command(domain=domain, action=action, target=target, url=url)
        print(f"[{domain}] done.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run split-domain Alembic migrations.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true", help="Run for all four domains.")
    group.add_argument("--domain", choices=DOMAINS, help="Single domain to migrate.")
    parser.add_argument(
        "action",
        choices=("upgrade", "downgrade", "current"),
        help="Alembic action to execute.",
    )
    parser.add_argument(
        "target",
        nargs="?",
        default="head",
        help="Revision target (e.g., head or base; default: head).",
    )
    parser.add_argument(
        "--docker-defaults",
        action="store_true",
        help="Use default local Docker Compose migrator URLs (ports 5433-5436).",
    )
    args = parser.parse_args()
    selected = DOMAINS if args.all else (args.domain,)
    run_for_domains(
        domains=selected,
        action=args.action,
        target=args.target,
        use_docker_defaults=args.docker_defaults,
    )


if __name__ == "__main__":
    main()
