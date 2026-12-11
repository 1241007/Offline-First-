"""Pydantic schemas for Personalized Roadmap Assessment, Canonical Graph, and Generation Jobs"""

from enum import Enum
from typing import List, Optional, Dict, Any
from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.schemas.roadmap import RoadmapItemResponse


# ---------------------------------------------------------------------------
# Skill Evidence & Assessment Enums (migrated from deprecated WebSocket schema)
# ---------------------------------------------------------------------------

class SkillStatusEnum(str, Enum):
    KNOWN = "known"
    MASTERED = "mastered"
    PARTIAL = "partial"
    WEAK = "weak"
    UNVERIFIED = "unverified"
    IRRELEVANT = "irrelevant"


class EvidenceSourceEnum(str, Enum):
    VERIFIED_RECORD = "verified_record"
    COURSE_COMPLETION = "course_completion"
    LEARNER_REPORTED = "learner_reported"
    DIAGNOSTIC_VERIFIED = "diagnostic_verified"
    VERIFIED_TOPIC_MASTERY = "verified_topic_mastery"
    INFERRED_ESTIMATE = "inferred_estimate"
    UNKNOWN = "unknown"


class EvidenceCategoryEnum(str, Enum):
    SELF_REPORTED = "self_reported"
    COURSE_COMPLETION = "course_completion"
    ASSESSMENT_DEMONSTRATED = "assessment_demonstrated"
    VERIFIED_TOPIC_MASTERY = "verified_topic_mastery"


class SkillEvidenceRecordDto(BaseModel):
    """Granular skill evidence with explicit provenance and confidence."""
    skill: str
    evidence_category: EvidenceCategoryEnum = Field(
        EvidenceCategoryEnum.SELF_REPORTED, alias="evidenceCategory"
    )
    source: EvidenceSourceEnum = EvidenceSourceEnum.LEARNER_REPORTED
    score: Optional[float] = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    verified_at: Optional[str] = Field(None, alias="verifiedAt")
    rationale: str = ""
    is_outdated: bool = Field(False, alias="isOutdated")

    model_config = ConfigDict(populate_by_name=True)


class SkillRecordDto(BaseModel):
    skill_id: str
    name: str
    description: str = ""
    status: SkillStatusEnum = SkillStatusEnum.UNVERIFIED
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    source: EvidenceSourceEnum = EvidenceSourceEnum.UNKNOWN
    evidence_notes: str = ""
    attempts: int = 0
    misconceptions: List[str] = Field(default_factory=list)
    prerequisite_ids: List[str] = Field(default_factory=list)


class DiagnosticQuestionDto(BaseModel):
    id: str
    prompt: str
    question_type: str = "multiple_choice"  # multiple_choice, code_output, debugging, conceptual, free_text
    options: List[str] = Field(default_factory=list)
    code_snippet: Optional[str] = None
    skill_tested_id: str
    skill_tested_name: str
    difficulty: str = "Intermediate"
    selection_rationale: str = ""


# ---------------------------------------------------------------------------
# Assessment Session Schemas
# ---------------------------------------------------------------------------

class AssessmentQuizPublicDto(BaseModel):
    """Diagnostic quiz presented to the client. Never contains correct_index or explanation!"""
    question: str
    options: List[str] = Field(default_factory=list)
    question_type: str = Field("multiple_choice", alias="questionType")
    code_snippet: Optional[str] = Field(None, alias="codeSnippet")
    skill_tested: Optional[str] = Field(None, alias="skillTested")
    difficulty: Optional[str] = None
    selection_rationale: Optional[str] = Field(None, alias="selectionRationale")

    model_config = ConfigDict(populate_by_name=True)


class AssessmentMessageItem(BaseModel):
    """Single turn in an assessment session"""
    sender: str  # "mentor" or "learner"
    text: str
    options: List[str] = Field(default_factory=list)
    quiz: Optional[AssessmentQuizPublicDto] = None
    step_id: Optional[str] = Field(None, alias="stepId")
    dimension: Optional[str] = None
    turn_index: Optional[int] = Field(None, alias="turnIndex")
    allow_free_text: bool = Field(True, alias="allowFreeText")
    timestamp: Optional[str] = None

    model_config = ConfigDict(populate_by_name=True)


class AssessmentSessionResponse(BaseModel):
    """Full assessment session state response for the client"""
    id: str
    state: str
    domain: str = "Python"
    app_mode: Optional[str] = Field(None, alias="appMode")
    education_mode: Optional[str] = Field(None, alias="educationMode")
    board: Optional[str] = None
    class_grade: Optional[str] = Field(None, alias="classGrade")
    subject: Optional[str] = None
    current_step_id: Optional[str] = Field(None, alias="currentStepId")
    completed_steps: List[str] = Field(default_factory=list, alias="completedSteps")
    goal: Optional[str] = None
    target_level: Optional[str] = Field(None, alias="targetLevel")
    target_timeline: Optional[str] = Field(None, alias="targetTimeline")
    weekly_hours: Optional[float] = Field(None, alias="weeklyHours")
    latest_message: Optional[str] = Field(None, alias="latestMessage")
    options: List[str] = Field(default_factory=list)
    quiz: Optional[AssessmentQuizPublicDto] = None
    completeness_percentage: int = Field(0, alias="completenessPercentage")
    summary: Optional[Dict[str, Any]] = None
    roadmap_id: Optional[str] = Field(None, alias="roadmapId")
    allow_free_text: bool = Field(True, alias="allowFreeText")
    covered_dimensions: List[str] = Field(default_factory=list, alias="coveredDimensions")
    missing_dimensions: List[str] = Field(default_factory=list, alias="missingDimensions")
    messages: List[AssessmentMessageItem] = Field(default_factory=list)

    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


class SubmitAssessmentAnswerRequest(BaseModel):
    """Learner's response to the mentor's question or quiz"""
    answer: str
    quiz_selected_index: Optional[int] = Field(None, alias="quizSelectedIndex")

    model_config = ConfigDict(populate_by_name=True)


class SubmitAnswerRequest(BaseModel):
    answer: str
    quiz_selected_index: Optional[int] = Field(None, alias="quizSelectedIndex")

    model_config = ConfigDict(populate_by_name=True)


class ProfileCorrectionRequest(BaseModel):
    """In-place correction of a specific profile field before generation"""
    field: str
    value: Any

    model_config = ConfigDict(populate_by_name=True)


class CorrectProfileFieldRequest(BaseModel):
    field: str
    value: Any

    model_config = ConfigDict(populate_by_name=True)


class EditAssessmentAnswerRequest(BaseModel):
    """Edit a previously submitted answer by turn index or dimension."""
    turn_index: Optional[int] = Field(None, alias="turnIndex")
    dimension: Optional[str] = None
    new_answer: str = Field(..., min_length=1, alias="newAnswer")

    model_config = ConfigDict(populate_by_name=True)


# ---------------------------------------------------------------------------
# Canonical Graph Representation Schemas (Schema v2.0 + v1 Compatibility)
# ---------------------------------------------------------------------------

class NodeTypeEnum(str, Enum):
    TOPIC = "topic"
    SUBTOPIC = "subtopic"
    PROJECT = "project"
    CHECKPOINT = "checkpoint"
    CAREER_MILESTONE = "career_milestone"


class NodeClassificationEnum(str, Enum):
    MANDATORY = "mandatory"
    OPTIONAL = "optional"
    SPECIALIZATION = "specialization"
    ALTERNATIVE = "alternative"


class EdgeRelationshipTypeEnum(str, Enum):
    PREREQUISITE = "prerequisite"
    RECOMMENDED_NEXT = "recommended_next"
    ALTERNATIVE_BRANCH = "alternative_branch"
    OPTIONAL_SPECIALIZATION = "optional_specialization"
    PROJECT_MILESTONE = "project_milestone"


class TopicCodeExampleDto(BaseModel):
    title: str
    code: str
    explanation: str
    expected_output: str = Field("", alias="expectedOutput")

    model_config = ConfigDict(populate_by_name=True)


class TopicCommonMistakeDto(BaseModel):
    mistake: str
    why_it_happens: str = Field(..., alias="whyItHappens")
    how_to_fix: str = Field(..., alias="howToFix")

    model_config = ConfigDict(populate_by_name=True)


class TopicLearningResourceDto(BaseModel):
    title: str
    url: str
    source_name: str = Field("Official Documentation", alias="sourceName")
    description: str = ""
    resource_type: str = Field("official_docs", alias="resourceType")
    authority_tier: str = Field("official", alias="authorityTier")
    discovery_source: str = Field("curated_registry", alias="discoverySource")
    discovered_at: Optional[str] = Field(None, alias="discoveredAt")
    verified_at: Optional[str] = Field(None, alias="verifiedAt")
    verification_status: str = Field("cached_verified", alias="verificationStatus")  # live_verified | cached_verified | unverified
    is_live_verified: bool = Field(False, alias="isLiveVerified")
    is_verified: bool = Field(True, alias="isVerified")
    relevance_score: float = Field(1.0, alias="relevanceScore")

    model_config = ConfigDict(populate_by_name=True)


class CanonicalRoadmapNodeSchema(BaseModel):
    """
    Single canonical graph node representation.
    - Subtopics reference their parent topic strictly via `parent_topic_id` (no duplicated `subtopic_ids`).
    - Prerequisite dependencies live strictly in `edges[]` with `relationshipType='prerequisite'`
      (`fromNodeId` = prerequisite, `toNodeId` = dependent topic).
    """
    id: str
    node_type: NodeTypeEnum = Field(NodeTypeEnum.TOPIC, alias="nodeType")
    title: str
    description: str = ""
    why_it_matters: str = Field("", alias="whyItMatters")
    parent_topic_id: Optional[str] = Field(None, alias="parentTopicId")
    phase_id: Optional[str] = Field(None, alias="phaseId")
    phase_title: str = Field("", alias="phaseTitle")
    category: str = "General"
    difficulty: str = "beginner"  # beginner | intermediate | advanced
    classification: NodeClassificationEnum = NodeClassificationEnum.MANDATORY
    is_optional: bool = Field(False, alias="isOptional")
    branch_group: Optional[str] = Field(None, alias="branchGroup")
    estimated_hours: float = Field(2.0, alias="estimatedHours")
    recommended_order: int = Field(0, alias="recommendedOrder")
    status: str = "UNLOCKED"  # LOCKED, UNLOCKED, IN_PROGRESS, REVIEWED, NEEDS_REVISION, VERIFIED_COMPLETE, MASTERED, COMPLETED, SKIPPED
    skip_reason: Optional[str] = Field(None, alias="skipReason")
    learning_objectives: List[str] = Field(default_factory=list, alias="learningObjectives")
    practical_exercises: List[str] = Field(default_factory=list, alias="practicalExercises")
    assessment_criteria: str = Field("", alias="assessmentCriteria")
    passing_criteria: str = Field("", alias="passingCriteria")
    deliverables: List[str] = Field(default_factory=list)
    action_items: List[str] = Field(default_factory=list, alias="actionItems")
    resources: List[TopicLearningResourceDto] = Field(default_factory=list)
    code_example: Optional[str] = Field(None, alias="codeExample")
    common_mistakes: List[TopicCommonMistakeDto] = Field(default_factory=list, alias="commonMistakes")
    subtopics: List[str] = Field(default_factory=list)  # Lightweight labels for v1 display compatibility only

    model_config = ConfigDict(populate_by_name=True)


class CanonicalRoadmapEdgeSchema(BaseModel):
    """
    Single source of truth for all graph relationships.
    Explicit direction for prerequisites:
      from_node_id = prerequisite
      to_node_id   = dependent topic
    """
    from_node_id: str = Field(..., alias="fromNodeId")
    to_node_id: str = Field(..., alias="toNodeId")
    relationship_type: EdgeRelationshipTypeEnum = Field(
        EdgeRelationshipTypeEnum.PREREQUISITE, alias="relationshipType"
    )

    model_config = ConfigDict(populate_by_name=True)

    @model_validator(mode="before")
    @classmethod
    def normalize_edge_keys(cls, data: Any) -> Any:
        if isinstance(data, dict):
            d = dict(data)
            if "fromNodeId" not in d and "from_node_id" not in d:
                if "fromTopicId" in d:
                    d["fromNodeId"] = d["fromTopicId"]
                elif "from" in d:
                    d["fromNodeId"] = d["from"]
            if "toNodeId" not in d and "to_node_id" not in d:
                if "toTopicId" in d:
                    d["toNodeId"] = d["toTopicId"]
                elif "to" in d:
                    d["toNodeId"] = d["to"]
            return d
        return data


class WorkloadSummarySchema(BaseModel):
    mandatory_hours: float = Field(0.0, alias="mandatoryHours")
    optional_hours: float = Field(0.0, alias="optionalHours")
    specialization_hours: float = Field(0.0, alias="specializationHours")
    total_effort_hours: float = Field(0.0, alias="totalEffortHours")
    critical_path_hours: float = Field(0.0, alias="criticalPathHours")
    parallel_track_factor: float = Field(1.0, alias="parallelTrackFactor")
    expected_calendar_weeks: int = Field(1, alias="expectedCalendarWeeks")
    weekly_hours: float = Field(5.0, alias="weeklyHours")
    duration_assumptions: List[str] = Field(default_factory=list, alias="durationAssumptions")

    model_config = ConfigDict(populate_by_name=True)


class ValidationMetadataSchema(BaseModel):
    schema_version: str = Field("2.0", alias="schemaVersion")
    publishable: bool = True
    generation_mode: str = Field("ai_personalized", alias="generationMode")
    repair_attempts: int = Field(0, alias="repairAttempts")
    node_counts: Dict[str, int] = Field(default_factory=dict, alias="nodeCounts")
    coverage_scores: Dict[str, Any] = Field(default_factory=dict, alias="coverageScores")
    hierarchy_valid: bool = Field(True, alias="hierarchyValid")
    dependency_dag_valid: bool = Field(True, alias="dependencyDagValid")
    resource_verification_summary: Dict[str, int] = Field(
        default_factory=dict, alias="resourceVerificationSummary"
    )
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    validated_at: Optional[str] = Field(None, alias="validatedAt")

    model_config = ConfigDict(populate_by_name=True)


# --- Legacy v1 & Phase Grouping Schemas ---

class PersonalizedTaskSchema(BaseModel):
    id: str
    title: str
    description: Optional[str] = ""
    instructions: str = ""
    estimated_hours: float = Field(1.0, alias="estimatedHours")
    resources: List[str] = Field(default_factory=list)
    completion_criteria: str = Field("", alias="completionCriteria")
    is_completed: bool = Field(False, alias="isCompleted")
    dependencies: List[str] = Field(default_factory=list)
    topic_id: Optional[str] = Field(None, alias="topicId")
    status: str = "UNLOCKED"
    subtopics: List[str] = Field(default_factory=list)
    learning_objectives: List[str] = Field(default_factory=list, alias="learningObjectives")
    code_example: Optional[str] = Field(None, alias="codeExample")
    skip_reason: Optional[str] = Field(None, alias="skipReason")

    model_config = ConfigDict(populate_by_name=True)


class PersonalizedMilestoneSchema(BaseModel):
    title: str
    completion_criteria: List[str] = Field(default_factory=list, alias="completionCriteria")
    assessment: str = ""
    passing_criteria: str = Field(..., alias="passingCriteria")

    model_config = ConfigDict(populate_by_name=True)


class PersonalizedPhaseSchema(BaseModel):
    """
    Phase grouping.
    In v2.0 canonical roadmaps, `node_ids` references `nodes[].id` without duplicating task objects.
    Legacy v1 fields (`tasks`, `topics`, `milestones`) remain optional for backward-compatible parsing.
    """
    id: Optional[str] = None
    title: str
    objective: str
    duration_weeks: int = Field(1, alias="durationWeeks")
    node_ids: List[str] = Field(default_factory=list, alias="nodeIds")
    topics: List[str] = Field(default_factory=list)
    tasks: List[PersonalizedTaskSchema] = Field(default_factory=list)
    activities: List[str] = Field(default_factory=list)
    resources: List[str] = Field(default_factory=list)
    milestones: List[PersonalizedMilestoneSchema] = Field(default_factory=list)
    recommended_course_ids: List[str] = Field(default_factory=list, alias="recommendedCourseIds")

    model_config = ConfigDict(populate_by_name=True)


class WeeklyScheduleItemSchema(BaseModel):
    day_or_week: str = Field(..., alias="dayOrWeek")
    focus_topic: str = Field(..., alias="focusTopic")
    estimated_hours: float = Field(..., alias="estimatedHours")
    tasks: List[str] = Field(default_factory=list)

    model_config = ConfigDict(populate_by_name=True)


class SkillGapItemSchema(BaseModel):
    skill: str
    status: str = "developing"
    source: str = "diagnostic_verified"
    evidence_category: str = Field("assessment_demonstrated", alias="evidenceCategory")
    score: Optional[float] = None
    confidence: float = 1.0
    verified_at: Optional[str] = Field(None, alias="verifiedAt")
    rationale: Optional[str] = None
    topic_id: Optional[str] = Field(None, alias="topicId")

    model_config = ConfigDict(populate_by_name=True)


class AssessmentSummarySchema(BaseModel):
    strengths: List[str] = Field(default_factory=list)
    skill_gaps: List[str] = Field(default_factory=list, alias="skillGaps")
    verified_evidence: List[str] = Field(default_factory=list, alias="verifiedEvidence")
    self_reported_information: List[str] = Field(default_factory=list, alias="selfReportedInformation")
    unknowns: List[str] = Field(default_factory=list)
    skill_gap_breakdown: List[SkillGapItemSchema] = Field(default_factory=list, alias="skillGapBreakdown")
    curriculum_rationale: Optional[str] = Field(None, alias="curriculumRationale")

    model_config = ConfigDict(populate_by_name=True)


class PersonalizedRoadmapSchema(BaseModel):
    """Full structured roadmap output supporting canonical v2.0 and legacy v1.0 structures."""
    schema_version: str = Field("2.0", alias="schemaVersion")
    is_fallback: bool = Field(False, alias="isFallback")
    generation_mode: str = Field("ai_personalized", alias="generationMode")
    title: str
    goal: str
    domain: str = "Python"
    starting_level: str = Field(..., alias="startingLevel")
    category: str = "General"
    estimated_duration: str = Field(..., alias="estimatedDuration")
    weekly_hours: float = Field(..., alias="weeklyHours")
    learner_profile: Dict[str, Any] = Field(default_factory=dict, alias="learnerProfile")
    learning_outcomes: List[str] = Field(default_factory=list, alias="learningOutcomes")
    assessment_summary: AssessmentSummarySchema = Field(..., alias="assessmentSummary")
    personalization_summary: Dict[str, Any] = Field(default_factory=dict, alias="personalizationSummary")
    workload_summary: Optional[WorkloadSummarySchema] = Field(None, alias="workloadSummary")
    validation_metadata: Optional[ValidationMetadataSchema] = Field(None, alias="validationMetadata")
    phases: List[PersonalizedPhaseSchema] = Field(default_factory=list)
    nodes: List[CanonicalRoadmapNodeSchema] = Field(default_factory=list)
    edges: List[CanonicalRoadmapEdgeSchema] = Field(default_factory=list)
    # Legacy v1 field accepted on input/migration; canonical storage uses `nodes`
    topics: List[Dict[str, Any]] = Field(default_factory=list)
    weekly_schedule: List[WeeklyScheduleItemSchema] = Field(default_factory=list, alias="weeklySchedule")
    assumptions: List[str] = Field(default_factory=list)
    capstone_project: str = Field(..., alias="capstoneProject")
    next_action: str = Field(..., alias="nextAction")
    completed_milestones: List[str] = Field(default_factory=list, alias="completedMilestones")

    model_config = ConfigDict(populate_by_name=True)


class PersonalizedRoadmapDetailResponse(BaseModel):
    """Detailed response for a saved personalized roadmap"""
    id: str
    title: str
    goal: str
    category: str
    level: str
    duration: str
    stages: int
    icon: str
    accent_theme: str = Field("primary", alias="accentTheme")
    structure: PersonalizedRoadmapSchema
    items: List[RoadmapItemResponse] = Field(default_factory=list)
    created_at: Optional[str] = Field(None, alias="createdAt")

    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


class SavePersonalizedRoadmapRequest(BaseModel):
    """Request to save or sync a personalized roadmap created locally or generated offline"""
    id: Optional[str] = None
    title: str
    goal: str
    category: Optional[str] = "General"
    level: Optional[str] = "Beginner"
    duration: Optional[str] = "8 weeks"
    icon: Optional[str] = "school"
    accent_theme: Optional[str] = Field("primary", alias="accentTheme")
    structure: PersonalizedRoadmapSchema

    model_config = ConfigDict(populate_by_name=True)


class RoadmapMilestonesSyncRequest(BaseModel):
    milestone_key: Optional[str] = Field(None, alias="milestoneKey")
    is_completed: Optional[bool] = Field(None, alias="isCompleted")
    completed_milestones: Optional[List[str]] = Field(None, alias="completedMilestones")

    model_config = ConfigDict(populate_by_name=True)


class RoadmapMilestonesSyncResponse(BaseModel):
    roadmap_id: str = Field(..., alias="roadmapId")
    completed_milestones: List[str] = Field(default_factory=list, alias="completedMilestones")

    model_config = ConfigDict(populate_by_name=True)


class RenamePersonalizedRoadmapRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)

    model_config = ConfigDict(populate_by_name=True)


class RenameRoadmapRequest(BaseModel):
    title: str

    model_config = ConfigDict(populate_by_name=True)


class StartAssessmentRequest(BaseModel):
    domain: Optional[str] = "Python"
    goal: Optional[str] = None
    level: Optional[str] = None
    weekly_hours: Optional[float] = Field(None, alias="weeklyHours")
    app_mode: Optional[str] = Field(None, alias="appMode")
    education_mode: Optional[str] = Field(None, alias="educationMode")
    board: Optional[str] = None
    class_grade: Optional[str] = Field(None, alias="classGrade")
    subject: Optional[str] = None

    model_config = ConfigDict(populate_by_name=True)


class ValidateSubjectRequest(BaseModel):
    subject: str


class ValidateSubjectResponse(BaseModel):
    is_valid: bool = Field(True, alias="isValid")
    standardized_name: str = Field(..., alias="standardizedName")
    suggestions: List[str] = Field(default_factory=list)

    model_config = ConfigDict(populate_by_name=True)


# ---------------------------------------------------------------------------
# Resumable Generation Job Schemas
# ---------------------------------------------------------------------------

class GenerateRoadmapRequest(BaseModel):
    idempotency_key: Optional[str] = Field(None, alias="idempotencyKey")
    force_retry: bool = Field(False, alias="forceRetry")

    model_config = ConfigDict(populate_by_name=True)


class GenerationJobResponse(BaseModel):
    job_id: str = Field(..., alias="jobId")
    session_id: str = Field(..., alias="sessionId")
    idempotency_key: str = Field(..., alias="idempotencyKey")
    status: str  # QUEUED | RUNNING | COMPLETED | FAILED
    stage: str
    stage_label: str = Field(..., alias="stageLabel")
    progress_pct: int = Field(0, alias="progressPct")
    attempt_count: int = Field(0, alias="attemptCount")
    max_attempts: int = Field(3, alias="maxAttempts")
    is_retryable: bool = Field(True, alias="isRetryable")
    error_code: Optional[str] = Field(None, alias="errorCode")
    error_message: Optional[str] = Field(None, alias="errorMessage")
    roadmap_id: Optional[str] = Field(None, alias="roadmapId")
    roadmap: Optional[PersonalizedRoadmapDetailResponse] = None
    created_at: Optional[str] = Field(None, alias="createdAt")
    updated_at: Optional[str] = Field(None, alias="updatedAt")

    model_config = ConfigDict(populate_by_name=True)


# ---------------------------------------------------------------------------
# Topic Learning, Assessment & Progress Adaptation Schemas
# ---------------------------------------------------------------------------

class TopicPracticeQuizDto(BaseModel):
    id: Optional[str] = None
    question: str
    options: List[str]
    correct_option_index: Optional[int] = Field(None, alias="correctOptionIndex")
    explanation: Optional[str] = None
    skill_tested: Optional[str] = Field(None, alias="skillTested")
    difficulty: Optional[str] = None

    model_config = ConfigDict(populate_by_name=True)


class IndependentPracticeTaskDto(BaseModel):
    title: str
    prompt: str
    instructions: str
    expected_deliverable: str = Field(..., alias="expectedDeliverable")

    model_config = ConfigDict(populate_by_name=True)


class ProgressiveHintsDto(BaseModel):
    hint1_concept: str = Field(..., alias="hint1Concept")
    hint2_strategy: str = Field(..., alias="hint2Strategy")
    hint3_scaffold: str = Field(..., alias="hint3Scaffold")
    solution: Optional[str] = None

    model_config = ConfigDict(populate_by_name=True)


class TopicLearningContentResponse(BaseModel):
    topic_id: str = Field(..., alias="topicId")
    topic_title: str = Field(..., alias="topicTitle")
    node_type: str = Field("topic", alias="nodeType")
    domain: str = "Python"
    difficulty: str = "beginner"
    classification: str = "mandatory"
    estimated_hours: float = Field(2.0, alias="estimatedHours")
    why_it_matters: str = Field("", alias="whyItMatters")
    prerequisites: List[str] = Field(default_factory=list)
    subtopics: List[str] = Field(default_factory=list)
    investigation_guidance: str = Field("", alias="investigationGuidance")
    learning_objectives: List[str] = Field(default_factory=list, alias="learningObjectives")
    beginner_explanation: str = Field("", alias="beginnerExplanation")
    syntax_and_concepts: str = Field("", alias="syntaxAndConcepts")
    practical_exercises: List[str] = Field(default_factory=list, alias="practicalExercises")
    deliverables: List[str] = Field(default_factory=list)
    independent_task: Optional[IndependentPracticeTaskDto] = Field(None, alias="independentTask")
    hints: Optional[ProgressiveHintsDto] = None
    code_examples: List[TopicCodeExampleDto] = Field(default_factory=list, alias="codeExamples")
    common_mistakes: List[TopicCommonMistakeDto] = Field(default_factory=list, alias="commonMistakes")
    practice_quiz: Optional[TopicPracticeQuizDto] = Field(None, alias="practiceQuiz")
    assessment_questions: List[TopicPracticeQuizDto] = Field(default_factory=list, alias="assessmentQuestions")
    verification_criteria: str = Field("", alias="verificationCriteria")
    current_status: str = Field("NOT_STARTED", alias="currentStatus")
    next_recommended_action: str = Field("", alias="nextRecommendedAction")
    resources: List[TopicLearningResourceDto] = Field(default_factory=list)

    model_config = ConfigDict(populate_by_name=True)


class CompleteTopicRequest(BaseModel):
    quiz_passed: bool = Field(True, alias="quizPassed")

    model_config = ConfigDict(populate_by_name=True)


class CompleteTopicResponse(BaseModel):
    roadmap_id: str = Field(..., alias="roadmapId")
    topic_id: str = Field(..., alias="topicId")
    is_completed: bool = Field(True, alias="isCompleted")
    progress_percentage: int = Field(..., alias="progressPercentage")
    completed_topic_ids: List[str] = Field(default_factory=list, alias="completedTopicIds")

    model_config = ConfigDict(populate_by_name=True)


class SubmitTopicAssessmentRequest(BaseModel):
    answers: List[int] = Field(default_factory=list)
    hints_used: int = Field(0, alias="hintsUsed")
    solution_revealed: bool = Field(False, alias="solutionRevealed")
    time_spent_minutes: Optional[int] = Field(None, alias="timeSpentMinutes")

    model_config = ConfigDict(populate_by_name=True)


class TopicAssessmentFeedbackItem(BaseModel):
    question: str
    selected_option_index: int = Field(..., alias="selectedOptionIndex")
    correct_option_index: int = Field(..., alias="correctOptionIndex")
    is_correct: bool = Field(..., alias="isCorrect")
    explanation: str

    model_config = ConfigDict(populate_by_name=True)


class SubmitTopicAssessmentResponse(BaseModel):
    roadmap_id: str = Field(..., alias="roadmapId")
    topic_id: str = Field(..., alias="topicId")
    score_percentage: int = Field(..., alias="scorePercentage")
    passed: bool
    status: str  # VERIFIED_COMPLETE, MASTERED, NEEDS_REVISION
    feedback: List[TopicAssessmentFeedbackItem] = Field(default_factory=list)
    revision_guidance: Optional[str] = Field(None, alias="revisionGuidance")
    progress_percentage: int = Field(..., alias="progressPercentage")
    completed_topic_ids: List[str] = Field(default_factory=list, alias="completedTopicIds")
    unlocked_topic_ids: List[str] = Field(default_factory=list, alias="unlockedTopicIds")

    model_config = ConfigDict(populate_by_name=True)


class ReviewTopicResponse(BaseModel):
    roadmap_id: str = Field(..., alias="roadmapId")
    topic_id: str = Field(..., alias="topicId")
    status: str = "REVIEWED"
    message: str = "Learning activity reviewed. Take the knowledge assessment to earn verified completion."

    model_config = ConfigDict(populate_by_name=True)


class TopicProgressUpdateRequest(BaseModel):
    status: Optional[str] = None  # IN_PROGRESS | REVIEWED | SKIPPED
    time_spent_minutes: Optional[int] = Field(None, ge=0, alias="timeSpentMinutes")
    mistake_note: Optional[str] = Field(None, alias="mistakeNote")

    model_config = ConfigDict(populate_by_name=True)


class RoadmapRecommendationsResponse(BaseModel):
    roadmap_id: str = Field(..., alias="roadmapId")
    recommended_next_topics: List[Dict[str, Any]] = Field(default_factory=list, alias="recommendedNextTopics")
    revision_required_topics: List[Dict[str, Any]] = Field(default_factory=list, alias="revisionRequiredTopics")
    weak_prerequisite_topics: List[Dict[str, Any]] = Field(default_factory=list, alias="weakPrerequisiteTopics")
    newly_unlocked_branches: List[Dict[str, Any]] = Field(default_factory=list, alias="newlyUnlockedBranches")
    schedule_adjustment: str = Field("", alias="scheduleAdjustment")
    pace_summary: Dict[str, Any] = Field(default_factory=dict, alias="paceSummary")

    model_config = ConfigDict(populate_by_name=True)


# ---------------------------------------------------------------------------
# Legacy v1 -> Canonical v2 Structure Normalization Helper
# ---------------------------------------------------------------------------

def normalize_roadmap_structure_v1_to_v2(raw_structure: Dict[str, Any]) -> Dict[str, Any]:
    """
    Backward-compatible adapter normalizing legacy v1 roadmap structures
    into canonical v2.0 (`nodes[]` + `edges[]` + `phases[].nodeIds`) without
    altering existing IDs, completedMilestones, topic_statuses, or assessments.
    """
    if not isinstance(raw_structure, dict):
        return raw_structure

    data = dict(raw_structure)
    existing_nodes = list(data.get("nodes") or [])
    existing_edges = list(data.get("edges") or [])
    existing_phases = list(data.get("phases") or [])

    if existing_nodes:
        # Ensure edge keys follow canonical fromNodeId/toNodeId/relationshipType
        normalized_edges = []
        for edge in existing_edges:
            if not isinstance(edge, dict):
                continue
            fn = edge.get("fromNodeId") or edge.get("from_node_id") or edge.get("fromTopicId") or edge.get("from")
            tn = edge.get("toNodeId") or edge.get("to_node_id") or edge.get("toTopicId") or edge.get("to")
            rt = edge.get("relationshipType") or edge.get("relationship_type") or "prerequisite"
            if fn and tn:
                normalized_edges.append({
                    "fromNodeId": str(fn),
                    "toNodeId": str(tn),
                    "relationshipType": str(rt),
                })
        data["edges"] = normalized_edges
        data.setdefault("schemaVersion", "2.0")
        return data

    # Legacy v1 conversion from topics[] and/or phases[].tasks[]
    nodes_by_id: Dict[str, Dict[str, Any]] = {}
    edge_pairs: set[tuple[str, str, str]] = set()
    completed_set = set(data.get("completedMilestones") or [])
    topic_statuses = dict(data.get("topic_statuses") or {})

    for edge in existing_edges:
        if not isinstance(edge, dict):
            continue
        fn = edge.get("fromNodeId") or edge.get("fromTopicId") or edge.get("from")
        tn = edge.get("toNodeId") or edge.get("toTopicId") or edge.get("to")
        rt = edge.get("relationshipType") or "prerequisite"
        if fn and tn:
            edge_pairs.add((str(fn), str(tn), str(rt)))

    for t in (data.get("topics") or []):
        if not isinstance(t, dict) or not t.get("id"):
            continue
        tid = str(t["id"])
        status = topic_statuses.get(tid) or t.get("status") or ("VERIFIED_COMPLETE" if tid in completed_set else "UNLOCKED")
        nodes_by_id[tid] = {
            "id": tid,
            "nodeType": "topic",
            "title": t.get("title", tid),
            "description": t.get("description", ""),
            "whyItMatters": t.get("whyItMatters", ""),
            "phaseTitle": t.get("phaseTitle", ""),
            "category": t.get("category") or t.get("phaseTitle") or "General",
            "difficulty": t.get("difficulty", "beginner"),
            "classification": "mandatory",
            "isOptional": False,
            "estimatedHours": float(t.get("estimatedHours", 2.0)),
            "status": status,
            "skipReason": t.get("skipReason"),
            "learningObjectives": list(t.get("learningObjectives") or []),
            "subtopics": list(t.get("subtopics") or []),
            "codeExample": t.get("codeExample"),
        }
        for dep in (t.get("prerequisiteTopicIds") or []):
            edge_pairs.add((str(dep), tid, "prerequisite"))

    normalized_phases = []
    for p_idx, phase in enumerate(existing_phases):
        if not isinstance(phase, dict):
            continue
        p_copy = dict(phase)
        p_id = p_copy.get("id") or f"phase_{p_idx + 1}"
        p_copy["id"] = p_id
        node_ids = list(p_copy.get("nodeIds") or [])

        for task in (p_copy.get("tasks") or []):
            if not isinstance(task, dict):
                continue
            tid = str(task.get("topicId") or task.get("id") or "")
            if not tid:
                continue
            if tid not in node_ids:
                node_ids.append(tid)
            if tid not in nodes_by_id:
                status = topic_statuses.get(tid) or task.get("status") or (
                    "VERIFIED_COMPLETE" if (task.get("isCompleted") or tid in completed_set) else "UNLOCKED"
                )
                nodes_by_id[tid] = {
                    "id": tid,
                    "nodeType": "topic",
                    "title": task.get("title", tid),
                    "description": task.get("description", ""),
                    "whyItMatters": task.get("instructions", ""),
                    "phaseId": p_id,
                    "phaseTitle": p_copy.get("title", ""),
                    "category": p_copy.get("title", "General"),
                    "difficulty": "beginner",
                    "classification": "mandatory",
                    "isOptional": False,
                    "estimatedHours": float(task.get("estimatedHours", 2.0)),
                    "status": status,
                    "skipReason": task.get("skipReason"),
                    "learningObjectives": list(task.get("learningObjectives") or []),
                    "assessmentCriteria": task.get("completionCriteria", ""),
                    "subtopics": list(task.get("subtopics") or []),
                    "codeExample": task.get("codeExample"),
                }
            for dep in (task.get("dependencies") or []):
                edge_pairs.add((str(dep), tid, "prerequisite"))

        p_copy["nodeIds"] = node_ids
        normalized_phases.append(p_copy)

    data["schemaVersion"] = data.get("schemaVersion") or "1.0"
    data["phases"] = normalized_phases
    data["nodes"] = list(nodes_by_id.values())
    data["edges"] = [
        {"fromNodeId": fn, "toNodeId": tn, "relationshipType": rt}
        for (fn, tn, rt) in sorted(edge_pairs)
        if fn in nodes_by_id and tn in nodes_by_id
    ]
    return data
