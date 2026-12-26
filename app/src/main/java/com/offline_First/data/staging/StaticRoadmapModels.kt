package com.offline_First.data.staging

import kotlinx.serialization.Serializable

@Serializable
data class LearningPathItem(
    val id: String,
    val title: String,
    val description: String,
    val iconKey: String,
    val category: String, // "Role-based" or "Skill-based"
    val level: String,
    val duration: String,
    val totalModules: Int,
    val totalProjects: Int,
    val isImplemented: Boolean = false
)

@Serializable
data class RoadmapLessonTopic(
    val id: String,
    val moduleId: String,
    val title: String,
    val summary: String,
    val estimatedMinutes: Int,
    val objectives: List<String>,
    val explanation: String,
    val codeSnippet: String,
    val keyTakeaways: List<String>
)

@Serializable
data class RoadmapModuleData(
    val id: String,
    val number: Int,
    val title: String,
    val description: String,
    val estimatedWeeks: String,
    val topics: List<RoadmapLessonTopic>
)

@Serializable
data class RoadmapProjectItem(
    val id: String,
    val title: String,
    val difficulty: String, // "Beginner", "Intermediate", "Advanced"
    val estimatedHours: Int,
    val description: String,
    val relevantSkills: List<String>,
    val deliverables: List<String>,
    val instructions: String
)

@Serializable
data class RoadmapFaqItem(
    val id: String,
    val question: String,
    val answer: String
)

@Serializable
data class VisualRoadmapNode(
    val id: String,
    val title: String,
    val section: String,
    val isMajor: Boolean = false,
    val objectives: List<String> = emptyList(),
    val explanation: String = "",
    val codeSnippet: String = "",
    val badge: String? = null
)

@Serializable
data class LessonPackItem(
    val id: String,
    val title: String,
    val description: String,
    val lessonCount: Int,
    val durationMinutes: Int,
    val category: String
)
