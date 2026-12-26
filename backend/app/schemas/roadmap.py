"""Roadmap-related Pydantic schemas"""

from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field


class RoadmapItemResponse(BaseModel):
    """Roadmap item in detail response"""
    id: str
    title: str
    description: Optional[str] = None
    course_id: Optional[str] = Field(None, alias="courseId")
    skills: Optional[List[str]] = None
    duration: Optional[str] = None
    
    model_config = ConfigDict(
        populate_by_name=True,
        from_attributes=True
    )


class RoadmapListResponse(BaseModel):
    """Roadmap in list view"""
    id: str
    title: str
    category: str
    description: str
    skills: List[str] = Field(default_factory=list)  # Aggregated from items
    level: str
    duration: str
    stages: int  # Calculated dynamically
    icon: str
    accent_theme: str = Field(alias="accentTheme")
    
    model_config = ConfigDict(
        populate_by_name=True,
        from_attributes=True
    )


class RoadmapDetailResponse(BaseModel):
    """Roadmap with full details including items"""
    id: str
    title: str
    category: str
    description: str
    level: str
    duration: str
    stages: int  # Calculated dynamically
    icon: str
    accent_theme: str = Field(alias="accentTheme")
    items: List[RoadmapItemResponse] = []
    
    model_config = ConfigDict(
        populate_by_name=True,
        from_attributes=True
    )


class SavedRoadmapActionResponse(BaseModel):
    """Response after saving or unsaving a roadmap"""
    success: bool = True
    message: str
    roadmap_id: str = Field(alias="roadmapId")
    is_saved: bool = Field(True, alias="isSaved")

    model_config = ConfigDict(populate_by_name=True)


class SavedRoadmapResponse(BaseModel):
    """Saved roadmap item with roadmap metadata for offline access"""
    id: str
    user_id: str = Field(alias="userId")
    roadmap_id: str = Field(alias="roadmapId")
    roadmap_type: str = Field("system", alias="roadmapType")
    saved_at: datetime = Field(alias="savedAt")
    title: str
    category: str
    description: str
    skills: List[str] = Field(default_factory=list)
    level: str
    duration: str
    stages: int = 0
    icon: str
    accent_theme: str = Field("primary", alias="accentTheme")

    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


class LearningPathItemSchema(BaseModel):
    id: str
    title: str
    description: str
    iconKey: str
    category: str
    level: str
    duration: str
    totalModules: int
    totalProjects: int
    isImplemented: bool = False


class LessonPackItemSchema(BaseModel):
    id: str
    title: str
    description: str
    lessonCount: int
    durationMinutes: int
    category: str


class RoadmapProjectItemSchema(BaseModel):
    id: str
    title: str
    difficulty: str
    estimatedHours: int
    description: str
    relevantSkills: List[str]
    deliverables: List[str]
    instructions: str


class RoadmapFaqItemSchema(BaseModel):
    id: str
    question: str
    answer: str


class VisualRoadmapNodeSchema(BaseModel):
    id: str
    title: str
    section: str
    isMajor: bool = False
    objectives: List[str] = Field(default_factory=list)
    explanation: str = ""
    codeSnippet: str = ""
    badge: Optional[str] = None


class RoadmapLessonTopicSchema(BaseModel):
    id: str
    moduleId: str
    title: str
    summary: str
    estimatedMinutes: int
    objectives: List[str]
    explanation: str
    codeSnippet: str
    keyTakeaways: List[str]


class RoadmapModuleDataSchema(BaseModel):
    id: str
    number: int
    title: str
    description: str
    estimatedWeeks: str
    topics: List[RoadmapLessonTopicSchema]


class PracticeQuestionSchema(BaseModel):
    id: str
    question: str
    options: List[str]
    correctIndex: int
    explanation: str


class PythonCodeExampleSchema(BaseModel):
    title: str
    code: str
    expectedOutput: str
    explanation: str


class PythonSubtopicSchema(BaseModel):
    title: str
    explanation: str
    keyPoints: List[str] = Field(default_factory=list)


class PythonTopicSchema(BaseModel):
    id: str
    moduleId: str
    title: str
    shortDescription: str
    overview: str
    learningObjectives: List[str]
    subtopics: List[PythonSubtopicSchema]
    codeExamples: List[PythonCodeExampleSchema]
    practiceQuestions: List[PracticeQuestionSchema]
    estimatedMinutes: int = 20


class PythonModuleSchema(BaseModel):
    id: str
    stageNumber: int
    title: str
    subtitle: str
    description: str
    iconKey: str = "python"
    topics: List[PythonTopicSchema]


class WebDevSubtopicSchema(BaseModel):
    title: str
    explanation: str
    keyPoints: List[str] = Field(default_factory=list)


class WebDevCodeExampleSchema(BaseModel):
    title: str
    language: str
    code: str
    expectedOutput: str
    explanation: str


class WebDevNodeSchema(BaseModel):
    id: str
    label: str
    subtitle: str = ""
    nodeType: str
    recommendation: str = "PERSONAL_RECOMMENDATION"
    parentId: Optional[str] = None
    category: str = "Frontend"
    overview: str = ""
    learningObjectives: List[str] = Field(default_factory=list)
    subtopics: List[WebDevSubtopicSchema] = Field(default_factory=list)
    codeExamples: List[WebDevCodeExampleSchema] = Field(default_factory=list)
    practiceQuestions: List[PracticeQuestionSchema] = Field(default_factory=list)
    estimatedMinutes: int = 20


class StaticCatalogResponse(BaseModel):
    """Curated static roadmap catalog tabs (role_based, skill_based, lesson_packs, learning_paths, projects)."""

    role_based_courses: List[str] = Field(default_factory=list, alias="roleBasedCourses")
    skill_based_courses: List[str] = Field(default_factory=list, alias="skillBasedCourses")
    learning_paths: List[LearningPathItemSchema] = Field(default_factory=list, alias="learningPaths")
    lesson_packs: List[LessonPackItemSchema] = Field(default_factory=list, alias="lessonPacks")
    projects: List[RoadmapProjectItemSchema] = Field(default_factory=list)

    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


class StaticRoadmapTrackResponse(BaseModel):
    """Full curated static roadmap payload (visual nodes, modules, FAQs, projects, webdev nodes)."""

    slug: str
    title: str
    description: str
    category: str
    visual_nodes: List[VisualRoadmapNodeSchema] = Field(default_factory=list, alias="visualNodes")
    staging_modules: List[RoadmapModuleDataSchema] = Field(default_factory=list, alias="stagingModules")
    study_modules: List[PythonModuleSchema] = Field(default_factory=list, alias="studyModules")
    webdev_nodes: List[WebDevNodeSchema] = Field(default_factory=list, alias="webdevNodes")
    faqs: List[RoadmapFaqItemSchema] = Field(default_factory=list)
    projects: List[RoadmapProjectItemSchema] = Field(default_factory=list)

    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


