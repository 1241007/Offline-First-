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
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.TransformOrigin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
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
import com.offline_First.ui.theme.EduNovaBackground
import com.offline_First.ui.theme.EduNovaPrimary
import com.offline_First.ui.theme.EduNovaSecondary
import com.offline_First.ui.theme.EduNovaSuccess
import com.offline_First.ui.theme.EduNovaTextPrimary
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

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
    OPTIONAL("Optional"),
    PROJECTS("Projects")
}

/**
 * Pure hierarchical roadmap.sh-style multi-track DAG layout engine styled consistently
 * with EduNova Standard Roadmaps:
 * - Spine nodes (`topic`, `project`, `checkpoint`, `career_milestone`) are ordered topologically
 *   along `PREREQUISITE` edges (with cycle safety).
 * - `subtopic` nodes branch cleanly left/right of their `parentTopicId` spine node.
 * - Parent -> subtopic links are excluded from vertical DAG arrows so lines never cross cards.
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

    val subtopicsByParent = topics
        .filter {
            it.nodeType == NodeType.SUBTOPIC &&
                !it.parentTopicId.isNullOrBlank() &&
                topicById.containsKey(it.parentTopicId)
        }
        .groupBy { it.parentTopicId!! }

    val spineTopics = topics.filter { t ->
        !(t.nodeType == NodeType.SUBTOPIC &&
            !t.parentTopicId.isNullOrBlank() &&
            topicById.containsKey(t.parentTopicId))
    }

    // Topological depth over spine nodes (with deterministic cycle guard).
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
            val fallbackId = remaining.minByOrNull { topicById[it]?.recommendedOrder ?: 0 } ?: remaining.first()
            val maxParentTier = prereqsByTarget[fallbackId].orEmpty().mapNotNull { tierMap[it] }.maxOrNull() ?: -1
            tierMap[fallbackId] = maxParentTier + 1
            remaining.remove(fallbackId)
        }
    }

    val tierGroups = spineTopics.groupBy { tierMap[it.id] ?: 0 }.toSortedMap()

    // Compact Standard-Roadmap dimensions so multi-branch rows fit cleanly on mobile screens
    val spineWidth = 186f
    val spineHeight = 56f
    val subWidth = 152f
    val subHeight = 46f
    val horizontalSubGap = 20f
    val columnGap = 24f
    val rowGap = 44f
    val outerPadX = 36f
    val outerPadY = 52f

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
    val maxRowWidth = (rowWidths.values.maxOrNull() ?: spineWidth).coerceAtLeast(360f)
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
                phaseBands.add(PhaseBand(activePhaseTitle!!, phaseStartY - 22f, (currentY - phaseStartY - 12f).coerceAtLeast(88f)))
            }
            activePhaseTitle = primaryPhase
            phaseStartY = currentY
        }

        val maxSubPairs = rowNodes.maxOfOrNull { t ->
            val count = subtopicsByParent[t.id]?.size ?: 0
            (count + 1) / 2
        } ?: 0
        val rowBlockHeight = max(spineHeight, maxSubPairs * (subHeight + 10f))

        val rowWidth = rowWidths[tierIdx] ?: spineWidth
        var cursorX = (canvasWidth - rowWidth) / 2f

        rowNodes.forEach { spine ->
            val subs = subtopicsByParent[spine.id].orEmpty()
            val cWidth = clusterWidth(spine.id)
            val spineX = if (subs.size >= 2) cursorX + subWidth + horizontalSubGap else cursorX
            val spineY = currentY + (rowBlockHeight - spineHeight) / 2f

            positioned[spine.id] = PositionedNode(
                topic = spine,
                xDp = spineX,
                yDp = spineY,
                widthDp = spineWidth,
                heightDp = spineHeight,
                tier = tierIdx
            )

            val leftSubs = mutableListOf<PersonalizedRoadmapTopic>()
            val rightSubs = mutableListOf<PersonalizedRoadmapTopic>()
            subs.forEachIndexed { idx, sub ->
                if (subs.size >= 2 && idx % 2 == 1) leftSubs.add(sub) else rightSubs.add(sub)
            }

            rightSubs.forEachIndexed { i, sub ->
                val sx = spineX + spineWidth + horizontalSubGap
                val sy = if (rightSubs.size == 1) {
                    spineY + (spineHeight - subHeight) / 2f
                } else {
                    currentY + i * (subHeight + 10f)
                }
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
                val sy = if (leftSubs.size == 1) {
                    spineY + (spineHeight - subHeight) / 2f
                } else {
                    currentY + i * (subHeight + 10f)
                }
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
        phaseBands.add(PhaseBand(activePhaseTitle!!, phaseStartY - 22f, (currentY - phaseStartY - 12f).coerceAtLeast(88f)))
    }

    // Exclude direct parent->subtopic links from vertical inter-tier DAG edges so arrows never cross cards
    val parentChildSet = parentChildLinks.toSet()
    val rawEdges = if (edges.isNotEmpty()) {
        edges.filter { positioned.containsKey(it.fromTopicId) && positioned.containsKey(it.toTopicId) }
    } else {
        prereqsByTarget.flatMap { (toId, fromIds) ->
            fromIds.map { fromId ->
                PersonalizedRoadmapEdge(fromTopicId = fromId, toTopicId = toId, relationshipType = EdgeRelationshipType.PREREQUISITE)
            }
        }
    }
    val displayEdges = rawEdges.filterNot { (it.fromTopicId to it.toTopicId) in parentChildSet }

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
 * Interactive 2D Navigable Diagram styled identically to EduNova's Standard Roadmaps
 * (`EduNovaZoomableCanvasBox` toolbar, mint & deep-teal nodes, orthogonal connectors).
 */
@Composable
fun PersonalizedNavigableGraphView(
    roadmap: PersonalizedRoadmapDetail,
    selectedTopicId: String?,
    onTopicSelected: (PersonalizedRoadmapTopic) -> Unit,
    modifier: Modifier = Modifier
) {
    val minScale = 0.35f
    val maxScale = 2.2f

    var scale by remember(roadmap.id) { mutableFloatStateOf(0.85f) }
    var offsetX by remember(roadmap.id) { mutableFloatStateOf(0f) }
    var offsetY by remember(roadmap.id) { mutableFloatStateOf(0f) }
    var viewportSize by remember { mutableStateOf(IntSize.Zero) }
    var hasAutoFitted by remember(roadmap.id) { mutableStateOf(false) }
    var activeFilter by remember { mutableStateOf(GraphNodeFilter.ALL) }
    var showLegend by remember { mutableStateOf(false) }

    val animatedScale by animateFloatAsState(targetValue = scale, label = "graphScale")
    val density = LocalDensity.current

    val layout = remember(roadmap.topics, roadmap.edges) {
        computeRoadmapShLayout(roadmap.topics, roadmap.edges)
    }

    fun fitWidthToViewport() {
        if (viewportSize.width <= 0) return
        val canvasWPx = with(density) { layout.canvasWidthDp.dp.toPx() }.coerceAtLeast(1f)
        val vw = viewportSize.width.toFloat()
        val fitted = (vw / canvasWPx).coerceIn(0.45f, 0.96f)
        scale = fitted
        offsetX = (vw - canvasWPx * fitted) / 2f
        offsetY = 12f
    }

    fun jumpToNextRecommended() {
        val targetTopic = roadmap.recommendedNextTopic ?: roadmap.topics.firstOrNull() ?: return
        val pos = layout.nodes[targetTopic.id] ?: return
        val targetScale = 0.92f
        scale = targetScale
        val cxPx = with(density) { pos.centerX.dp.toPx() } * targetScale
        val cyPx = with(density) { pos.centerY.dp.toPx() } * targetScale
        offsetX = viewportSize.width / 2f - cxPx
        offsetY = (viewportSize.height / 2f - cyPx).coerceAtMost(24f)
        onTopicSelected(targetTopic)
    }

    LaunchedEffect(roadmap.id, viewportSize.width, layout.canvasWidthDp) {
        if (viewportSize.width > 0 && !hasAutoFitted) {
            fitWidthToViewport()
            hasAutoFitted = true
        }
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

    Card(
        modifier = modifier.fillMaxSize(),
        shape = RoundedCornerShape(16.dp),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline.copy(alpha = 0.16f))
    ) {
        Column(modifier = Modifier.fillMaxSize()) {
            // --- 1. Dedicated Top Toolbar (Matches EduNovaZoomableCanvasBox, never overlaps diagram) ---
            Surface(
                color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.35f),
                modifier = Modifier.fillMaxWidth()
            ) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 10.dp, vertical = 6.dp),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp)
                    ) {
                        Icon(
                            imageVector = Icons.Default.TouchApp,
                            contentDescription = null,
                            modifier = Modifier.size(15.dp),
                            tint = EduNovaPrimaryConnectorColor
                        )
                        Text(
                            text = "Drag • Pinch zoom",
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Surface(
                            onClick = { jumpToNextRecommended() },
                            shape = RoundedCornerShape(8.dp),
                            color = EduNovaSupportingBoxBg,
                            border = BorderStroke(1.dp, EduNovaSupportingBoxBorder)
                        ) {
                            Text(
                                text = "Next Step",
                                style = MaterialTheme.typography.labelSmall,
                                fontWeight = FontWeight.SemiBold,
                                color = EduNovaTextPrimary,
                                modifier = Modifier.padding(horizontal = 7.dp, vertical = 3.dp)
                            )
                        }
                    }

                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(2.dp)
                    ) {
                        IconButton(
                            onClick = { scale = (scale - 0.14f).coerceIn(minScale, maxScale) },
                            modifier = Modifier.size(28.dp)
                        ) {
                            Icon(Icons.Default.Remove, contentDescription = "Zoom Out", modifier = Modifier.size(15.dp))
                        }
                        Surface(
                            shape = RoundedCornerShape(6.dp),
                            color = MaterialTheme.colorScheme.surface,
                            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline.copy(alpha = 0.15f))
                        ) {
                            Text(
                                text = "${(scale * 100).roundToInt()}%",
                                style = MaterialTheme.typography.labelSmall,
                                fontWeight = FontWeight.Bold,
                                modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp)
                            )
                        }
                        IconButton(
                            onClick = { scale = (scale + 0.14f).coerceIn(minScale, maxScale) },
                            modifier = Modifier.size(28.dp)
                        ) {
                            Icon(Icons.Default.Add, contentDescription = "Zoom In", modifier = Modifier.size(15.dp))
                        }
                        IconButton(
                            onClick = { fitWidthToViewport() },
                            modifier = Modifier.size(28.dp)
                        ) {
                            Icon(Icons.Default.RestartAlt, contentDescription = "Fit Width", modifier = Modifier.size(15.dp))
                        }
                        IconButton(
                            onClick = { showLegend = !showLegend },
                            modifier = Modifier.size(28.dp)
                        ) {
                            Icon(
                                Icons.Default.Info,
                                contentDescription = "Legend",
                                tint = if (showLegend) EduNovaPrimaryConnectorColor else MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.size(15.dp)
                            )
                        }
                    }
                }
            }

            // Compact inline filter strip
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState())
                    .padding(horizontal = 10.dp, vertical = 5.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                GraphNodeFilter.entries.forEach { filter ->
                    val selected = activeFilter == filter
                    Surface(
                        onClick = { activeFilter = filter },
                        shape = RoundedCornerShape(8.dp),
                        color = if (selected) EduNovaMilestoneBoxBg else MaterialTheme.colorScheme.surface,
                        border = BorderStroke(
                            1.dp,
                            if (selected) EduNovaMilestoneBoxBorder else MaterialTheme.colorScheme.outline.copy(alpha = 0.22f)
                        )
                    ) {
                        Text(
                            text = filter.label,
                            style = MaterialTheme.typography.labelSmall,
                            fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
                            color = if (selected) Color.White else MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp)
                        )
                    }
                }
            }

            HorizontalDivider(color = MaterialTheme.colorScheme.outline.copy(alpha = 0.12f))

            // --- 2. Zoomable & Pannable Graph Viewport (Exact EduNovaBackground #FAF8F2) ---
            Box(
                modifier = Modifier
                    .weight(1f)
                    .fillMaxWidth()
                    .clipToBounds()
                    .background(EduNovaBackground)
                    .onSizeChanged { viewportSize = it }
                    .pointerInput(roadmap.id) {
                        detectTransformGestures { _, pan, zoom, _ ->
                            val newScale = (scale * zoom).coerceIn(minScale, maxScale)
                            scale = newScale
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
                    // Phase swimlanes + Orthogonal Connectors Canvas
                    Canvas(modifier = Modifier.fillMaxSize()) {
                        layout.phaseBands.forEachIndexed { idx, band ->
                            val bandColor = if (idx % 2 == 0) {
                                EduNovaPrimaryConnectorColor.copy(alpha = 0.045f)
                            } else {
                                EduNovaSecondaryConnectorColor.copy(alpha = 0.045f)
                            }
                            drawRoundRect(
                                color = bandColor,
                                topLeft = Offset(14.dp.toPx(), band.topDp.dp.toPx()),
                                size = Size(
                                    (layout.canvasWidthDp - 28f).dp.toPx(),
                                    band.heightDp.dp.toPx()
                                ),
                                cornerRadius = CornerRadius(10.dp.toPx(), 10.dp.toPx())
                            )
                        }

                        // Parent Topic <-> Side Subtopic horizontal orthogonal dashed branches
                        val subDash = PathEffect.dashPathEffect(floatArrayOf(6f, 6f), 0f)
                        layout.parentChildLinks.forEach { (parentId, childId) ->
                            val p = layout.nodes[parentId] ?: return@forEach
                            val c = layout.nodes[childId] ?: return@forEach
                            val isRight = c.centerX >= p.centerX
                            val pX = (if (isRight) p.xDp + p.widthDp else p.xDp).dp.toPx()
                            val cX = (if (isRight) c.xDp else c.xDp + c.widthDp).dp.toPx()
                            val pY = p.centerY.dp.toPx()
                            val cY = c.centerY.dp.toPx()
                            val midX = (pX + cX) / 2f

                            val path = Path().apply {
                                moveTo(pX, pY)
                                lineTo(midX, pY)
                                lineTo(midX, cY)
                                lineTo(cX, cY)
                            }
                            drawPath(
                                path = path,
                                color = EduNovaSecondaryConnectorColor,
                                style = Stroke(
                                    width = 1.6.dp.toPx(),
                                    cap = StrokeCap.Round,
                                    join = StrokeJoin.Round,
                                    pathEffect = subDash
                                )
                            )
                        }

                        // Spine Orthogonal Roadmap Connectors (matching PythonRoadmapVisualComponents)
                        val optDash = PathEffect.dashPathEffect(floatArrayOf(8f, 6f), 0f)
                        layout.edges.forEach { edge ->
                            val fromPos = layout.nodes[edge.fromTopicId] ?: return@forEach
                            val toPos = layout.nodes[edge.toTopicId] ?: return@forEach

                            val start = Offset(fromPos.centerX.dp.toPx(), fromPos.bottomCenterY.dp.toPx())
                            val end = Offset(toPos.centerX.dp.toPx(), toPos.topCenterY.dp.toPx())
                            val midY = (start.y + end.y) / 2f

                            val path = Path().apply {
                                moveTo(start.x, start.y)
                                lineTo(start.x, midY)
                                lineTo(end.x, midY)
                                lineTo(end.x, end.y)
                            }

                            val isDonePath = fromPos.topic.status.isDone && toPos.topic.status != PersonalizedTopicStatus.LOCKED
                            val isPrereq = edge.relationshipType == EdgeRelationshipType.PREREQUISITE
                            val lineColor = when {
                                isDonePath && isPrereq -> EduNovaSuccess
                                isPrereq -> EduNovaPrimaryConnectorColor
                                edge.relationshipType == EdgeRelationshipType.PROJECT_MILESTONE -> EduNovaAccent
                                else -> EduNovaSecondaryConnectorColor
                            }

                            drawPath(
                                path = path,
                                color = lineColor,
                                style = Stroke(
                                    width = if (isPrereq) 2.2.dp.toPx() else 1.7.dp.toPx(),
                                    cap = StrokeCap.Round,
                                    join = StrokeJoin.Round,
                                    pathEffect = if (isPrereq) null else optDash
                                )
                            )

                            // Compact downward arrowhead at destination top edge
                            val arrowSize = 5.dp.toPx()
                            val arrow = Path().apply {
                                moveTo(end.x, end.y)
                                lineTo(end.x - arrowSize, end.y - arrowSize * 1.4f)
                                lineTo(end.x + arrowSize, end.y - arrowSize * 1.4f)
                                close()
                            }
                            drawPath(path = arrow, color = lineColor)
                        }
                    }

                    // Compact Phase Pill Labels positioned cleanly above each phase section
                    layout.phaseBands.forEach { band ->
                        Surface(
                            color = Color.White.copy(alpha = 0.94f),
                            shape = RoundedCornerShape(6.dp),
                            border = BorderStroke(1.dp, EduNovaSupportingBoxBorder),
                            modifier = Modifier.offset {
                                IntOffset(22.dp.roundToPx(), (band.topDp + 4f).dp.roundToPx())
                            }
                        ) {
                            Text(
                                text = band.title,
                                style = MaterialTheme.typography.labelSmall,
                                fontWeight = FontWeight.Bold,
                                color = EduNovaMilestoneBoxBg,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp)
                            )
                        }
                    }

                    // Positioned Nodes styled with EduNovaMilestoneBox & EduNovaSupportingBox hierarchy
                    layout.nodes.values.forEach { node ->
                        val highlighted = matchesFilter(node.topic)
                        StandardConsistentGraphNodeCard(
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

                // Dismissible Legend Card shown ONLY when user taps the Info icon
                if (showLegend) {
                    Surface(
                        color = MaterialTheme.colorScheme.surface.copy(alpha = 0.97f),
                        shape = RoundedCornerShape(12.dp),
                        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline.copy(alpha = 0.2f)),
                        shadowElevation = 6.dp,
                        modifier = Modifier
                            .align(Alignment.TopEnd)
                            .padding(10.dp)
                            .width(200.dp)
                    ) {
                        Column(
                            modifier = Modifier.padding(10.dp),
                            verticalArrangement = Arrangement.spacedBy(5.dp)
                        ) {
                            Text("Node Guide", style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.Bold)
                            LegendRow(EduNovaMilestoneBoxBg, "Core Topic / Milestone")
                            LegendRow(EduNovaSupportingBoxBg, "Subtopic / Optional", borderColor = EduNovaSupportingBoxBorder)
                            LegendRow(EduNovaSuccess, "Completed / Verified")
                            LegendRow(EduNovaAccent, "Next Recommended")
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun LegendRow(color: Color, label: String, borderColor: Color = color) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Surface(
            shape = CircleShape,
            color = color,
            border = BorderStroke(1.dp, borderColor),
            modifier = Modifier.size(10.dp)
        ) {}
        Spacer(Modifier.width(7.dp))
        Text(label, style = MaterialTheme.typography.labelSmall)
    }
}

@Composable
private fun StandardConsistentGraphNodeCard(
    topic: PersonalizedRoadmapTopic,
    isSelected: Boolean,
    isNextRecommended: Boolean,
    dimmed: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier
) {
    val isMajorSpine = topic.nodeType != NodeType.SUBTOPIC &&
        topic.classification == TopicClassification.MANDATORY &&
        !topic.isOptional

    val isDone = topic.status.isDone
    val isLocked = topic.status == PersonalizedTopicStatus.LOCKED

    val bgColor = when {
        isDone -> if (isMajorSpine) Color(0xFF2A6D5E) else Color(0xFFD6F0E4)
        isSelected -> if (isMajorSpine) Color(0xFF1B6064) else Color(0xFFCEEEE6)
        isMajorSpine -> EduNovaMilestoneBoxBg
        else -> EduNovaSupportingBoxBg
    }

    val borderColor = when {
        isSelected -> Color(0xFF104A4D)
        isNextRecommended -> EduNovaAccent
        isDone -> EduNovaSuccess
        isMajorSpine -> EduNovaMilestoneBoxBorder
        else -> EduNovaSupportingBoxBorder
    }

    val borderWidth = when {
        isSelected || isNextRecommended -> 2.2.dp
        isMajorSpine -> 1.8.dp
        isDone -> 1.6.dp
        else -> 1.1.dp
    }

    val textColor = if (isMajorSpine) Color.White else EduNovaTextPrimary

    val cornerBadge = when (topic.nodeType) {
        NodeType.PROJECT -> "Project"
        NodeType.CHECKPOINT -> "Quiz"
        NodeType.CAREER_MILESTONE -> "Goal"
        else -> if (topic.isOptional || topic.classification != TopicClassification.MANDATORY) "Opt" else null
    }

    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(6.dp),
        color = bgColor,
        border = BorderStroke(borderWidth, borderColor),
        shadowElevation = if (isMajorSpine && !dimmed) 2.dp else 0.dp,
        modifier = modifier.alpha(if (dimmed) 0.32f else if (isLocked && !isSelected) 0.82f else 1f)
    ) {
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(horizontal = 8.dp, vertical = 5.dp)
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.Center,
                modifier = Modifier.align(Alignment.Center)
            ) {
                if (isDone) {
                    Icon(
                        imageVector = Icons.Default.CheckCircle,
                        contentDescription = "Completed",
                        tint = if (isMajorSpine) Color(0xFFB5E8D5) else EduNovaSuccess,
                        modifier = Modifier
                            .size(13.dp)
                            .padding(end = 3.dp)
                    )
                } else if (topic.status == PersonalizedTopicStatus.IN_PROGRESS) {
                    Icon(
                        imageVector = Icons.Default.PlayCircle,
                        contentDescription = "In Progress",
                        tint = if (isMajorSpine) Color(0xFFFDE68A) else EduNovaPrimary,
                        modifier = Modifier
                            .size(13.dp)
                            .padding(end = 3.dp)
                    )
                } else if (isLocked) {
                    Icon(
                        imageVector = Icons.Default.Lock,
                        contentDescription = "Locked",
                        tint = if (isMajorSpine) Color.White.copy(alpha = 0.65f) else EduNovaTextPrimary.copy(alpha = 0.45f),
                        modifier = Modifier
                            .size(11.dp)
                            .padding(end = 3.dp)
                    )
                }

                Text(
                    text = topic.title,
                    style = if (topic.nodeType == NodeType.SUBTOPIC) {
                        MaterialTheme.typography.labelSmall.copy(fontSize = 10.sp, lineHeight = 12.sp)
                    } else {
                        MaterialTheme.typography.labelMedium.copy(fontSize = 11.sp, lineHeight = 13.5.sp)
                    },
                    fontWeight = if (isMajorSpine || isSelected) FontWeight.Bold else FontWeight.Medium,
                    color = textColor,
                    textAlign = TextAlign.Center,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis
                )
            }

            cornerBadge?.let { tag ->
                Surface(
                    shape = RoundedCornerShape(4.dp),
                    color = if (isMajorSpine) Color.White.copy(alpha = 0.22f) else EduNovaAccent.copy(alpha = 0.28f),
                    modifier = Modifier.align(Alignment.BottomEnd)
                ) {
                    Text(
                        text = tag,
                        fontSize = 8.sp,
                        fontWeight = FontWeight.Bold,
                        color = if (isMajorSpine) Color.White else EduNovaSecondary,
                        modifier = Modifier.padding(horizontal = 4.dp, vertical = 1.dp)
                    )
                }
            }
        }
    }
}
