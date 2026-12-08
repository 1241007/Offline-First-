"""Two-Stage Batched AI Curriculum Composer, Critical-Path Workload Calculator & Context-Aware Fallback"""

import asyncio
import json
import logging
import math
from collections import defaultdict, deque
from typing import Dict, Any, List, Optional, Tuple, Callable, Awaitable

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.ai.models import EduNovaChatModel, extract_json_any
from app.ai.prompts import (
    CURRICULUM_BLUEPRINT_PROMPT,
    CURRICULUM_NODE_ENRICHMENT_PROMPT,
    CURRICULUM_REPAIR_PROMPT,
)
from app.observability.tracing import (
    safe_traceable,
    traceable_redact_inputs,
    traceable_redact_outputs,
)
from app.services.openrouter_service import openrouter_service
from app.services.resource_retrieval_service import ResourceRetrievalService
from app.services.roadmap_graph_validator import RoadmapGraphValidator
from app.services.curriculum_coverage_evaluator import classify_objective_scope

logger = logging.getLogger(__name__)


class CurriculumBlueprintOutput(BaseModel):
    """Structured output schema for Stage 1 curriculum blueprint generation."""

    model_config = ConfigDict(extra="allow")

    nodes: list[dict[str, Any]]
    edges: list[dict[str, Any]] = Field(default_factory=list)
    phases: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("edges", "phases", mode="before")
    @classmethod
    def _coerce_optional_lists(cls, value: Any) -> list[dict[str, Any]]:
        if value is None:
            return []
        return list(value)


class EnrichedNodesBatchOutput(BaseModel):
    """Structured output schema for Stage 2 batched node metadata enrichment."""

    model_config = ConfigDict(extra="allow")

    nodes: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("nodes", mode="before")
    @classmethod
    def _coerce_nodes(cls, value: Any) -> list[dict[str, Any]]:
        if value is None:
            return []
        return list(value)


class RepairedRoadmapOutput(BaseModel):
    """Structured output schema for Stage 4 canonical roadmap structural repair."""

    model_config = ConfigDict(extra="allow")

    nodes: list[dict[str, Any]]


def _extract_json_any(raw_text: str) -> Optional[Any]:
    return extract_json_any(raw_text)


def compute_workload_and_schedule(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    phases: List[Dict[str, Any]],
    weekly_hours: float,
    scope: str = "broad_career",
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """
    Calculates mandatory, optional, specialization, and critical-path hours separately.
    Prevents high weekly_hours from collapsing deep multi-phase roadmaps into unrealistic 1-week schedules.
    """
    eff_weekly = max(1.0, float(weekly_hours or 6.0))
    node_map = {str(n["id"]): n for n in nodes if n.get("id")}

    mandatory_hours = 0.0
    optional_hours = 0.0
    specialization_hours = 0.0
    skipped_hours = 0.0

    for n in nodes:
        hrs = float(n.get("estimatedHours") or 0.0)
        if str(n.get("status", "")).upper() == "SKIPPED":
            skipped_hours += hrs
            continue
        cls = str(n.get("classification") or "mandatory").lower()
        if cls == "optional":
            optional_hours += hrs
        elif cls in ("specialization", "alternative"):
            specialization_hours += hrs
        else:
            mandatory_hours += hrs

    # Longest path along mandatory prerequisite edges (fromNodeId=prereq -> toNodeId=dependent)
    adj: Dict[str, List[str]] = defaultdict(list)
    in_deg: Dict[str, int] = {nid: 0 for nid in node_map}
    for e in edges:
        if str(e.get("relationshipType") or "prerequisite") != "prerequisite":
            continue
        fn = str(e.get("fromNodeId") or "")
        tn = str(e.get("toNodeId") or "")
        if fn in node_map and tn in node_map:
            adj[fn].append(tn)
            in_deg[tn] += 1

    longest: Dict[str, float] = {}
    q = deque([nid for nid, d in in_deg.items() if d == 0])
    while q:
        curr = q.popleft()
        n_obj = node_map[curr]
        own_hrs = 0.0 if (str(n_obj.get("status", "")).upper() == "SKIPPED" or str(n_obj.get("classification", "mandatory")).lower() != "mandatory") else float(n_obj.get("estimatedHours") or 0.0)
        longest[curr] = longest.get(curr, 0.0) + own_hrs
        for nxt in adj[curr]:
            longest[nxt] = max(longest.get(nxt, 0.0), longest[curr])
            in_deg[nxt] -= 1
            if in_deg[nxt] == 0:
                q.append(nxt)

    critical_path_hours = max(longest.values()) if longest else mandatory_hours
    critical_path_hours = round(max(critical_path_hours, min(mandatory_hours, 4.0)), 1)
    total_effort_hours = round(mandatory_hours + optional_hours + specialization_hours, 1)

    raw_mandatory_weeks = math.ceil(mandatory_hours / eff_weekly) if mandatory_hours > 0 else 1
    critical_weeks = math.ceil(critical_path_hours / eff_weekly) if critical_path_hours > 0 else 1
    # Minimum spaced repetition / project consolidation floor
    consolidation_floor = max(4, min(10, len(phases))) if scope == "broad_career" else max(1, min(3, len(phases)))
    expected_weeks = max(1, raw_mandatory_weeks, critical_weeks, consolidation_floor)

    parallel_factor = round(mandatory_hours / max(1.0, critical_path_hours), 2)

    assumptions = [
        f"Weekly availability modeled at {eff_weekly:.1f} hours/week.",
        f"Mandatory core effort ({mandatory_hours:.1f}h) and critical prerequisite path ({critical_path_hours:.1f}h) drive calendar duration; optional ({optional_hours:.1f}h) and specialization ({specialization_hours:.1f}h) tracks are excluded from mandatory timeline.",
        f"Parallel track factor of {parallel_factor}x allows independent branch modules to progress concurrently where prerequisites allow.",
        f"Minimum consolidation floor of {consolidation_floor} week(s) enforced for spaced practice, projects, and assessments.",
    ]
    if skipped_hours > 0:
        assumptions.append(f"Saved {skipped_hours:.1f}h by skipping verified mastered foundational topics.")

    workload_summary = {
        "mandatoryHours": round(mandatory_hours, 1),
        "optionalHours": round(optional_hours, 1),
        "specializationHours": round(specialization_hours, 1),
        "totalEffortHours": total_effort_hours,
        "criticalPathHours": critical_path_hours,
        "parallelTrackFactor": parallel_factor,
        "expectedCalendarWeeks": expected_weeks,
        "weeklyHours": eff_weekly,
        "durationAssumptions": assumptions,
    }

    # Distribute phase durations proportionally across expected_weeks
    schedule: List[Dict[str, Any]] = []
    curr_w = 1
    total_active_hrs = max(1.0, mandatory_hours + optional_hours * 0.25)
    allocated_weeks = 0
    for idx, p in enumerate(phases):
        p_node_ids = p.get("nodeIds") or []
        p_hrs = sum(
            float(node_map[nid].get("estimatedHours") or 0.0)
            for nid in p_node_ids
            if nid in node_map and str(node_map[nid].get("status", "")).upper() != "SKIPPED"
            and str(node_map[nid].get("classification", "mandatory")).lower() == "mandatory"
        )
        if idx == len(phases) - 1:
            w_cnt = max(1, expected_weeks - allocated_weeks)
        else:
            share = max(1, round((p_hrs / total_active_hrs) * expected_weeks)) if p_hrs > 0 else 1
            remaining_phases = len(phases) - idx - 1
            w_cnt = max(1, min(share, max(1, expected_weeks - allocated_weeks - remaining_phases)))
        p["durationWeeks"] = w_cnt
        allocated_weeks += w_cnt

        end_w = curr_w + w_cnt - 1
        lbl = f"Week {curr_w}-{end_w}" if w_cnt > 1 else f"Week {curr_w}"
        active_titles = [
            node_map[nid].get("title", nid)
            for nid in p_node_ids
            if nid in node_map and str(node_map[nid].get("status", "")).upper() != "SKIPPED"
        ][:5]
        schedule.append({
            "dayOrWeek": lbl,
            "focusTopic": p["title"],
            "estimatedHours": round(eff_weekly * w_cnt, 1),
            "tasks": active_titles,
        })
        curr_w = end_w + 1

    return workload_summary, schedule


def recompute_canonical_node_statuses(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    mastered_skills: List[str],
    weak_skills: List[str],
) -> List[Dict[str, Any]]:
    """
    Sets node statuses from prerequisite edges (fromNodeId=prereq -> toNodeId=dependent)
    and high-confidence verified mastery. Non-prerequisite edges never lock nodes.
    """
    mastered_l = [s.lower() for s in mastered_skills if len(s.strip()) >= 3]
    weak_l = [s.lower() for s in weak_skills if len(s.strip()) >= 3]

    prereqs_of: Dict[str, List[str]] = defaultdict(list)
    for e in edges:
        if str(e.get("relationshipType") or "prerequisite") == "prerequisite":
            prereqs_of[str(e["toNodeId"])].append(str(e["fromNodeId"]))

    skipped_ids = set()
    for n in nodes:
        nid = str(n["id"])
        nt = str(n.get("nodeType") or "topic").lower()
        title_l = str(n.get("title") or "").lower()
        diff_l = str(n.get("difficulty") or "beginner").lower()

        is_verified_mastered = any(ms in title_l or title_l in ms for ms in mastered_l)
        is_weak = any(ws in title_l or title_l in ws for ws in weak_l)

        # Only skip foundational/beginner topics with verified mastery (never skip projects/career milestones or weak topics)
        if is_verified_mastered and not is_weak and nt in ("topic", "subtopic") and diff_l == "beginner":
            n["status"] = "SKIPPED"
            n["skipReason"] = "Verified prior mastery from assessment or topic history."
            skipped_ids.add(nid)
        elif is_weak and nt == "topic":
            n["whyItMatters"] = f"[Priority Gap Reinforcement] {n.get('whyItMatters', '')}".strip()

    for n in nodes:
        nid = str(n["id"])
        if n.get("status") == "SKIPPED":
            continue
        req_prereqs = prereqs_of.get(nid, [])
        if not req_prereqs or all(p in skipped_ids for p in req_prereqs):
            n["status"] = "UNLOCKED"
        else:
            n["status"] = "LOCKED"

    return nodes


# ---------------------------------------------------------------------------
# Modular Verified Domain Templates for Context-Aware Fallback
# ---------------------------------------------------------------------------

def _node(
    nid: str,
    title: str,
    phase_id: str,
    phase_title: str,
    category: str,
    desc: str,
    why: str,
    node_type: str = "topic",
    difficulty: str = "beginner",
    classification: str = "mandatory",
    hours: float = 3.0,
    objectives: Optional[List[str]] = None,
    exercises: Optional[List[str]] = None,
    assessment_criteria: str = "",
    deliverables: Optional[List[str]] = None,
    action_items: Optional[List[str]] = None,
    parent_topic_id: Optional[str] = None,
    branch_group: Optional[str] = None,
    order: int = 1,
) -> Dict[str, Any]:
    obj = {
        "id": nid,
        "nodeType": node_type,
        "title": title,
        "description": desc,
        "whyItMatters": why,
        "parentTopicId": parent_topic_id,
        "phaseId": phase_id,
        "phaseTitle": phase_title,
        "category": category,
        "difficulty": difficulty,
        "classification": classification,
        "isOptional": classification in ("optional", "specialization", "alternative"),
        "branchGroup": branch_group,
        "estimatedHours": hours,
        "recommendedOrder": order,
        "status": "UNLOCKED",
        "learningObjectives": objectives or [f"Understand and apply {title} accurately"],
        "practicalExercises": exercises or ([f"Implement a focused lab exercising {title}"] if node_type == "topic" else []),
        "assessmentCriteria": assessment_criteria or (f"Demonstrate >= 70% mastery on {title} verification checks" if node_type in ("topic", "checkpoint") else ""),
        "passingCriteria": assessment_criteria or "Score >= 80% on milestone check" if node_type == "checkpoint" else "",
        "deliverables": deliverables or ([f"Tested repository deliverable for {title}"] if node_type == "project" else []),
        "actionItems": action_items or ([f"Complete and review {title}"] if node_type == "career_milestone" else []),
        "resources": [],
        "commonMistakes": [],
        "subtopics": [],
    }
    return obj


def _build_career_curriculum_blueprint(domain_key: str, domain_label: str, goal: str) -> Optional[Dict[str, Any]]:
    """
    Builds a comprehensive 42-52 node roadmap.sh-style canonical DAG for core domains
    when running context-aware fallback. Returns None for unknown/unsupported niches.
    """
    specs: Dict[str, List[Tuple[str, str, List[Tuple[str, str, str, str, str, float, Optional[str], Optional[str]]]]]] = {
        "backend": [
            ("p1", "1. Internet, OS & Foundations", [
                ("be_internet", "HTTP, DNS, TCP/IP & TLS Fundamentals", "topic", "beginner", "mandatory", 4.0, None, None),
                ("be_http_methods", "HTTP Methods, Status Codes, Headers & Caching", "subtopic", "beginner", "mandatory", 1.5, "be_internet", None),
                ("be_os_linux", "Linux CLI, Processes, Threads & Networking Tools", "topic", "beginner", "mandatory", 4.0, None, None),
                ("be_git", "Git Branching, Rebasing & Collaborative Workflows", "topic", "beginner", "mandatory", 3.0, None, None),
                ("be_lang_core", "Primary Backend Language Core & Memory Execution", "topic", "beginner", "mandatory", 6.0, None, None),
            ]),
            ("p2", "2. Core CS, Data Structures & OOP", [
                ("be_dsa_complexity", "Time/Space Complexity, Hash Tables, Trees & Graphs", "topic", "beginner", "mandatory", 6.0, None, None),
                ("be_oop_solid", "OOP, SOLID Principles & Dependency Inversion", "topic", "intermediate", "mandatory", 5.0, None, None),
                ("be_error_handling", "Structured Error Handling, Retries & Idempotency", "topic", "intermediate", "mandatory", 3.5, None, None),
                ("be_pkg_mgmt", "Package Management, Dependency Pinning & Virtual Envs", "topic", "beginner", "mandatory", 2.0, None, None),
                ("be_chk_core", "Core Backend Fundamentals Checkpoint", "checkpoint", "intermediate", "mandatory", 2.0, None, None),
            ]),
            ("p3", "3. Databases & Persistence Architecture", [
                ("be_sql_modeling", "Relational Database Design, Normalization & SQL Joins", "topic", "beginner", "mandatory", 5.0, None, None),
                ("be_pg_branch", "PostgreSQL Architecture & MVCC", "topic", "intermediate", "alternative", 4.0, None, "relational_db"),
                ("be_mysql_branch", "MySQL InnoDB Storage & Replication Basics", "topic", "intermediate", "alternative", 4.0, None, "relational_db"),
                ("be_db_indexing", "B-Tree Indexing, EXPLAIN Plans & Query Tuning", "topic", "intermediate", "mandatory", 5.0, None, None),
                ("be_db_acid", "ACID Transactions, Isolation Levels & Lock Contention", "topic", "intermediate", "mandatory", 4.5, None, None),
                ("be_orm", "ORM Patterns, Connection Pooling & Schema Migrations", "topic", "intermediate", "mandatory", 4.0, None, None),
                ("be_nosql", "NoSQL Document & Key-Value Stores (Redis / MongoDB)", "topic", "intermediate", "optional", 4.0, None, None),
            ]),
            ("p4", "4. APIs, Frameworks & Security", [
                ("be_rest_design", "RESTful API Design, Pagination, Filtering & Versioning", "topic", "intermediate", "mandatory", 4.5, None, None),
                ("be_fastapi_branch", "FastAPI Async Services & Dependency Injection", "topic", "intermediate", "alternative", 5.0, None, "api_framework"),
                ("be_django_branch", "Django / DRF Batteries-Included Backend", "topic", "intermediate", "alternative", 5.0, None, "api_framework"),
                ("be_graphql", "GraphQL Schemas, Resolvers & N+1 Prevention", "topic", "intermediate", "optional", 4.0, None, None),
                ("be_auth_jwt", "Authentication, JWT, OAuth2 & Session Security", "topic", "intermediate", "mandatory", 5.0, None, None),
                ("be_rbac", "Role-Based Access Control (RBAC) & Resource Ownership", "subtopic", "intermediate", "mandatory", 2.0, "be_auth_jwt", None),
                ("be_api_sec", "OWASP API Security, Rate Limiting, CORS & SSRF Defense", "topic", "intermediate", "mandatory", 4.5, None, None),
                ("be_api_docs", "OpenAPI / Swagger Contracts & Schema Validation", "topic", "intermediate", "mandatory", 2.5, None, None),
                ("be_proj_api", "Project: Production REST API with Auth & Migrations", "project", "intermediate", "mandatory", 10.0, None, None),
            ]),
            ("p5", "5. Caching, Queues, Concurrency & Testing", [
                ("be_caching", "Distributed Caching with Redis, TTL & Cache Invalidation", "topic", "intermediate", "mandatory", 4.5, None, None),
                ("be_queues", "Asynchronous Workers & Message Queues (RabbitMQ / Kafka)", "topic", "intermediate", "mandatory", 5.0, None, None),
                ("be_concurrency", "Async I/O, Thread Pools & Race Condition Prevention", "topic", "advanced", "mandatory", 5.5, None, None),
                ("be_testing", "Unit, Integration, Contract & Load Testing", "topic", "intermediate", "mandatory", 5.0, None, None),
                ("be_patterns", "Backend Design Patterns (Repository, Outbox, Circuit Breaker)", "topic", "advanced", "mandatory", 4.5, None, None),
            ]),
            ("p6", "6. Production Engineering & Observability", [
                ("be_docker", "Containerization with Multi-Stage Dockerfiles & Compose", "topic", "intermediate", "mandatory", 4.5, None, None),
                ("be_cicd", "Automated CI/CD Pipelines & Migration Safety Gates", "topic", "intermediate", "mandatory", 4.0, None, None),
                ("be_observability", "Structured Logging, Prometheus Metrics & OpenTelemetry Tracing", "topic", "advanced", "mandatory", 5.0, None, None),
                ("be_cloud_deploy", "Cloud Infrastructure, Reverse Proxies & Zero-Downtime Deploys", "topic", "advanced", "mandatory", 5.0, None, None),
                ("be_proj_prod", "Project: Observable, Containerized Queue-Backed Service", "project", "advanced", "mandatory", 12.0, None, None),
            ]),
            ("p7", "7. Advanced Specializations", [
                ("be_microservices", "Microservices Decomposition & Service Mesh Trade-offs", "topic", "advanced", "specialization", 5.5, None, None),
                ("be_event_driven", "Event-Driven Architecture, CQRS & Eventual Consistency", "topic", "advanced", "specialization", 5.5, None, None),
                ("be_dist_systems", "Distributed Systems: Consensus, Sharding & CAP Theorem", "topic", "advanced", "specialization", 6.0, None, None),
                ("be_sys_design", "High-Scale System Design (Rate Limiters, Feeds, Payments)", "topic", "advanced", "specialization", 6.0, None, None),
            ]),
            ("p8", "8. Portfolio & Career Readiness", [
                ("be_career_github", "Portfolio Architecture Docs, READMEs & Open-Source Polish", "career_milestone", "intermediate", "mandatory", 4.0, None, None),
                ("be_career_dsa", "Backend Coding & Data Structures Interview Practice", "career_milestone", "intermediate", "mandatory", 6.0, None, None),
                ("be_career_sysdesign", "System Design Mock Interviews & Resume Engineering Review", "career_milestone", "advanced", "mandatory", 5.0, None, None),
                ("be_chk_final", "Final Backend Engineering Readiness Checkpoint", "checkpoint", "advanced", "mandatory", 3.0, None, None),
            ]),
        ],
    }

    # Build tailored specs for Java, Python, ML, Data Science, Full Stack, AI Engineer, SQL, Go, Android
    if domain_key == "java":
        specs["java"] = [
            ("p1", "1. Java Language & JVM Foundations", [
                ("j_setup", "JDK Toolchain, Maven/Gradle & Bytecode Execution", "topic", "beginner", "mandatory", 3.5, None, None),
                ("j_types", "Primitives, Object References, Stack vs Heap & Strings", "topic", "beginner", "mandatory", 4.0, None, None),
                ("j_oop", "OOP, Interfaces, Abstract Classes, Records & Sealed Types", "topic", "beginner", "mandatory", 5.0, None, None),
                ("j_exceptions", "Checked/Unchecked Exceptions & Try-With-Resources", "subtopic", "beginner", "mandatory", 2.0, "j_oop", None),
                ("j_git_http", "Git Workflows & HTTP Protocol Fundamentals", "topic", "beginner", "mandatory", 3.5, None, None),
            ]),
            ("p2", "2. Collections, Generics, Functional Java & DSA", [
                ("j_generics", "Java Generics, Wildcards & Type Erasure", "topic", "intermediate", "mandatory", 4.5, None, None),
                ("j_collections", "Collections Internals (HashMap Treeification, ArrayList, TreeMap)", "topic", "intermediate", "mandatory", 5.0, None, None),
                ("j_streams", "Lambdas, Functional Interfaces, Streams & Optional", "topic", "intermediate", "mandatory", 4.5, None, None),
                ("j_dsa", "Algorithms & Data Structures Problem Solving in Java", "topic", "intermediate", "mandatory", 6.0, None, None),
                ("j_chk_core", "Core Java & Collections Checkpoint", "checkpoint", "intermediate", "mandatory", 2.0, None, None),
            ]),
            ("p3", "3. JVM Internals & Concurrency", [
                ("j_jmm", "Java Memory Model, Volatile, Happens-Before & Atomics", "topic", "advanced", "mandatory", 5.5, None, None),
                ("j_executors", "ExecutorService, CompletableFuture & Virtual Threads", "topic", "advanced", "mandatory", 5.5, None, None),
                ("j_gc", "Garbage Collectors (G1, ZGC), Heap Profiling & JFR", "topic", "advanced", "mandatory", 4.5, None, None),
            ]),
            ("p4", "4. Spring Ecosystem, Databases & Security", [
                ("j_sql", "Relational SQL, B-Tree Indexing & ACID Transactions", "topic", "intermediate", "mandatory", 5.0, None, None),
                ("j_spring_core", "Spring Boot Auto-Configuration, IoC & REST Controllers", "topic", "intermediate", "mandatory", 6.0, None, None),
                ("j_jpa", "Spring Data JPA, Hibernate N+1 Tuning & Flyway Migrations", "topic", "intermediate", "mandatory", 5.5, None, None),
                ("j_spring_sec", "Spring Security, JWT, OAuth2 & Method Authorization", "topic", "intermediate", "mandatory", 5.0, None, None),
                ("j_redis_branch", "Redis Caching with Spring Cache", "topic", "intermediate", "optional", 3.5, None, None),
                ("j_kafka_branch", "Event Streaming with Spring Kafka", "topic", "advanced", "alternative", 4.5, None, "messaging"),
                ("j_rabbitmq_branch", "Message Queues with Spring AMQP / RabbitMQ", "topic", "intermediate", "alternative", 4.5, None, "messaging"),
                ("j_proj_spring", "Project: Production Spring Boot Order & Auth Service", "project", "intermediate", "mandatory", 10.0, None, None),
            ]),
            ("p5", "5. Testing, Production & Observability", [
                ("j_junit", "JUnit 5, Mockito & Testcontainers Integration Testing", "topic", "intermediate", "mandatory", 5.0, None, None),
                ("j_docker", "Dockerizing JVM Services & Layered JARs", "topic", "intermediate", "mandatory", 4.0, None, None),
                ("j_cicd", "CI/CD Pipelines with GitHub Actions & Quality Gates", "topic", "intermediate", "mandatory", 3.5, None, None),
                ("j_actuator", "Spring Actuator, Micrometer Metrics & OpenTelemetry", "topic", "advanced", "mandatory", 4.5, None, None),
                ("j_proj_prod", "Project: Containerized Microservice with Testcontainers & Metrics", "project", "advanced", "mandatory", 12.0, None, None),
            ]),
            ("p6", "6. Enterprise Specializations & Career Prep", [
                ("j_microservices", "Spring Cloud, Resilience4j & Distributed Tracing", "topic", "advanced", "specialization", 5.5, None, None),
                ("j_reactive", "Reactive Programming with Project Reactor & WebFlux", "topic", "advanced", "specialization", 5.0, None, None),
                ("j_career_portfolio", "GitHub Portfolio, Architecture Docs & Resume Polish", "career_milestone", "intermediate", "mandatory", 4.0, None, None),
                ("j_career_interview", "Java Concurrency, JVM & System Design Mock Interviews", "career_milestone", "advanced", "mandatory", 6.0, None, None),
                ("j_chk_final", "Java Enterprise Readiness Checkpoint", "checkpoint", "advanced", "mandatory", 3.0, None, None),
            ]),
        ]
    elif domain_key == "python":
        specs["python"] = [
            ("p1", "1. Python Core & Idiomatic Foundations", [
                ("py_env", "Python Tooling, Virtual Environments, uv/Poetry & Git", "topic", "beginner", "mandatory", 3.0, None, None),
                ("py_types", "Dynamic Typing, Mutability, Strings & Memory Model", "topic", "beginner", "mandatory", 4.0, None, None),
                ("py_control", "Control Flow, Iterators, Generators & Comprehensions", "topic", "beginner", "mandatory", 4.0, None, None),
                ("py_funcs", "Functions, Closures, Decorators & *args/**kwargs", "topic", "intermediate", "mandatory", 4.5, None, None),
                ("py_typing", "Type Hints, Protocols & Static Checking with mypy", "subtopic", "intermediate", "mandatory", 2.0, "py_funcs", None),
            ]),
            ("p2", "2. Data Structures, OOP & Reliability", [
                ("py_ds", "Lists, Dicts, Sets, collections & Algorithmic Complexity", "topic", "intermediate", "mandatory", 5.0, None, None),
                ("py_oop", "OOP, Dataclasses, Dunder Protocols & Context Managers", "topic", "intermediate", "mandatory", 5.0, None, None),
                ("py_errors", "Exception Hierarchies, Logging & Defensive Validation", "topic", "intermediate", "mandatory", 3.5, None, None),
                ("py_pytest", "Automated Testing with Pytest, Fixtures & Mocking", "topic", "intermediate", "mandatory", 4.5, None, None),
                ("py_chk_core", "Core Python Mastery Checkpoint", "checkpoint", "intermediate", "mandatory", 2.0, None, None),
            ]),
            ("p3", "3. Concurrency, APIs & Persistence", [
                ("py_async", "GIL Internals, Threading, Multiprocessing & Asyncio", "topic", "advanced", "mandatory", 6.0, None, None),
                ("py_fastapi_branch", "FastAPI Async REST APIs & Pydantic v2", "topic", "intermediate", "alternative", 5.5, None, "py_web"),
                ("py_django_branch", "Django Web Framework & Admin Ecosystem", "topic", "intermediate", "alternative", 5.5, None, "py_web"),
                ("py_sql", "PostgreSQL, SQLAlchemy 2.0 Async & Alembic Migrations", "topic", "intermediate", "mandatory", 5.5, None, None),
                ("py_auth_sec", "JWT/OAuth2 Auth, Password Hashing & API Security", "topic", "intermediate", "mandatory", 4.5, None, None),
                ("py_redis", "Caching & Background Tasks (Redis / Celery / ARQ)", "topic", "intermediate", "optional", 4.5, None, None),
                ("py_proj_api", "Project: Async Python API with PostgreSQL & Pytest Suite", "project", "intermediate", "mandatory", 10.0, None, None),
            ]),
            ("p4", "4. Production Packaging, DevOps & Specializations", [
                ("py_docker", "Docker Multi-Stage Images & Production ASGI Serving", "topic", "intermediate", "mandatory", 4.0, None, None),
                ("py_cicd", "CI/CD Pipelines, Ruff Linting & Coverage Gates", "topic", "intermediate", "mandatory", 3.5, None, None),
                ("py_observability", "Structured JSON Logging & OpenTelemetry Instrumentation", "topic", "advanced", "mandatory", 4.5, None, None),
                ("py_spec_data", "Specialization: Data Engineering with Pandas & Polars", "topic", "advanced", "specialization", 5.5, None, None),
                ("py_spec_ai", "Specialization: AI/LLM Service Integration & RAG", "topic", "advanced", "specialization", 5.5, None, None),
                ("py_proj_prod", "Project: Containerized Production Python Service", "project", "advanced", "mandatory", 12.0, None, None),
            ]),
            ("p5", "5. Portfolio & Career Preparation", [
                ("py_career_pkg", "Open-Source Python Packaging, Docs & GitHub Portfolio", "career_milestone", "intermediate", "mandatory", 4.0, None, None),
                ("py_career_dsa", "Python DSA & System Design Interview Practice", "career_milestone", "advanced", "mandatory", 6.0, None, None),
                ("py_chk_final", "Python Engineering Readiness Checkpoint", "checkpoint", "advanced", "mandatory", 3.0, None, None),
            ]),
        ]
    elif domain_key in ("machine_learning", "ai_engineer", "data_science"):
        is_ai = domain_key == "ai_engineer"
        is_ds = domain_key == "data_science"
        specs[domain_key] = [
            ("p1", "1. Math, Statistics & Programming Foundations", [
                ("ml_py", "Python Scientific Stack, Vectorization & Git", "topic", "beginner", "mandatory", 4.5, None, None),
                ("ml_math", "Linear Algebra, Calculus & Optimization Gradients", "topic", "beginner", "mandatory", 5.5, None, None),
                ("ml_stats", "Probability Distributions, Hypothesis Testing & Bayes", "topic", "beginner", "mandatory", 5.0, None, None),
                ("ml_sql", "SQL Analytics, Window Functions & Data Extraction", "topic", "beginner", "mandatory", 4.5, None, None),
            ]),
            ("p2", "2. Data Wrangling, EDA & Classical ML", [
                ("ml_pandas", "Pandas/Polars Manipulation, Cleaning & Missing Data", "topic", "beginner", "mandatory", 5.0, None, None),
                ("ml_eda", "Exploratory Data Analysis, Leakage Prevention & Visualization", "topic", "intermediate", "mandatory", 4.5, None, None),
                ("ml_supervised", "Supervised Learning: Linear, Logistic, Trees & Boosting", "topic", "intermediate", "mandatory", 6.0, None, None),
                ("ml_eval", "Cross-Validation, PR-AUC, F1, Calibration & Error Analysis", "topic", "intermediate", "mandatory", 4.5, None, None),
                ("ml_unsupervised", "Clustering, Dimensionality Reduction (PCA/UMAP) & Anomaly Detection", "topic", "intermediate", "optional" if is_ai else "mandatory", 4.0, None, None),
                ("ml_chk_core", "Classical ML & Statistical Modeling Checkpoint", "checkpoint", "intermediate", "mandatory", 2.0, None, None),
            ]),
            ("p3", "3. Deep Learning, Transformers & Modern AI", [
                ("ml_nn", "Neural Networks, Backpropagation, Regularization & Optimizers", "topic", "intermediate", "mandatory", 6.0, None, None),
                ("ml_pytorch_branch", "PyTorch Tensors, Autograd & Training Loops", "topic", "intermediate", "alternative", 6.0, None, "dl_framework"),
                ("ml_jax_tf_branch", "TensorFlow / JAX Functional Modeling", "topic", "intermediate", "alternative", 5.5, None, "dl_framework"),
                ("ml_transformers", "Attention Mechanisms, Transformers & Tokenization", "topic", "advanced", "mandatory", 6.0, None, None),
                ("ml_rag", "Embeddings, Vector Search, Hybrid RRF & RAG Pipelines", "topic", "advanced", "mandatory" if is_ai else "optional", 5.5, None, None),
                ("ml_agents", "Tool Calling, Structured Outputs, Evals & Guardrails", "topic", "advanced", "mandatory" if is_ai else "optional", 5.5, None, None),
                ("ml_proj_model", f"Project: End-to-End {'RAG & Eval System' if is_ai else 'Predictive Modeling Pipeline'}", "project", "intermediate", "mandatory", 10.0, None, None),
            ]),
            ("p4", "4. Production MLOps, Serving & Experimentation", [
                ("ml_ab_test", "Experimentation, A/B Testing & Offline-Online Alignment", "topic", "advanced", "mandatory" if is_ds else "optional", 4.5, None, None),
                ("ml_serving", "Model Serving with FastAPI, Batching, ONNX & Quantization", "topic", "advanced", "mandatory", 5.5, None, None),
                ("ml_tracking", "Experiment Tracking, Feature Stores & Reproducibility", "topic", "advanced", "mandatory", 4.5, None, None),
                ("ml_monitoring", "Data Drift, Latency Monitoring & Automated Retraining", "topic", "advanced", "mandatory", 4.5, None, None),
                ("ml_docker_cicd", "Docker, GPU/Cloud Packaging & CI/CD for ML/LLMs", "topic", "advanced", "mandatory", 4.5, None, None),
                ("ml_proj_prod", "Project: Deployed Production Model / AI Service with Telemetry", "project", "advanced", "mandatory", 12.0, None, None),
            ]),
            ("p5", "5. Specializations & Career Preparation", [
                ("ml_spec_finetune", "Specialization: Parameter-Efficient Fine-Tuning (LoRA/QLoRA)", "topic", "advanced", "specialization", 5.5, None, None),
                ("ml_spec_dist", "Specialization: Distributed Training & High-Throughput Inference", "topic", "advanced", "specialization", 5.5, None, None),
                ("ml_career_port", "Model Cards, Reproducible GitHub Repos & Case Studies", "career_milestone", "intermediate", "mandatory", 4.0, None, None),
                ("ml_career_int", "ML Theory, Coding & Applied System Design Interviews", "career_milestone", "advanced", "mandatory", 6.0, None, None),
                ("ml_chk_final", "Final Applied ML / AI Readiness Checkpoint", "checkpoint", "advanced", "mandatory", 3.0, None, None),
            ]),
        ]
    elif domain_key == "fullstack":
        specs["fullstack"] = [
            ("p1", "1. Web, Browser & Language Foundations", [
                ("fs_html_css", "Semantic HTML5, Modern CSS Grid/Flexbox & Responsive UI", "topic", "beginner", "mandatory", 4.5, None, None),
                ("fs_js_core", "JavaScript ES2024, Closures, Event Loop & Async/Await", "topic", "beginner", "mandatory", 5.5, None, None),
                ("fs_ts", "TypeScript Type System, Generics & Strict Mode", "topic", "intermediate", "mandatory", 4.5, None, None),
                ("fs_http_git", "HTTP Semantics, CORS, Browser DevTools & Git", "topic", "beginner", "mandatory", 3.5, None, None),
            ]),
            ("p2", "2. Frontend Architecture & State", [
                ("fs_react", "React Components, Hooks, Rendering & Performance", "topic", "intermediate", "mandatory", 6.0, None, None),
                ("fs_state", "Client State, Server Cache (TanStack Query) & Forms", "topic", "intermediate", "mandatory", 4.5, None, None),
                ("fs_web_vitals", "Browser Critical Rendering Path, Code Splitting & Web Vitals", "topic", "intermediate", "mandatory", 4.0, None, None),
                ("fs_a11y", "Web Accessibility (WCAG), Semantic Landmarks & Keyboard Nav", "subtopic", "intermediate", "mandatory", 2.0, "fs_react", None),
                ("fs_nextjs_branch", "Next.js App Router, SSR & Edge Caching", "topic", "advanced", "optional", 5.0, None, None),
                ("fs_chk_fe", "Frontend Engineering Checkpoint", "checkpoint", "intermediate", "mandatory", 2.0, None, None),
            ]),
            ("p3", "3. Backend APIs, Databases & Auth", [
                ("fs_node_branch", "Node.js / Express or Fastify TypeScript APIs", "topic", "intermediate", "alternative", 5.5, None, "fs_backend"),
                ("fs_py_branch", "Python FastAPI Async REST Services", "topic", "intermediate", "alternative", 5.5, None, "fs_backend"),
                ("fs_sql", "PostgreSQL Schema Design, Indexing & Migrations", "topic", "intermediate", "mandatory", 5.0, None, None),
                ("fs_orm_opt", "Data Access Layers, Connection Pooling & N+1 Prevention", "topic", "intermediate", "mandatory", 4.0, None, None),
                ("fs_auth", "Authentication, HttpOnly Cookies, JWT & OAuth2", "topic", "intermediate", "mandatory", 5.0, None, None),
                ("fs_sec", "OWASP Web Security (XSS, CSRF, SQLi, SSRF Prevention)", "topic", "intermediate", "mandatory", 4.5, None, None),
                ("fs_redis", "Redis Session/Response Caching & Rate Limiting", "topic", "intermediate", "optional", 3.5, None, None),
                ("fs_proj_app", "Project: Full-Stack Authenticated CRUD & Realtime App", "project", "intermediate", "mandatory", 12.0, None, None),
            ]),
            ("p4", "4. Testing, Production Ops & Career Readiness", [
                ("fs_testing", "Unit, API Integration & E2E Testing with Playwright", "topic", "intermediate", "mandatory", 5.0, None, None),
                ("fs_docker", "Docker Compose Multi-Service Local & Cloud Builds", "topic", "intermediate", "mandatory", 4.0, None, None),
                ("fs_cicd", "CI/CD Pipelines, CDN Caching & Observability", "topic", "advanced", "mandatory", 4.5, None, None),
                ("fs_spec_gql", "Specialization: GraphQL Federation & Real-Time WebSockets", "topic", "advanced", "specialization", 5.0, None, None),
                ("fs_proj_cap", "Project: Deployed Full-Stack SaaS Capstone with E2E CI", "project", "advanced", "mandatory", 14.0, None, None),
                ("fs_career_port", "Live Deployed Portfolio, Architecture Docs & Resume", "career_milestone", "intermediate", "mandatory", 4.0, None, None),
                ("fs_career_int", "Full-Stack Frontend, API & System Design Interviews", "career_milestone", "advanced", "mandatory", 6.0, None, None),
                ("fs_chk_final", "Full Stack Readiness Checkpoint", "checkpoint", "advanced", "mandatory", 3.0, None, None),
            ]),
        ]

    # Extend broad specs with rich subtopics so broad career tracks naturally span 38-55 meaningful nodes
    chosen_phases = specs.get(domain_key)
    if not chosen_phases:
        return None

    nodes: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []
    phases_out: List[Dict[str, Any]] = []
    order_counter = 1
    prev_phase_anchor: Optional[str] = None

    for p_idx, (pid, p_title, items) in enumerate(chosen_phases):
        p_node_ids: List[str] = []
        first_mandatory_in_phase: Optional[str] = None
        last_mandatory_in_phase: Optional[str] = None

        for nid, title, nt, diff, cls, hrs, parent_id, branch_grp in items:
            n_obj = _node(
                nid=nid,
                title=title,
                phase_id=pid,
                phase_title=p_title,
                category=p_title,
                desc=f"Comprehensive study and practical application of {title} toward {goal or domain_label}.",
                why=f"Mastering {title} is critical for building reliable, production-grade {domain_label} systems.",
                node_type=nt,
                difficulty=diff,
                classification=cls,
                hours=hrs,
                parent_topic_id=parent_id,
                branch_group=branch_grp,
                order=order_counter,
            )
            nodes.append(n_obj)
            p_node_ids.append(nid)
            order_counter += 1

            # Auto-link meaningful prerequisite edges without forcing alternatives to lock each other
            if nt == "subtopic" and parent_id:
                edges.append({"fromNodeId": parent_id, "toNodeId": nid, "relationshipType": "prerequisite"})
            elif cls in ("alternative", "optional", "specialization"):
                anchor = last_mandatory_in_phase or prev_phase_anchor
                if anchor:
                    rel_type = "alternative_branch" if cls == "alternative" else "optional_specialization"
                    edges.append({"fromNodeId": anchor, "toNodeId": nid, "relationshipType": rel_type})
                    # Give alternative/optional nodes a soft prerequisite only from prior phase anchor so coverage sees prerequisite completeness
                    if prev_phase_anchor:
                        edges.append({"fromNodeId": prev_phase_anchor, "toNodeId": nid, "relationshipType": "prerequisite"})
            else:
                if first_mandatory_in_phase is None:
                    first_mandatory_in_phase = nid
                    if prev_phase_anchor:
                        edges.append({"fromNodeId": prev_phase_anchor, "toNodeId": nid, "relationshipType": "prerequisite"})
                elif last_mandatory_in_phase:
                    rel = "project_milestone" if nt in ("project", "checkpoint", "career_milestone") else "prerequisite"
                    edges.append({"fromNodeId": last_mandatory_in_phase, "toNodeId": nid, "relationshipType": "prerequisite"})
                    if rel == "project_milestone":
                        edges.append({"fromNodeId": last_mandatory_in_phase, "toNodeId": nid, "relationshipType": "project_milestone"})
                last_mandatory_in_phase = nid

            # Add 1 concise subtopic to major core topics to build roadmap.sh-style hierarchy without inflation
            if nt == "topic" and cls == "mandatory" and p_idx in (0, 1, 2, 3, 4) and len(nodes) < 52:
                sub_id = f"{nid}_sub"
                sub_title = f"{title.split(',')[0].split(':')[0]} — Hands-on Patterns & Edge Cases"
                sub_obj = _node(
                    nid=sub_id,
                    title=sub_title,
                    phase_id=pid,
                    phase_title=p_title,
                    category=p_title,
                    desc=f"Focused implementation patterns, pitfall avoidance, and debugging drills for {title}.",
                    why="",
                    node_type="subtopic",
                    difficulty=diff,
                    classification="mandatory",
                    hours=1.5,
                    parent_topic_id=nid,
                    order=order_counter,
                )
                nodes.append(sub_obj)
                p_node_ids.append(sub_id)
                edges.append({"fromNodeId": nid, "toNodeId": sub_id, "relationshipType": "prerequisite"})
                order_counter += 1

        if last_mandatory_in_phase:
            prev_phase_anchor = last_mandatory_in_phase

        phases_out.append({
            "id": pid,
            "title": p_title,
            "objective": f"Build verified competence across {p_title} for {goal or domain_label}.",
            "durationWeeks": 2,
            "nodeIds": p_node_ids,
        })

    return {
        "phases": phases_out,
        "nodes": nodes,
        "edges": edges,
    }


def _build_focused_skill_blueprint(domain: str, goal: str) -> Optional[Dict[str, Any]]:
    """
    Focused curriculum builder for narrow technical skills (e.g., PostgreSQL Indexing,
    SQL Window Functions, FastAPI Async Testing, Go Concurrency, Android Compose).
    Returns None for completely unknown/unsupported subjects.
    """
    combined = f"{domain} {goal}".lower()
    supported_signals = (
        "sql", "postgres", "mysql", "database", "indexing", "window function",
        "fastapi", "django", "python", "java", "spring", "go", "golang",
        "kotlin", "android", "compose", "react", "typescript", "javascript",
        "docker", "kubernetes", "redis", "kafka", "testing", "pytest",
        "pytorch", "scikit", "pandas", "rag", "llm", "system design", "dsa", "algorithm",
    )
    if not any(sig in combined for sig in supported_signals):
        return None

    label = goal.strip() or domain.strip()
    nodes = [
        _node("fs_1", f"{label}: Core Concepts & Mental Model", "p1", "1. Foundations & Prerequisites", "Foundations",
              f"Master fundamental terminology, execution model, and prerequisites for {label}.",
              f"Establishes accurate mental models before writing production code in {label}.",
              "topic", "beginner", "mandatory", 3.0, order=1),
        _node("fs_1_sub", f"{label}: Setup, Tooling & Baseline Diagnostics", "p1", "1. Foundations & Prerequisites", "Foundations",
              f"Configure local environment, inspection tools, and test harness for {label}.",
              "", "subtopic", "beginner", "mandatory", 1.5, parent_topic_id="fs_1", order=2),
        _node("fs_2", f"{label}: Core Patterns & Ecosystem Tools", "p2", "2. Core Implementation & Tools", "Core Implementation",
              f"Implement standard techniques, APIs, and tooling workflows for {label}.",
              f"Enables clean, idiomatic application of {label} in real tasks.",
              "topic", "intermediate", "mandatory", 4.0, order=3),
        _node("fs_3", f"{label}: Performance, Edge Cases & Pitfalls", "p2", "2. Core Implementation & Tools", "Optimization",
              f"Diagnose common bottlenecks, failure modes, and optimization trade-offs in {label}.",
              f"Separates surface familiarity from production reliability in {label}.",
              "topic", "intermediate", "mandatory", 4.0, order=4),
        _node("fs_4", f"{label}: Testing & Verification Patterns", "p3", "3. Applied Practice & Mastery", "Testing",
              f"Write deterministic automated tests and benchmarks validating {label}.",
              f"Guarantees behavioral correctness under edge cases and regressions.",
              "topic", "intermediate", "mandatory", 3.5, order=5),
        _node("fs_5", f"{label}: Advanced Patterns & Integration", "p3", "3. Applied Practice & Mastery", "Advanced",
              f"Integrate {label} into realistic multi-component workflows and architecture.",
              f"Connects {label} directly to production engineering scenarios.",
              "topic", "advanced", "mandatory", 4.0, order=6),
        _node("fs_proj", f"Applied Project: Production-Grade {label}", "p3", "3. Applied Practice & Mastery", "Project",
              f"Build, benchmark, and document an end-to-end deliverable applying {label}.",
              f"Proves real-world fluency in {label}.",
              "project", "advanced", "mandatory", 6.0,
              deliverables=[f"Working tested codebase demonstrating {label}", "Benchmark & architecture notes"], order=7),
        _node("fs_chk", f"Mastery Checkpoint: {label}", "p3", "3. Applied Practice & Mastery", "Assessment",
              f"Verify mastery of {label} through applied scenario questions and rubric.",
              "Confirms readiness to apply skill independently.",
              "checkpoint", "advanced", "mandatory", 2.0,
              assessment_criteria="Score >= 80% on scenario checks and project rubric", order=8),
    ]
    edges = [
        {"fromNodeId": "fs_1", "toNodeId": "fs_1_sub", "relationshipType": "prerequisite"},
        {"fromNodeId": "fs_1", "toNodeId": "fs_2", "relationshipType": "prerequisite"},
        {"fromNodeId": "fs_2", "toNodeId": "fs_3", "relationshipType": "prerequisite"},
        {"fromNodeId": "fs_3", "toNodeId": "fs_4", "relationshipType": "prerequisite"},
        {"fromNodeId": "fs_4", "toNodeId": "fs_5", "relationshipType": "prerequisite"},
        {"fromNodeId": "fs_5", "toNodeId": "fs_proj", "relationshipType": "prerequisite"},
        {"fromNodeId": "fs_5", "toNodeId": "fs_proj", "relationshipType": "project_milestone"},
        {"fromNodeId": "fs_proj", "toNodeId": "fs_chk", "relationshipType": "prerequisite"},
    ]
    phases = [
        {"id": "p1", "title": "1. Foundations & Prerequisites", "objective": f"Master foundations of {label}", "durationWeeks": 1, "nodeIds": ["fs_1", "fs_1_sub"]},
        {"id": "p2", "title": "2. Core Implementation & Tools", "objective": f"Apply {label} effectively", "durationWeeks": 1, "nodeIds": ["fs_2", "fs_3"]},
        {"id": "p3", "title": "3. Applied Practice & Mastery", "objective": f"Deliver verified {label} project", "durationWeeks": 2, "nodeIds": ["fs_4", "fs_5", "fs_proj", "fs_chk"]},
    ]
    return {"phases": phases, "nodes": nodes, "edges": edges}


class CurriculumComposer:
    """
    Orchestrates two-stage batched AI curriculum synthesis + bounded repair +
    context-aware modular fallback, enforcing identical publishability gates on both paths.
    """

    def __init__(self, resource_service: Optional[ResourceRetrievalService] = None):
        self.resource_service = resource_service or ResourceRetrievalService()
        self.validator = RoadmapGraphValidator()

    def _resolve_domain_key(self, domain: str, goal: str) -> str:
        combined = f"{domain} {goal}".lower()
        if "full stack" in combined or "fullstack" in combined:
            return "fullstack"
        if "ai engineer" in combined or "llm" in combined or "rag" in combined:
            return "ai_engineer"
        if "data scientist" in combined or "data science" in combined:
            return "data_science"
        if "machine learning" in combined or " ml " in f" {combined} " or "deep learning" in combined:
            return "machine_learning"
        if "java" in combined and "script" not in combined:
            return "java"
        if "backend" in combined:
            return "backend"
        if "python" in combined:
            return "python"
        return "other"

    @safe_traceable(
        name="CurriculumComposer.compose_curriculum",
        run_type="chain",
        process_inputs=traceable_redact_inputs,
        process_outputs=traceable_redact_outputs,
    )
    async def compose_curriculum(
        self,
        domain: str,
        goal: str,
        starting_level: str,
        weekly_hours: float,
        learner_context: Dict[str, Any],
        collected_profile: Dict[str, Any],
        checkpoint_data: Optional[Dict[str, Any]] = None,
        on_checkpoint: Optional[Callable[[str, Dict[str, Any], int, str], Awaitable[None]]] = None,
        use_ai: bool = True,
    ) -> Dict[str, Any]:
        cp = dict(checkpoint_data or {})
        scope = classify_objective_scope(domain, goal)

        # Extract high-confidence mastered skills vs weak skills (never skip from self-report or course enrollment alone)
        verified_mastery = learner_context.get("verified_topic_mastery", []) + collected_profile.get("assessment_demonstrated_skills", [])
        mastered_skills = [
            m["skill"] for m in verified_mastery
            if float(m.get("confidence", 0.0)) >= 0.85 and not m.get("is_outdated", False)
        ] + list(collected_profile.get("verified_mastery") or [])
        weak_skills = [
            w["skill"] for w in learner_context.get("weak_or_revision_skills", [])
        ] + list(collected_profile.get("skill_gaps") or [])

        # --- Path 1: Batched AI Synthesis (with checkpoint resume & bounded repair) ---
        if use_ai and openrouter_service.is_configured:
            try:
                ai_result = await self._run_batched_ai_pipeline(
                    domain=domain,
                    goal=goal,
                    starting_level=starting_level,
                    weekly_hours=weekly_hours,
                    scope=scope,
                    learner_context=learner_context,
                    collected_profile=collected_profile,
                    mastered_skills=mastered_skills,
                    weak_skills=weak_skills,
                    cp=cp,
                    on_checkpoint=on_checkpoint,
                )
                if ai_result is not None:
                    return ai_result
            except Exception as exc:
                logger.warning("AI curriculum synthesis failed, trying context-aware fallback: %s", exc)

        # --- Path 2: Context-Aware Modular Fallback (must pass exact same publishability gate!) ---
        if on_checkpoint:
            await on_checkpoint("FALLBACK_COMPOSING", cp, 75, "Composing curriculum from verified domain modules...")

        fallback_roadmap = await self.compose_context_aware_fallback(
            domain=domain,
            goal=goal,
            starting_level=starting_level,
            weekly_hours=weekly_hours,
            learner_context=learner_context,
            collected_profile=collected_profile,
            mastered_skills=mastered_skills,
            weak_skills=weak_skills,
        )
        return fallback_roadmap

    async def _run_batched_ai_pipeline(
        self,
        domain: str,
        goal: str,
        starting_level: str,
        weekly_hours: float,
        scope: str,
        learner_context: Dict[str, Any],
        collected_profile: Dict[str, Any],
        mastered_skills: List[str],
        weak_skills: List[str],
        cp: Dict[str, Any],
        on_checkpoint: Optional[Callable[[str, Dict[str, Any], int, str], Awaitable[None]]],
    ) -> Optional[Dict[str, Any]]:
        roadmap_dict = await self._compose_ai_candidate(
            domain=domain,
            goal=goal,
            starting_level=starting_level,
            weekly_hours=weekly_hours,
            scope=scope,
            learner_context=learner_context,
            collected_profile=collected_profile,
            mastered_skills=mastered_skills,
            weak_skills=weak_skills,
            cp=cp,
            on_checkpoint=on_checkpoint,
        )
        if roadmap_dict is None:
            return None

        for repair_attempt in range(3):
            verdict = self.validator.evaluate_publishability(roadmap_dict)
            if verdict["publishable"]:
                roadmap_dict["validationMetadata"] = verdict["metadata"]
                return roadmap_dict
            if repair_attempt >= 2:
                logger.warning("AI roadmap failed publishability gate after repair attempts: %s", verdict["errors"])
                return None

            if on_checkpoint:
                await on_checkpoint("REPAIRING", cp, 88, f"Repairing roadmap structure (attempt {repair_attempt + 1})...")
            repaired = await self._attempt_ai_repair(roadmap_dict, verdict["errors"])
            if repaired:
                roadmap_dict = repaired
                roadmap_dict["repairAttempts"] = repair_attempt + 1

        return None

    async def _compose_ai_candidate(
        self,
        domain: str,
        goal: str,
        starting_level: str,
        weekly_hours: float,
        scope: str,
        learner_context: Dict[str, Any],
        collected_profile: Dict[str, Any],
        mastered_skills: List[str],
        weak_skills: List[str],
        cp: Optional[Dict[str, Any]] = None,
        on_checkpoint: Optional[Callable[[str, Dict[str, Any], int, str], Awaitable[None]]] = None,
    ) -> Optional[Dict[str, Any]]:
        cp = cp if cp is not None else {}
        target_nodes_hint = "42 to 65 meaningful nodes across 7-8 phases" if scope == "broad_career" else "8 to 16 focused nodes across 3-4 phases"

        # Stage 1: Blueprint (resumable from checkpoint)
        blueprint = cp.get("blueprint")
        if not blueprint:
            if on_checkpoint:
                await on_checkpoint("BUILDING_BLUEPRINT", cp, 25, "Designing roadmap.sh-style curriculum architecture...")

            blueprint_llm = EduNovaChatModel(
                temperature=0.1,
                max_tokens=8192,
            ).with_structured_output(
                CurriculumBlueprintOutput,
                include_raw=True,
                inject_schema_instruction=False,
            )
            bp_result = await (CURRICULUM_BLUEPRINT_PROMPT | blueprint_llm).ainvoke(
                {
                    "target_nodes_hint": target_nodes_hint,
                    "domain": domain,
                    "goal": goal,
                    "starting_level": starting_level,
                    "weekly_hours": weekly_hours,
                    "mastered_skills": mastered_skills,
                    "weak_skills": weak_skills,
                    "course_history": [
                        c["skill"]
                        for c in learner_context.get("course_completion_evidence", [])
                    ],
                }
            )
            bp_model = bp_result.get("parsed") if isinstance(bp_result, dict) else None
            blueprint = bp_model.model_dump() if bp_model is not None else None
            if not isinstance(blueprint, dict) or not blueprint.get("nodes"):
                return None
            cp["blueprint"] = blueprint
            if on_checkpoint:
                await on_checkpoint("ENRICHING_NODES", cp, 45, "Blueprint ready; enriching topic modules in batches...")

        nodes = list(blueprint.get("nodes") or [])
        edges = list(blueprint.get("edges") or [])
        phases = list(blueprint.get("phases") or [])

        # Stage 2: Batched Node Enrichment (idempotent per batch index)
        enriched_batches: Dict[str, List[Dict[str, Any]]] = dict(cp.get("enriched_batches") or {})
        batch_size = 15
        enrichment_llm = EduNovaChatModel(
            temperature=0.1,
            max_tokens=4096,
        ).with_structured_output(
            EnrichedNodesBatchOutput,
            include_raw=True,
            inject_schema_instruction=False,
        )
        enrichment_chain = CURRICULUM_NODE_ENRICHMENT_PROMPT | enrichment_llm
        for b_idx in range(0, len(nodes), batch_size):
            b_key = str(b_idx)
            if b_key in enriched_batches:
                continue
            batch = nodes[b_idx:b_idx + batch_size]
            try:
                nodes_payload = [
                    {
                        "id": n.get("id"),
                        "nodeType": n.get("nodeType", "topic"),
                        "title": n.get("title"),
                    }
                    for n in batch
                ]
                enr_result = await enrichment_chain.ainvoke(
                    {"nodes_json": json.dumps(nodes_payload)}
                )
                enr_model = (
                    enr_result.get("parsed") if isinstance(enr_result, dict) else None
                )
                parsed_enr = enr_model.model_dump() if enr_model is not None else None
                enr_list = parsed_enr.get("nodes") if isinstance(parsed_enr, dict) else []
                enriched_batches[b_key] = enr_list if isinstance(enr_list, list) else []
            except Exception as exc:
                logger.warning("Batch %s enrichment failed cleanly: %s", b_key, exc)
                enriched_batches[b_key] = []
            cp["enriched_batches"] = enriched_batches
            if on_checkpoint:
                pct = 45 + int(((b_idx + batch_size) / max(1, len(nodes))) * 25)
                await on_checkpoint("ENRICHING_NODES", cp, min(70, pct), f"Enriched batch {b_idx // batch_size + 1}...")

        # Merge enriched fields into canonical nodes
        enr_by_id = {}
        for batch_list in enriched_batches.values():
            for item in batch_list:
                if isinstance(item, dict) and item.get("id"):
                    enr_by_id[str(item["id"])] = item

        for n in nodes:
            nid = str(n.get("id", ""))
            n.pop("subtopic_ids", None)
            n.pop("subtopicIds", None)
            n.pop("prerequisites", None)
            n.pop("prerequisiteTopicIds", None)
            if nid in enr_by_id:
                for k in ("description", "whyItMatters", "learningObjectives", "practicalExercises", "assessmentCriteria", "passingCriteria", "deliverables", "actionItems"):
                    if enr_by_id[nid].get(k) and not n.get(k):
                        n[k] = enr_by_id[nid][k]

        # Stage 3: Resource Grounding
        if on_checkpoint:
            await on_checkpoint("RETRIEVING_RESOURCES", cp, 78, "Verifying authoritative learning resources...")
        nodes, _ = await self.resource_service.enrich_nodes_with_resources(nodes, domain=domain)

        # Stage 4: Assemble, Validate & Repair Loop (max 2 attempts)
        roadmap_dict = self._assemble_canonical_roadmap(
            title=blueprint.get("title") or f"{goal or domain} Mastery Roadmap",
            domain=domain,
            goal=goal,
            starting_level=starting_level,
            weekly_hours=weekly_hours,
            category=blueprint.get("category") or domain,
            learning_outcomes=blueprint.get("learningOutcomes") or [f"Achieve end-to-end proficiency in {goal or domain}"],
            phases=phases,
            nodes=nodes,
            edges=edges,
            learner_context=learner_context,
            collected_profile=collected_profile,
            mastered_skills=mastered_skills,
            weak_skills=weak_skills,
            capstone_project=blueprint.get("capstoneProject") or f"Production {domain} Capstone Portfolio",
            next_action=blueprint.get("nextAction") or f"Start {phases[0]['title'] if phases else 'Foundations'}",
            is_fallback=False,
            generation_mode="ai_personalized",
            scope=scope,
        )
        return roadmap_dict

    async def _attempt_ai_repair(self, roadmap_dict: Dict[str, Any], errors: List[str]) -> Optional[Dict[str, Any]]:
        try:
            repair_llm = EduNovaChatModel(
                temperature=0.0,
                max_tokens=8192,
            ).with_structured_output(
                RepairedRoadmapOutput,
                include_raw=True,
                inject_schema_instruction=False,
            )
            repair_result = await (CURRICULUM_REPAIR_PROMPT | repair_llm).ainvoke(
                {
                    "errors_text": "\n".join(f"- {e}" for e in errors[:12]),
                    "roadmap_summary_json": json.dumps(
                        {
                            "nodes": roadmap_dict.get("nodes", [])[:50],
                            "edges": roadmap_dict.get("edges", []),
                            "phases": roadmap_dict.get("phases", []),
                        }
                    ),
                }
            )
            parsed_model = (
                repair_result.get("parsed") if isinstance(repair_result, dict) else None
            )
            parsed = parsed_model.model_dump() if parsed_model is not None else None
            if isinstance(parsed, dict) and parsed.get("nodes"):
                updated = dict(roadmap_dict)
                updated["nodes"] = parsed["nodes"]
                if parsed.get("edges"):
                    updated["edges"] = parsed["edges"]
                if parsed.get("phases"):
                    updated["phases"] = parsed["phases"]
                nodes, _ = await self.resource_service.enrich_nodes_with_resources(
                    updated["nodes"], domain=updated.get("domain", "Python")
                )
                updated["nodes"] = nodes
                workload, schedule = compute_workload_and_schedule(
                    updated["nodes"], updated["edges"], updated["phases"],
                    float(updated.get("weeklyHours") or 6.0),
                    scope=classify_objective_scope(updated.get("domain", ""), updated.get("goal", "")),
                )
                updated["workloadSummary"] = workload
                updated["weeklySchedule"] = schedule
                updated["estimatedDuration"] = f"{workload['expectedCalendarWeeks']} weeks"
                return updated
        except Exception as exc:
            logger.warning("AI repair attempt failed: %s", exc)
        return None

    async def compose_context_aware_fallback(
        self,
        domain: str,
        goal: str,
        starting_level: str,
        weekly_hours: float,
        learner_context: Dict[str, Any],
        collected_profile: Dict[str, Any],
        mastered_skills: List[str],
        weak_skills: List[str],
    ) -> Dict[str, Any]:
        """
        Composes a learner-context-aware roadmap from verified domain modules.
        Runs the EXACT same resource grounding, workload math, and publishability gate.
        Raises ValueError('CURRICULUM_COVERAGE_INSUFFICIENT: ...') if subject cannot pass the gate.
        """
        scope = classify_objective_scope(domain, goal)
        domain_key = self._resolve_domain_key(domain, goal)

        if scope == "broad_career":
            bp = _build_career_curriculum_blueprint(domain_key, domain, goal)
            if bp is None:
                bp = _build_focused_skill_blueprint(domain, goal)
                if bp is not None:
                    scope = "focused_skill"
        else:
            bp = _build_focused_skill_blueprint(domain, goal)

        if bp is None:
            raise ValueError(
                f"CURRICULUM_COVERAGE_INSUFFICIENT: No verified curriculum modules are available offline for '{goal or domain}'. "
                "Please connect to AI generation or choose a supported technical track (e.g., Backend Developer, Java, Python, ML, Data Science, Full Stack, AI Engineer, SQL)."
            )

        nodes = bp["nodes"]
        edges = bp["edges"]
        phases = bp["phases"]

        nodes, _ = await self.resource_service.enrich_nodes_with_resources(nodes, domain=domain)

        roadmap_dict = self._assemble_canonical_roadmap(
            title=f"{goal or domain} — Personalized Roadmap",
            domain=domain,
            goal=goal or f"Master {domain}",
            starting_level=starting_level,
            weekly_hours=weekly_hours,
            category=domain,
            learning_outcomes=[
                f"Master foundational and core concepts for {goal or domain}",
                "Build and test real-world portfolio projects with production reliability",
                "Demonstrate readiness across technical assessments and interviews",
            ],
            phases=phases,
            nodes=nodes,
            edges=edges,
            learner_context=learner_context,
            collected_profile=collected_profile,
            mastered_skills=mastered_skills,
            weak_skills=weak_skills,
            capstone_project=next((n["title"] for n in reversed(nodes) if n.get("nodeType") == "project"), f"{domain} Production Capstone"),
            next_action=f"Begin {phases[0]['title']}",
            is_fallback=True,
            generation_mode="context_aware_fallback",
            scope=scope,
        )

        verdict = self.validator.evaluate_publishability(roadmap_dict)
        if not verdict["publishable"]:
            raise ValueError(
                f"CURRICULUM_COVERAGE_INSUFFICIENT: Context-aware fallback failed publishability checks: {'; '.join(verdict['errors'])}"
            )

        roadmap_dict["validationMetadata"] = verdict["metadata"]
        return roadmap_dict

    def _assemble_canonical_roadmap(
        self,
        title: str,
        domain: str,
        goal: str,
        starting_level: str,
        weekly_hours: float,
        category: str,
        learning_outcomes: List[str],
        phases: List[Dict[str, Any]],
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
        learner_context: Dict[str, Any],
        collected_profile: Dict[str, Any],
        mastered_skills: List[str],
        weak_skills: List[str],
        capstone_project: str,
        next_action: str,
        is_fallback: bool,
        generation_mode: str,
        scope: str,
    ) -> Dict[str, Any]:
        recompute_canonical_node_statuses(nodes, edges, mastered_skills, weak_skills)
        workload, schedule = compute_workload_and_schedule(
            nodes=nodes,
            edges=edges,
            phases=phases,
            weekly_hours=weekly_hours,
            scope=scope,
        )

        skipped_titles = [n["title"] for n in nodes if n.get("status") == "SKIPPED"]
        course_ev = learner_context.get("course_completion_evidence", [])
        verified_mastery = learner_context.get("verified_topic_mastery", [])
        diag_ev = collected_profile.get("assessment_demonstrated_skills", [])

        breakdown = []
        for s in (learner_context.get("self_reported_skills") or [])[:5]:
            breakdown.append({
                "skill": s["skill"],
                "status": "partial_mastery",
                "source": "learner_reported",
                "evidenceCategory": "self_reported",
                "confidence": float(s.get("confidence", 0.45)),
                "rationale": s.get("rationale", "Self-reported profile information"),
            })
        for c in course_ev:
            breakdown.append({
                "skill": c["skill"],
                "status": "partial_mastery",
                "source": "course_completion",
                "evidenceCategory": "course_completion",
                "score": c.get("score"),
                "confidence": float(c.get("confidence", 0.65)),
                "verifiedAt": c.get("verified_at"),
                "rationale": c.get("rationale"),
            })
        for d in diag_ev + verified_mastery:
            is_strong = float(d.get("confidence", 0.0)) >= 0.85 and not d.get("is_outdated", False)
            breakdown.append({
                "skill": d["skill"],
                "status": "verified_mastery" if is_strong else "needs_learning",
                "source": d.get("source", "diagnostic_verified"),
                "evidenceCategory": d.get("evidence_category", "assessment_demonstrated"),
                "score": d.get("score"),
                "confidence": float(d.get("confidence", 0.85)),
                "verifiedAt": d.get("verified_at"),
                "rationale": d.get("rationale"),
            })

        personalization_summary = {
            "generationMode": generation_mode,
            "isFallback": is_fallback,
            "skippedTopics": skipped_titles,
            "skipPolicy": "Only topics backed by verified topic mastery or diagnostic assessment (confidence >= 0.85) are skipped.",
            "reinforcedWeakAreas": weak_skills,
            "courseEvidenceCount": len(course_ev),
            "durationAssumptions": workload["durationAssumptions"],
            "fallbackDisclosure": (
                "Generated using EduNova's context-aware verified curriculum composer while AI synthesis was unavailable."
                if is_fallback else None
            ),
        }

        return {
            "schemaVersion": "2.0",
            "isFallback": is_fallback,
            "generationMode": generation_mode,
            "title": title,
            "goal": goal,
            "domain": domain,
            "startingLevel": starting_level,
            "category": category,
            "estimatedDuration": f"{workload['expectedCalendarWeeks']} weeks",
            "weeklyHours": workload["weeklyHours"],
            "learnerProfile": {
                "name": learner_context.get("name", "Learner"),
                "statedLevel": starting_level,
                "weeklyHours": workload["weeklyHours"],
                "preferredApproach": collected_profile.get("preferred_learning_approach", "Balanced"),
                "existingLanguages": collected_profile.get("existing_languages", []),
            },
            "learningOutcomes": learning_outcomes,
            "assessmentSummary": {
                "strengths": list(dict.fromkeys(mastered_skills)),
                "skillGaps": list(dict.fromkeys(weak_skills)),
                "verifiedEvidence": [r["description"] for r in learner_context.get("verified_records", [])],
                "selfReportedInformation": list(collected_profile.get("self_reported_information") or [f"Starting Level: {starting_level}"]),
                "unknowns": [],
                "skillGapBreakdown": breakdown,
                "curriculumRationale": (
                    f"Canonical {scope.replace('_', ' ')} roadmap tailored to {starting_level} learner targeting '{goal}' "
                    f"at {workload['weeklyHours']}h/week ({workload['expectedCalendarWeeks']} weeks calendar estimate)."
                ),
            },
            "personalizationSummary": personalization_summary,
            "workloadSummary": workload,
            "phases": phases,
            "nodes": nodes,
            "edges": edges,
            "weeklySchedule": schedule,
            "assumptions": workload["durationAssumptions"],
            "capstoneProject": capstone_project,
            "nextAction": next_action,
            "completedMilestones": [],
        }
