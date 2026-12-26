"""Roadmap API routes for System and Personalized Roadmaps"""

from typing import List, Optional
from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.cache_control import (
    PRIVATE_NO_STORE_CACHE_CONTROL,
    PUBLIC_CATALOG_CACHE_CONTROL,
)
from app.core.database import get_roadmap_db
from app.core.deps import get_current_user_id
from app.services.roadmap_event_consumer import handle_roadmap_event  # noqa: F401
from app.services.roadmap_service import RoadmapService
from app.services.personalized_roadmap_service import PersonalizedRoadmapService
from app.schemas.roadmap import (
    RoadmapListResponse,
    RoadmapDetailResponse,
    SavedRoadmapActionResponse,
    SavedRoadmapResponse,
    StaticCatalogResponse,
    StaticRoadmapTrackResponse,
)
from app.schemas.personalized_roadmap import (
    AssessmentSessionResponse,
    SubmitAssessmentAnswerRequest,
    ProfileCorrectionRequest,
    EditAssessmentAnswerRequest,
    GenerateRoadmapRequest,
    GenerationJobResponse,
    PersonalizedRoadmapDetailResponse,
    SavePersonalizedRoadmapRequest,
    RoadmapMilestonesSyncRequest,
    RoadmapMilestonesSyncResponse,
    RenamePersonalizedRoadmapRequest,
    StartAssessmentRequest,
    ValidateSubjectRequest,
    ValidateSubjectResponse,
    TopicLearningContentResponse,
    CompleteTopicRequest,
    CompleteTopicResponse,
    SubmitTopicAssessmentRequest,
    SubmitTopicAssessmentResponse,
    ReviewTopicResponse,
    TopicProgressUpdateRequest,
    RoadmapRecommendationsResponse,
)

router = APIRouter(prefix="/api/v1", tags=["roadmaps"])


# --- System Roadmaps ---

@router.get("/roadmaps", response_model=List[RoadmapListResponse])
async def get_roadmaps(
    response: Response,
    category: Optional[str] = Query(None, description="Filter by category"),
    limit: Optional[int] = Query(None, ge=1, le=100, description="Page limit"),
    offset: int = Query(0, ge=0, description="Page offset"),
    db: AsyncSession = Depends(get_roadmap_db)
):
    """
    Get system roadmaps with optional category filter and pagination.
    """
    service = RoadmapService(db)
    roadmaps = await service.get_all_roadmaps(category=category, limit=limit, offset=offset)
    response.headers["Cache-Control"] = PUBLIC_CATALOG_CACHE_CONTROL
    return roadmaps


@router.get("/roadmaps/categories", response_model=List[str])
async def get_roadmap_categories(
    response: Response,
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Get all roadmap categories.
    """
    service = RoadmapService(db)
    categories = await service.get_categories()
    response.headers["Cache-Control"] = PUBLIC_CATALOG_CACHE_CONTROL
    return categories


@router.get("/roadmaps/static-catalog", response_model=StaticCatalogResponse)
async def get_static_roadmap_catalog(
    response: Response,
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Get curated static roadmap catalog (Role-based, Skill-based, Lesson Packs, Learning Paths, Projects).
    """
    service = RoadmapService(db)
    catalog = await service.get_static_catalog()
    response.headers["Cache-Control"] = PUBLIC_CATALOG_CACHE_CONTROL
    return catalog


@router.get("/roadmaps/static/{slug}", response_model=StaticRoadmapTrackResponse)
async def get_static_roadmap_track(
    slug: str,
    response: Response,
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Get full curated static roadmap content for a visual/study track slug.
    """
    service = RoadmapService(db)
    track = await service.get_static_track(slug)
    response.headers["Cache-Control"] = PUBLIC_CATALOG_CACHE_CONTROL
    return track


# --- Personalized Roadmap Assessment & Generation ---

@router.post(
    "/roadmaps/personalized/start",
    response_model=AssessmentSessionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def start_personalized_assessment(
    payload: Optional[StartAssessmentRequest] = None,
    domain: Optional[str] = Query(None),
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Start a stateful personalized roadmap assessment session for the authenticated user.
    Gathers authentic user context and returns the mentor's greeting and first question.
    """
    target_domain = (payload.domain if payload and payload.domain else domain) or "Python"
    service = PersonalizedRoadmapService(db)
    return await service.start_assessment_session(
        user_id=current_user_id,
        domain=target_domain,
        app_mode=payload.app_mode if payload else None,
        education_mode=payload.education_mode if payload else None,
        board=payload.board if payload else None,
        class_grade=payload.class_grade if payload else None,
        subject=payload.subject if payload else None,
        goal=payload.goal if payload else None,
        level=payload.level if payload else None,
        weekly_hours=payload.weekly_hours if payload else None,
    )


@router.get(
    "/roadmaps/personalized/active",
    response_model=Optional[AssessmentSessionResponse],
)
async def get_active_assessment_session(
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Retrieve user's active in-progress assessment session if one exists for resumption.
    """
    service = PersonalizedRoadmapService(db)
    return await service.get_active_session(user_id=current_user_id)


@router.get(
    "/roadmaps/personalized/session/{session_id}",
    response_model=AssessmentSessionResponse,
)
async def get_assessment_session_by_id(
    session_id: str,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Get assessment session state and history by ID.
    """
    service = PersonalizedRoadmapService(db)
    session_resp = await service.get_session_by_id(session_id=session_id, user_id=current_user_id)
    if not session_resp:
        raise HTTPException(status_code=404, detail="Assessment session not found")
    return session_resp


@router.post(
    "/roadmaps/personalized/session/{session_id}/message",
    response_model=AssessmentSessionResponse,
)
async def submit_assessment_answer(
    session_id: str,
    payload: SubmitAssessmentAnswerRequest,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Submit learner response or quiz choice to the AI advisor.
    Updates skill gaps, scores quizzes securely on server, and asks the next question.
    """
    service = PersonalizedRoadmapService(db)
    try:
        return await service.process_learner_response(
            user_id=current_user_id,
            session_id=session_id,
            answer=payload.answer,
            quiz_selected_index=payload.quiz_selected_index,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post(
    "/roadmaps/personalized/session/{session_id}/correct-field",
    response_model=AssessmentSessionResponse,
)
async def correct_profile_field(
    session_id: str,
    payload: ProfileCorrectionRequest,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    In-place edit of learner profile fields during Stage E review without resetting assessment.
    """
    service = PersonalizedRoadmapService(db)
    try:
        return await service.correct_profile_field(
            user_id=current_user_id,
            session_id=session_id,
            field=payload.field,
            value=payload.value,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post(
    "/roadmaps/personalized/session/{session_id}/edit-answer",
    response_model=AssessmentSessionResponse,
)
async def edit_assessment_answer(
    session_id: str,
    payload: EditAssessmentAnswerRequest,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """Edit a previously submitted assessment answer and re-evaluate readiness."""
    service = PersonalizedRoadmapService(db)
    try:
        return await service.edit_assessment_answer(
            user_id=current_user_id,
            session_id=session_id,
            new_answer=payload.new_answer,
            turn_index=payload.turn_index,
            dimension=payload.dimension,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post(
    "/roadmaps/personalized/session/{session_id}/generate",
    response_model=GenerationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def generate_personalized_roadmap(
    session_id: str,
    payload: Optional[GenerateRoadmapRequest] = Body(default=None),
    idempotency_key_header: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Idempotently enqueue or retrieve a durable personalized roadmap generation job.
    """
    service = PersonalizedRoadmapService(db)
    eff_key = (
        (payload.idempotency_key if payload and payload.idempotency_key else None)
        or idempotency_key_header
    )
    force_retry = bool(payload.force_retry) if payload else False
    try:
        return await service.enqueue_generation_job(
            user_id=current_user_id,
            session_id=session_id,
            idempotency_key=eff_key,
            force_retry=force_retry,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get(
    "/roadmaps/personalized/jobs/{job_id}",
    response_model=GenerationJobResponse,
)
async def get_personalized_generation_job(
    job_id: str,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """Poll durable generation job status, stage, progress, and result."""
    service = PersonalizedRoadmapService(db)
    job = await service.get_generation_job(user_id=current_user_id, job_id=job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Generation job not found")
    return job


@router.get(
    "/roadmaps/personalized/session/{session_id}/job",
    response_model=GenerationJobResponse,
)
async def get_session_generation_job(
    session_id: str,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """Retrieve latest generation job for an assessment session (resumable polling)."""
    service = PersonalizedRoadmapService(db)
    job = await service.get_session_generation_job(user_id=current_user_id, session_id=session_id)
    if not job:
        raise HTTPException(status_code=404, detail="No generation job found for session")
    return job


@router.post(
    "/roadmaps/personalized/jobs/{job_id}/retry",
    response_model=GenerationJobResponse,
)
async def retry_personalized_generation_job(
    job_id: str,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """Retry a failed or interrupted generation job from its last committed checkpoint."""
    service = PersonalizedRoadmapService(db)
    try:
        return await service.retry_generation_job(user_id=current_user_id, job_id=job_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post(
    "/roadmaps/personalized/save",
    response_model=PersonalizedRoadmapDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
@router.post(
    "/roadmaps/personalized",
    response_model=PersonalizedRoadmapDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
async def save_personalized_roadmap(
    payload: SavePersonalizedRoadmapRequest,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Save or synchronize a locally created or generated personalized roadmap to the cloud.
    Ensures authenticated-user ownership, idempotency, and server-side authorization.
    """
    service = PersonalizedRoadmapService(db)
    return await service.save_or_sync_personalized_roadmap(
        user_id=current_user_id, payload=payload
    )


@router.get(
    "/roadmaps/personalized/my-roadmaps",
    response_model=List[PersonalizedRoadmapDetailResponse],
)
async def get_my_personalized_roadmaps(
    limit: Optional[int] = Query(None, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    List all personalized roadmaps created by the authenticated user.
    """
    service = PersonalizedRoadmapService(db)
    return await service.get_user_personalized_roadmaps(
        user_id=current_user_id, limit=limit, offset=offset
    )


@router.get(
    "/roadmaps/personalized/{roadmap_id}",
    response_model=PersonalizedRoadmapDetailResponse,
)
async def get_personalized_roadmap_detail(
    roadmap_id: str,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Retrieve full personalized roadmap detail with phases, milestones, weekly schedule, and assessment summary.
    """
    service = PersonalizedRoadmapService(db)
    roadmap = await service.get_personalized_roadmap_detail(
        roadmap_id=roadmap_id, user_id=current_user_id
    )
    if not roadmap:
        raise HTTPException(status_code=404, detail="Personalized roadmap not found")
    return roadmap


@router.get(
    "/roadmaps/personalized/{roadmap_id}/milestones",
    response_model=RoadmapMilestonesSyncResponse,
)
async def get_roadmap_milestones(
    roadmap_id: str,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Retrieve current completed milestones for a personalized roadmap.
    """
    service = PersonalizedRoadmapService(db)
    completed = await service.get_roadmap_milestones(
        roadmap_id=roadmap_id, user_id=current_user_id
    )
    return RoadmapMilestonesSyncResponse(
        roadmapId=roadmap_id,
        completedMilestones=completed,
    )


@router.put(
    "/roadmaps/personalized/{roadmap_id}/milestones",
    response_model=RoadmapMilestonesSyncResponse,
)
async def sync_roadmap_milestones(
    roadmap_id: str,
    payload: RoadmapMilestonesSyncRequest,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Update or merge completed milestones for a personalized roadmap.
    Supports atomic single milestone toggle or batch list synchronization.
    """
    service = PersonalizedRoadmapService(db)
    try:
        updated = await service.sync_roadmap_milestones(
            roadmap_id=roadmap_id,
            user_id=current_user_id,
            milestone_key=payload.milestone_key,
            is_completed=payload.is_completed,
            completed_milestones=payload.completed_milestones,
        )
        return RoadmapMilestonesSyncResponse(
            roadmapId=roadmap_id,
            completedMilestones=updated,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.delete(
    "/roadmaps/personalized/{roadmap_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_personalized_roadmap(
    roadmap_id: str,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Delete a user's personalized roadmap.
    """
    service = PersonalizedRoadmapService(db)
    success = await service.delete_personalized_roadmap(
        roadmap_id=roadmap_id, user_id=current_user_id
    )
    if not success:
        raise HTTPException(status_code=404, detail="Personalized roadmap not found or unauthorized")
    return None


@router.patch(
    "/roadmaps/personalized/{roadmap_id}/rename",
    response_model=PersonalizedRoadmapDetailResponse,
)
async def rename_personalized_roadmap(
    roadmap_id: str,
    payload: RenamePersonalizedRoadmapRequest,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Rename a user's personalized roadmap.
    """
    service = PersonalizedRoadmapService(db)
    updated = await service.rename_personalized_roadmap(
        roadmap_id=roadmap_id, user_id=current_user_id, new_title=payload.title
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Personalized roadmap not found or unauthorized")
    return updated

@router.post(
    "/roadmaps/personalized/validate-subject",
    response_model=ValidateSubjectResponse,
)
async def validate_personalized_subject(
    payload: ValidateSubjectRequest,
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Validate and standardize user-entered course/domain before assessment.
    """
    service = PersonalizedRoadmapService(db)
    return service.validate_subject(payload.subject)


@router.get(
    "/roadmaps/personalized/{roadmap_id}/topics/{topic_id}/content",
    response_model=TopicLearningContentResponse,
)
async def get_topic_learning_content(
    roadmap_id: str,
    topic_id: str,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Get rich structured learning content, objectives, code examples, common mistakes, and quiz for a topic.
    """
    service = PersonalizedRoadmapService(db)
    content = await service.get_topic_learning_content(
        roadmap_id=roadmap_id, topic_id=topic_id, user_id=current_user_id
    )
    if not content:
        raise HTTPException(status_code=404, detail="Topic learning content not found")
    return content


@router.post(
    "/roadmaps/personalized/{roadmap_id}/topics/{topic_id}/complete",
    response_model=CompleteTopicResponse,
)
async def complete_topic(
    roadmap_id: str,
    topic_id: str,
    payload: CompleteTopicRequest,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Mark a topic complete, unlock downstream dependencies, and update progress percentage.
    """
    service = PersonalizedRoadmapService(db)
    try:
        return await service.complete_topic(
            roadmap_id=roadmap_id,
            topic_id=topic_id,
            user_id=current_user_id,
            quiz_passed=payload.quiz_passed,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post(
    "/roadmaps/personalized/{roadmap_id}/topics/{topic_id}/review",
    response_model=ReviewTopicResponse,
)
async def review_topic(
    roadmap_id: str,
    topic_id: str,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Record that learner reviewed study material, updating topic status to REVIEWED without bypassing assessment.
    """
    service = PersonalizedRoadmapService(db)
    try:
        return await service.review_topic(
            roadmap_id=roadmap_id,
            topic_id=topic_id,
            user_id=current_user_id,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post(
    "/roadmaps/personalized/{roadmap_id}/topics/{topic_id}/submit-assessment",
    response_model=SubmitTopicAssessmentResponse,
)
async def submit_topic_assessment(
    roadmap_id: str,
    topic_id: str,
    payload: SubmitTopicAssessmentRequest,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Evaluate topic assessment answers, determine verified completion or mastery, unlock downstream dependencies, and recalculate progress.
    """
    service = PersonalizedRoadmapService(db)
    try:
        return await service.submit_topic_assessment(
            roadmap_id=roadmap_id,
            topic_id=topic_id,
            user_id=current_user_id,
            answers=payload.answers,
            hints_used=payload.hints_used,
            solution_revealed=payload.solution_revealed,
            time_spent_minutes=payload.time_spent_minutes,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post(
    "/roadmaps/personalized/{roadmap_id}/topics/{topic_id}/progress",
    response_model=RoadmapRecommendationsResponse,
)
async def update_topic_progress(
    roadmap_id: str,
    topic_id: str,
    payload: TopicProgressUpdateRequest,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """Track study time, repeated mistakes, and topic progress; returns updated recommendations."""
    service = PersonalizedRoadmapService(db)
    try:
        return await service.update_topic_progress(
            roadmap_id=roadmap_id,
            topic_id=topic_id,
            user_id=current_user_id,
            status=payload.status,
            time_spent_minutes=payload.time_spent_minutes,
            mistake_note=payload.mistake_note,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get(
    "/roadmaps/personalized/{roadmap_id}/recommendations",
    response_model=RoadmapRecommendationsResponse,
)
async def get_roadmap_recommendations(
    roadmap_id: str,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """Retrieve progress-driven next topics, revision suggestions, and pace feedback."""
    service = PersonalizedRoadmapService(db)
    try:
        return await service.get_roadmap_recommendations(
            roadmap_id=roadmap_id, user_id=current_user_id
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))



# --- Saved Roadmaps ---

@router.get("/roadmaps/saved", response_model=List[SavedRoadmapResponse])
async def get_saved_roadmaps(
    response: Response,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    List all saved roadmaps for the authenticated user.
    """
    service = RoadmapService(db)
    saved = await service.get_saved_roadmaps(user_id=current_user_id)
    response.headers["Cache-Control"] = PRIVATE_NO_STORE_CACHE_CONTROL
    return saved


@router.post("/roadmaps/{roadmap_id}/save", response_model=SavedRoadmapResponse)
async def save_roadmap(
    roadmap_id: str,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Save a roadmap for offline access (idempotent).
    Enforces authorization for personalized roadmaps.
    """
    service = RoadmapService(db)
    return await service.save_roadmap(user_id=current_user_id, roadmap_id=roadmap_id)


@router.delete("/roadmaps/{roadmap_id}/save", response_model=SavedRoadmapActionResponse)
async def unsave_roadmap(
    roadmap_id: str,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_roadmap_db),
):
    """
    Unsave a roadmap for the authenticated user (idempotent).
    """
    service = RoadmapService(db)
    return await service.unsave_roadmap(user_id=current_user_id, roadmap_id=roadmap_id)


# --- General Roadmap Detail (System & User) ---

@router.get("/roadmaps/{roadmap_id}", response_model=RoadmapDetailResponse)
async def get_roadmap_detail(
    roadmap_id: str,
    response: Response,
    db: AsyncSession = Depends(get_roadmap_db)
):
    """
    Get standard roadmap details with items.
    Only system roadmaps emit public CDN Cache-Control headers; personalized roadmaps emit private, no-store.
    """
    service = RoadmapService(db)
    result = await service.get_roadmap_detail_with_visibility(roadmap_id)

    if not result:
        raise HTTPException(status_code=404, detail="Roadmap not found")

    roadmap, is_system = result
    response.headers["Cache-Control"] = (
        PUBLIC_CATALOG_CACHE_CONTROL if is_system else PRIVATE_NO_STORE_CACHE_CONTROL
    )
    return roadmap
