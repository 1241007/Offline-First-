"""AST-based architectural boundary tests for EduNova domain decomposition.

Prevents new cross-domain coupling during Phases 0-7 and enforces strict isolation on:
- app.contracts (framework-neutral DTOs/events/utilities only)
- app.domains.<domain> (isolated domain models/packages)
- legacy app.* modules (shrinking allowlist of known Phase 0 violations)
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Dict, Iterable, Set, Tuple

BACKEND_APP_DIR = Path(__file__).resolve().parent.parent / "app"
CONTRACTS_DIR = BACKEND_APP_DIR / "contracts"
DOMAINS_DIR = BACKEND_APP_DIR / "domains"

# Domain ownership of existing monolith modules.
# Shared/infra modules ("app.core.*", "app.middleware.*", "app.observability.*", "app.schemas.*")
# are handled separately below.
MODULE_DOMAIN: Dict[str, str] = {
    # Auth
    "app.api.routes.auth": "auth",
    "app.services.auth_service": "auth",
    "app.services.password_reset_delivery": "auth",
    "app.models.user": "auth",
    # Learning
    "app.api.routes.courses": "learning",
    "app.api.routes.learning": "learning",
    "app.api.routes.profile": "learning",
    "app.api.routes.internal_learning": "learning",
    "app.services.course_service": "learning",
    "app.services.learning_service": "learning",
    "app.services.learning_event_consumer": "learning",
    "app.services.profile_service": "learning",
    "app.repositories.course_repository": "learning",
    "app.repositories.learning_repository": "learning",
    "app.repositories.profile_repository": "learning",
    "app.models.course": "learning",
    "app.models.progress": "learning",
    "app.models.profile": "learning",
    # AI
    "app.api.routes.chat": "ai",
    "app.api.routes.retrieve": "ai",
    "app.api.routes.memory": "ai",
    "app.api.routes.syllabus_sync": "ai",
    "app.api.routes.internal_ai": "ai",
    "app.services.chat_service": "ai",
    "app.services.openrouter_service": "ai",
    "app.services.supabase_retrieval_service": "ai",
    "app.services.local_e5_service": "ai",
    "app.services.embedding_service": "ai",
    "app.services.routing_service": "ai",
    "app.services.domain_policy": "ai",
    "app.services.memory_service": "ai",
    "app.services.ai_event_consumer": "ai",
    "app.services.ai_curriculum_service": "ai",
    "app.services.learner_context_resolver": "ai",
    "app.services.resource_retrieval_service": "ai",
    "app.services.route_header_parser": "ai",
    "app.repositories.chat_repository": "ai",
    "app.repositories.memory_repository": "ai",
    "app.models.conversation": "ai",
    "app.models.message": "ai",
    "app.models.memory": "ai",
    "app.models.chat_generation_request": "ai",
    "app.models.syllabus": "ai",
    "app.models.learner_context_projection": "ai",
    "app.models.ai_generation_job": "ai",
    "app.graphs.chat_graph": "ai",
    "app.graphs.rag_graph": "ai",
    "app.graphs.tutor_graph": "ai",
    "app.graphs.ai_state": "ai",
    "app.ai.models": "ai",
    "app.ai.prompts": "ai",
    "app.ai.retrievers": "ai",
    "app.ai.tools": "ai",
    # Roadmap
    "app.api.routes.roadmaps": "roadmap",
    "app.api.routes.internal_roadmap_worker": "roadmap",
    "app.services.roadmap_service": "roadmap",
    "app.services.personalized_roadmap_service": "roadmap",
    "app.services.roadmap_planner": "roadmap",
    "app.services.roadmap_graph_validator": "roadmap",
    "app.services.roadmap_knowledge_graph": "roadmap",
    "app.services.curriculum_composer": "roadmap",
    "app.services.curriculum_coverage_evaluator": "roadmap",
    "app.services.adaptive_assessment_engine": "roadmap",
    "app.services.roadmap_job_worker": "roadmap",
    "app.services.roadmap_worker_dispatcher": "roadmap",
    "app.services.roadmap_event_consumer": "roadmap",
    "app.services.roadmap_internal_clients": "roadmap",
    "app.repositories.roadmap_repository": "roadmap",
    "app.repositories.roadmap_assessment_repository": "roadmap",
    "app.models.roadmap": "roadmap",
    "app.models.roadmap_assessment": "roadmap",
    "app.models.roadmap_generation_job": "roadmap",
    "app.graphs.learning_graph": "roadmap",
    "app.graphs.learning_state": "roadmap",
}

# Explicit Phase 0-4 cross-domain allowlist (now completely cleared).
BASELINE_CROSS_DOMAIN_IMPORTS: Set[Tuple[str, str]] = set()

FORBIDDEN_CONTRACT_IMPORTS = {
    "sqlalchemy",
    "fastapi",
    "starlette",
    "httpx",
    "alembic",
    "langchain",
    "langgraph",
    "app.models",
    "app.repositories",
    "app.services",
    "app.graphs",
    "app.ai",
    "app.core",
    "app.domains",
}


def _file_to_module(py_file: Path) -> str:
    rel = py_file.relative_to(BACKEND_APP_DIR.parent).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _extract_imported_modules(py_file: Path) -> Set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    imports: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.level == 0:
                imports.add(node.module)
                # Also resolve `from app.models import User, Roadmap` -> app.models.*
                if node.module in {"app.models", "app.graphs"}:
                    for alias in node.names:
                        imports.add(f"{node.module}.{alias.name}")
            else:
                # Relative import inside package
                pkg_parts = _file_to_module(py_file).split(".")
                if py_file.name != "__init__.py":
                    pkg_parts = pkg_parts[:-1]
                base = pkg_parts[: len(pkg_parts) - (node.level - 1)]
                imports.add(".".join([*base, node.module]))
    return imports


def _resolve_target_domain(imported: str) -> str | None:
    if imported in MODULE_DOMAIN:
        return MODULE_DOMAIN[imported]
    # Check package prefixes (e.g., app.domains.auth.models -> auth)
    if imported.startswith("app.domains."):
        parts = imported.split(".")
        if len(parts) >= 3:
            return parts[2]
    # Map monolith `from app.models import Symbol` heuristics cleanly
    if imported.startswith("app.models."):
        symbol = imported.split(".")[-1]
        symbol_map = {
            "User": "auth",
            "RefreshToken": "auth",
            "PasswordResetToken": "auth",
            "UserProfile": "learning",
            "Course": "learning",
            "CourseCategory": "learning",
            "CourseModule": "learning",
            "Lesson": "learning",
            "UserSavedCourse": "learning",
            "UserCourseProgress": "learning",
            "UserLessonProgress": "learning",
            "UserRevisionItem": "learning",
            "Conversation": "ai",
            "Message": "ai",
            "UserMemory": "ai",
            "ChatGenerationRequest": "ai",
            "SyllabusDocument": "ai",
            "SyllabusChunk": "ai",
            "LearnerContextProjection": "ai",
            "AIGenerationJob": "ai",
            "Roadmap": "roadmap",
            "RoadmapItem": "roadmap",
            "UserSavedRoadmap": "roadmap",
            "RoadmapAssessmentSession": "roadmap",
            "RoadmapGenerationJob": "roadmap",
        }
        return symbol_map.get(symbol)
    if imported.startswith("app.graphs."):
        symbol = imported.split(".")[-1]
        if symbol in {
            "learning_graph",
            "learning_state",
            "LearningGraphState",
            "build_learning_graph",
            "run_learning_graph",
        }:
            return "roadmap"
        if any(k in symbol for k in ("chat", "rag", "tutor", "ai_state", "GraphState")):
            return "ai"
    return None


def _iter_python_files(root: Path) -> Iterable[Path]:
    if not root.exists():
        return []
    return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def test_contracts_package_is_framework_and_domain_neutral():
    violations = []
    for py_file in _iter_python_files(CONTRACTS_DIR):
        mod_name = _file_to_module(py_file)
        for imp in _extract_imported_modules(py_file):
            if any(imp == bad or imp.startswith(f"{bad}.") for bad in FORBIDDEN_CONTRACT_IMPORTS):
                violations.append((mod_name, imp))
    assert not violations, f"app.contracts must remain framework/ORM-free; found: {violations}"


def test_roadmap_validator_no_longer_imports_ai_resource_service():
    validator_file = BACKEND_APP_DIR / "services" / "roadmap_graph_validator.py"
    imports = _extract_imported_modules(validator_file)
    assert not any(
        imp.startswith("app.services.resource_retrieval_service") for imp in imports
    ), "RoadmapGraphValidator must import validate_and_pin_public_url from app.contracts.url_safety"


def test_no_new_cross_domain_imports_in_legacy_modules():
    observed_cross_domain: Set[Tuple[str, str]] = set()
    for py_file in _iter_python_files(BACKEND_APP_DIR):
        src_mod = _file_to_module(py_file)
        src_domain = MODULE_DOMAIN.get(src_mod)
        if not src_domain:
            continue
        for imp in _extract_imported_modules(py_file):
            dst_domain = _resolve_target_domain(imp)
            if dst_domain and dst_domain != src_domain:
                # Normalize `app.models.User` -> `app.models.user` etc.
                norm_imp = imp
                if imp.startswith("app.models.") and imp.split(".")[-1][0].isupper():
                    model_file_map = {
                        "auth": "app.models.user",
                        "learning": (
                            "app.models.profile"
                            if "Profile" in imp
                            else "app.models.progress"
                            if "Progress" in imp or "Revision" in imp
                            else "app.models.course"
                        ),
                        "ai": (
                            "app.models.memory"
                            if "Memory" in imp
                            else "app.models.conversation"
                            if "Conversation" in imp
                            else "app.models.message"
                            if "Message" in imp
                            else "app.models.syllabus"
                            if "Syllabus" in imp
                            else "app.models.learner_context_projection"
                            if "LearnerContextProjection" in imp
                            else "app.models.ai_generation_job"
                            if "AIGenerationJob" in imp
                            else "app.models.chat_generation_request"
                        ),
                        "roadmap": "app.models.roadmap",
                    }
                    norm_imp = model_file_map.get(dst_domain, imp)
                if imp.startswith("app.graphs."):
                    sym = imp.split(".")[-1]
                    if sym not in {"ai_state", "learning_state", "chat_graph", "rag_graph", "tutor_graph", "learning_graph"}:
                        if "tutor" in sym:
                            norm_imp = "app.graphs.tutor_graph"
                        elif "chat" in sym:
                            norm_imp = "app.graphs.chat_graph"
                        elif "rag" in sym:
                            norm_imp = "app.graphs.rag_graph"
                        elif "learning" in sym:
                            norm_imp = "app.graphs.learning_graph"
                        elif "GraphState" in sym:
                            norm_imp = (
                                "app.graphs.learning_state"
                                if sym == "LearningGraphState"
                                else "app.graphs.ai_state"
                            )
                observed_cross_domain.add((src_mod, norm_imp))

    unexpected = sorted(observed_cross_domain - BASELINE_CROSS_DOMAIN_IMPORTS)
    assert not unexpected, (
        "New cross-domain imports detected! Do not add cross-domain imports; "
        f"use app.contracts instead. Unexpected: {unexpected}"
    )

    stale = sorted(BASELINE_CROSS_DOMAIN_IMPORTS - observed_cross_domain)
    assert not stale, (
        "Remove resolved cross-domain imports from BASELINE_CROSS_DOMAIN_IMPORTS so they stay locked: "
        f"{stale}"
    )


def test_isolated_domain_packages_have_zero_cross_domain_imports():
    if not DOMAINS_DIR.exists():
        return
    violations = []
    for py_file in _iter_python_files(DOMAINS_DIR):
        src_mod = _file_to_module(py_file)
        parts = src_mod.split(".")
        if len(parts) < 3:
            continue
        src_domain = parts[2]
        for imp in _extract_imported_modules(py_file):
            if imp.startswith("app.domains."):
                imp_parts = imp.split(".")
                if len(imp_parts) >= 3 and imp_parts[2] != src_domain:
                    violations.append((src_mod, imp))
            elif imp.startswith(("app.models", "app.repositories")):
                dst_domain = _resolve_target_domain(imp)
                if dst_domain and dst_domain != src_domain:
                    violations.append((src_mod, imp))
    assert not violations, f"Isolated domain modules must not cross domain boundaries: {violations}"


def test_extracted_api_and_metrics_modules_do_not_import_roadmap_job_worker():
    """Phase 6: non-worker APIs, dispatcher, consumers, and metrics must not import in-process roadmap_job_worker."""
    disallowed_caller_files = [
        BACKEND_APP_DIR / "services" / "personalized_roadmap_service.py",
        BACKEND_APP_DIR / "services" / "roadmap_event_consumer.py",
        BACKEND_APP_DIR / "services" / "roadmap_worker_dispatcher.py",
        BACKEND_APP_DIR / "services_entrypoints" / "core_api.py",
        BACKEND_APP_DIR / "services_entrypoints" / "roadmap_api.py",
        BACKEND_APP_DIR / "services_entrypoints" / "auth_api.py",
        BACKEND_APP_DIR / "services_entrypoints" / "learning_api.py",
        BACKEND_APP_DIR / "services_entrypoints" / "ai_api.py",
        BACKEND_APP_DIR / "observability" / "metrics.py",
    ]
    offenders = []
    for py_file in disallowed_caller_files:
        for imp in _extract_imported_modules(py_file):
            if imp == "app.services.roadmap_job_worker" or imp.startswith("app.services.roadmap_job_worker."):
                offenders.append((_file_to_module(py_file), imp))
    assert not offenders, f"Removed Phase 6 worker/notify coupling re-introduced in: {offenders}"


def test_extracted_five_service_entrypoints_have_zero_monolith_or_core_coupling():
    """Phase 7: extracted 5 service entrypoints must never import main or core_api, and get_current_user_id must not bind get_db."""
    extracted = {
        "auth_api": {"app.api.routes.auth", "app.api.routes.internal_events"},
        "learning_api": {
            "app.api.routes.courses",
            "app.api.routes.learning",
            "app.api.routes.profile",
            "app.api.routes.internal_learning",
            "app.api.routes.internal_events",
            "app.services.learning_event_consumer",
        },
        "ai_api": {
            "app.api.routes.chat",
            "app.api.routes.retrieve",
            "app.api.routes.memory",
            "app.api.routes.syllabus_sync",
            "app.api.routes.internal_ai",
            "app.api.routes.internal_events",
            "app.services.ai_event_consumer",
            "app.services.local_e5_service",
            "app.services.openrouter_service",
        },
        "roadmap_api": {
            "app.api.routes.roadmaps",
            "app.api.routes.internal_events",
            "app.services.roadmap_event_consumer",
        },
        "roadmap_worker_api": {
            "app.api.routes.internal_roadmap_worker",
            "app.api.routes.internal_events",
            "app.services.roadmap_event_consumer",
        },
    }
    entrypoints_dir = BACKEND_APP_DIR / "services_entrypoints"
    for fname, allowed_app_imports in extracted.items():
        py_file = entrypoints_dir / f"{fname}.py"
        assert py_file.exists(), f"Missing extracted entrypoint {py_file}"
        imports = _extract_imported_modules(py_file)
        assert not any(
            imp == "app.main" or imp.startswith("app.main.") or imp == "app.services_entrypoints.core_api"
            for imp in imports
        ), f"{fname}.py must not depend on monolith app.main or core_api: {imports}"
        for imp in imports:
            if imp.startswith(("app.api.", "app.services.", "app.repositories.", "app.models.", "app.graphs.", "app.ai.")):
                assert any(imp == a or imp.startswith(f"{a}.") for a in allowed_app_imports), (
                    f"Unexpected cross-service import {imp!r} inside {fname}.py"
                )

    deps_source = (BACKEND_APP_DIR / "core" / "deps.py").read_text(encoding="utf-8")
    deps_tree = ast.parse(deps_source)
    for node in ast.walk(deps_tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "get_current_user_id":
            arg_names = [a.arg for a in node.args.args]
            assert "db" not in arg_names, "get_current_user_id must not inject unused monolith get_db session"
