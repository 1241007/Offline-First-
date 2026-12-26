"""Course API routes"""

from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.cache_control import (
    PRIVATE_NO_STORE_CACHE_CONTROL,
    PUBLIC_CATALOG_CACHE_CONTROL,
)
from app.core.database import get_learning_db
from app.core.deps import get_current_user_id
from app.services.course_service import CourseService
from app.schemas.course import (
    CourseListResponse,
    CourseDetailResponse,
    SavedCourseResponse,
    SavedCourseActionResponse,
)

router = APIRouter(prefix="/api/v1", tags=["courses"])



@router.get("/courses", response_model=List[CourseListResponse])
async def get_courses(
    response: Response,
    featured: Optional[bool] = Query(None, description="Filter for featured courses"),
    category: Optional[str] = Query(None, description="Filter by category slug"),
    limit: Optional[int] = Query(None, ge=1, le=100, description="Page limit"),
    offset: int = Query(0, ge=0, description="Page offset"),
    db: AsyncSession = Depends(get_learning_db)
):
    """
    Get active courses with optional filtering and pagination.
    
    Optionally filter by:
    - featured: Show only featured courses
    - category: Filter by category slug
    - limit: Page size (1-100)
    - offset: Number of records to skip
    """
    service = CourseService(db)
    courses = await service.get_courses(featured=featured, category=category, limit=limit, offset=offset)
    response.headers["Cache-Control"] = PUBLIC_CATALOG_CACHE_CONTROL
    return courses


@router.get("/courses/saved", response_model=List[SavedCourseResponse])
async def get_saved_courses(
    response: Response,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_learning_db),
):
    """
    List all saved courses for the authenticated user.
    """
    service = CourseService(db)
    saved = await service.get_saved_courses(user_id=current_user_id)
    response.headers["Cache-Control"] = PRIVATE_NO_STORE_CACHE_CONTROL
    return saved


@router.post("/courses/{course_id}/save", response_model=SavedCourseResponse)
async def save_course(
    course_id: str,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_learning_db),
):
    """
    Save a course for offline access (idempotent).
    """
    service = CourseService(db)
    return await service.save_course(user_id=current_user_id, course_id=course_id)


@router.delete("/courses/{course_id}/save", response_model=SavedCourseActionResponse)
async def unsave_course(
    course_id: str,
    current_user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_learning_db),
):
    """
    Unsave a course for the authenticated user (idempotent).
    """
    service = CourseService(db)
    return await service.unsave_course(user_id=current_user_id, course_id=course_id)


@router.get("/courses/{course_id}", response_model=CourseDetailResponse)
async def get_course_detail(
    course_id: str,
    response: Response,
    db: AsyncSession = Depends(get_learning_db)
):
    """
    Get course details with modules and lessons.
    """
    service = CourseService(db)
    course = await service.get_course_detail(course_id)
    
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")
    
    response.headers["Cache-Control"] = PUBLIC_CATALOG_CACHE_CONTROL
    return course

