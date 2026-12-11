"""Learner Context Assembler for EduNova Personalized Roadmap"""

from datetime import datetime, timezone, timedelta
from typing import Dict, Any, List, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.models import (
    UserProfile,
    UserCourseProgress,
    UserLessonProgress,
    UserRevisionItem,
    UserMemory,
    Roadmap,
)
from app.repositories.profile_repository import ProfileRepository
from app.repositories.learning_repository import LearningRepository
from app.repositories.memory_repository import MemoryRepository
from app.repositories.course_repository import CourseRepository
from app.schemas.personalized_roadmap import (
    EvidenceSourceEnum,
    EvidenceCategoryEnum,
)


class LearnerContextAssembler:
    """
    Gathers authentic, strictly user-scoped records for the authenticated learner.
    Separates skill evidence into 4 explicit buckets with provenance, scores, and confidence:
      1. self_reported_skills
      2. course_completion_evidence (coarse signal; never assumes mastery of every topic)
      3. assessment_demonstrated_skills
      4. verified_topic_mastery
    """

    def __init__(self, db: AsyncSession):
        self.db = db
        self.profile_repo = ProfileRepository(db)
        self.learning_repo = LearningRepository(db)
        self.memory_repo = MemoryRepository(db)
        self.course_repo = CourseRepository(db)

    async def assemble_context(self, user_id: str, target_domain: str = "Python") -> Dict[str, Any]:
        profile: Optional[UserProfile] = await self.profile_repo.get_by_user_id(user_id)

        in_progress_courses = await self.learning_repo.get_user_course_progress(
            user_id=user_id, status="in_progress"
        )
        completed_courses = await self.learning_repo.get_user_course_progress(
            user_id=user_id, status="completed"
        )
        memories = await self.memory_repo.list_memories(
            user_id=user_id, active_only=True
        )

        # User-scoped completed lessons for activity & pace estimation
        lesson_query = select(UserLessonProgress).where(
            UserLessonProgress.user_id == user_id,
            UserLessonProgress.completed == True,
        )
        lesson_result = await self.db.execute(lesson_query)
        completed_lessons = list(lesson_result.scalars().all())

        # User-scoped revision items (weak concepts needing review)
        rev_query = (
            select(UserRevisionItem)
            .where(UserRevisionItem.user_id == user_id)
            .options(selectinload(UserRevisionItem.lesson))
        )
        rev_result = await self.db.execute(rev_query)
        revision_items = list(rev_result.scalars().all())

        # User-scoped personalized roadmaps (prior topic mastery, quiz scores, weak topics, time spent)
        roadmap_query = select(Roadmap).where(
            Roadmap.user_id == user_id,
            Roadmap.is_system == False,
        )
        roadmap_result = await self.db.execute(roadmap_query)
        user_roadmaps = list(roadmap_result.scalars().all())

        now = datetime.now(timezone.utc)
        stale_cutoff = now - timedelta(days=90)

        self_reported_skills: List[Dict[str, Any]] = []
        course_completion_evidence: List[Dict[str, Any]] = []
        assessment_demonstrated_skills: List[Dict[str, Any]] = []
        verified_topic_mastery: List[Dict[str, Any]] = []
        weak_or_revision_skills: List[Dict[str, Any]] = []
        verified_records: List[Dict[str, Any]] = []
        existing_goals: List[str] = []
        existing_projects: List[str] = []
        total_study_minutes = 0
        prior_weekly_hours: Optional[float] = None

        # 1. Course completion & in-progress evidence (coarse signal, not per-topic mastery)
        for c in completed_courses:
            c_name = c.course.name if c.course else "Course"
            verified_records.append({
                "type": "completed_course",
                "course_id": c.course_id,
                "course_name": c_name,
                "progress_pct": 100,
                "source": EvidenceSourceEnum.COURSE_COMPLETION.value,
                "description": f"Completed course: {c_name} (100% progress)",
            })
            course_completion_evidence.append({
                "skill": c_name,
                "evidence_category": EvidenceCategoryEnum.COURSE_COMPLETION.value,
                "source": EvidenceSourceEnum.COURSE_COMPLETION.value,
                "score": 100.0,
                "confidence": 0.65,
                "verified_at": c.updated_at.isoformat() if c.updated_at else now.isoformat(),
                "rationale": f"Completed course '{c_name}', indicating foundational familiarity pending topic-level verification.",
                "is_outdated": bool(c.updated_at and c.updated_at.replace(tzinfo=timezone.utc) < stale_cutoff),
            })

        for ip in in_progress_courses:
            c_name = ip.course.name if ip.course else "Course"
            pct = int(ip.completion_percentage)
            verified_records.append({
                "type": "in_progress_course",
                "course_id": ip.course_id,
                "course_name": c_name,
                "progress_pct": pct,
                "source": EvidenceSourceEnum.VERIFIED_RECORD.value,
                "description": f"In-progress course: {c_name} ({pct}% complete)",
            })

        if completed_lessons:
            verified_records.append({
                "type": "completed_lessons",
                "count": len(completed_lessons),
                "source": EvidenceSourceEnum.VERIFIED_RECORD.value,
                "description": f"Completed {len(completed_lessons)} individual lesson(s)",
            })

        # 2. Prior personalized roadmap mastery, scores, telemetry & weak areas
        for rm in user_roadmaps:
            if rm.description:
                existing_goals.append(rm.description)
            struct = rm.structure if isinstance(rm.structure, dict) else {}
            if not prior_weekly_hours and struct.get("weeklyHours"):
                try:
                    prior_weekly_hours = float(struct["weeklyHours"])
                except (TypeError, ValueError):
                    pass

            topic_statuses = struct.get("topic_statuses") or {}
            assessment_history = struct.get("topic_assessment_history") or {}
            telemetry = struct.get("topic_telemetry") or {}

            # Build title map from nodes or phases/topics
            title_map: Dict[str, str] = {}
            node_type_map: Dict[str, str] = {}
            for node in (struct.get("nodes") or struct.get("topics") or []):
                if isinstance(node, dict) and node.get("id"):
                    title_map[str(node["id"])] = node.get("title") or str(node["id"])
                    node_type_map[str(node["id"])] = node.get("nodeType") or "topic"
            for ph in (struct.get("phases") or []):
                for t in (ph.get("tasks") or []):
                    tid = str(t.get("topicId") or t.get("id") or "")
                    if tid:
                        title_map.setdefault(tid, t.get("title") or tid)

            for tid, t_status in topic_statuses.items():
                t_title = title_map.get(tid, tid)
                hist_entries = assessment_history.get(tid) or []
                latest_score = hist_entries[-1].get("score_percentage") if hist_entries else None
                verified_ts = hist_entries[-1].get("timestamp") if hist_entries else (
                    rm.updated_at.isoformat() if rm.updated_at else now.isoformat()
                )
                is_outdated = False
                if rm.updated_at:
                    upd = rm.updated_at if rm.updated_at.tzinfo else rm.updated_at.replace(tzinfo=timezone.utc)
                    is_outdated = upd < stale_cutoff

                if t_status in ("MASTERED", "VERIFIED_COMPLETE", "COMPLETED"):
                    if node_type_map.get(tid) == "project":
                        existing_projects.append(t_title)
                    conf = 0.95 if t_status == "MASTERED" else 0.88
                    if is_outdated:
                        conf = max(0.60, conf - 0.20)
                    verified_topic_mastery.append({
                        "skill": t_title,
                        "topic_id": tid,
                        "evidence_category": EvidenceCategoryEnum.VERIFIED_TOPIC_MASTERY.value,
                        "source": EvidenceSourceEnum.VERIFIED_TOPIC_MASTERY.value,
                        "score": float(latest_score) if latest_score is not None else 85.0,
                        "confidence": conf,
                        "verified_at": verified_ts,
                        "rationale": f"Verified via roadmap assessment ({t_status})" + (" [outdated >90d]" if is_outdated else ""),
                        "is_outdated": is_outdated,
                    })
                    verified_records.append({
                        "type": "verified_topic_mastery",
                        "topic_id": tid,
                        "course_name": t_title,
                        "score": latest_score,
                        "source": EvidenceSourceEnum.VERIFIED_TOPIC_MASTERY.value,
                        "description": f"Verified mastery: {t_title}" + (f" ({latest_score}%)" if latest_score is not None else ""),
                    })
                elif t_status == "NEEDS_REVISION":
                    weak_or_revision_skills.append({
                        "skill": t_title,
                        "topic_id": tid,
                        "score": latest_score,
                        "reason": "Topic assessment scored below threshold (NEEDS_REVISION)",
                    })

            for tid, tel in telemetry.items():
                if isinstance(tel, dict):
                    total_study_minutes += int(tel.get("time_spent_minutes") or 0)
                    if (tel.get("mistake_count") or 0) >= 2:
                        weak_or_revision_skills.append({
                            "skill": title_map.get(tid, tid),
                            "topic_id": tid,
                            "score": None,
                            "reason": f"Repeated mistakes recorded ({tel.get('mistake_count')} times)",
                        })

        for rev in revision_items:
            lesson_title = rev.lesson.title if getattr(rev, "lesson", None) else f"Revision item ({rev.lesson_id})"
            weak_or_revision_skills.append({
                "skill": lesson_title,
                "lesson_id": rev.lesson_id,
                "course_id": rev.course_id,
                "reason": "Flagged in user revision queue",
            })

        # 3. Profile & memory (self-reported signals)
        learner_reported: List[Dict[str, Any]] = []
        if profile and profile.level:
            learner_reported.append({
                "field": "stated_level",
                "value": profile.level,
                "source": EvidenceSourceEnum.LEARNER_REPORTED.value,
            })
            self_reported_skills.append({
                "skill": f"{target_domain} ({profile.level} self-reported)",
                "evidence_category": EvidenceCategoryEnum.SELF_REPORTED.value,
                "source": EvidenceSourceEnum.LEARNER_REPORTED.value,
                "score": None,
                "confidence": 0.45,
                "verified_at": None,
                "rationale": f"User profile states general level '{profile.level}'.",
                "is_outdated": False,
            })
        if profile and profile.interests:
            learner_reported.append({
                "field": "interests",
                "value": profile.interests,
                "source": EvidenceSourceEnum.LEARNER_REPORTED.value,
            })
            for raw_tag in profile.interests.split(","):
                tag = raw_tag.strip()
                if tag:
                    self_reported_skills.append({
                        "skill": tag,
                        "evidence_category": EvidenceCategoryEnum.SELF_REPORTED.value,
                        "source": EvidenceSourceEnum.LEARNER_REPORTED.value,
                        "score": None,
                        "confidence": 0.40,
                        "verified_at": None,
                        "rationale": "Listed in learner profile interests.",
                        "is_outdated": False,
                    })

        relevant_memories = [f"{m.category}: {m.content}" for m in memories]
        for m in memories:
            if m.category in ("skill", "project", "certification"):
                self_reported_skills.append({
                    "skill": m.content,
                    "evidence_category": EvidenceCategoryEnum.SELF_REPORTED.value,
                    "source": EvidenceSourceEnum.LEARNER_REPORTED.value,
                    "score": None,
                    "confidence": float(getattr(m, "confidence", 0.5) or 0.5),
                    "verified_at": None,
                    "rationale": f"Stored user memory ({m.category})",
                    "is_outdated": False,
                })

        recent_cutoff = now - timedelta(days=30)
        recent_lessons = sum(
            1 for lp in completed_lessons
            if lp.completion_date and (
                lp.completion_date if lp.completion_date.tzinfo else lp.completion_date.replace(tzinfo=timezone.utc)
            ) >= recent_cutoff
        )

        has_domain_exp = any(
            target_domain.lower() in str(rec.get("course_name", "")).lower()
            for rec in verified_records
        ) or any(
            target_domain.lower() in str(item.get("skill", "")).lower()
            for item in verified_topic_mastery
        )

        return {
            "user_id": user_id,
            "target_domain": target_domain,
            "name": profile.full_name if (profile and profile.full_name) else "Learner",
            "education_mode": profile.education_mode if profile else "general",
            "board": profile.board if profile else None,
            "class_grade": profile.class_grade if profile else None,
            "subject": profile.subject if profile else None,
            "stated_level": profile.level if (profile and profile.level) else "Beginner",
            "interests": profile.interests if (profile and profile.interests) else "",
            "preferred_language": profile.preferred_language if profile else "en",
            "verified_records": verified_records,
            "learner_reported": learner_reported,
            "memories": relevant_memories,
            "has_domain_experience": has_domain_exp,
            # 4 explicit evidence buckets
            "self_reported_skills": self_reported_skills,
            "course_completion_evidence": course_completion_evidence,
            "assessment_demonstrated_skills": assessment_demonstrated_skills,
            "verified_topic_mastery": verified_topic_mastery,
            "weak_or_revision_skills": weak_or_revision_skills,
            "existing_goals": list(dict.fromkeys(existing_goals)),
            "existing_projects": list(dict.fromkeys(existing_projects)),
            "learning_pace_metrics": {
                "completed_lessons_total": len(completed_lessons),
                "completed_lessons_last_30d": recent_lessons,
                "total_study_minutes": total_study_minutes,
                "prior_weekly_hours": prior_weekly_hours,
                "prior_roadmaps_count": len(user_roadmaps),
            },
        }
