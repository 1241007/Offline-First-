"""Curriculum Coverage Evaluator (Domain-Adapted 10-Dimension Rubric)"""

from typing import Dict, Any, List, Tuple


BROAD_CAREER_KEYWORDS = {
    "backend", "java developer", "python developer", "machine learning", "ml engineer",
    "data scientist", "data science", "full stack", "fullstack", "ai engineer",
    "software engineer", "devops", "cloud", "frontend developer", "data analysis",
}

COVERAGE_DIMENSIONS = [
    ("foundations", [
        "foundation", "prerequisite", "fundamental", "syntax", "basics", "setup",
        "http", "math", "linear algebra", "statistics", "interpreter", "variables",
        "typing", "toolchain", "git", "runtime", "environment", "protocol",
        "jvm", "html", "css", "javascript", "memory model", "probability", "sql analytics",
    ]),
    ("core_concepts", ["core", "data structure", "algorithm", "oop", "object-oriented", "concurrency", "memory", "model", "type", "functional"]),
    ("tools_and_ecosystem", ["framework", "api", "rest", "graphql", "sql", "nosql", "database", "cache", "redis", "queue", "library", "spring", "fastapi", "pytorch", "react", "pandas"]),
    ("prerequisite_completeness", []),  # Evaluated structurally from prerequisite edges
    ("intermediate_advanced", ["optimization", "indexing", "transaction", "distributed", "security", "auth", "testing", "design pattern", "architecture", "tuning", "backpropagation", "async"]),
    ("practical_exercises", []),  # Evaluated from topic practicalExercises & labs
    ("real_world_projects", []),  # Evaluated from project nodes
    ("production_application", ["deployment", "ci/cd", "docker", "container", "cloud", "monitoring", "logging", "observability", "scalability", "reliability", "mlops", "serving", "production"]),
    ("specialization_options", []),  # Evaluated from optional/specialization/alternative nodes
    ("final_mastery_career_prep", ["portfolio", "github", "resume", "interview", "system design", "career", "capstone", "mock", "documentation"]),
]


def classify_objective_scope(domain: str, goal: str) -> str:
    combined = f"{domain} {goal}".lower()
    # Narrow technical scopes explicitly targeting a single sub-skill or focused framework module
    narrow_markers = [
        "window function", "indexing", "unit testing", "async testing", "regex",
        "git basics", "decorators", "generics", "jetpack compose", "offline-first",
    ]
    role_markers = ("developer", "engineer", "scientist", "architect", "full stack", "fullstack", "career")
    if any(m in combined for m in narrow_markers) and not any(b in combined for b in role_markers):
        return "focused_skill"
    if any(k in combined for k in BROAD_CAREER_KEYWORDS) or any(role in combined for role in role_markers):
        return "broad_career"
    return "focused_skill"


class CurriculumCoverageEvaluator:
    """
    Evaluates curriculum breadth and depth across 10 dimensions adapted to domain & objective.
    Never evaluates quality by raw node count alone; counts topics, subtopics, projects,
    checkpoints, and career milestones separately.
    """

    def evaluate(
        self,
        roadmap_dict: Dict[str, Any],
        domain: str,
        goal: str,
    ) -> Dict[str, Any]:
        nodes: List[Dict[str, Any]] = list(roadmap_dict.get("nodes") or [])
        edges: List[Dict[str, Any]] = list(roadmap_dict.get("edges") or [])
        scope = classify_objective_scope(domain, goal)
        combined_text = f"{domain} {goal}".lower()
        if roadmap_dict.get("scope") == "focused_skill" and not any(k in combined_text for k in BROAD_CAREER_KEYWORDS):
            scope = "focused_skill"

        counts = {
            "topic": 0,
            "subtopic": 0,
            "project": 0,
            "checkpoint": 0,
            "career_milestone": 0,
        }
        for n in nodes:
            nt = str(n.get("nodeType") or n.get("node_type") or "topic").lower()
            counts[nt] = counts.get(nt, 0) + 1

        prereq_edges = [
            e for e in edges
            if str(e.get("relationshipType") or e.get("relationship_type") or "prerequisite") == "prerequisite"
        ]
        incoming_prereqs = {str(e.get("toNodeId") or e.get("to_node_id")) for e in prereq_edges}

        corpus_texts = [
            f"{n.get('title', '')} {n.get('description', '')} {n.get('category', '')} {n.get('phaseTitle', '')}".lower()
            for n in nodes
        ]
        full_corpus = " ".join(corpus_texts)

        dimension_results: Dict[str, Dict[str, Any]] = {}
        missing_dimensions: List[str] = []

        for dim_name, keywords in COVERAGE_DIMENSIONS:
            if dim_name == "prerequisite_completeness":
                non_foundational = [
                    n for n in nodes
                    if n.get("difficulty") in ("intermediate", "advanced")
                    or n.get("nodeType") in ("project", "checkpoint", "career_milestone")
                ]
                linked = sum(1 for n in non_foundational if str(n.get("id")) in incoming_prereqs)
                ratio = (linked / len(non_foundational)) if non_foundational else 1.0
                passed = ratio >= 0.70
                dimension_results[dim_name] = {
                    "covered": passed,
                    "score": round(ratio, 2),
                    "detail": f"{linked}/{len(non_foundational)} intermediate/advanced/milestone nodes have explicit prerequisites",
                }
            elif dim_name == "practical_exercises":
                topic_nodes = [n for n in nodes if n.get("nodeType") == "topic"]
                with_ex = sum(1 for n in topic_nodes if len(n.get("practicalExercises") or []) >= 1)
                ratio = (with_ex / len(topic_nodes)) if topic_nodes else 0.0
                passed = ratio >= 0.65
                dimension_results[dim_name] = {
                    "covered": passed,
                    "score": round(ratio, 2),
                    "detail": f"{with_ex}/{len(topic_nodes)} topic nodes include practical exercises",
                }
            elif dim_name == "real_world_projects":
                req_projects = 2 if scope == "broad_career" else 1
                passed = counts["project"] >= req_projects
                dimension_results[dim_name] = {
                    "covered": passed,
                    "score": min(1.0, counts["project"] / max(1, req_projects)),
                    "detail": f"{counts['project']} project nodes (required >= {req_projects})",
                }
            elif dim_name == "specialization_options":
                opt_count = sum(
                    1 for n in nodes
                    if n.get("isOptional") or n.get("classification") in ("optional", "specialization", "alternative")
                )
                req_opt = 2 if scope == "broad_career" else 0
                passed = opt_count >= req_opt
                dimension_results[dim_name] = {
                    "covered": passed,
                    "score": min(1.0, opt_count / max(1, req_opt)) if req_opt > 0 else 1.0,
                    "detail": f"{opt_count} optional/specialization/alternative nodes",
                }
            elif dim_name == "final_mastery_career_prep":
                has_milestone = (counts["career_milestone"] + counts["checkpoint"]) >= (2 if scope == "broad_career" else 1)
                has_kw = any(kw in full_corpus for kw in keywords)
                passed = has_milestone and (has_kw or scope == "focused_skill")
                dimension_results[dim_name] = {
                    "covered": passed,
                    "score": 1.0 if passed else 0.3,
                    "detail": f"{counts['career_milestone']} career milestones, {counts['checkpoint']} checkpoints",
                }
            else:
                hits = sum(1 for kw in keywords if kw in full_corpus)
                req_hits = 2 if scope == "broad_career" else 1
                if scope == "focused_skill" and dim_name == "production_application":
                    req_hits = 0  # Focused skill drills do not require full cloud/K8s production ops
                passed = hits >= req_hits
                dimension_results[dim_name] = {
                    "covered": passed,
                    "score": round(min(1.0, hits / max(1, req_hits)), 2) if req_hits > 0 else 1.0,
                    "detail": f"Matched {hits} domain indicators",
                }

            if not dimension_results[dim_name]["covered"]:
                missing_dimensions.append(dim_name)

        total_meaningful_nodes = sum(counts.values())
        min_expected_topics = 15 if scope == "broad_career" else 4
        min_expected_total = 35 if scope == "broad_career" else 7

        sufficient_breadth = (
            counts["topic"] >= min_expected_topics
            and total_meaningful_nodes >= min_expected_total
            and len(missing_dimensions) == 0
        )

        return {
            "scope": scope,
            "counts_by_type": counts,
            "total_nodes": total_meaningful_nodes,
            "dimensions": dimension_results,
            "missing_dimensions": missing_dimensions,
            "sufficient_coverage": sufficient_breadth,
            "coverage_score": round(
                sum(d["score"] for d in dimension_results.values()) / len(dimension_results), 2
            ),
        }
