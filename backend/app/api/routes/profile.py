"""User profile API routes."""

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts.internal_learning import ProfileProvisioningPendingResponse
from app.core.database import get_learning_db
from app.core.deps import get_current_user_id
from app.core.outbox import register_domain_event_handler
from app.schemas.profile import ProfileResponse, ProfileUpdateRequest
from app.services.learning_event_consumer import handle_learning_event
from app.services.profile_service import ProfileService

router = APIRouter(prefix="/api/v1", tags=["profile"])

# Register Core Learning's inbox consumer whenever Learning routes are mounted.
register_domain_event_handler("learning", handle_learning_event)


@router.get(
    "/profile",
    response_model=ProfileResponse,
    responses={
        202: {
            "model": ProfileProvisioningPendingResponse,
            "description": "Learner profile provisioning is pending eventual consistency.",
        }
    },
)
async def get_profile(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_learning_db),
):
    """
    Get user profile. Returns HTTP 202 PROFILE_PROVISIONING while eventual profile
    creation from Auth events completes.
    """
    service = ProfileService(db)
    profile = await service.get_profile(user_id)

    if not profile:
        pending = ProfileProvisioningPendingResponse(retry_after_seconds=1)
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=pending.model_dump(by_alias=True),
            headers={"Retry-After": "1"},
        )

    return profile


@router.put("/profile", response_model=ProfileResponse)
async def update_profile(
    data: ProfileUpdateRequest,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_learning_db),
):
    """Update or create user profile in Core Learning DB."""
    service = ProfileService(db)
    return await service.update_profile(user_id, data)
