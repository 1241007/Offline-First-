package com.offline_First.ui.screens.roadmap

import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.TransformOrigin
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.offline_First.domain.model.EdgeRelationshipType
import com.offline_First.domain.model.NodeType
import com.offline_First.domain.model.PersonalizedRoadmapDetail
import com.offline_First.domain.model.PersonalizedRoadmapEdge
import com.offline_First.domain.model.PersonalizedRoadmapTopic
import com.offline_First.domain.model.PersonalizedTopicStatus
import com.offline_First.domain.model.TopicClassification
import com.offline_First.ui.theme.EduNovaAccent
import com.offline_First.ui.theme.EduNovaPrimary
import com.offline_First.ui.theme.EduNovaSecondary
import com.offline_First.ui.theme.EduNovaSuccess
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sin

internal data class PositionedNode(
    val topic: PersonalizedRoadmapTopic,
    val xDp: Float,
    val yDp: Float,
    val widthDp: Float,
    val heightDp: Float,
    val tier: Int
) {
    val centerX: Float get() = xDp + widthDp / 2f
    val centerY: Float get() = yDp + heightDp / 2f
    val topCenterY: Float get() = yDp
    val bottomCenterY: Float get() = yDp + heightDp
}

internal data class PhaseBand(
    val title: String,
    val topDp: Float,
    val heightDp: Float
)

internal data class RoadmapGraphLayout(
    val nodes: Map<String, PositionedNode>,
    val edges: List<PersonalizedRoadmapEdge>,
    val parentChildLinks: List<Pair<String, String>>,
    val phaseBands: List<PhaseBand>,
    val canvasWidthDp: Float,
    val canvasHeightDp: Float
)

internal enum class GraphNodeFilter(val label: String) {
    ALL("All"),
    MANDATORY("Core"),
    OPTIONAL("Optional / Spec"),
    PROJECTS("Projects & Checkpoints")
}

/**
 * Pure hierarchical roadmap.sh-style multi-track DAG layout engine.
 * - Spine nodes (`topic`, `project`, `checkpoint`, `career_milestone`) are ordered topologically
 *   along `PREREQUISITE` edges (breaking cycles safely if any).
 * - `subtopic` nodes attach cleanly on left/right branches beside their `parentTopicId` spine node.
 * - Guarantees strictly non-overlapping positive bounding coordinates across large 40–120 node graphs.
 */
internal fun computeRoadmapShLayout(
    topics: List<PersonalizedRoadmapTopic>,
    edges: List<PersonalizedRoadmapEdge>
): RoadmapGraphLayout {
    if (topics.isEmpty()) {
        return RoadmapGraphLayout(
            nodes = emptyMap(),
            edges = emptyList(),
            parentChildLinks = emptyList(),
            phaseBands = emptyList(),
            canvasWidthDp = 420f,
            canvasHeightDp = 420f
        )
    }

    val topicById = topics.associateBy { it.id }

    // Effective prerequisite edges: PREREQUISITE edges take precedence; fallback to topic.prerequisiteTopicIds.
    val explicitPrereqEdges = edges.filter { it.relationshipType == EdgeRelationshipType.PREREQUISITE }
    val prereqsByTarget = mutableMapOf<String, MutableSet<String>>()
    topics.forEach { t -> prereqsByTarget[t.id] = mutableSetOf() }

    if (explicitPrereqEdges.isNotEmpty()) {
        explicitPrereqEdges.forEach { edge ->
            if (topicById.containsKey(edge.fromTopicId) &&
                topicById.containsKey(edge.toTopicId) &&
                edge.fromTopicId != edge.toTopicId
            ) {
                prereqsByTarget.getOrPut(edge.toTopicId) { mutableSetOf() }.add(edge.fromTopicId)
            }
        }
    } else {
        topics.forEach { t ->
            t.prerequisiteTopicIds.forEach { dep ->
                if (topicById.containsKey(dep) && dep != t.id) {
                    prereqsByTarget.getOrPut(t.id) { mutableSetOf() }.add(dep)
                }
            }
        }
    }

    // Separate subtopics with a valid parentTopicId so they fan cleanly beside their parent node.
    val subtopicsByParent = topics
        .filter { it.nodeType == NodeType.SUBTOPIC && !it.parentTopicId.isNullOrBlank() && topicById.containsKey(it.parentTopicId) }
        .groupBy { it.parentTopicId!! }

    val spineTopics = topics.filter { t ->
        !(t.nodeType == NodeType.SUBTOPIC && !t.parentTopicId.isNullOrBlank() && topicById.containsKey(t.parentTopicId))
    }

    // Kahn's topological depth calculation over spine nodes (with cycle guard).
    val tierMap = mutableMapOf<String, Int>()
    val remaining = spineTopics.map { it.id }.toMutableSet()
    var safety = 0
    while (remaining.isNotEmpty() && safety <= spineTopics.size + 4) {
        safety++
        var progressed = false
        val snapshot = remaining.toList()
        for (id in snapshot) {
            val deps = prereqsByTarget[id].orEmpty().filter { it in remaining }
            if (deps.isEmpty()) {
                val allDeps = prereqsByTarget[id].orEmpty()
                val maxParentTier = allDeps.mapNotNull { tierMap[it] }.maxOrNull() ?: -1
                tierMap[id] = maxParentTier + 1
                remaining.remove(id)
                progressed = true
            }
        }
        if (!progressed && remaining.isNotEmpty()) {
            // Break cycle deterministically using recommendedOrder
            val fallbackId = remaining.minByOrNull { topicById[it]?.recommendedOrder ?: 0 } ?: remaining.first()
            val maxParentTier = prereqsByTarget[fallbackId].orEmpty().mapNotNull { tierMap[it] }.maxOrNull() ?: -1
            tierMap[fallbackId] = maxParentTier + 1
            remaining.remove(fallbackId)
        }
    }

    val tierGroups = spineTopics.groupBy { tierMap[it.id] ?: 0 }.toSortedMap()

    val spineWidth = 210f
    val spineHeight = 84f
    val subWidth = 166f
    val subHeight = 56f
    val horizontalSubGap = 24f
    val columnGap = 44f
    val rowGap = 64f
    val outerPadX = 64f
    val outerPadY = 72f

    // Group clusters width per spine node (accounting for left/right subtopic wings).
    fun clusterWidth(spineId: String): Float {
        val subs = subtopicsByParent[spineId].orEmpty()
        return when {
            subs.isEmpty() -> spineWidth
            subs.size == 1 -> spineWidth + horizontalSubGap + subWidth
            else -> subWidth + horizontalSubGap + spineWidth + horizontalSubGap + subWidth
        }
    }

    val rowWidths = tierGroups.mapValues { (_, list) ->
        list.sumOf { clusterWidth(it.id).toDouble() }.toFloat() + (list.size - 1).coerceAtLeast(0) * columnGap
    }
    val maxRowWidth = (rowWidths.values.maxOrNull() ?: spineWidth).coerceAtLeast(420f)
    val canvasWidth = maxRowWidth + outerPadX * 2f

    val positioned = mutableMapOf<String, PositionedNode>()
    val parentChildLinks = mutableListOf<Pair<String, String>>()
    val phaseBands = mutableListOf<PhaseBand>()

    var currentY = outerPadY
    var activePhaseTitle: String? = null
    var phaseStartY = currentY

    tierGroups.forEach { (tierIdx, rowNodesRaw) ->
        val rowNodes = rowNodesRaw.sortedWith(
            compareBy<PersonalizedRoadmapTopic>({ it.recommendedOrder }, { it.classification.ordinal }, { it.title })
        )

        val primaryPhase = rowNodes.firstNotNullOfOrNull { it.phaseTitle.takeIf { p -> p.isNotBlank() } }
        if (primaryPhase != null && primaryPhase != activePhaseTitle) {
            if (activePhaseTitle != null) {
                phaseBands.add(PhaseBand(activePhaseTitle!!, phaseStartY - 24f, (currentY - phaseStartY).coerceAtLeast(110f)))
            }
            activePhaseTitle = primaryPhase
            phaseStartY = currentY
        }

        val maxSubPairs = rowNodes.maxOfOrNull { t ->
            val count = subtopicsByParent[t.id]?.size ?: 0
            (count + 1) / 2
        } ?: 0
        val rowBlockHeight = max(spineHeight, maxSubPairs * (subHeight + 12f))

        val rowWidth = rowWidths[tierIdx] ?: spineWidth
        var cursorX = (canvasWidth - rowWidth) / 2f

        rowNodes.forEach { spine ->
            val subs = subtopicsByParent[spine.id].orEmpty()
            val cWidth = clusterWidth(spine.id)
            val spineX = when {
                subs.size >= 2 -> cursorX + subWidth + horizontalSubGap
                else -> cursorX
            }
            val spineY = currentY + (rowBlockHeight - spineHeight) / 2f
            positioned[spine.id] = PositionedNode(
                topic = spine,
                xDp = spineX,
                yDp = spineY,
                widthDp = spineWidth,
                heightDp = spineHeight,
                tier = tierIdx
            )

            // Split subtopics into right / left balanced wings
            val leftSubs = mutableListOf<PersonalizedRoadmapTopic>()
            val rightSubs = mutableListOf<PersonalizedRoadmapTopic>()
            subs.forEachIndexed { idx, sub ->
                if (subs.size >= 2 && idx % 2 == 1) {
                    leftSubs.add(sub)
                } else {
                    rightSubs.add(sub)
                }
            }

            rightSubs.forEachIndexed { i, sub ->
                val sx = spineX + spineWidth + horizontalSubGap
                val sy = currentY + i * (subHeight + 12f)
                positioned[sub.id] = PositionedNode(
                    topic = sub,
                    xDp = sx,
                    yDp = sy,
                    widthDp = subWidth,
                    heightDp = subHeight,
                    tier = tierIdx
                )
                parentChildLinks.add(spine.id to sub.id)
            }

            leftSubs.forEachIndexed { i, sub ->
                val sx = cursorX
                val sy = currentY + i * (subHeight + 12f)
                positioned[sub.id] = PositionedNode(
                    topic = sub,
                    xDp = sx,
                    yDp = sy,
                    widthDp = subWidth,
                    heightDp = subHeight,
                    tier = tierIdx
                )
                parentChildLinks.add(spine.id to sub.id)
            }

            cursorX += cWidth + columnGap
        }

        currentY += rowBlockHeight + rowGap
    }

    if (activePhaseTitle != null) {
        phaseBands.add(PhaseBand(activePhaseTitle!!, phaseStartY - 24f, (currentY - phaseStartY).coerceAtLeast(110f)))
    }

    // Collect effective display edges
    val displayEdges = if (edges.isNotEmpty()) {
        edges.filter { positioned.containsKey(it.fromTopicId) && positioned.containsKey(it.toTopicId) }
    } else {
        prereqsByTarget.flatMap { (toId, fromIds) ->
            fromIds.map { fromId ->
                PersonalizedRoadmapEdge(fromTopicId = fromId, toTopicId = toId, relationshipType = EdgeRelationshipType.PREREQUISITE)
            }
        }
    }

    val canvasHeight = (currentY + outerPadY).coerceAtLeast(480f)
    return RoadmapGraphLayout(
        nodes = positioned,
        edges = displayEdges,
        parentChildLinks = parentChildLinks,
        phaseBands = phaseBands,
        canvasWidthDp = canvasWidth,
        canvasHeightDp = canvasHeight
    )
}

/**
 * Interactive 2D Navigable roadmap.sh-style DAG Graph Canvas.
 */
@Composable
fun PersonalizedNavigableGraphView(
    roadmap: PersonalizedRoadmapDetail,
    selectedTopicId: String?,
    onTopicSelected: (PersonalizedRoadmapTopic) -> Unit,
    modifier: Modifier = Modifier
) {
    var scale by remember(roadmap.id) { mutableFloatStateOf(0.82f) }
    var offsetX by remember(roadmap.id) { mutableFloatStateOf(0f) }
    var offsetY by remember(roadmap.id) { mutableFloatStateOf(0f) }
    var viewportSize by remember { mutableStateOf(IntSize(1080, 1200)) }
    var activeFilter by remember { mutableStateOf(GraphNodeFilter.ALL) }
    var showLegend by remember { mutableStateOf(false) }

    val animatedScale by animateFloatAsState(targetValue = scale, label = "graphScale")
    val density = LocalDensity.current

    val layout = remember(roadmap.topics, roadmap.edges) {
        computeRoadmapShLayout(roadmap.topics, roadmap.edges)
    }

    // Center horizontally when viewport changes on first load
    LaunchedEffect(roadmap.id, viewportSize.width, layout.canvasWidthDp) {
        if (viewportSize.width > 0) {
            val canvasPx = with(density) { layout.canvasWidthDp.dp.toPx() } * scale
            offsetX = ((viewportSize.width - canvasPx) / 2f).coerceIn(-canvasPx, viewportSize.width.toFloat())
            offsetY = 16f
        }
    }

    fun fitToViewport() {
        val canvasWPx = with(density) { layout.canvasWidthDp.dp.toPx() }.coerceAtLeast(1f)
        val canvasHPx = with(density) { layout.canvasHeightDp.dp.toPx() }.coerceAtLeast(1f)
        val vw = viewportSize.width.toFloat().coerceAtLeast(300f)
        val vh = viewportSize.height.toFloat().coerceAtLeast(300f)
        val fitted = min(vw / canvasWPx, vh / canvasHPx).coerceIn(0.28f, 1.3f)
        scale = fitted
        offsetX = (vw - canvasWPx * fitted) / 2f
        offsetY = 12f
    }

    fun jumpToNextRecommended() {
        val targetTopic = roadmap.recommendedNextTopic ?: roadmap.topics.firstOrNull() ?: return
        val pos = layout.nodes[targetTopic.id] ?: return
        val targetScale = 0.95f
        scale = targetScale
        val cxPx = with(density) { pos.centerX.dp.toPx() } * targetScale
        val cyPx = with(density) { pos.centerY.dp.toPx() } * targetScale
        offsetX = viewportSize.width / 2f - cxPx
        offsetY = viewportSize.height / 2f - cyPx
        onTopicSelected(targetTopic)
    }

    fun matchesFilter(topic: PersonalizedRoadmapTopic): Boolean = when (activeFilter) {
        GraphNodeFilter.ALL -> true
        GraphNodeFilter.MANDATORY -> topic.classification == TopicClassification.MANDATORY && !topic.isOptional
        GraphNodeFilter.OPTIONAL -> topic.isOptional || topic.classification != TopicClassification.MANDATORY
        GraphNodeFilter.PROJECTS -> topic.nodeType in setOf(
            NodeType.PROJECT,
            NodeType.CHECKPOINT,
            NodeType.CAREER_MILESTONE
        )
    }

    Column(modifier = modifier.fillMaxSize()) {
        // --- Filter Strip ---
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .horizontalScroll(rememberScrollState())
                .padding(horizontal = 12.dp, vertical = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            GraphNodeFilter.entries.forEach { filter ->
                FilterChip(
                    selected = activeFilter == filter,
                    onClick = { activeFilter = filter },
                    label = { Text(filter.label, style = MaterialTheme.typography.labelSmall) }
                )
            }
            Spacer(modifier = Modifier.width(4.dp))
            AssistChip(
                onClick = { jumpToNextRecommended() },
                leadingIcon = { Icon(Icons.Default.MyLocation, null, modifier = Modifier.size(16.dp)) },
                label = { Text("Jump to Next", style = MaterialTheme.typography.labelSmall) }
            )
        }

        // --- Pan & Zoom Interactive Graph Viewport ---
        Box(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .padding(horizontal = 8.dp)
                .clip(RoundedCornerShape(16.dp))
                .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.22f))
                .onSizeChanged { viewportSize = it }
                .pointerInput(roadmap.id) {
                    detectTransformGestures { _, pan, zoom, _ ->
                        scale = (scale * zoom).coerceIn(0.25f, 2.5f)
                        offsetX += pan.x
                        offsetY += pan.y
                    }
                }
        ) {
            Box(
                modifier = Modifier
                    .size(layout.canvasWidthDp.dp, layout.canvasHeightDp.dp)
                    .graphicsLayer {
                        transformOrigin = TransformOrigin(0f, 0f)
                        scaleX = animatedScale
                        scaleY = animatedScale
                        translationX = offsetX
                        translationY = offsetY
                    }
            ) {
                // 1. Phase bands + typed DAG edges drawn directly in the virtual canvas coordinate space
                Canvas(modifier = Modifier.fillMaxSize()) {
                    // Phase Swimlanes
                    layout.phaseBands.forEachIndexed { idx, band ->
                        val bandColor = if (idx % 2 == 0) {
                            EduNovaPrimary.copy(alpha = 0.04f)
                        } else {
                            EduNovaSecondary.copy(alpha = 0.04f)
                        }
                        drawRoundRect(
                            color = bandColor,
                            topLeft = Offset(16.dp.toPx(), band.topDp.dp.toPx()),
                            size = androidx.compose.ui.geometry.Size(
                                (layout.canvasWidthDp - 32f).dp.toPx(),
                                band.heightDp.dp.toPx()
                            ),
                            cornerRadius = CornerRadius(14.dp.toPx(), 14.dp.toPx())
                        )
                    }

                    // Parent Topic -> Subtopic dotted branches
                    layout.parentChildLinks.forEach { (parentId, childId) ->
                        val p = layout.nodes[parentId] ?: return@forEach
                        val c = layout.nodes[childId] ?: return@forEach
                        val pAttachX = if (c.centerX >= p.centerX) p.xDp + p.widthDp else p.xDp
                        val cAttachX = if (c.centerX >= p.centerX) c.xDp else c.xDp + c.widthDp
                        val start = Offset(pAttachX.dp.toPx(), p.centerY.dp.toPx())
                        val end = Offset(cAttachX.dp.toPx(), c.centerY.dp.toPx())
                        val midX = (start.x + end.x) / 2f
                        val path = Path().apply {
                            moveTo(start.x, start.y)
                            cubicTo(midX, start.y, midX, end.y, end.x, end.y)
                        }
                        drawPath(
                            path = path,
                            color = EduNovaSecondary.copy(alpha = 0.55f),
                            style = Stroke(
                                width = 2.dp.toPx(),
                                cap = StrokeCap.Round,
                                pathEffect = PathEffect.dashPathEffect(floatArrayOf(10f, 8f), 0f)
                            )
                        )
                    }

                    // Canonical Directed Edges
                    layout.edges.forEach { edge ->
                        val fromPos = layout.nodes[edge.fromTopicId] ?: return@forEach
                        val toPos = layout.nodes[edge.toTopicId] ?: return@forEach

                        val start = Offset(fromPos.centerX.dp.toPx(), fromPos.bottomCenterY.dp.toPx())
                        val end = Offset(toPos.centerX.dp.toPx(), toPos.topCenterY.dp.toPx())
                        val controlY = (start.y + end.y) / 2f

                        val path = Path().apply {
                            moveTo(start.x, start.y)
                            cubicTo(start.x, controlY, end.x, controlY, end.x, end.y)
                        }

                        val isCompletedPath = fromPos.topic.status.isDone && toPos.topic.status != PersonalizedTopicStatus.LOCKED
                        val edgeColor = when (edge.relationshipType) {
                            EdgeRelationshipType.PREREQUISITE ->
                                if (isCompletedPath) EduNovaSuccess else EduNovaPrimary.copy(alpha = 0.72f)
                            EdgeRelationshipType.RECOMMENDED_NEXT -> EduNovaSecondary.copy(alpha = 0.78f)
                            EdgeRelationshipType.ALTERNATIVE_BRANCH,
                            EdgeRelationshipType.OPTIONAL_SPECIALIZATION -> EduNovaAccent.copy(alpha = 0.68f)
                            EdgeRelationshipType.PROJECT_MILESTONE -> Color(0xFFF59E0B).copy(alpha = 0.8f)
                        }
                        val isDashed = edge.relationshipType != EdgeRelationshipType.PREREQUISITE
                        val strokeWidth = if (edge.relationshipType == EdgeRelationshipType.PREREQUISITE) 2.8.dp.toPx() else 2.dp.toPx()

                        drawPath(
                            path = path,
                            color = edgeColor,
                            style = Stroke(
                                width = strokeWidth,
                                cap = StrokeCap.Round,
                                pathEffect = if (isDashed) PathEffect.dashPathEffect(floatArrayOf(12f, 8f), 0f) else null
                            )
                        )

                        // Arrowhead for Prerequisite & Milestone links
                        val angle = atan2((end.y - controlY).toDouble(), (end.x - start.x).toDouble())
                        val arrowSize = 8.dp.toPx()
                        val arrowPath = Path().apply {
                            moveTo(end.x, end.y)
                            lineTo(
                                (end.x - arrowSize * cos(angle - Math.PI / 6)).toFloat(),
                                (end.y - arrowSize * sin(angle - Math.PI / 6)).toFloat()
                            )
                            lineTo(
                                (end.x - arrowSize * cos(angle + Math.PI / 6)).toFloat(),
                                (end.y - arrowSize * sin(angle + Math.PI / 6)).toFloat()
                            )
                            close()
                        }
                        drawPath(path = arrowPath, color = edgeColor)
                    }
                }

                // 2. Phase labels along left margin
                layout.phaseBands.forEach { band ->
                    Surface(
                        color = MaterialTheme.colorScheme.surface.copy(alpha = 0.9f),
                        shape = RoundedCornerShape(8.dp),
                        border = BorderStroke(1.dp, EduNovaPrimary.copy(alpha = 0.25f)),
                        modifier = Modifier.offset {
                            IntOffset(24.dp.roundToPx(), (band.topDp + 6f).dp.roundToPx())
                        }
                    ) {
                        Text(
                            text = band.title,
                            style = MaterialTheme.typography.labelSmall,
                            fontWeight = FontWeight.Bold,
                            color = EduNovaPrimary,
                            modifier = Modifier.padding(horizontal = 8.dp, vertical = 4.dp)
                        )
                    }
                }

                // 3. Positioned Graph Nodes
                layout.nodes.values.forEach { node ->
                    val highlighted = matchesFilter(node.topic)
                    GraphNodeCard(
                        topic = node.topic,
                        isSelected = node.topic.id == selectedTopicId,
                        isNextRecommended = roadmap.recommendedNextTopic?.id == node.topic.id,
                        dimmed = !highlighted,
                        onClick = { onTopicSelected(node.topic) },
                        modifier = Modifier
                            .offset { IntOffset(node.xDp.dp.roundToPx(), node.yDp.dp.roundToPx()) }
                            .size(node.widthDp.dp, node.heightDp.dp)
                    )
                }
            }

            // --- Status Summary + Legend Toggle (Top-Left Overlay) ---
            Surface(
                color = MaterialTheme.colorScheme.surface.copy(alpha = 0.92f),
                shape = RoundedCornerShape(12.dp),
                shadowElevation = 2.dp,
                modifier = Modifier
                    .align(Alignment.TopStart)
                    .padding(10.dp)
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp)
                ) {
                    Text(
                        "${roadmap.completedCount}/${roadmap.topics.size} nodes · ${(scale * 100).roundToInt()}%",
                        style = MaterialTheme.typography.labelSmall,
                        fontWeight = FontWeight.SemiBold
                    )
                    Spacer(Modifier.width(8.dp))
                    IconButton(
                        onClick = { showLegend = !showLegend },
                        modifier = Modifier.size(20.dp)
                    ) {
                        Icon(Icons.Default.Info, contentDescription = "Legend", modifier = Modifier.size(16.dp))
                    }
                }
            }

            if (showLegend) {
                Surface(
                    color = MaterialTheme.colorScheme.surface.copy(alpha = 0.96f),
                    shape = RoundedCornerShape(12.dp),
                    shadowElevation = 6.dp,
                    modifier = Modifier
                        .align(Alignment.TopStart)
                        .padding(start = 10.dp, top = 50.dp)
                        .width(220.dp)
                ) {
                    Column(modifier = Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text("Map Legend", style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.Bold)
                        LegendRow(EduNovaSuccess, "Completed / Verified")
                        LegendRow(EduNovaPrimary, "Unlocked / In Progress")
                        LegendRow(Color(0xFFF59E0B), "Project / Milestone")
                        LegendRow(EduNovaSecondary, "Subtopic / Recommended")
                        LegendRow(EduNovaAccent, "Optional / Revision")
                    }
                }
            }

            // --- Zoom & Fit Controls (Bottom-Right Overlay) ---
            Surface(
                color = MaterialTheme.colorScheme.surface.copy(alpha = 0.94f),
                shape = RoundedCornerShape(24.dp),
                shadowElevation = 4.dp,
                modifier = Modifier
                    .align(Alignment.BottomEnd)
                    .padding(12.dp)
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    modifier = Modifier.padding(horizontal = 4.dp)
                ) {
                    IconButton(onClick = { scale = (scale - 0.18f).coerceAtLeast(0.25f) }) {
                        Icon(Icons.Default.ZoomOut, contentDescription = "Zoom out")
                    }
                    IconButton(onClick = { fitToViewport() }) {
                        Icon(Icons.Default.FitScreen, contentDescription = "Fit all")
                    }
                    IconButton(onClick = { scale = (scale + 0.18f).coerceAtMost(2.5f) }) {
                        Icon(Icons.Default.ZoomIn, contentDescription = "Zoom in")
                    }
                }
            }
        }
    }
}

@Composable
private fun LegendRow(color: Color, label: String) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Box(modifier = Modifier.size(10.dp).clip(CircleShape).background(color))
        Spacer(Modifier.width(6.dp))
        Text(label, style = MaterialTheme.typography.labelSmall)
    }
}

@Composable
private fun GraphNodeCard(
    topic: PersonalizedRoadmapTopic,
    isSelected: Boolean,
    isNextRecommended: Boolean,
    dimmed: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier
) {
    val typeAccent = when (topic.nodeType) {
        NodeType.PROJECT -> Color(0xFFF59E0B)
        NodeType.CHECKPOINT -> Color(0xFF7C3AED)
        NodeType.CAREER_MILESTONE -> EduNovaSuccess
        NodeType.SUBTOPIC -> EduNovaSecondary
        NodeType.TOPIC -> if (topic.classification != TopicClassification.MANDATORY) EduNovaAccent else EduNovaPrimary
    }

    val containerColor = when {
        dimmed -> MaterialTheme.colorScheme.surface.copy(alpha = 0.4f)
        topic.status.isDone -> EduNovaSuccess.copy(alpha = 0.16f)
        topic.status == PersonalizedTopicStatus.NEEDS_REVISION -> EduNovaAccent.copy(alpha = 0.14f)
        topic.status == PersonalizedTopicStatus.IN_PROGRESS -> EduNovaPrimary.copy(alpha = 0.15f)
        topic.status == PersonalizedTopicStatus.SKIPPED -> MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.6f)
        topic.status == PersonalizedTopicStatus.LOCKED -> MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.42f)
        else -> MaterialTheme.colorScheme.surface
    }

    val borderColor = when {
        isSelected -> EduNovaPrimary
        isNextRecommended -> EduNovaSecondary
        topic.status.isDone -> EduNovaSuccess
        else -> typeAccent.copy(alpha = if (dimmed) 0.25f else 0.72f)
    }

    val statusIcon = when {
        topic.status.isDone -> Icons.Default.CheckCircle
        topic.status == PersonalizedTopicStatus.IN_PROGRESS -> Icons.Default.PlayCircle
        topic.status == PersonalizedTopicStatus.NEEDS_REVISION -> Icons.Default.Warning
        topic.status == PersonalizedTopicStatus.REVIEWED -> Icons.Default.Visibility
        topic.status == PersonalizedTopicStatus.SKIPPED -> Icons.Default.FastForward
        topic.status == PersonalizedTopicStatus.LOCKED -> Icons.Default.Lock
        topic.nodeType == NodeType.PROJECT -> Icons.Default.Build
        topic.nodeType == NodeType.CHECKPOINT -> Icons.Default.Quiz
        topic.nodeType == NodeType.CAREER_MILESTONE -> Icons.Default.EmojiEvents
        else -> Icons.Default.RadioButtonUnchecked
    }

    Surface(
        color = containerColor,
        shape = RoundedCornerShape(if (topic.nodeType == NodeType.SUBTOPIC) 10.dp else 12.dp),
        border = BorderStroke(if (isSelected || isNextRecommended) 2.5.dp else 1.5.dp, borderColor),
        shadowElevation = if (isSelected) 6.dp else 2.dp,
        modifier = modifier.clickable(onClick = onClick)
    ) {
        Column(
            verticalArrangement = Arrangement.SpaceBetween,
            modifier = Modifier
                .fillMaxSize()
                .padding(horizontal = 10.dp, vertical = if (topic.nodeType == NodeType.SUBTOPIC) 6.dp else 8.dp)
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier.fillMaxWidth()
            ) {
                Icon(
                    imageVector = statusIcon,
                    contentDescription = topic.status.name,
                    tint = when {
                        topic.status.isDone -> EduNovaSuccess
                        topic.status == PersonalizedTopicStatus.NEEDS_REVISION -> EduNovaAccent
                        topic.status == PersonalizedTopicStatus.LOCKED -> MaterialTheme.colorScheme.outline
                        else -> typeAccent
                    },
                    modifier = Modifier.size(16.dp)
                )
                Spacer(Modifier.width(6.dp))
                Text(
                    text = topic.title,
                    style = if (topic.nodeType == NodeType.SUBTOPIC) {
                        MaterialTheme.typography.labelMedium
                    } else {
                        MaterialTheme.typography.bodySmall
                    },
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                    color = if (topic.status == PersonalizedTopicStatus.LOCKED) {
                        MaterialTheme.colorScheme.onSurface.copy(alpha = 0.6f)
                    } else {
                        MaterialTheme.colorScheme.onSurface
                    },
                    modifier = Modifier.weight(1f)
                )
            }

            if (topic.nodeType != NodeType.SUBTOPIC) {
                Row(
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                    modifier = Modifier.fillMaxWidth()
                ) {
                    val tagText = when (topic.nodeType) {
                        NodeType.PROJECT -> "Project"
                        NodeType.CHECKPOINT -> "Checkpoint"
                        NodeType.CAREER_MILESTONE -> "Milestone"
                        else -> if (topic.isOptional) "Optional" else topic.difficulty.replaceFirstChar { it.uppercase() }
                    }
                    Text(
                        text = tagText,
                        fontSize = 10.sp,
                        fontWeight = FontWeight.Medium,
                        color = typeAccent
                    )
                    Text(
                        text = "${topic.estimatedMinutes / 60}h",
                        fontSize = 10.sp,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
            }
        }
    }
}
