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
    "app.services.chat_service": "ai",
    "app.services.openrouter_service": "ai",
    "app.services.gemini_service": "ai",
    "app.services.supabase_retrieval_service": "ai",
    "app.services.local_e5_service": "ai",
    "app.services.embedding_service": "ai",
    "app.services.routing_service": "ai",
    "app.services.domain_policy": "ai",
    "app.services.memory_service": "ai",
    "app.services.ai_event_consumer": "ai",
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
    "app.graphs.chat_graph": "ai",
    "app.graphs.rag_graph": "ai",
    "app.graphs.tutor_graph": "ai",
    "app.ai.models": "ai",
    "app.ai.prompts": "ai",
    "app.ai.retrievers": "ai",
    "app.ai.tools": "ai",
    # Roadmap
    "app.api.routes.roadmaps": "roadmap",
    "app.services.roadmap_service": "roadmap",
    "app.services.personalized_roadmap_service": "roadmap",
    "app.services.roadmap_planner": "roadmap",
    "app.services.roadmap_graph_validator": "roadmap",
    "app.services.roadmap_knowledge_graph": "roadmap",
    "app.services.curriculum_composer": "roadmap",
    "app.services.curriculum_coverage_evaluator": "roadmap",
    "app.services.adaptive_assessment_engine": "roadmap",
    "app.services.roadmap_job_worker": "roadmap",
    "app.repositories.roadmap_repository": "roadmap",
    "app.repositories.roadmap_assessment_repository": "roadmap",
    "app.models.roadmap": "roadmap",
    "app.models.roadmap_assessment": "roadmap",
    "app.models.roadmap_generation_job": "roadmap",
    "app.graphs.learning_graph": "roadmap",
    # Intentionally ambiguous / cross-domain legacy modules being decomposed in Phase 4
    "app.services.learner_context_assembler": "mixed_legacy",
    "app.graphs.state": "mixed_legacy",
}

# Explicit Phase 0 baseline of known cross-domain imports in monolith files.
# Every entry here must be removed as Phases 2-4 complete; NO NEW entries may be added.
BASELINE_CROSS_DOMAIN_IMPORTS: Set[Tuple[str, str]] = {
    # Phase 4 removals (Roadmap <-> AI / Learning / Auth / Mixed)
    ("app.services.personalized_roadmap_service", "app.models.user"),
    ("app.services.personalized_roadmap_service", "app.repositories.course_repository"),
    ("app.services.personalized_roadmap_service", "app.repositories.profile_repository"),
    ("app.services.personalized_roadmap_service", "app.repositories.learning_repository"),
    ("app.services.personalized_roadmap_service", "app.repositories.memory_repository"),
    ("app.services.personalized_roadmap_service", "app.services.learner_context_assembler"),
    ("app.services.personalized_roadmap_service", "app.services.resource_retrieval_service"),
    ("app.services.personalized_roadmap_service", "app.services.openrouter_service"),
    ("app.services.personalized_roadmap_service", "app.graphs.state"),
    ("app.services.personalized_roadmap_service", "app.graphs.tutor_graph"),
    ("app.services.roadmap_job_worker", "app.graphs.state"),
    ("app.services.curriculum_composer", "app.ai.models"),
    ("app.services.curriculum_composer", "app.ai.prompts"),
    ("app.services.curriculum_composer", "app.services.openrouter_service"),
    ("app.services.curriculum_composer", "app.services.resource_retrieval_service"),
    ("app.services.adaptive_assessment_engine", "app.ai.models"),
    ("app.services.adaptive_assessment_engine", "app.ai.prompts"),
    ("app.services.adaptive_assessment_engine", "app.services.openrouter_service"),
    ("app.graphs.learning_graph", "app.graphs.state"),
    ("app.graphs.learning_graph", "app.services.learner_context_assembler"),
    ("app.graphs.learning_graph", "app.services.openrouter_service"),
    ("app.graphs.tutor_graph", "app.graphs.state"),
    ("app.graphs.tutor_graph", "app.services.adaptive_assessment_engine"),
    ("app.graphs.tutor_graph", "app.services.learner_context_assembler"),
    ("app.graphs.chat_graph", "app.graphs.state"),
    ("app.graphs.rag_graph", "app.graphs.state"),
    ("app.services.chat_service", "app.graphs.state"),
    ("app.ai.tools", "app.services.learner_context_assembler"),
    # Mixed legacy module cross-domain dependencies (retired in Phase 4)
    ("app.services.learner_context_assembler", "app.models.profile"),
    ("app.services.learner_context_assembler", "app.models.progress"),
    ("app.services.learner_context_assembler", "app.models.memory"),
    ("app.services.learner_context_assembler", "app.models.roadmap"),
    ("app.services.learner_context_assembler", "app.repositories.profile_repository"),
    ("app.services.learner_context_assembler", "app.repositories.learning_repository"),
    ("app.services.learner_context_assembler", "app.repositories.memory_repository"),
    ("app.services.learner_context_assembler", "app.repositories.course_repository"),
}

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
            "Roadmap": "roadmap",
            "RoadmapItem": "roadmap",
            "UserSavedRoadmap": "roadmap",
            "RoadmapAssessmentSession": "roadmap",
            "RoadmapGenerationJob": "roadmap",
        }
        return symbol_map.get(symbol)
    if imported.startswith("app.graphs."):
        symbol = imported.split(".")[-1]
        if symbol in {"learning_graph", "build_learning_graph", "run_learning_graph"}:
            return "roadmap"
        if any(k in symbol for k in ("chat", "rag", "tutor")):
            return "ai"
        if symbol in {
            "state",
            "DEFAULT_LANGGRAPH_RECURSION_LIMIT",
            "RAGGraphState",
            "ChatGraphState",
            "TutorGraphState",
            "LearningGraphState",
            "get_graph_configurable",
            "resolve_recursion_limit",
            "build_graph_config",
        }:
            return "mixed_legacy"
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
                            else "app.models.chat_generation_request"
                        ),
                        "roadmap": "app.models.roadmap",
                    }
                    norm_imp = model_file_map.get(dst_domain, imp)
                if imp.startswith("app.graphs."):
                    sym = imp.split(".")[-1]
                    if sym not in {"state", "chat_graph", "rag_graph", "tutor_graph", "learning_graph"}:
                        if "tutor" in sym:
                            norm_imp = "app.graphs.tutor_graph"
                        elif "chat" in sym:
                            norm_imp = "app.graphs.chat_graph"
                        elif "rag" in sym:
                            norm_imp = "app.graphs.rag_graph"
                        elif "learning" in sym:
                            norm_imp = "app.graphs.learning_graph"
                        else:
                            norm_imp = "app.graphs.state"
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
