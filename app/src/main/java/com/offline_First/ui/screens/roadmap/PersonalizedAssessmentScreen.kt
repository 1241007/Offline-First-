package com.offline_First.ui.screens.roadmap

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.viewmodel.compose.viewModel
import com.offline_First.domain.model.AssessmentPhase
import com.offline_First.domain.model.AssessmentQuestion
import com.offline_First.domain.model.AssessmentQuestionType
import com.offline_First.domain.model.AssessmentSpeaker
import com.offline_First.domain.model.TopicMasteryLevel
import com.offline_First.ui.theme.EduNovaAccent
import com.offline_First.ui.theme.EduNovaPrimary
import com.offline_First.ui.theme.EduNovaSuccess

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PersonalizedAssessmentScreen(
    onBack: () -> Unit,
    onRoadmapReady: () -> Unit,
    viewModel: PersonalizedRoadmapViewModel = viewModel(),
    isStudentMode: Boolean = false,
    board: String? = null,
    classGrade: String? = null,
    subject: String? = null
) {
    val uiState by viewModel.uiState.collectAsState()
    val session = uiState.assessmentState

    LaunchedEffect(isStudentMode, board, classGrade, subject) {
        viewModel.updateEducationContext(isStudentMode, board, classGrade, subject)
    }

    LaunchedEffect(Unit) {
        if (session == null) {
            viewModel.checkActiveAssessmentSession()
        }
    }

    LaunchedEffect(uiState.roadmapJustGenerated) {
        if (uiState.roadmapJustGenerated) {
            viewModel.consumeRoadmapGenerated()
            onRoadmapReady()
        }
    }

    // Auto-trigger roadmap generation when assessment completes
    var hasAutoTriggered by remember { mutableStateOf(false) }
    LaunchedEffect(session?.phase, session?.isComplete) {
        if (session != null &&
            session.phase == AssessmentPhase.SUMMARY &&
            session.isComplete &&
            !hasAutoTriggered &&
            !uiState.isGenerating &&
            session.correctionPrompt == null  // Don't auto-trigger if there's a correction prompt
        ) {
            hasAutoTriggered = true
            viewModel.generateRoadmap()
        }
    }

    val primaryColor = MaterialTheme.colorScheme.primary
    val surfaceColor = MaterialTheme.colorScheme.surface
    val onSurface = MaterialTheme.colorScheme.onSurface
    val onSurfaceVariant = MaterialTheme.colorScheme.onSurfaceVariant

    var selectedOptionIndex by remember { mutableStateOf<Int?>(null) }
    var selectedTextAnswer by remember { mutableStateOf("") }
    var hasAnsweredCurrent by remember { mutableStateOf(false) }

    LaunchedEffect(session?.currentQuestion?.id) {
        selectedOptionIndex = null
        selectedTextAnswer = ""
        hasAnsweredCurrent = false
    }

    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        topBar = {
            Surface(
                color = surfaceColor,
                tonalElevation = 2.dp,
                shadowElevation = 2.dp
            ) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .statusBarsPadding()
                ) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(horizontal = 12.dp, vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        IconButton(onClick = onBack) {
                            Icon(
                                imageVector = Icons.AutoMirrored.Filled.ArrowBack,
                                contentDescription = "Back",
                                tint = onSurface
                            )
                        }

                        Column(modifier = Modifier.weight(1f)) {
                            Text(
                                text = if (session != null) "${session.domain} Diagnostic Assessment" else "Personalized Learning Path",
                                style = MaterialTheme.typography.titleMedium,
                                fontWeight = FontWeight.Bold
                            )
                            Text(
                                text = when (session?.phase) {
                                    AssessmentPhase.PROFILE_COLLECTION -> "Phase 1: Learning Profile"
                                    AssessmentPhase.DIAGNOSTIC -> "Phase 2: Adaptive Knowledge Check"
                                    AssessmentPhase.SUMMARY -> "Phase 3: Diagnostic Insights"
                                    else -> "Step 1: Choose Course or Skill"
                                },
                                style = MaterialTheme.typography.bodySmall,
                                color = onSurfaceVariant
                            )
                        }

                        if (session != null && session.totalQuestions > 0) {
                            Text(
                                text = "${session.questionNumber}/${session.totalQuestions}",
                                style = MaterialTheme.typography.labelMedium,
                                color = primaryColor,
                                fontWeight = FontWeight.Bold,
                                modifier = Modifier.padding(end = 8.dp)
                            )
                        }
                    }

                    if (session != null && session.totalQuestions > 0) {
                        LinearProgressIndicator(
                            progress = { session.questionNumber.toFloat() / session.totalQuestions.toFloat() },
                            modifier = Modifier.fillMaxWidth(),
                            color = primaryColor,
                            trackColor = primaryColor.copy(alpha = 0.15f)
                        )
                    }
                }
            }
        }
    ) { padding ->
        if (session == null) {
            LazyColumn(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(padding)
                    .padding(horizontal = 20.dp, vertical = 16.dp),
                verticalArrangement = Arrangement.spacedBy(16.dp)
            ) {
                uiState.resumableSession?.let { resumable ->
                    item(key = "resumable_banner") {
                        Card(
                            modifier = Modifier.fillMaxWidth(),
                            shape = RoundedCornerShape(16.dp),
                            colors = CardDefaults.cardColors(containerColor = EduNovaPrimary.copy(alpha = 0.08f)),
                            border = BorderStroke(1.dp, EduNovaPrimary.copy(alpha = 0.3f))
                        ) {
                            Column(
                                modifier = Modifier.padding(16.dp),
                                verticalArrangement = Arrangement.spacedBy(8.dp)
                            ) {
                                Text(
                                    text = "Resume Unfinished Assessment: ${resumable.domain}",
                                    style = MaterialTheme.typography.titleSmall,
                                    fontWeight = FontWeight.Bold,
                                    color = EduNovaPrimary
                                )
                                Text(
                                    text = "You reached ${resumable.completenessPercentage}% progress. Pick up right where you left off.",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = onSurfaceVariant
                                )
                                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                    Button(onClick = { viewModel.resumeActiveSession() }) {
                                        Text("Resume Session")
                                    }
                                    TextButton(onClick = { viewModel.dismissResumableSession() }) {
                                        Text("Start Fresh")
                                    }
                                }
                            }
                        }
                    }
                }

                item {
                    Card(
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(20.dp),
                        colors = CardDefaults.cardColors(containerColor = surfaceColor),
                        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline.copy(alpha = 0.2f))
                    ) {
                        Column(
                            modifier = Modifier.padding(20.dp),
                            verticalArrangement = Arrangement.spacedBy(16.dp)
                        ) {
                            val effectiveStudentMode = isStudentMode || uiState.isStudentMode
                            val activeGrade = classGrade ?: uiState.classGrade
                            val activeBoard = board ?: uiState.board

                            Text(
                                text = if (effectiveStudentMode) {
                                    "What subject do you want to master?"
                                } else {
                                    "What do you want to learn?"
                                },
                                style = MaterialTheme.typography.titleLarge,
                                fontWeight = FontWeight.Bold
                            )
                            Text(
                                text = if (effectiveStudentMode) {
                                    val gradeLabel = activeGrade?.let { "Class $it" } ?: "Class 9–12"
                                    val boardLabel = activeBoard ?: "NCERT/CBSE"
                                    "Choose your $boardLabel $gradeLabel subject. EduNova builds an assessment and chapter-by-chapter roadmap grounded in your official syllabus."
                                } else {
                                    "Enter a career path or specific technology (e.g., Backend Developer, AI Engineer, Java Developer, Python). EduNova adapts questions from your learning history and builds an interactive roadmap.sh-style path."
                                },
                                style = MaterialTheme.typography.bodyMedium,
                                color = onSurfaceVariant
                            )

                            OutlinedTextField(
                                value = uiState.targetCourseInput,
                                onValueChange = { viewModel.updateCourseInput(it) },
                                label = { Text(if (effectiveStudentMode) "Class 9–12 Subject" else "Career Track, Language or Skill") },
                                placeholder = {
                                    Text(
                                        if (effectiveStudentMode) "e.g. Science, Physics, Mathematics"
                                        else "e.g. Backend Developer, Java Developer, ML Engineer"
                                    )
                                },
                                modifier = Modifier.fillMaxWidth(),
                                shape = RoundedCornerShape(12.dp),
                                singleLine = true,
                                isError = uiState.courseValidationError != null
                            )

                            if (uiState.courseValidationError != null) {
                                Text(
                                    text = uiState.courseValidationError!!,
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.error
                                )
                            }

                            Text(
                                text = if (effectiveStudentMode) {
                                    val gradeLabel = activeGrade?.let { "Class $it " } ?: ""
                                    "${activeBoard ?: "CBSE"} ${gradeLabel}Subjects:".trim()
                                } else {
                                    "Popular Career Tracks & Skills:"
                                },
                                style = MaterialTheme.typography.labelMedium,
                                fontWeight = FontWeight.SemiBold,
                                color = onSurfaceVariant
                            )

                            val chipOptions = if (effectiveStudentMode) {
                                listOf(
                                    "Science",
                                    "Mathematics",
                                    "Physics",
                                    "Chemistry",
                                    "Biology",
                                    "Social Science",
                                    "Computer Science",
                                    "English"
                                )
                            } else {
                                listOf(
                                    "Backend Developer",
                                    "Java Developer",
                                    "Python Developer",
                                    "Machine Learning Engineer",
                                    "Data Scientist",
                                    "Full Stack Developer",
                                    "AI Engineer",
                                    "React",
                                    "SQL",
                                    "Docker"
                                )
                            }

                            FlowRow(
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                                verticalArrangement = Arrangement.spacedBy(8.dp)
                            ) {
                                chipOptions.forEach { chip ->
                                    FilterChip(
                                        selected = uiState.targetCourseInput.equals(chip, ignoreCase = true),
                                        onClick = { viewModel.updateCourseInput(chip) },
                                        label = { Text(chip) },
                                        shape = RoundedCornerShape(8.dp)
                                    )
                                }
                            }

                            val displayError = uiState.courseValidationError ?: uiState.errorMessage
                            if (displayError != null) {
                                Surface(
                                    color = MaterialTheme.colorScheme.errorContainer.copy(alpha = 0.5f),
                                    shape = RoundedCornerShape(10.dp),
                                    modifier = Modifier.fillMaxWidth()
                                ) {
                                    Text(
                                        text = displayError,
                                        color = MaterialTheme.colorScheme.error,
                                        style = MaterialTheme.typography.bodySmall,
                                        modifier = Modifier.padding(12.dp)
                                    )
                                }
                                Spacer(modifier = Modifier.height(8.dp))
                            }

                            Button(
                                onClick = {
                                    val target = uiState.targetCourseInput.ifBlank { "React" }
                                    viewModel.validateAndStartAssessment(target)
                                },
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .height(52.dp),
                                shape = RoundedCornerShape(14.dp),
                                colors = ButtonDefaults.buttonColors(containerColor = primaryColor),
                                enabled = !uiState.isValidatingCourse && !uiState.isLoading
                            ) {
                                if (uiState.isValidatingCourse || uiState.isLoading) {
                                    CircularProgressIndicator(
                                        color = Color.White,
                                        modifier = Modifier.size(22.dp),
                                        strokeWidth = 2.dp
                                    )
                                    Spacer(modifier = Modifier.width(10.dp))
                                    Text("Validating & Preparing Assessment...")
                                } else {
                                    Text("Start Diagnostic Assessment", fontWeight = FontWeight.Bold)
                                }
                            }
                        }
                    }
                }
            }
        } else {
            LazyColumn(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(padding)
                    .padding(horizontal = 20.dp, vertical = 16.dp),
                verticalArrangement = Arrangement.spacedBy(16.dp)
            ) {
                // SUMMARY PHASE
                if (session.phase == AssessmentPhase.SUMMARY || session.isComplete) {
                    item(key = "summary_card") {
                        Card(
                            modifier = Modifier.fillMaxWidth(),
                            shape = RoundedCornerShape(20.dp),
                            colors = CardDefaults.cardColors(containerColor = surfaceColor),
                            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline.copy(alpha = 0.2f))
                        ) {
                            Column(
                                modifier = Modifier.padding(20.dp),
                                verticalArrangement = Arrangement.spacedBy(14.dp)
                            ) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Box(
                                        modifier = Modifier
                                            .size(44.dp)
                                            .background(EduNovaSuccess.copy(alpha = 0.15f), CircleShape),
                                        contentAlignment = Alignment.Center
                                    ) {
                                        Icon(
                                            Icons.Default.Check,
                                            contentDescription = null,
                                            tint = EduNovaSuccess,
                                            modifier = Modifier.size(24.dp)
                                        )
                                    }
                                    Spacer(modifier = Modifier.width(12.dp))
                                    Column {
                                        Text(
                                            text = "Assessment Completed!",
                                            style = MaterialTheme.typography.titleLarge,
                                            fontWeight = FontWeight.Bold
                                        )
                                        val evidenceCount = session.masteryMap.size.takeIf { it > 0 }
                                            ?: session.coveredDimensions.size.coerceAtLeast(session.completedSteps.size)
                                        val summarySubtitle = if (session.masteryMap.isNotEmpty()) {
                                            "Diagnostic evaluation gathered across $evidenceCount core topics."
                                        } else {
                                            "Profile & readiness captured across $evidenceCount dimensions."
                                        }
                                        Text(
                                            text = summarySubtitle,
                                            style = MaterialTheme.typography.bodySmall,
                                            color = onSurfaceVariant
                                        )
                                    }
                                }

                                HorizontalDivider()

                                if (session.masteryMap.isNotEmpty()) {
                                    Text(
                                        text = "Topic Mastery Evidence",
                                        style = MaterialTheme.typography.titleMedium,
                                        fontWeight = FontWeight.Bold
                                    )
                                } else {
                                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                        Text(
                                            text = "Captured Learning Profile",
                                            style = MaterialTheme.typography.titleMedium,
                                            fontWeight = FontWeight.Bold
                                        )
                                        session.goal?.let {
                                            Text("Goal: $it", style = MaterialTheme.typography.bodySmall, color = onSurfaceVariant)
                                        }
                                        session.targetLevel?.let {
                                            Text("Level: $it", style = MaterialTheme.typography.bodySmall, color = onSurfaceVariant)
                                        }
                                        session.weeklyHours?.let {
                                            Text("Weekly Pace: ${it.toInt()} hrs/week", style = MaterialTheme.typography.bodySmall, color = onSurfaceVariant)
                                        }
                                    }
                                }

                                session.masteryMap.values.forEach { mastery ->
                                    Row(
                                        modifier = Modifier.fillMaxWidth(),
                                        horizontalArrangement = Arrangement.SpaceBetween,
                                        verticalAlignment = Alignment.CenterVertically
                                    ) {
                                        Text(
                                            text = mastery.topicTag.replace("python_", "").replace("_", " ").replaceFirstChar { it.uppercase() },
                                            style = MaterialTheme.typography.bodyMedium,
                                            fontWeight = FontWeight.Medium
                                        )

                                        val (badgeColor, label) = when (mastery.masteryLevel) {
                                            TopicMasteryLevel.STRONG -> EduNovaSuccess to "Strong (Accelerated)"
                                            TopicMasteryLevel.ADEQUATE -> EduNovaPrimary to "Proficient"
                                            TopicMasteryLevel.WEAK -> EduNovaAccent to "Needs Practice"
                                            TopicMasteryLevel.UNKNOWN -> Color.Gray to "Insufficient Data"
                                        }

                                        Surface(
                                            shape = RoundedCornerShape(8.dp),
                                            color = badgeColor.copy(alpha = 0.15f)
                                        ) {
                                            Text(
                                                text = label,
                                                style = MaterialTheme.typography.labelSmall,
                                                color = badgeColor,
                                                fontWeight = FontWeight.Bold,
                                                modifier = Modifier.padding(horizontal = 8.dp, vertical = 4.dp)
                                            )
                                        }
                                    }
                                }

                                // Profile Inconsistency Prompt
                                session.correctionPrompt?.let { correction ->
                                    Spacer(modifier = Modifier.height(8.dp))
                                    Card(
                                        shape = RoundedCornerShape(14.dp),
                                        colors = CardDefaults.cardColors(containerColor = EduNovaAccent.copy(alpha = 0.1f)),
                                        border = BorderStroke(1.dp, EduNovaAccent.copy(alpha = 0.4f))
                                    ) {
                                        Column(
                                            modifier = Modifier.padding(14.dp),
                                            verticalArrangement = Arrangement.spacedBy(8.dp)
                                        ) {
                                            Row(verticalAlignment = Alignment.CenterVertically) {
                                                Icon(
                                                    Icons.Default.Info,
                                                    contentDescription = null,
                                                    tint = EduNovaAccent,
                                                    modifier = Modifier.size(18.dp)
                                                )
                                                Spacer(modifier = Modifier.width(6.dp))
                                                Text(
                                                    text = "Curriculum Recommendation",
                                                    style = MaterialTheme.typography.labelMedium,
                                                    color = EduNovaAccent,
                                                    fontWeight = FontWeight.Bold
                                                )
                                            }

                                            Text(
                                                text = correction.reason,
                                                style = MaterialTheme.typography.bodySmall
                                            )

                                            Row(
                                                modifier = Modifier.fillMaxWidth(),
                                                horizontalArrangement = Arrangement.End,
                                                verticalAlignment = Alignment.CenterVertically
                                            ) {
                                                TextButton(
                                                    onClick = {
                                                        viewModel.correctProfileField(correction.field, correction.suggestedValue)
                                                    }
                                                ) {
                                                    Text("Accept ${correction.suggestedValue}")
                                                }
                                            }
                                        }
                                    }
                                }

                                uiState.generationJob?.let { job ->
                                    Surface(
                                        color = primaryColor.copy(alpha = 0.08f),
                                        shape = RoundedCornerShape(12.dp),
                                        modifier = Modifier.fillMaxWidth()
                                    ) {
                                        Column(
                                            modifier = Modifier.padding(12.dp),
                                            verticalArrangement = Arrangement.spacedBy(6.dp)
                                        ) {
                                            Row(
                                                modifier = Modifier.fillMaxWidth(),
                                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                                                verticalAlignment = Alignment.CenterVertically
                                            ) {
                                                Text(
                                                    text = job.stageLabel.ifBlank { job.stage },
                                                    style = MaterialTheme.typography.labelMedium,
                                                    fontWeight = FontWeight.SemiBold,
                                                    color = primaryColor,
                                                    maxLines = 2,
                                                    overflow = TextOverflow.Ellipsis,
                                                    modifier = Modifier.weight(1f)
                                                )
                                                Text(
                                                    text = "${job.progressPct}% (Attempt ${job.attemptCount.coerceAtLeast(1)}/${job.maxAttempts})",
                                                    style = MaterialTheme.typography.labelSmall,
                                                    color = onSurfaceVariant,
                                                    maxLines = 1,
                                                    softWrap = false
                                                )
                                            }
                                            LinearProgressIndicator(
                                                progress = { (job.progressPct / 100f).coerceIn(0f, 1f) },
                                                modifier = Modifier.fillMaxWidth().height(6.dp).clip(RoundedCornerShape(3.dp)),
                                                color = if (job.status == "FAILED") MaterialTheme.colorScheme.error else primaryColor
                                            )
                                        }
                                    }
                                }

                                if (uiState.errorMessage != null) {
                                    Surface(
                                        color = MaterialTheme.colorScheme.errorContainer.copy(alpha = 0.5f),
                                        shape = RoundedCornerShape(10.dp),
                                        modifier = Modifier.fillMaxWidth()
                                    ) {
                                        Text(
                                            text = uiState.errorMessage!!,
                                            color = MaterialTheme.colorScheme.error,
                                            style = MaterialTheme.typography.bodySmall,
                                            modifier = Modifier.padding(12.dp)
                                        )
                                    }
                                }

                                Spacer(modifier = Modifier.height(8.dp))

                                val jobFailed = uiState.generationJob?.status == "FAILED"
                                if (jobFailed) {
                                    OutlinedButton(
                                        onClick = { viewModel.retryGeneration() },
                                        enabled = !uiState.isGenerating,
                                        shape = RoundedCornerShape(14.dp),
                                        modifier = Modifier.fillMaxWidth()
                                    ) {
                                        Icon(Icons.Default.Refresh, contentDescription = null)
                                        Spacer(modifier = Modifier.width(8.dp))
                                        Text("Retry Resumable Generation")
                                    }
                                }

                                Button(
                                    onClick = {
                                        if (jobFailed) viewModel.retryGeneration() else viewModel.generateRoadmap()
                                    },
                                    enabled = !uiState.isGenerating,
                                    shape = RoundedCornerShape(14.dp),
                                    modifier = Modifier.fillMaxWidth()
                                ) {
                                    if (uiState.isGenerating) {
                                        CircularProgressIndicator(
                                            modifier = Modifier.size(20.dp),
                                            color = Color.White,
                                            strokeWidth = 2.dp
                                        )
                                        Spacer(modifier = Modifier.width(8.dp))
                                        Text(uiState.generationJob?.stageLabel?.takeIf { it.isNotBlank() } ?: "Building Personalized Roadmap...")
                                    } else {
                                        Icon(Icons.Default.AutoAwesome, contentDescription = null)
                                        Spacer(modifier = Modifier.width(8.dp))
                                        Text("Generate My Personalized Roadmap")
                                    }
                                }
                            }
                        }
                    }
                } else {
                    // QUESTION PRESENTATION (Profile or Diagnostic)
                    val question = session.currentQuestion ?: AssessmentQuestion(
                        id = session.currentStepId ?: "step_${session.completedSteps.size + 1}",
                        topicTag = "general",
                        questionType = AssessmentQuestionType.MULTIPLE_CHOICE,
                        prompt = session.latestMessage ?: "Please select an option to continue:",
                        options = session.options
                    )
                    item(key = question.id) {
                            Card(
                                modifier = Modifier.fillMaxWidth(),
                                shape = RoundedCornerShape(20.dp),
                                colors = CardDefaults.cardColors(containerColor = surfaceColor),
                                border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline.copy(alpha = 0.2f))
                            ) {
                                Column(
                                    modifier = Modifier.padding(20.dp),
                                    verticalArrangement = Arrangement.spacedBy(14.dp)
                                ) {
                                    // Question Header
                                    Row(
                                        modifier = Modifier.fillMaxWidth(),
                                        horizontalArrangement = Arrangement.SpaceBetween,
                                        verticalAlignment = Alignment.CenterVertically
                                    ) {
                                        Surface(
                                            shape = RoundedCornerShape(8.dp),
                                            color = primaryColor.copy(alpha = 0.1f)
                                        ) {
                                            Text(
                                                text = when (question.questionType) {
                                                    AssessmentQuestionType.CODE_OUTPUT -> "Code Output Prediction"
                                                    AssessmentQuestionType.DEBUGGING -> "Debugging"
                                                    else -> "Multiple Choice"
                                                },
                                                style = MaterialTheme.typography.labelSmall,
                                                color = primaryColor,
                                                fontWeight = FontWeight.Bold,
                                                modifier = Modifier.padding(horizontal = 8.dp, vertical = 4.dp)
                                            )
                                        }

                                        if (session.phase == AssessmentPhase.DIAGNOSTIC) {
                                            Text(
                                                text = "Difficulty Level: ${question.difficultyLevel}",
                                                style = MaterialTheme.typography.labelSmall,
                                                color = onSurfaceVariant
                                            )
                                        }
                                    }

                                    // Prompt
                                    Text(
                                        text = question.prompt,
                                        style = MaterialTheme.typography.titleMedium,
                                        fontWeight = FontWeight.Bold,
                                        lineHeight = 24.sp
                                    )

                                    // Code Snippet Box (if present)
                                    question.codeSnippet?.let { snippet ->
                                        Surface(
                                            shape = RoundedCornerShape(12.dp),
                                            color = Color(0xFF1E1E1E),
                                            modifier = Modifier.fillMaxWidth()
                                        ) {
                                            Text(
                                                text = snippet,
                                                fontFamily = FontFamily.Monospace,
                                                fontSize = 13.sp,
                                                color = Color(0xFFE0E0E0),
                                                lineHeight = 18.sp,
                                                modifier = Modifier.padding(14.dp)
                                            )
                                        }
                                    }

                                    // Options List
                                    question.options.forEachIndexed { index, optionText ->
                                        val isSelected = selectedOptionIndex == index
                                        val isCorrect = question.correctOptionIndex == index

                                        val (btnBorder, btnBg) = when {
                                            hasAnsweredCurrent && isCorrect ->
                                                BorderStroke(1.5.dp, EduNovaSuccess) to EduNovaSuccess.copy(alpha = 0.12f)
                                            hasAnsweredCurrent && isSelected && !isCorrect ->
                                                BorderStroke(1.5.dp, MaterialTheme.colorScheme.error) to MaterialTheme.colorScheme.error.copy(alpha = 0.1f)
                                            isSelected ->
                                                BorderStroke(1.5.dp, primaryColor) to primaryColor.copy(alpha = 0.08f)
                                            else ->
                                                BorderStroke(1.dp, MaterialTheme.colorScheme.outline.copy(alpha = 0.3f)) to surfaceColor
                                        }

                                        Surface(
                                            modifier = Modifier
                                                .fillMaxWidth()
                                                .clickable(enabled = !hasAnsweredCurrent) {
                                                    selectedOptionIndex = index
                                                    selectedTextAnswer = optionText
                                                },
                                            shape = RoundedCornerShape(14.dp),
                                            border = btnBorder,
                                            color = btnBg
                                        ) {
                                            Row(
                                                modifier = Modifier.padding(14.dp),
                                                verticalAlignment = Alignment.CenterVertically
                                            ) {
                                                Box(
                                                    modifier = Modifier
                                                        .size(24.dp)
                                                        .background(
                                                            if (isSelected) primaryColor else Color.Transparent,
                                                            CircleShape
                                                        ),
                                                    contentAlignment = Alignment.Center
                                                ) {
                                                    Text(
                                                        text = ('A' + index).toString(),
                                                        color = if (isSelected) Color.White else onSurfaceVariant,
                                                        fontWeight = FontWeight.Bold,
                                                        fontSize = 12.sp
                                                    )
                                                }
                                                Spacer(modifier = Modifier.width(12.dp))
                                                Text(
                                                    text = optionText,
                                                    style = MaterialTheme.typography.bodyMedium,
                                                    color = onSurface
                                                )
                                            }
                                        }
                                    }

                                    // Free-text input when supported or no MCQ options
                                    if (question.allowFreeText || question.options.isEmpty()) {
                                        OutlinedTextField(
                                            value = selectedTextAnswer,
                                            onValueChange = {
                                                selectedTextAnswer = it
                                                if (it.isNotBlank()) selectedOptionIndex = null
                                            },
                                            label = {
                                                Text(
                                                    if (question.options.isEmpty()) "Your answer"
                                                    else "Or type your own detailed answer (optional)"
                                                )
                                            },
                                            placeholder = { Text("Describe your experience, goal, or answer...") },
                                            enabled = !hasAnsweredCurrent && !uiState.isSubmittingAnswer,
                                            modifier = Modifier.fillMaxWidth(),
                                            shape = RoundedCornerShape(12.dp),
                                            minLines = if (question.options.isEmpty()) 2 else 1,
                                            maxLines = 4
                                        )
                                    }

                                    // Feedback explanation card (shown after answering in diagnostic mode)
                                    if (hasAnsweredCurrent && question.explanation.isNotEmpty()) {
                                        Card(
                                            shape = RoundedCornerShape(12.dp),
                                            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.5f))
                                        ) {
                                            Row(
                                                modifier = Modifier.padding(12.dp),
                                                verticalAlignment = Alignment.Top
                                            ) {
                                                Icon(
                                                    Icons.Default.Lightbulb,
                                                    contentDescription = null,
                                                    tint = primaryColor,
                                                    modifier = Modifier.size(20.dp)
                                                )
                                                Spacer(modifier = Modifier.width(8.dp))
                                                Text(
                                                    text = question.explanation,
                                                    style = MaterialTheme.typography.bodySmall,
                                                    color = onSurface
                                                )
                                            }
                                        }
                                    }

                                    Spacer(modifier = Modifier.height(8.dp))

                                    val canSubmit = (selectedOptionIndex != null || selectedTextAnswer.isNotBlank()) && !uiState.isSubmittingAnswer

                                    // Action Button
                                    if (!hasAnsweredCurrent) {
                                        Button(
                                            onClick = {
                                                if (session.phase == AssessmentPhase.DIAGNOSTIC && question.correctOptionIndex != null && selectedOptionIndex != null) {
                                                    hasAnsweredCurrent = true
                                                } else {
                                                    viewModel.submitAnswer(
                                                        answer = selectedTextAnswer,
                                                        quizSelectedIndex = selectedOptionIndex
                                                    )
                                                }
                                            },
                                            enabled = canSubmit,
                                            shape = RoundedCornerShape(14.dp),
                                            modifier = Modifier.fillMaxWidth()
                                        ) {
                                            Text(if (session.phase == AssessmentPhase.DIAGNOSTIC) "Submit Answer" else "Next")
                                        }
                                    } else {
                                        Button(
                                            onClick = {
                                                viewModel.submitAnswer(
                                                    answer = selectedTextAnswer,
                                                    quizSelectedIndex = selectedOptionIndex
                                                )
                                            },
                                            enabled = !uiState.isSubmittingAnswer,
                                            shape = RoundedCornerShape(14.dp),
                                            modifier = Modifier.fillMaxWidth()
                                        ) {
                                            Text("Continue")
                                        }
                                    }
                                }
                            }
                        }

                    val learnerAnswers = session.messages.mapIndexedNotNull { idx, msg ->
                        if (msg.speaker == AssessmentSpeaker.LEARNER) idx to msg else null
                    }
                    if (learnerAnswers.isNotEmpty()) {
                        item(key = "edit_previous_answers") {
                            var editingTurnIdx by remember { mutableStateOf<Int?>(null) }
                            var editDraft by remember { mutableStateOf("") }

                            Card(
                                modifier = Modifier.fillMaxWidth(),
                                shape = RoundedCornerShape(16.dp),
                                colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.35f))
                            ) {
                                Column(
                                    modifier = Modifier.padding(14.dp),
                                    verticalArrangement = Arrangement.spacedBy(8.dp)
                                ) {
                                    Text(
                                        text = "Your Answers (Tap to Edit)",
                                        style = MaterialTheme.typography.labelLarge,
                                        fontWeight = FontWeight.Bold
                                    )
                                    learnerAnswers.takeLast(5).forEach { (msgIdx, msg) ->
                                        Row(
                                            modifier = Modifier
                                                .fillMaxWidth()
                                                .clickable {
                                                    editingTurnIdx = msgIdx
                                                    editDraft = msg.text
                                                }
                                                .padding(vertical = 4.dp),
                                            verticalAlignment = Alignment.CenterVertically,
                                            horizontalArrangement = Arrangement.SpaceBetween
                                        ) {
                                            Text(
                                                text = msg.text,
                                                style = MaterialTheme.typography.bodySmall,
                                                modifier = Modifier.weight(1f)
                                            )
                                            Icon(
                                                Icons.Default.Edit,
                                                contentDescription = "Edit answer",
                                                tint = primaryColor,
                                                modifier = Modifier.size(16.dp)
                                            )
                                        }
                                    }
                                }
                            }

                            if (editingTurnIdx != null) {
                                AlertDialog(
                                    onDismissRequest = { editingTurnIdx = null },
                                    title = { Text("Update Answer") },
                                    text = {
                                        OutlinedTextField(
                                            value = editDraft,
                                            onValueChange = { editDraft = it },
                                            singleLine = false,
                                            maxLines = 3,
                                            modifier = Modifier.fillMaxWidth()
                                        )
                                    },
                                    confirmButton = {
                                        TextButton(
                                            onClick = {
                                                val tIdx = editingTurnIdx
                                                editingTurnIdx = null
                                                if (tIdx != null && editDraft.isNotBlank()) {
                                                    viewModel.editAssessmentAnswer(turnIndex = tIdx, newAnswer = editDraft)
                                                }
                                            }
                                        ) { Text("Save") }
                                    },
                                    dismissButton = {
                                        TextButton(onClick = { editingTurnIdx = null }) { Text("Cancel") }
                                    }
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}
