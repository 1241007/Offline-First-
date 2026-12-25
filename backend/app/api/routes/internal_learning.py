"""Service-authenticated internal Core Learning APIs (/internal/v1/*)."""

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts.internal_learning import (
    CourseDetailInternalResponse,
    LearnerContextResponse,
    LearnerCurriculumContextResponse,
    LearnerProgressSummaryResponse,
    ProfileProvisioningPendingResponse,
)
from app.core.database import get_learning_db
from app.core.deps import require_internal_service_auth
from app.core.internal_bridges import register_learning_context_provider
from app.services.learning_service import LearningService

router = APIRouter(
    prefix="/internal/v1",
    tags=["internal-learning"],
    dependencies=[Depends(require_internal_service_auth)],
)


@router.get(
    "/learners/{user_id}/context",
    response_model=LearnerContextResponse,
)
async def get_internal_learner_context(
    user_id: str,
    target_domain: str = Query("Python"),
    db: AsyncSession = Depends(get_learning_db),
):
    """Authoritative learner profile + learning progress snapshot for Roadmap."""
    service = LearningService(db)
    return await service.get_learner_context(user_id=user_id, target_domain=target_domain)


@router.get(
    "/learners/{user_id}/curriculum-context",
    response_model=LearnerCurriculumContextResponse,
    responses={202: {"model": ProfileProvisioningPendingResponse}},
)
async def get_internal_learner_curriculum_context(
    user_id: str,
    db: AsyncSession = Depends(get_learning_db),
):
    """Minimal authoritative curriculum gating projection for AI failsafe fallback."""
    service = LearningService(db)
    ctx = await service.get_curriculum_context(user_id=user_id)
    if ctx is None:
        pending = ProfileProvisioningPendingResponse(retry_after_seconds=1)
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=pending.model_dump(by_alias=True),
            headers={"Retry-After": "1"},
        )
    return ctx


@router.get(
    "/learners/{user_id}/progress",
    response_model=LearnerProgressSummaryResponse,
)
async def get_internal_learner_progress(
    user_id: str,
    db: AsyncSession = Depends(get_learning_db),
):
    """Authoritative learner course/lesson progress and revision queue."""
    service = LearningService(db)
    return await service.get_progress_summary(user_id=user_id)


@router.get(
    "/courses/{course_id}",
    response_model=CourseDetailInternalResponse,
)
async def get_internal_course_detail(
    course_id: str,
    db: AsyncSession = Depends(get_learning_db),
):
    """Course metadata and syllabus outline for cross-service course references."""
    service = LearningService(db)
    course = await service.get_course_internal_detail(course_id)
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")
    return course


async def _bridge_learning_context(
    db: AsyncSession,
    *,
    user_id: str,
    target_domain: str = "Python",
) -> LearnerContextResponse:
    return await LearningService(db).get_learner_context(
        user_id=user_id,
        target_domain=target_domain,
    )


register_learning_context_provider(_bridge_learning_context)
