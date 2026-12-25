"""Framework-neutral transport DTOs, event envelopes, and pure utilities shared across domain boundaries.

MUST NOT import SQLAlchemy, FastAPI, httpx, or any domain repository/service/model.
"""

from .events import (
    AIGenerationCompletedPayload,
    AIGenerationFailedPayload,
    DomainEventEnvelope,
    EventType,
    IdentityUserCreatedPayload,
    IdentityUserDeletedPayload,
    IdentityUserDisabledPayload,
    LearnerProfileUpdatedPayload,
    LearningProgressUpdatedPayload,
    RoadmapGenerationCompletedPayload,
    normalize_iso_language,
)
from .internal_ai import (
    AIGenerationAcceptedResponse,
    AIGenerationRequest,
    AIGenerationStatus,
    AIGenerationStatusResponse,
    MemorySummaryResponse,
    ResourceDiscoveryRequest,
    ResourceDiscoveryResponse,
    TutorTurnRequest,
    TutorTurnResponse,
)
from .internal_learning import (
    CourseDetailInternalResponse,
    LearnerContextResponse,
    LearnerCurriculumContextResponse,
    LearnerProgressSummaryResponse,
    ProfileProvisioningPendingResponse,
)
from .json_utils import extract_json_any, extract_json_dict
from .url_safety import validate_and_pin_public_url
from .outbox import (
    EVENT_TARGET_DOMAINS,
    EventDeliveryRequest,
    EventDeliveryResponse,
    InboxStatus,
    OutboxMessageRecord,
    OutboxStatus,
    OutboxSweepRequest,
    OutboxSweepResponse,
)
from .internal_worker import (
    RoadmapJobExecuteRequest,
    RoadmapJobExecuteResponse,
    RoadmapJobSweepRequest,
    RoadmapJobSweepResponse,
)

__all__ = [
    "EventType",
    "DomainEventEnvelope",
    "IdentityUserCreatedPayload",
    "IdentityUserDisabledPayload",
    "IdentityUserDeletedPayload",
    "LearnerProfileUpdatedPayload",
    "LearningProgressUpdatedPayload",
    "AIGenerationCompletedPayload",
    "AIGenerationFailedPayload",
    "RoadmapGenerationCompletedPayload",
    "normalize_iso_language",
    "ProfileProvisioningPendingResponse",
    "LearnerCurriculumContextResponse",
    "LearnerContextResponse",
    "LearnerProgressSummaryResponse",
    "CourseDetailInternalResponse",
    "AIGenerationStatus",
    "AIGenerationRequest",
    "AIGenerationAcceptedResponse",
    "AIGenerationStatusResponse",
    "TutorTurnRequest",
    "TutorTurnResponse",
    "ResourceDiscoveryRequest",
    "ResourceDiscoveryResponse",
    "MemorySummaryResponse",
    "validate_and_pin_public_url",
    "EVENT_TARGET_DOMAINS",
    "OutboxStatus",
    "InboxStatus",
    "OutboxMessageRecord",
    "EventDeliveryRequest",
    "EventDeliveryResponse",
    "OutboxSweepRequest",
    "OutboxSweepResponse",
    "RoadmapJobExecuteRequest",
    "RoadmapJobExecuteResponse",
    "RoadmapJobSweepRequest",
    "RoadmapJobSweepResponse",
]
