"""Type-Specific Node, Separate Hierarchy/Dependency Graph & Publishability Quality Gate Validator"""

import logging
import re
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Dict, Any, List, Tuple, Set

from app.schemas.personalized_roadmap import PersonalizedRoadmapSchema
from app.services.curriculum_coverage_evaluator import CurriculumCoverageEvaluator
from app.services.resource_retrieval_service import validate_and_pin_public_url

logger = logging.getLogger(__name__)

BOILERPLATE_PHRASES = (
    "lorem ipsum",
    "todo",
    "tbd",
    "placeholder",
    "coming soon",
)


def _normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


class RoadmapGraphValidator:
    """
    Deterministic validation pipeline enforcing:
      1. Schema compliance (PersonalizedRoadmapSchema v2.0 + v1 legacy).
      2. Type-specific node validation (topic, subtopic, project, checkpoint, career_milestone).
      3. Anti-inflation / duplicate / meaningless node rejection.
      4. Separate hierarchy validation (`parent_topic_id` only; zero duplicated `subtopic_ids`).
      5. Separate prerequisite DAG validation (`fromNodeId` = prerequisite -> `toNodeId` = dependent).
      6. Non-prerequisite typed edge validation without imposing mandatory locks.
      7. Resource URL safety & accurate verification status checks.
      8. Workload & duration consistency.
      9. 10-dimension CurriculumCoverageEvaluator & 7-criteria Publishability Quality Gate.
    """

    def __init__(self):
        self.coverage_evaluator = CurriculumCoverageEvaluator()

    def validate_roadmap(self, roadmap_dict: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Backward-compatible boolean/errors validation entry point."""
        result = self.evaluate_publishability(roadmap_dict)
        return result["publishable"], result["errors"]

    def evaluate_publishability(
        self,
        roadmap_dict: Dict[str, Any],
        enforce_coverage_gate: bool = True,
    ) -> Dict[str, Any]:
        errors: List[str] = []
        warnings: List[str] = []
        now_iso = datetime.now(timezone.utc).isoformat()

        # 1. Schema validation
        try:
            PersonalizedRoadmapSchema.model_validate(roadmap_dict)
        except Exception as exc:
            errors.append(f"Schema validation failure: {exc}")
            return {
                "publishable": False,
                "errors": errors,
                "warnings": warnings,
                "metadata": {
                    "schemaVersion": roadmap_dict.get("schemaVersion", "2.0"),
                    "publishable": False,
                    "errors": errors,
                    "warnings": warnings,
                    "validatedAt": now_iso,
                },
            }

        nodes: List[Dict[str, Any]] = list(roadmap_dict.get("nodes") or [])
        edges: List[Dict[str, Any]] = list(roadmap_dict.get("edges") or [])
        phases: List[Dict[str, Any]] = list(roadmap_dict.get("phases") or [])

        # Support legacy v1 unit tests that pass `topics` directly without `nodes`
        if not nodes and (roadmap_dict.get("topics") or (roadmap_dict.get("structure") or {}).get("topics")):
            legacy_topics = roadmap_dict.get("topics") or (roadmap_dict.get("structure") or {}).get("topics", [])
            return self._validate_legacy_v1_payload(roadmap_dict, legacy_topics, phases, now_iso)

        # 2. Unique IDs & anti-inflation duplicate title detection
        node_map: Dict[str, Dict[str, Any]] = {}
        seen_titles_by_type: Dict[str, Set[str]] = defaultdict(set)

        for n in nodes:
            nid = n.get("id")
            if not nid or not str(nid).strip():
                errors.append("Node found with missing or blank ID")
                continue
            nid = str(nid)
            if nid in node_map:
                errors.append(f"Duplicate node ID found: {nid}")
                continue
            node_map[nid] = n

            nt = str(n.get("nodeType") or n.get("node_type") or "topic").lower()
            norm_t = _normalize_title(n.get("title", ""))
            if not norm_t or len(norm_t) < 2:
                errors.append(f"Node {nid} has blank or meaningless title")
            elif norm_t in seen_titles_by_type[nt]:
                errors.append(f"Duplicate/inflated {nt} node title detected: '{n.get('title')}'")
            else:
                seen_titles_by_type[nt].add(norm_t)

            # Canonical check: no duplicated subtopic_ids or independent prerequisite arrays
            if "subtopic_ids" in n or "subtopicIds" in n:
                errors.append(f"Node {nid} must not duplicate subtopic_ids (use parent_topic_id on subtopics only)")
            if "prerequisiteTopicIds" in n or "prerequisites" in n:
                errors.append(f"Node {nid} must not carry independent prerequisite arrays (use canonical edges[])")

        # 3. Type-specific node content validation
        for nid, n in node_map.items():
            nt = str(n.get("nodeType") or "topic").lower()
            title = str(n.get("title") or "")
            desc = str(n.get("description") or "").strip()
            desc_l = desc.lower()

            if len(desc) < 15 or any(bp in desc_l for bp in BOILERPLATE_PHRASES):
                errors.append(f"Node {nid} ('{title}') lacks a meaningful description")

            est_hrs = float(n.get("estimatedHours") or 0.0)
            if est_hrs <= 0 and nt != "subtopic":
                errors.append(f"Node {nid} ('{title}') must have positive estimatedHours")

            if nt == "topic":
                if len(str(n.get("whyItMatters") or "").strip()) < 10:
                    errors.append(f"Topic {nid} ('{title}') requires meaningful whyItMatters")
                if not (n.get("learningObjectives") or []):
                    errors.append(f"Topic {nid} ('{title}') requires at least 1 learningObjective")
                if not (n.get("practicalExercises") or []) and not str(n.get("assessmentCriteria") or "").strip():
                    errors.append(f"Topic {nid} ('{title}') requires practicalExercises or assessmentCriteria")

            elif nt == "subtopic":
                if not n.get("parentTopicId"):
                    errors.append(f"Subtopic {nid} ('{title}') must specify parentTopicId")
                if not (n.get("learningObjectives") or []):
                    errors.append(f"Subtopic {nid} ('{title}') requires at least 1 learningObjective")

            elif nt == "project":
                if not (n.get("learningObjectives") or []):
                    errors.append(f"Project {nid} ('{title}') requires learningObjectives")
                if not (n.get("deliverables") or []):
                    errors.append(f"Project {nid} ('{title}') requires concrete deliverables")

            elif nt == "checkpoint":
                if not str(n.get("assessmentCriteria") or n.get("passingCriteria") or "").strip():
                    errors.append(f"Checkpoint {nid} ('{title}') requires assessmentCriteria or passingCriteria")

            elif nt == "career_milestone":
                if not (n.get("actionItems") or []) and not (n.get("deliverables") or []):
                    errors.append(f"Career milestone {nid} ('{title}') requires actionItems or deliverables")

            # Skip justification invariant
            if str(n.get("status", "")).upper() == "SKIPPED":
                if not str(n.get("skipReason") or "").strip():
                    errors.append(f"Node {nid} marked SKIPPED without skipReason")

            # Resource URL & verification-status integrity
            for res in (n.get("resources") or []):
                url = str(res.get("url") or "")
                is_safe_syntax = url.startswith("https://") and not any(
                    bad in url.lower() for bad in ("example.com", "docs.edunova.app", "localhost", "127.0.0.1")
                )
                if not is_safe_syntax:
                    errors.append(f"Node {nid} contains invalid or placeholder resource URL: {url}")
                ver_status = str(res.get("verificationStatus") or "cached_verified")
                if ver_status == "cached_verified" and res.get("isLiveVerified") is True:
                    errors.append(f"Node {nid} mislabels cached resource as live_verified: {url}")

        # 4. Separate Hierarchy Validation (parent_topic_id)
        hierarchy_valid = True
        for nid, n in node_map.items():
            pid = n.get("parentTopicId")
            if pid:
                if pid not in node_map:
                    errors.append(f"Subtopic {nid} references missing parentTopicId '{pid}'")
                    hierarchy_valid = False
                elif pid == nid:
                    errors.append(f"Subtopic {nid} cannot be its own parent")
                    hierarchy_valid = False
                elif str(node_map[pid].get("nodeType") or "").lower() != "topic":
                    errors.append(f"Subtopic {nid} parentTopicId '{pid}' must point to a topic node")
                    hierarchy_valid = False

        # 5. Phase grouping references check
        for p_idx, p in enumerate(phases):
            for ref_id in (p.get("nodeIds") or []):
                if ref_id not in node_map:
                    errors.append(f"Phase {p_idx + 1} references missing nodeId '{ref_id}'")

        # 6. Separate Typed Edge & Prerequisite DAG Validation
        # Explicit direction: fromNodeId = prerequisite, toNodeId = dependent topic
        prereq_adj: Dict[str, List[str]] = defaultdict(list)
        prereq_in_degree: Dict[str, int] = {nid: 0 for nid in node_map}
        dependency_dag_valid = True

        for edge in edges:
            fn = str(edge.get("fromNodeId") or edge.get("from_node_id") or "")
            tn = str(edge.get("toNodeId") or edge.get("to_node_id") or "")
            rt = str(edge.get("relationshipType") or edge.get("relationship_type") or "prerequisite").lower()

            if fn not in node_map:
                errors.append(f"Edge references non-existent fromNodeId '{fn}'")
                dependency_dag_valid = False
                continue
            if tn not in node_map:
                errors.append(f"Edge references non-existent toNodeId '{tn}'")
                dependency_dag_valid = False
                continue
            if fn == tn:
                errors.append(f"Self-loop edge detected on node '{fn}'")
                dependency_dag_valid = False
                continue

            if rt == "prerequisite":
                prereq_adj[fn].append(tn)
                prereq_in_degree[tn] += 1
            elif rt == "project_milestone":
                target_type = str(node_map[tn].get("nodeType") or "").lower()
                if target_type not in ("project", "checkpoint", "career_milestone"):
                    warnings.append(f"project_milestone edge targets non-milestone node '{tn}'")

        # Kahn's topological sort strictly on prerequisite subgraph
        queue = deque([nid for nid, deg in prereq_in_degree.items() if deg == 0])
        visited = 0
        while queue:
            curr = queue.popleft()
            visited += 1
            for nxt in prereq_adj[curr]:
                prereq_in_degree[nxt] -= 1
                if prereq_in_degree[nxt] == 0:
                    queue.append(nxt)

        if visited != len(node_map):
            errors.append("Cycle detected in prerequisite dependency graph; prerequisite edges must form a strict DAG")
            dependency_dag_valid = False

        # 7. Duration & workload integrity check
        weekly_hours = float(roadmap_dict.get("weeklyHours") or 5.0)
        if weekly_hours <= 0:
            errors.append("weeklyHours must be positive")
        workload = roadmap_dict.get("workloadSummary") or {}
        if workload:
            cal_weeks = int(workload.get("expectedCalendarWeeks") or 0)
            if cal_weeks <= 0:
                errors.append("expectedCalendarWeeks must be >= 1")

        # 8. Personalization explainability check
        pers_sum = roadmap_dict.get("personalizationSummary") or {}
        if not pers_sum and not (roadmap_dict.get("assessmentSummary") or {}).get("curriculumRationale"):
            warnings.append("Missing explicit personalization rationale")

        # 9. Curriculum Coverage Evaluator
        domain = str(roadmap_dict.get("domain") or "Python")
        goal = str(roadmap_dict.get("goal") or roadmap_dict.get("title") or "")
        coverage = self.coverage_evaluator.evaluate(roadmap_dict, domain=domain, goal=goal)

        if enforce_coverage_gate and not coverage["sufficient_coverage"]:
            if coverage["missing_dimensions"]:
                errors.append(
                    f"Curriculum coverage incomplete; missing dimensions: {', '.join(coverage['missing_dimensions'])}"
                )
            if coverage["scope"] == "broad_career" and coverage["total_nodes"] < 35:
                errors.append(
                    f"Broad career roadmap has insufficient depth ({coverage['total_nodes']} nodes, expected >= 35 meaningful nodes)"
                )

        # Resource verification breakdown
        res_summary = {"live_verified": 0, "cached_verified": 0, "unverified": 0}
        for n in nodes:
            for r in (n.get("resources") or []):
                st = str(r.get("verificationStatus") or "cached_verified")
                res_summary[st] = res_summary.get(st, 0) + 1

        publishable = len(errors) == 0
        metadata = {
            "schemaVersion": str(roadmap_dict.get("schemaVersion") or "2.0"),
            "publishable": publishable,
            "generationMode": str(roadmap_dict.get("generationMode") or "ai_personalized"),
            "repairAttempts": int(roadmap_dict.get("repairAttempts") or 0),
            "nodeCounts": coverage["counts_by_type"],
            "coverageScores": {
                "scope": coverage["scope"],
                "overall": coverage["coverage_score"],
                "missingDimensions": coverage["missing_dimensions"],
                "dimensions": coverage["dimensions"],
            },
            "hierarchyValid": hierarchy_valid,
            "dependencyDagValid": dependency_dag_valid,
            "resourceVerificationSummary": res_summary,
            "errors": errors,
            "warnings": warnings,
            "validatedAt": now_iso,
        }

        return {
            "publishable": publishable,
            "errors": errors,
            "warnings": warnings,
            "metadata": metadata,
        }

    def _validate_legacy_v1_payload(
        self,
        roadmap_dict: Dict[str, Any],
        topics: List[Dict[str, Any]],
        phases: List[Dict[str, Any]],
        now_iso: str,
    ) -> Dict[str, Any]:
        """Legacy v1 DAG structural validator preserved for backward compatibility."""
        errors: List[str] = []
        topic_ids: Set[str] = set()
        for t in topics:
            tid = t.get("id")
            if not tid:
                errors.append("Topic found with missing or blank ID")
            elif tid in topic_ids:
                errors.append(f"Duplicate topic ID found: {tid}")
            else:
                topic_ids.add(tid)

        task_ids: Set[str] = set()
        for p in phases:
            for task in p.get("tasks", []):
                tk_id = task.get("id")
                if not tk_id:
                    errors.append("Task found with missing or blank ID")
                elif tk_id in task_ids:
                    errors.append(f"Duplicate task ID found: {tk_id}")
                else:
                    task_ids.add(tk_id)

        in_degree: Dict[str, int] = {tid: 0 for tid in topic_ids}
        adj_list: Dict[str, List[str]] = defaultdict(list)
        for t in topics:
            tid = t.get("id")
            for p in t.get("prerequisiteTopicIds", []):
                if p not in topic_ids:
                    errors.append(f"Topic {tid} references non-existent prerequisite {p}")
                else:
                    adj_list[p].append(tid)
                    in_degree[tid] += 1

        queue = deque([tid for tid, deg in in_degree.items() if deg == 0])
        visited = 0
        while queue:
            node = queue.popleft()
            visited += 1
            for nbr in adj_list[node]:
                in_degree[nbr] -= 1
                if in_degree[nbr] == 0:
                    queue.append(nbr)

        if visited != len(topic_ids):
            errors.append("Cycle detected in topic prerequisite graph; graph must be a strict DAG")

        for t in topics:
            if str(t.get("status", "")).upper() == "SKIPPED" and not (t.get("skipReason") or "").strip():
                errors.append(f"Topic {t.get('id')} marked SKIPPED without justified skipReason")

        publishable = len(errors) == 0
        return {
            "publishable": publishable,
            "errors": errors,
            "warnings": [],
            "metadata": {
                "schemaVersion": "1.0",
                "publishable": publishable,
                "generationMode": "legacy_v1",
                "errors": errors,
                "warnings": [],
                "validatedAt": now_iso,
            },
        }
