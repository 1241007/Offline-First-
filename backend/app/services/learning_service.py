"""Learning progress and internal context service (Learning DB only)."""

from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional
import uuid

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.contracts.events import (
    DomainEventEnvelope,
    EventType,
    LearningProgressUpdatedPayload,
)
from app.contracts.internal_learning import (
    CourseDetailInternalResponse,
    CourseLessonInternalDto,
    CourseModuleInternalDto,
    LearnerContextResponse,
    LearnerCurriculumContextResponse,
    LearnerProgressCourseRecord,
    LearnerProgressSummaryResponse,
    LearnerRevisionItemRecord,
)
from app.core.errors import ACCOUNT_DISABLED, AuthException
from app.core.outbox import (
    dispatch_after_commit,
    enqueue_outbox_event,
    has_inbox_event_for_aggregate,
)
from app.middleware.correlation import correlation_id_var
from app.models import (
    CourseModule,
    Lesson,
    UserLessonProgress,
    UserRevisionItem,
)
from app.repositories.course_repository import CourseRepository
from app.repositories.learning_repository import LearningRepository
from app.repositories.profile_repository import ProfileRepository
from app.schemas.learning import LearningCourseResponse
from app.services.profile_service import (
    ensure_learner_account_active,
    normalize_iso_language,
)


class LearningService:
    """Service for learning progress and Learning-owned internal projections."""

    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = LearningRepository(db)
        self.course_repo = CourseRepository(db)
        self.profile_repo = ProfileRepository(db)

    async def get_in_progress_courses(
        self,
        user_id: str,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[LearningCourseResponse]:
        """Get user's in-progress courses with optional pagination."""
        await ensure_learner_account_active(self.db, user_id)
        progress_records = await self.repo.get_user_course_progress(
            user_id=user_id,
            status="in_progress",
            limit=limit,
            offset=offset,
        )

        result = []
        for progress in progress_records:
            course = progress.course
            current_lesson_title = "Start Learning"
            if course.modules:
                for module in course.modules:
                    if module.lessons:
                        for lesson in module.lessons:
                            lesson_progress = await self.repo.get_user_lesson_progress(
                                user_id, lesson.id
                            )
                            if not lesson_progress or not lesson_progress.completed:
                                current_lesson_title = lesson.title
                                break
                        if current_lesson_title != "Start Learning":
                            break

            result.append(
                LearningCourseResponse(
                    id=course.id,
                    name=course.name,
                    lesson=current_lesson_title,
                    progress=progress.completion_percentage / 100.0,
                )
            )

        return result

    async def get_completed_courses(
        self,
        user_id: str,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[LearningCourseResponse]:
        """Get user's completed courses with optional pagination."""
        await ensure_learner_account_active(self.db, user_id)
        progress_records = await self.repo.get_user_course_progress(
            user_id=user_id,
            status="completed",
            limit=limit,
            offset=offset,
        )

        return [
            LearningCourseResponse(
                id=progress.course.id,
                name=progress.course.name,
                lesson="Completed",
                progress=1.0,
            )
            for progress in progress_records
        ]

    async def enroll_in_course(self, user_id: str, course_id: str) -> bool:
        """Enroll user in a course and emit LEARNING_PROGRESS_UPDATED."""
        await ensure_learner_account_active(self.db, user_id)
        course = await self.course_repo.get_course_by_id(course_id)
        if not course:
            return False

        existing = await self.repo.get_user_course_progress_by_course(
            user_id, course.id
        )
        if existing:
            return True

        progress = await self.repo.create_course_enrollment(user_id, course.id)
        cid = correlation_id_var.get() or str(uuid.uuid4())
        envelope = DomainEventEnvelope(
            event_type=EventType.LEARNING_PROGRESS_UPDATED,
            schema_version=1,
            aggregate_id=user_id,
            correlation_id=cid,
            idempotency_key=f"progress-enroll:{user_id}:{course.id}",
            payload=LearningProgressUpdatedPayload(
                user_id=user_id,
                course_id=course.id,
                lesson_id=None,
                completion_percentage=float(progress.completion_percentage or 0.0),
                status=progress.status,
            ),
        )
        outbox_row = await enqueue_outbox_event(self.db, envelope)
        await self.db.commit()
        await dispatch_after_commit(self.db, [outbox_row], monolith_db=self.db)
        return True

    async def complete_lesson(self, user_id: str, lesson_id: str) -> bool:
        """Mark lesson complete, update course progress, and emit LEARNING_PROGRESS_UPDATED."""
        await ensure_learner_account_active(self.db, user_id)
        query = select(Lesson).where(Lesson.id == lesson_id)
        lesson = (await self.db.execute(query)).scalar_one_or_none()
        if not lesson:
            return False

        mod_query = select(CourseModule).where(CourseModule.id == lesson.module_id)
        module = (await self.db.execute(mod_query)).scalar_one_or_none()
        if not module:
            return False

        course_id = module.course_id
        progress = await self.repo.get_user_course_progress_by_course(user_id, course_id)
        if not progress:
            progress = await self.repo.create_course_enrollment(user_id, course_id)

        await self.repo.mark_lesson_complete(user_id, lesson_id)
        await self.repo.update_course_progress(user_id, course_id)
        progress = await self.repo.get_user_course_progress_by_course(user_id, course_id)

        cid = correlation_id_var.get() or str(uuid.uuid4())
        pct = float(progress.completion_percentage if progress else 0.0)
        prog_status = progress.status if progress else "in_progress"
        envelope = DomainEventEnvelope(
            event_type=EventType.LEARNING_PROGRESS_UPDATED,
            schema_version=1,
            aggregate_id=user_id,
            correlation_id=cid,
            idempotency_key=f"progress-lesson:{user_id}:{lesson_id}:{int(round(pct))}",
            payload=LearningProgressUpdatedPayload(
                user_id=user_id,
                course_id=course_id,
                lesson_id=lesson_id,
                completion_percentage=pct,
                status=prog_status,
            ),
        )
        outbox_row = await enqueue_outbox_event(self.db, envelope)
        await self.db.commit()
        await dispatch_after_commit(self.db, [outbox_row], monolith_db=self.db)
        return True

    async def get_curriculum_context(
        self, user_id: str
    ) -> Optional[LearnerCurriculumContextResponse]:
        """Authoritative curriculum gating projection for internal consumers."""
        profile = await self.profile_repo.get_by_user_id(user_id)
        if profile is None:
            if await has_inbox_event_for_aggregate(
                self.db,
                aggregate_id=user_id,
                event_type=EventType.IDENTITY_USER_DELETED.value,
            ):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Learner not found",
                )
            if await has_inbox_event_for_aggregate(
                self.db,
                aggregate_id=user_id,
                event_type=EventType.IDENTITY_USER_DISABLED.value,
            ):
                raise AuthException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    code=ACCOUNT_DISABLED,
                    message="User account is inactive",
                )
            return None

        if getattr(profile, "account_status", "active") != "active":
            raise AuthException(
                status_code=status.HTTP_403_FORBIDDEN,
                code=ACCOUNT_DISABLED,
                message="User account is inactive",
            )

        return LearnerCurriculumContextResponse(
            user_id=profile.user_id,
            context_version=int(getattr(profile, "context_version", 1) or 1),
            education_mode=profile.education_mode,
            board=profile.board,
            class_grade=profile.class_grade,
            subject=profile.subject,
            preferred_language=normalize_iso_language(profile.preferred_language),
            updated_at=profile.updated_at,
        )

    async def get_progress_summary(
        self, user_id: str
    ) -> LearnerProgressSummaryResponse:
        """Authoritative Learning progress summary for internal callers."""
        in_prog = await self.repo.get_user_course_progress(
            user_id=user_id, status="in_progress"
        )
        completed = await self.repo.get_user_course_progress(
            user_id=user_id, status="completed"
        )

        lesson_rows = (
            await self.db.execute(
                select(UserLessonProgress).where(
                    UserLessonProgress.user_id == user_id,
                    UserLessonProgress.completed.is_(True),
                )
            )
        ).scalars().all()
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(days=30)
        recent_count = 0
        for lp in lesson_rows:
            if lp.completion_date:
                ts = (
                    lp.completion_date
                    if lp.completion_date.tzinfo
                    else lp.completion_date.replace(tzinfo=timezone.utc)
                )
                if ts >= cutoff:
                    recent_count += 1

        rev_rows = (
            await self.db.execute(
                select(UserRevisionItem)
                .where(UserRevisionItem.user_id == user_id)
                .options(selectinload(UserRevisionItem.lesson))
            )
        ).scalars().all()

        return LearnerProgressSummaryResponse(
            user_id=user_id,
            completed_courses=[
                LearnerProgressCourseRecord(
                    course_id=c.course_id,
                    course_name=c.course.name if c.course else "Course",
                    status=c.status,
                    completion_percentage=float(c.completion_percentage or 100.0),
                    updated_at=c.updated_at,
                )
                for c in completed
            ],
            in_progress_courses=[
                LearnerProgressCourseRecord(
                    course_id=c.course_id,
                    course_name=c.course.name if c.course else "Course",
                    status=c.status,
                    completion_percentage=float(c.completion_percentage or 0.0),
                    updated_at=c.updated_at,
                )
                for c in in_prog
            ],
            completed_lessons_total=len(lesson_rows),
            completed_lessons_last_30d=recent_count,
            revision_items=[
                LearnerRevisionItemRecord(
                    course_id=r.course_id,
                    lesson_id=r.lesson_id,
                    lesson_title=r.lesson.title if getattr(r, "lesson", None) else f"Revision item ({r.lesson_id})",
                )
                for r in rev_rows
            ],
        )

    async def get_learner_context(
        self, user_id: str, target_domain: str = "Python"
    ) -> LearnerContextResponse:
        """Build Learning-owned LearnerContextResponse without querying Auth/AI/Roadmap tables."""
        profile = await self.profile_repo.get_by_user_id(user_id)
        if profile and getattr(profile, "account_status", "active") != "active":
            raise AuthException(
                status_code=status.HTTP_403_FORBIDDEN,
                code=ACCOUNT_DISABLED,
                message="User account is inactive",
            )

        summary = await self.get_progress_summary(user_id)
        now = datetime.now(timezone.utc)
        stale_cutoff = now - timedelta(days=90)

        course_completion_evidence: List[Dict] = []
        verified_records: List[Dict] = []
        weak_or_revision_skills: List[Dict] = []
        self_reported_skills: List[Dict] = []
        learner_reported: List[Dict] = []

        for c in summary.completed_courses:
            verified_records.append(
                {
                    "type": "completed_course",
                    "course_id": c.course_id,
                    "course_name": c.course_name,
                    "progress_pct": 100,
                    "source": "course_completion",
                    "description": f"Completed course: {c.course_name} (100% progress)",
                }
            )
            upd = c.updated_at
            if upd and not upd.tzinfo:
                upd = upd.replace(tzinfo=timezone.utc)
            course_completion_evidence.append(
                {
                    "skill": c.course_name,
                    "evidence_category": "course_completion",
                    "source": "course_completion",
                    "score": 100.0,
                    "confidence": 0.65,
                    "verified_at": (upd or now).isoformat(),
                    "rationale": f"Completed course '{c.course_name}', indicating foundational familiarity pending topic-level verification.",
                    "is_outdated": bool(upd and upd < stale_cutoff),
                }
            )

        for ip in summary.in_progress_courses:
            verified_records.append(
                {
                    "type": "in_progress_course",
                    "course_id": ip.course_id,
                    "course_name": ip.course_name,
                    "progress_pct": int(ip.completion_percentage),
                    "source": "verified_record",
                    "description": f"In-progress course: {ip.course_name} ({int(ip.completion_percentage)}% complete)",
                }
            )

        if summary.completed_lessons_total:
            verified_records.append(
                {
                    "type": "completed_lessons",
                    "count": summary.completed_lessons_total,
                    "source": "verified_record",
                    "description": f"Completed {summary.completed_lessons_total} individual lesson(s)",
                }
            )

        for rev in summary.revision_items:
            weak_or_revision_skills.append(
                {
                    "skill": rev.lesson_title,
                    "lesson_id": rev.lesson_id,
                    "course_id": rev.course_id,
                    "reason": "Flagged in user revision queue",
                }
            )

        if profile and profile.level:
            learner_reported.append(
                {
                    "field": "stated_level",
                    "value": profile.level,
                    "source": "learner_reported",
                }
            )
            self_reported_skills.append(
                {
                    "skill": f"{target_domain} ({profile.level} self-reported)",
                    "evidence_category": "self_reported",
                    "source": "learner_reported",
                    "score": None,
                    "confidence": 0.45,
                    "verified_at": None,
                    "rationale": f"User profile states general level '{profile.level}'.",
                    "is_outdated": False,
                }
            )
        if profile and profile.interests:
            learner_reported.append(
                {
                    "field": "interests",
                    "value": profile.interests,
                    "source": "learner_reported",
                }
            )
            for raw_tag in profile.interests.split(","):
                tag = raw_tag.strip()
                if tag:
                    self_reported_skills.append(
                        {
                            "skill": tag,
                            "evidence_category": "self_reported",
                            "source": "learner_reported",
                            "score": None,
                            "confidence": 0.40,
                            "verified_at": None,
                            "rationale": "Listed in learner profile interests.",
                            "is_outdated": False,
                        }
                    )

        return LearnerContextResponse(
            user_id=user_id,
            target_domain=target_domain,
            name=profile.full_name if (profile and profile.full_name) else "Learner",
            education_mode=profile.education_mode if profile else "general",
            board=profile.board if profile else None,
            class_grade=profile.class_grade if profile else None,
            subject=profile.subject if profile else None,
            stated_level=profile.level if (profile and profile.level) else "Beginner",
            interests=profile.interests if (profile and profile.interests) else "",
            preferred_language=normalize_iso_language(
                profile.preferred_language if profile else "en"
            ),
            course_completion_evidence=course_completion_evidence,
            verified_records=verified_records,
            weak_or_revision_skills=weak_or_revision_skills,
            self_reported_skills=self_reported_skills,
            learner_reported=learner_reported,
            completed_lessons_total=summary.completed_lessons_total,
            completed_lessons_last_30d=summary.completed_lessons_last_30d,
        )

    async def get_course_internal_detail(
        self, course_id: str
    ) -> Optional[CourseDetailInternalResponse]:
        """Return course metadata and outline for cross-service Roadmap callers."""
        course = await self.course_repo.get_course_by_id(course_id)
        if not course:
            return None
        sorted_modules = sorted(course.modules, key=lambda m: m.display_order)
        return CourseDetailInternalResponse(
            id=course.id,
            name=course.name,
            slug=course.slug,
            description=course.description,
            category=course.category.name if course.category else "",
            level=course.level,
            duration_hours=course.duration_hours,
            prerequisites=list(course.prerequisites or []),
            modules=[
                CourseModuleInternalDto(
                    id=mod.id,
                    title=mod.title,
                    display_order=mod.display_order,
                    lessons=[
                        CourseLessonInternalDto(
                            id=les.id,
                            title=les.title,
                            content_type=les.content_type,
                            duration_minutes=les.duration_minutes,
                            display_order=les.display_order,
                        )
                        for les in sorted(mod.lessons, key=lambda l: l.display_order)
                    ],
                )
                for mod in sorted_modules
            ],
        )
