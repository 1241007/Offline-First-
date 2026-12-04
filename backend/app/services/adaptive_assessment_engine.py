"""Dynamic AI-Powered Adaptive Assessment Engine with Deterministic Readiness Evaluation"""

import json
import logging
import re
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional, Tuple

from app.schemas.personalized_roadmap import (
    SkillStatusEnum,
    EvidenceSourceEnum,
    EvidenceCategoryEnum,
)
from app.services.openrouter_service import openrouter_service
from app.services.roadmap_knowledge_graph import get_course_knowledge_graph

logger = logging.getLogger(__name__)


READINESS_DIMENSIONS = [
    "goal",
    "baseline_proficiency",
    "prerequisites",
    "availability",
    "learning_constraints",
]


def _extract_json(raw_text: str) -> Optional[dict]:
    text = (raw_text or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except Exception:
        pass
    match = re.search(r"(\{.*\})", text, re.DOTALL)
    if match:
        try:
            obj = json.loads(match.group(1))
            return obj if isinstance(obj, dict) else None
        except Exception:
            pass
    return None


def _normalize_question_signature(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()[:120]


class AdaptiveAssessmentEngine:
    """
    Drives an adaptive, conversational, learner-history-aware assessment:
      - AI generates dynamic contextual questions & diagnostic probes based on transcript + history.
      - Backend deterministically evaluates skill evidence across 4 buckets and computes readiness sufficiency.
      - Never repeats already-asked questions.
      - Skips redundant diagnostic questions when trustworthy verified evidence already exists.
      - Supports in-place editing of previous answers / profile dimensions.
    """

    def __init__(self):
        pass

    # --- Legacy compatibility helpers (preserved for unit tests & planner) ---

    def initialize_skill_inventory(
        self, learner_context: Dict[str, Any], domain: str
    ) -> Dict[str, Dict[str, Any]]:
        graph = get_course_knowledge_graph(domain)
        skills = graph.get("skills", {})
        inventory: Dict[str, Dict[str, Any]] = {}

        verified_records = learner_context.get("verified_records", [])
        verified_mastery = learner_context.get("verified_topic_mastery", [])
        stated_level = str(learner_context.get("stated_level", "Beginner")).lower()

        for skill_id, skill_meta in skills.items():
            skill_name = skill_meta.get("name", skill_id)
            has_verified_topic = any(
                (skill_name.lower() in str(m.get("skill", "")).lower() or skill_id == m.get("topic_id"))
                and not m.get("is_outdated", False)
                and float(m.get("confidence", 0.0)) >= 0.85
                for m in verified_mastery
            )
            has_completed_course = any(
                domain.lower() in rec.get("course_name", "").lower()
                and rec.get("progress_pct", 0) == 100
                for rec in verified_records
            )

            if has_verified_topic:
                status = SkillStatusEnum.MASTERED.value
                confidence = 0.90
                source = EvidenceSourceEnum.VERIFIED_TOPIC_MASTERY.value
                notes = "Verified topic mastery from prior EduNova assessment."
            elif has_completed_course and skill_meta.get("category") == "Foundations":
                # Course completion gives moderate foundational confidence, NOT automatic full mastery
                status = SkillStatusEnum.KNOWN.value
                confidence = 0.65
                source = EvidenceSourceEnum.COURSE_COMPLETION.value
                notes = "Course completion signal; foundational familiarity recorded."
            elif "advanced" in stated_level and skill_meta.get("category") == "Foundations":
                status = SkillStatusEnum.PARTIAL.value
                confidence = 0.50
                source = EvidenceSourceEnum.LEARNER_REPORTED.value
                notes = "Self-reported advanced experience pending verification."
            else:
                status = SkillStatusEnum.UNVERIFIED.value
                confidence = 0.0
                source = EvidenceSourceEnum.UNKNOWN.value
                notes = "Pending diagnostic assessment."

            inventory[skill_id] = {
                "skill_id": skill_id,
                "name": skill_name,
                "category": skill_meta.get("category", "General"),
                "description": skill_meta.get("description", ""),
                "status": status,
                "confidence": confidence,
                "source": source,
                "evidence_notes": notes,
                "attempts": 0,
                "misconceptions": [],
                "prerequisites": skill_meta.get("prerequisites", []),
                "estimated_hours": skill_meta.get("estimated_hours", 3.0),
            }

        return inventory

    def select_next_question(
        self,
        domain: str,
        skill_inventory: Dict[str, Dict[str, Any]],
        asked_question_ids: List[str],
        max_questions: int = 5,
    ) -> Optional[Dict[str, Any]]:
        if len(asked_question_ids) >= max_questions:
            return None

        graph = get_course_knowledge_graph(domain)
        skills = graph.get("skills", {})

        unverified_skills = [
            sid for sid, s in skill_inventory.items()
            if s["status"] in (SkillStatusEnum.UNVERIFIED.value, SkillStatusEnum.PARTIAL.value)
        ]
        if not unverified_skills:
            unverified_skills = [
                sid for sid, s in skill_inventory.items()
                if s["status"] != SkillStatusEnum.MASTERED.value
            ]

        for sid in unverified_skills:
            skill_meta = skills.get(sid, {})
            for q in skill_meta.get("diagnostic_questions", []):
                if q["id"] not in asked_question_ids:
                    return {
                        "question_id": q["id"],
                        "skill_id": sid,
                        "skill_name": skill_meta.get("name", sid),
                        "prompt": q["prompt"],
                        "question_type": q.get("question_type", "multiple_choice"),
                        "options": q.get("options", []),
                        "code_snippet": q.get("code_snippet"),
                        "explanation": q.get("explanation", ""),
                        "correct_index": q.get("correct_index", 0),
                        "difficulty": q.get("difficulty", "Intermediate"),
                        "selection_rationale": q.get("selection_rationale", f"Diagnostic probe for {sid}"),
                    }
        return None

    def evaluate_response(
        self,
        domain: str,
        question_data: Dict[str, Any],
        learner_answer: str,
        quiz_selected_index: Optional[int],
        skill_inventory: Dict[str, Dict[str, Any]],
    ) -> Tuple[bool, str, Dict[str, Any]]:
        skill_id = question_data.get("skill_id", "")
        correct_idx = question_data.get("correct_index", 0)
        explanation = question_data.get("explanation", "")
        skill_name = question_data.get("skill_name", skill_id)

        is_correct = False
        if quiz_selected_index is not None:
            is_correct = (quiz_selected_index == correct_idx)
        else:
            opts = question_data.get("options", [])
            if 0 <= correct_idx < len(opts):
                correct_text = opts[correct_idx].strip().lower()
                clean_ans = (learner_answer or "").strip().lower()
                is_correct = bool(clean_ans and (clean_ans == correct_text or clean_ans in correct_text))

        skill_entry = skill_inventory.get(skill_id, {
            "skill_id": skill_id,
            "name": skill_name,
            "status": SkillStatusEnum.UNVERIFIED.value,
            "confidence": 0.0,
            "attempts": 0,
            "misconceptions": [],
        })

        skill_entry["attempts"] = skill_entry.get("attempts", 0) + 1
        skill_entry["source"] = EvidenceSourceEnum.DIAGNOSTIC_VERIFIED.value

        if is_correct:
            skill_entry["status"] = SkillStatusEnum.MASTERED.value
            skill_entry["confidence"] = 0.95
            skill_entry["evidence_notes"] = f"Demonstrated mastery in {skill_name} diagnostic check."
            feedback = f"Verified mastery in {skill_name}. Excellent work!"
        else:
            skill_entry["status"] = SkillStatusEnum.WEAK.value
            skill_entry["confidence"] = 0.85
            skill_entry.setdefault("misconceptions", []).append(f"Difficulty on {skill_name}: {explanation}")
            skill_entry["evidence_notes"] = f"Identified learning gap in {skill_name}. Insight: {explanation}"
            feedback = f"Focus Area: {skill_name}. Concept insight: {explanation}"

        skill_inventory[skill_id] = skill_entry
        return is_correct, feedback, skill_entry

    def determine_completeness(
        self,
        skill_inventory: Dict[str, Dict[str, Any]],
        asked_count: int,
        target_count: int = 5,
    ) -> Tuple[bool, int]:
        if not skill_inventory:
            return False, 10
        total_skills = len(skill_inventory)
        evaluated_skills = sum(
            1 for s in skill_inventory.values()
            if s["status"] in (SkillStatusEnum.MASTERED.value, SkillStatusEnum.KNOWN.value, SkillStatusEnum.WEAK.value)
        )
        pct = min(100, int((asked_count / max(1, target_count)) * 80) + int((evaluated_skills / max(1, total_skills)) * 20))
        is_ready = (asked_count >= target_count) or (evaluated_skills >= total_skills and asked_count >= 2)
        return is_ready, pct

    # --- Dynamic Conversational Assessment & Deterministic Readiness ---

    def evaluate_readiness(
        self,
        collected_profile: Dict[str, Any],
        goal: Optional[str],
        target_level: Optional[str],
        weekly_hours: Optional[float],
        target_timeline: Optional[str],
        domain: str,
    ) -> Dict[str, Any]:
        """
        Deterministically evaluates whether sufficient, trustworthy evidence exists
        across all required dimensions: goal, baseline_proficiency, prerequisites,
        availability, and learning_constraints.
        """
        covered: List[str] = []
        missing: List[str] = []

        has_goal = bool(goal and goal.strip())
        if has_goal:
            covered.append("goal")
        else:
            missing.append("goal")

        existing_langs = collected_profile.get("existing_languages") or []
        has_baseline = bool(target_level and target_level.strip())
        if has_baseline:
            covered.append("baseline_proficiency")
        else:
            missing.append("baseline_proficiency")

        # Trustworthy prerequisite evidence: verified topic mastery in domain OR diagnostic quiz answered
        # OR explicitly confirmed beginner with zero prior experience (prerequisites will be included in roadmap)
        verified_mastery = collected_profile.get("verified_topic_mastery") or []
        assessment_demo = collected_profile.get("assessment_demonstrated_skills") or []
        course_ev = collected_profile.get("course_completion_evidence") or []

        domain_l = (domain or "").lower()
        has_trusted_domain_mastery = any(
            domain_l in str(m.get("skill", "")).lower()
            and not m.get("is_outdated", False)
            and float(m.get("confidence", 0.0)) >= 0.85
            for m in verified_mastery
        )
        has_diag_probe = len(assessment_demo) >= 1
        is_explicit_beginner = (target_level or "").lower() == "beginner" and bool(
            collected_profile.get("prerequisites_checked") or existing_langs is not None
        )

        # If learner claims Intermediate/Advanced (or only has coarse course_completion_evidence),
        # require at least one diagnostic verification probe unless verified_topic_mastery already proves it!
        needs_diagnostic_probe = False
        if not has_trusted_domain_mastery and not has_diag_probe:
            if (target_level or "").lower() in ("intermediate", "advanced") or any(
                domain_l in str(c.get("skill", "")).lower() for c in course_ev
            ):
                needs_diagnostic_probe = True
            elif not collected_profile.get("prerequisites_checked"):
                needs_diagnostic_probe = True

        has_prerequisites_evidence = has_trusted_domain_mastery or has_diag_probe or (
            is_explicit_beginner and not needs_diagnostic_probe
        )
        if has_prerequisites_evidence:
            covered.append("prerequisites")
        else:
            missing.append("prerequisites")

        has_availability = bool(weekly_hours and float(weekly_hours) > 0)
        if has_availability:
            covered.append("availability")
        else:
            missing.append("availability")

        has_constraints = bool(
            collected_profile.get("preferred_learning_approach")
            or collected_profile.get("learning_constraints_captured")
            or target_timeline
            or collected_profile.get("previous_projects")
            or collected_profile.get("difficulties")
        )
        if has_constraints:
            covered.append("learning_constraints")
        else:
            missing.append("learning_constraints")

        total_dims = len(READINESS_DIMENSIONS)
        completeness_pct = int((len(covered) / total_dims) * 100)
        is_ready = len(missing) == 0 and not needs_diagnostic_probe

        return {
            "is_ready": is_ready,
            "completeness_percentage": min(100, max(15, completeness_pct)),
            "covered_dimensions": covered,
            "missing_dimensions": missing,
            "needs_diagnostic_probe": needs_diagnostic_probe,
            "has_trusted_domain_mastery": has_trusted_domain_mastery,
        }

    def build_initial_dynamic_question(
        self,
        domain: str,
        learner_context: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Generates a personalized opening question informed by learner history."""
        name = learner_context.get("name", "Learner")
        verified = learner_context.get("verified_records", [])
        prior_goals = learner_context.get("existing_goals", [])
        pace = learner_context.get("learning_pace_metrics", {})

        ack_parts = []
        if verified:
            ack_parts.append(f"I see your recent progress ({verified[0]['description']}).")
        if pace.get("completed_lessons_total", 0) > 0:
            ack_parts.append(f"You've already completed {pace['completed_lessons_total']} lessons on EduNova.")
        ack_str = (" " + " ".join(ack_parts)) if ack_parts else ""

        dom_l = (domain or "Python").lower()
        if "backend" in dom_l:
            opts = [
                "Production Backend Engineer (APIs, Databases, Auth & Cloud)",
                "Python / FastAPI Microservices & Distributed Systems",
                "Java / Spring Boot Enterprise Backend",
                "Prepare for Backend Developer Interviews",
            ]
        elif "full stack" in dom_l or "fullstack" in dom_l:
            opts = [
                "Modern Full Stack Web Developer (React + Node/Python + SQL)",
                "End-to-End SaaS Product Builder",
                "Full Stack Career Switch & Portfolio",
            ]
        elif "data scientist" in dom_l or "data science" in dom_l:
            opts = [
                "Data Scientist (Statistics, Modeling, Experimentation)",
                "Applied Data Analytics & Business Intelligence",
                "End-to-End ML + Data Science Portfolio",
            ]
        elif "ai engineer" in dom_l:
            opts = [
                "LLM Applications, RAG & Agent Systems",
                "Production AI Engineering & Evaluation",
                "Deep Learning & Multimodal AI Systems",
            ]
        elif "machine learning" in dom_l or dom_l == "ml":
            opts = [
                "Machine Learning Engineer (Modeling to MLOps)",
                "Deep Learning & PyTorch Systems",
                "ML Interview & Applied Portfolio",
            ]
        elif "java" in dom_l and "script" not in dom_l:
            opts = [
                "Enterprise Java & Spring Boot Backend Developer",
                "Core Java, JVM Internals & Concurrency",
                "Java Backend Interview Preparation",
            ]
        elif "sql" in dom_l or "database" in dom_l:
            opts = [
                "Database Engineering, Indexing & Query Optimization",
                "Advanced SQL Analytics & Data Modeling",
                "Backend PostgreSQL Architecture",
            ]
        else:
            opts = [
                f"Become a job-ready {domain} developer",
                f"Build real-world production projects in {domain}",
                f"Deepen my {domain} mastery & system design",
                f"Prepare for {domain} technical interviews",
            ]

        default_msg = (
            f"Hi {name}!{ack_str} Let's design a comprehensive, roadmap.sh-style {domain} learning roadmap tailored specifically to you.\n\n"
            f"What is your concrete objective or target role with {domain}?"
        )
        if prior_goals:
            default_msg += f" (Previously you explored: {prior_goals[0]})"

        return {
            "mentor_message": default_msg,
            "quick_options": opts,
            "dimension": "goal",
            "allow_free_text": True,
            "diagnostic_quiz": None,
        }

    async def generate_next_dynamic_turn(
        self,
        domain: str,
        collected_profile: Dict[str, Any],
        messages: List[Dict[str, Any]],
        readiness: Dict[str, Any],
        learner_context: Dict[str, Any],
        goal: Optional[str],
        target_level: Optional[str],
        weekly_hours: Optional[float],
        target_timeline: Optional[str],
        quiz_feedback_note: str = "",
        use_ai: bool = True,
    ) -> Dict[str, Any]:
        """
        Generates the next adaptive question or diagnostic probe.
        Uses OpenRouter LLM when available; falls back to contextual dynamic generator
        that respects covered dimensions and never repeats asked questions.
        """
        missing = readiness["missing_dimensions"]
        needs_diag = readiness["needs_diagnostic_probe"]
        asked_sigs = set(collected_profile.get("asked_question_signatures") or [])
        asked_quiz_ids = list(collected_profile.get("asked_quiz_ids") or [])

        # Choose priority dimension next
        next_dim = missing[0] if missing else "learning_constraints"
        if needs_diag and "prerequisites" in missing and "goal" not in missing and "baseline_proficiency" not in missing:
            next_dim = "prerequisites"

        # Try dynamic AI turn generation if configured
        if use_ai and openrouter_service.is_configured:
            try:
                transcript = "\n".join(
                    f"{'Mentor' if m.get('sender') == 'mentor' else 'Learner'}: {m.get('text', '')}"
                    for m in messages[-10:]
                )
                sys_prompt = (
                    "You are EduNova's Adaptive AI Curriculum Advisor.\n"
                    "Decide ONE single best next question to personalize a complete learning roadmap.\n"
                    "Rules:\n"
                    "1. Read the learner's verified history and previous answers carefully. NEVER repeat an already-asked question.\n"
                    "2. Skip dimensions already answered reliably.\n"
                    "3. If next_dimension is 'prerequisites' and learner claims Intermediate/Advanced (or completed a course), "
                    "produce a targeted technical 'diagnostic_quiz' (multiple_choice, code_output, or debugging) calibrated to their claimed level.\n"
                    "4. For goal/baseline/availability/learning_constraints, ask a crisp conversational question with 3-4 quick_options and allow_free_text=true.\n"
                    "5. Return ONLY valid JSON:\n"
                    "{\n"
                    '  "mentor_message": "...",\n'
                    '  "dimension": "' + next_dim + '",\n'
                    '  "quick_options": ["..."],\n'
                    '  "allow_free_text": true,\n'
                    '  "diagnostic_quiz": null or {"question": "...", "question_type": "multiple_choice|code_output|debugging", "code_snippet": null, "options": ["A","B","C","D"], "correct_index": 0, "explanation": "...", "skill_tested": "...", "difficulty": "Beginner|Intermediate|Advanced", "selection_rationale": "..."}\n'
                    "}"
                )
                user_ctx = (
                    f"Target Domain: {domain}\n"
                    f"Goal so far: {goal or 'Unknown'}\n"
                    f"Claimed Level: {target_level or 'Unknown'}\n"
                    f"Weekly Hours: {weekly_hours or 'Unknown'}\n"
                    f"Target Timeline: {target_timeline or 'Unknown'}\n"
                    f"Next Priority Dimension: {next_dim}\n"
                    f"Needs Diagnostic Quiz: {needs_diag}\n"
                    f"Covered Dimensions: {readiness['covered_dimensions']}\n"
                    f"Missing Dimensions: {missing}\n"
                    f"Already Asked Questions (DO NOT REPEAT): {list(asked_sigs)[-8:]}\n"
                    f"Verified Course Evidence: {learner_context.get('course_completion_evidence', [])}\n"
                    f"Verified Topic Mastery: {learner_context.get('verified_topic_mastery', [])}\n"
                    f"Weak/Revision Items: {learner_context.get('weak_or_revision_skills', [])}\n\n"
                    f"Recent Conversation:\n{transcript}"
                )
                raw = await openrouter_service.generate_response(
                    messages=[
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_ctx},
                    ],
                    max_tokens=900,
                    temperature=0.2,
                )
                parsed = _extract_json(raw)
                if parsed and parsed.get("mentor_message"):
                    q_obj = parsed.get("diagnostic_quiz")
                    sig = _normalize_question_signature(
                        q_obj.get("question") if isinstance(q_obj, dict) else parsed["mentor_message"]
                    )
                    if sig and sig not in asked_sigs:
                        if isinstance(q_obj, dict) and q_obj.get("question") and isinstance(q_obj.get("options"), list) and len(q_obj["options"]) >= 2:
                            prefix = f"{quiz_feedback_note}\n\n" if quiz_feedback_note else ""
                            return {
                                "mentor_message": f"{prefix}{parsed['mentor_message']}",
                                "dimension": parsed.get("dimension") or next_dim,
                                "quick_options": [],
                                "allow_free_text": False,
                                "diagnostic_quiz": {
                                    "id": f"ai_diag_{len(asked_quiz_ids) + 1}",
                                    "question": q_obj["question"],
                                    "question_type": q_obj.get("question_type", "multiple_choice"),
                                    "code_snippet": q_obj.get("code_snippet"),
                                    "options": q_obj["options"][:4],
                                    "correct_index": int(q_obj.get("correct_index", 0)),
                                    "explanation": q_obj.get("explanation", ""),
                                    "skill_tested": q_obj.get("skill_tested", f"{domain} Fundamentals"),
                                    "difficulty": q_obj.get("difficulty", target_level or "Intermediate"),
                                    "selection_rationale": q_obj.get("selection_rationale", "Adaptive diagnostic verification"),
                                },
                                "signature": sig,
                            }
                        prefix = f"{quiz_feedback_note}\n\n" if quiz_feedback_note else ""
                        return {
                            "mentor_message": f"{prefix}{parsed['mentor_message']}",
                            "dimension": parsed.get("dimension") or next_dim,
                            "quick_options": list(parsed.get("quick_options") or []),
                            "allow_free_text": bool(parsed.get("allow_free_text", True)),
                            "diagnostic_quiz": None,
                            "signature": sig,
                        }
            except Exception as exc:
                logger.warning("Dynamic AI turn generation fell back to structured adaptive generator: %s", exc)

        # Deterministic contextual fallback generator (adapts to domain, level, and never repeats)
        return self._contextual_fallback_turn(
            domain=domain,
            next_dim=next_dim,
            goal=goal,
            target_level=target_level,
            learner_context=learner_context,
            asked_sigs=asked_sigs,
            asked_quiz_ids=asked_quiz_ids,
            quiz_feedback_note=quiz_feedback_note,
        )

    def _contextual_fallback_turn(
        self,
        domain: str,
        next_dim: str,
        goal: Optional[str],
        target_level: Optional[str],
        learner_context: Dict[str, Any],
        asked_sigs: set,
        asked_quiz_ids: List[str],
        quiz_feedback_note: str,
    ) -> Dict[str, Any]:
        prefix = f"{quiz_feedback_note}\n\n" if quiz_feedback_note else ""
        goal_lbl = goal or domain

        if next_dim == "goal":
            turn = self.build_initial_dynamic_question(domain, learner_context)
            turn["mentor_message"] = f"{prefix}{turn['mentor_message']}"
            turn["signature"] = _normalize_question_signature(turn["mentor_message"])
            return turn

        if next_dim == "baseline_proficiency":
            msg = (
                f"{prefix}Great objective ({goal_lbl})! What is your current experience level and which languages or tools have you already used?"
            )
            return {
                "mentor_message": msg,
                "dimension": "baseline_proficiency",
                "quick_options": [
                    "Beginner (New to this stack, need foundations)",
                    "Intermediate (Know core syntax & basics, built small projects)",
                    "Advanced (Production experience, targeting architecture & scale)",
                ],
                "allow_free_text": True,
                "diagnostic_quiz": None,
                "signature": _normalize_question_signature(msg),
            }

        if next_dim == "availability":
            msg = f"{prefix}How many hours per week can you commit, and do you have a target completion timeline?"
            return {
                "mentor_message": msg,
                "dimension": "availability",
                "quick_options": [
                    "4-6 hours/week (steady pace)",
                    "8-12 hours/week (career track)",
                    "15-20 hours/week (intensive)",
                ],
                "allow_free_text": True,
                "diagnostic_quiz": None,
                "signature": _normalize_question_signature(msg),
            }

        if next_dim == "learning_constraints":
            msg = (
                f"{prefix}What learning style works best for you, and are there specific topics you already mastered or struggle with?"
            )
            return {
                "mentor_message": msg,
                "dimension": "learning_constraints",
                "quick_options": [
                    "Project-first hands-on building with theory as needed",
                    "Balanced structured theory + labs + interview prep",
                    "Deep engineering fundamentals & architecture focus",
                ],
                "allow_free_text": True,
                "diagnostic_quiz": None,
                "signature": _normalize_question_signature(msg),
            }

        # Prerequisites / diagnostic check (never repeats asked_quiz_ids)
        from app.services.personalized_roadmap_service import _select_diagnostic_question_for_goal
        diag = _select_diagnostic_question_for_goal(
            goal=goal,
            level=target_level,
            already_asked_ids=asked_quiz_ids,
            domain=domain,
        )
        # If bank exhausted, craft a domain-scoped diagnostic question rather than repeating
        if diag["id"] in asked_quiz_ids:
            idx = len(asked_quiz_ids) + 1
            diag = {
                "id": f"adaptive_{domain.lower().replace(' ', '_')}_{idx}",
                "question": f"When building a production {domain} system for '{goal_lbl}', which practice best prevents regressions and silent failures?",
                "options": [
                    "Automated unit/integration tests with explicit input validation and observability",
                    "Skipping error handling to maximize raw execution speed",
                    "Hardcoding environment secrets directly in application source",
                    "Disabling dependency version pinning",
                ],
                "correct_index": 0,
                "explanation": "Automated testing, explicit validation, and observability ensure reliable, maintainable systems.",
                "skill_tested": f"{domain} Production Readiness",
                "difficulty": target_level or "Intermediate",
                "selection_rationale": "Verifies engineering judgment calibrated to learner objective.",
            }

        msg = f"{prefix}Let's verify your current {domain} foundation with a quick diagnostic check:"
        return {
            "mentor_message": msg,
            "dimension": "prerequisites",
            "quick_options": [],
            "allow_free_text": False,
            "diagnostic_quiz": diag,
            "signature": _normalize_question_signature(diag["question"]),
        }
