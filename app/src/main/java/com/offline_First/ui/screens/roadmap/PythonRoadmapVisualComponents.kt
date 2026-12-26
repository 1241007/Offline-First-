package com.offline_First.ui.screens.roadmap

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.layout.LayoutCoordinates
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.offline_First.data.staging.VisualRoadmapNode
import com.offline_First.ui.theme.*

/**
 * Connected Visual Diagram for Python Programming Roadmap.
 * Strictly reflects Screenshot 1 learning flow and connections while adopting
 * Screenshot 5's EduNova Java visual language (mint/teal palette, compact rectangular nodes, orthogonal lines).
 */
@Composable
fun EduNovaPythonVisualRoadmapDiagram(
    nodes: List<VisualRoadmapNode>,
    selectedNodeId: String?,
    completedTopicIds: Set<String>,
    onSelectNode: (VisualRoadmapNode) -> Unit,
    modifier: Modifier = Modifier
) {
    val nodesById = remember(nodes) { nodes.associateBy { it.id } }
    fun node(id: String): VisualRoadmapNode =
        nodesById[id] ?: VisualRoadmapNode(id = id, title = id, section = "")
    val canvasWidth = 640.dp
    var rootCoordinates by remember { mutableStateOf<LayoutCoordinates?>(null) }
    val nodeCoords = remember { mutableStateMapOf<String, LayoutCoordinates>() }

    val primaryConnector = EduNovaPrimaryConnectorColor
    val secondaryConnector = EduNovaSecondaryConnectorColor
    val secondaryDashEffect = PathEffect.dashPathEffect(floatArrayOf(5f, 5f), 0f)

    Box(
        modifier = modifier
            .width(canvasWidth)
            .padding(horizontal = 12.dp)
            .onGloballyPositioned { rootCoordinates = it }
    ) {
        // --- 1. RECTILINEAR & FANNING CONNECTOR CANVAS DRAWN BEHIND NODES ---
        Canvas(modifier = Modifier.matchParentSize()) {
            val root = rootCoordinates ?: return@Canvas
            if (!root.isAttached) return@Canvas

            fun getBounds(id: String): Rect? {
                val coords = nodeCoords[id] ?: return null
                if (!coords.isAttached) return null
                val pos = root.localPositionOf(coords, Offset.Zero)
                return Rect(pos, Size(coords.size.width.toFloat(), coords.size.height.toFloat()))
            }

            fun drawStraightLine(start: Offset, end: Offset, isDashed: Boolean = false) {
                if (isDashed) {
                    drawLine(
                        color = secondaryConnector,
                        start = start,
                        end = end,
                        strokeWidth = 1.8.dp.toPx(),
                        pathEffect = secondaryDashEffect
                    )
                } else {
                    drawLine(
                        color = primaryConnector,
                        start = start,
                        end = end,
                        strokeWidth = 2.5.dp.toPx()
                    )
                }
            }

            fun drawOrthogonalPath(start: Offset, end: Offset, isDashed: Boolean = false) {
                val path = Path().apply {
                    moveTo(start.x, start.y)
                    val midY = (start.y + end.y) / 2f
                    lineTo(start.x, midY)
                    lineTo(end.x, midY)
                    lineTo(end.x, end.y)
                }
                if (isDashed) {
                    drawPath(
                        path = path,
                        color = secondaryConnector,
                        style = Stroke(width = 1.8.dp.toPx(), pathEffect = secondaryDashEffect)
                    )
                } else {
                    drawPath(
                        path = path,
                        color = primaryConnector,
                        style = Stroke(width = 2.5.dp.toPx())
                    )
                }
            }

            fun drawFanningDottedCurve(start: Offset, end: Offset, isLeft: Boolean) {
                val path = Path().apply {
                    moveTo(start.x, start.y)
                    val controlOffsetX = 28.dp.toPx() * (if (isLeft) -1f else 1f)
                    cubicTo(
                        start.x + controlOffsetX, start.y,
                        end.x - controlOffsetX, end.y,
                        end.x, end.y
                    )
                }
                drawPath(
                    path = path,
                    color = secondaryConnector,
                    style = Stroke(width = 1.8.dp.toPx(), pathEffect = secondaryDashEffect)
                )
            }

            // Top Header: Root "Python" -> Learn the Basics
            val rootPillB = getBounds("python_root_pill")
            val basicsB = getBounds(node("basics_center").id)
            if (rootPillB != null && basicsB != null) {
                drawStraightLine(Offset(rootPillB.center.x, rootPillB.bottom), Offset(basicsB.center.x, basicsB.top))
            }

            // Basics -> Left Wing (Syntax, Variables, Operators, Strings, Conditionals, Loops)
            basicsB?.let { b ->
                val leftAnchor = Offset(b.left, b.center.y)
                listOf(
                    node("node_syntax").id,
                    node("node_variables").id,
                    node("node_operators").id,
                    node("node_strings").id,
                    node("node_conditionals").id,
                    node("node_loops").id
                ).forEach { id ->
                    getBounds(id)?.let { targetB ->
                        drawFanningDottedCurve(leftAnchor, Offset(targetB.right, targetB.center.y), isLeft = true)
                    }
                }
            }

            // Operators -> Operators @
            val opB = getBounds(node("node_operators").id)
            val opAtB = getBounds(node("node_operators_at").id)
            if (opB != null && opAtB != null) {
                drawStraightLine(Offset(opB.right, opB.center.y), Offset(opAtB.left, opAtB.center.y), isDashed = true)
            }

            // Basics -> Right Wing (Lists, Dicts, Casting, Functions, Exceptions, Comments)
            basicsB?.let { b ->
                val rightAnchor = Offset(b.right, b.center.y)
                listOf(
                    node("node_lists").id,
                    node("node_dicts").id,
                    node("node_casting").id,
                    node("node_functions").id,
                    node("node_exceptions").id,
                    node("node_comments").id
                ).forEach { id ->
                    getBounds(id)?.let { targetB ->
                        drawFanningDottedCurve(rightAnchor, Offset(targetB.left, targetB.center.y), isLeft = false)
                    }
                }
            }

            // Lists -> Tuples -> Sets
            val listsB = getBounds(node("node_lists").id)
            val tuplesB = getBounds(node("node_tuples").id)
            val setsB = getBounds(node("node_sets").id)
            if (listsB != null && tuplesB != null) {
                drawStraightLine(Offset(listsB.right, listsB.center.y), Offset(tuplesB.left, tuplesB.center.y), isDashed = true)
            }
            if (tuplesB != null && setsB != null) {
                drawStraightLine(Offset(tuplesB.right, tuplesB.center.y), Offset(setsB.left, setsB.center.y), isDashed = true)
            }

            // Comments -> Type Annot.
            val commentsB = getBounds(node("node_comments").id)
            val annotB = getBounds(node("node_scope_annot").id)
            if (commentsB != null && annotB != null) {
                drawStraightLine(Offset(commentsB.right, commentsB.center.y), Offset(annotB.left, annotB.center.y), isDashed = true)
            }

            // Basics -> DSA Center
            val dsaB = getBounds(node("dsa_center").id)
            if (basicsB != null && dsaB != null) {
                drawStraightLine(Offset(basicsB.center.x, basicsB.bottom), Offset(dsaB.center.x, dsaB.top))
            }

            // DSA -> Subtopics Column (Arrays, HashMaps, Heaps/Stacks, BST, Recursion, Sorting)
            dsaB?.let { b ->
                val dsaSubtopics = listOf(
                    node("node_arrays_lists").id,
                    node("node_hash_maps").id,
                    node("node_stacks_queues").id,
                    node("node_bst").id,
                    node("node_recursion").id,
                    node("node_sorting_searching").id
                )
                var prevAnchor = Offset(b.center.x, b.bottom)
                dsaSubtopics.forEach { id ->
                    getBounds(id)?.let { subB ->
                        drawStraightLine(prevAnchor, Offset(subB.center.x, subB.top), isDashed = true)
                        prevAnchor = Offset(subB.center.x, subB.bottom)
                    }
                }
            }

            // DSA -> Package Managers (Left Branch)
            val pkgMgrB = getBounds(node("node_pkg_managers").id)
            if (dsaB != null && pkgMgrB != null) {
                drawOrthogonalPath(Offset(dsaB.left, dsaB.center.y), Offset(pkgMgrB.right, pkgMgrB.center.y))
            }

            // Package Managers -> Top Grid (PyPI, Pip, Conda, UV, Poetry, PDM)
            pkgMgrB?.let { b ->
                val topAnchor = Offset(b.center.x, b.top)
                getBounds(node("node_poetry").id)?.let { pB ->
                    drawStraightLine(topAnchor, Offset(pB.center.x, pB.bottom), isDashed = true)
                }
            }

            // Package Managers -> Bottom Chain (Common Packages, pyproject, Comprehensions, etc.)
            pkgMgrB?.let { b ->
                val bottomAnchor = Offset(b.center.x, b.bottom)
                getBounds(node("node_common_packages").id)?.let { cB ->
                    drawStraightLine(bottomAnchor, Offset(cB.center.x, cB.top))
                }
            }
            val pkgSubChain = listOf(
                node("node_common_packages").id,
                node("node_pyproject").id,
                node("node_comprehensions").id,
                node("node_generator_expressions").id,
                node("node_paradigms").id,
                node("node_context_managers").id
            )
            for (i in 0 until pkgSubChain.size - 1) {
                val curB = getBounds(pkgSubChain[i])
                val nextB = getBounds(pkgSubChain[i + 1])
                if (curB != null && nextB != null) {
                    drawStraightLine(Offset(curB.center.x, curB.bottom), Offset(nextB.center.x, nextB.top))
                }
            }

            // DSA -> Modules (Right Branch)
            val modulesB = getBounds(node("node_modules").id)
            if (dsaB != null && modulesB != null) {
                drawOrthogonalPath(Offset(dsaB.right, dsaB.center.y), Offset(modulesB.left, modulesB.center.y))
            }

            // Builtin / Custom -> Modules
            val builtinB = getBounds(node("node_builtin").id)
            if (builtinB != null && modulesB != null) {
                drawStraightLine(Offset(builtinB.center.x, builtinB.bottom), Offset(builtinB.center.x, modulesB.top), isDashed = true)
            }
            val customB = getBounds(node("node_custom").id)
            if (customB != null && modulesB != null) {
                drawStraightLine(Offset(customB.center.x, customB.bottom), Offset(customB.center.x, modulesB.top), isDashed = true)
            }

            // Modules Chain (Modules -> Error Handling -> Lambdas -> Decorators -> Iterators -> Regex -> Variable Scope)
            val modulesChain = listOf(
                node("node_modules").id,
                node("node_error_handling").id,
                node("node_lambdas").id,
                node("node_decorators").id,
                node("node_iterators").id,
                node("node_regex").id,
                node("node_variable_scope").id
            )
            for (i in 0 until modulesChain.size - 1) {
                val curB = getBounds(modulesChain[i])
                val nextB = getBounds(modulesChain[i + 1])
                if (curB != null && nextB != null) {
                    drawStraightLine(Offset(curB.center.x, curB.bottom), Offset(nextB.center.x, nextB.top))
                }
            }

            // DSA Subtopics Bottom -> OOP Center
            val sortingB = getBounds(node("node_sorting_searching").id)
            val oopB = getBounds(node("oop_center").id)
            if (sortingB != null && oopB != null) {
                drawStraightLine(Offset(sortingB.center.x, sortingB.bottom), Offset(oopB.center.x, oopB.top))
            }

            // OOP Center -> OOP Subtopics (Classes, Methods, Inheritance, Encapsulation)
            oopB?.let { b ->
                val oopSubAnchor = Offset(b.center.x, b.bottom)
                getBounds(node("node_classes").id)?.let { cB ->
                    drawStraightLine(oopSubAnchor, Offset(cB.center.x, cB.top), isDashed = true)
                }
            }

            // OOP -> Right Branch to Environments and Static Typing
            val staticTypingB = getBounds(node("node_static_typing").id)
            if (oopB != null && staticTypingB != null) {
                drawOrthogonalPath(Offset(oopB.right, oopB.center.y), Offset(staticTypingB.left, staticTypingB.center.y))
            }

            // Static Typing -> Subtopics (typing, mypy, pyright, pyre, pydantic)
            staticTypingB?.let { b ->
                val typingChain = listOf(
                    node("node_static_typing").id,
                    node("node_typing").id,
                    node("node_mypy").id,
                    node("node_pyright").id,
                    node("node_pyre").id,
                    node("node_pydantic").id
                )
                for (i in 0 until typingChain.size - 1) {
                    val curB = getBounds(typingChain[i])
                    val nextB = getBounds(typingChain[i + 1])
                    if (curB != null && nextB != null) {
                        drawStraightLine(Offset(curB.center.x, curB.bottom), Offset(nextB.center.x, nextB.top), isDashed = true)
                    }
                }
            }

            // OOP Subtopics Bottom -> Concurrency Center
            val inheritanceB = getBounds(node("node_inheritance").id)
            val concurrencyB = getBounds(node("concurrency_center").id)
            if (inheritanceB != null && concurrencyB != null) {
                drawStraightLine(Offset(concurrencyB.center.x, inheritanceB.bottom + 8f), Offset(concurrencyB.center.x, concurrencyB.top))
            }

            // Concurrency -> Subtopics (Multiprocessing, Asynchrony, GIL, Threading, glob)
            concurrencyB?.let { b ->
                val concChain = listOf(
                    node("concurrency_center").id,
                    node("node_multiprocessing").id,
                    node("node_asynchrony").id,
                    node("node_gil").id,
                    node("node_threading").id,
                    node("node_glob").id
                )
                for (i in 0 until concChain.size - 1) {
                    val curB = getBounds(concChain[i])
                    val nextB = getBounds(concChain[i + 1])
                    if (curB != null && nextB != null) {
                        drawStraightLine(Offset(curB.center.x, curB.bottom), Offset(nextB.center.x, nextB.top), isDashed = true)
                    }
                }
            }

            // Context Managers -> Learn a Framework (Left Branch)
            val ctxMgrB = getBounds(node("node_context_managers").id)
            val frameworkB = getBounds(node("node_learn_framework").id)
            if (ctxMgrB != null && frameworkB != null) {
                drawStraightLine(Offset(ctxMgrB.center.x, ctxMgrB.bottom), Offset(frameworkB.center.x, frameworkB.top))
            }

            // Concurrency -> Code Formatting (Right Branch)
            val codeFormatB = getBounds(node("node_code_formatting").id)
            if (concurrencyB != null && codeFormatB != null) {
                drawOrthogonalPath(Offset(concurrencyB.right, concurrencyB.center.y), Offset(codeFormatB.left, codeFormatB.center.y))
            }

            // Code Formatting -> Subtopics (yapf, black, ruff)
            codeFormatB?.let { b ->
                val leftAnchor = Offset(b.left, b.center.y)
                listOf(
                    node("node_yapf").id,
                    node("node_black").id,
                    node("node_ruff").id
                ).forEach { id ->
                    getBounds(id)?.let { targetB ->
                        drawFanningDottedCurve(leftAnchor, Offset(targetB.right, targetB.center.y), isLeft = true)
                    }
                }
            }

            // Code Formatting -> File Handling -> Testing
            val fileHandlingB = getBounds(node("node_file_handling").id)
            if (codeFormatB != null && fileHandlingB != null) {
                drawStraightLine(Offset(codeFormatB.center.x, codeFormatB.bottom), Offset(fileHandlingB.center.x, fileHandlingB.top))
            }

            val testingB = getBounds(node("testing_center").id)
            if (fileHandlingB != null && testingB != null) {
                drawStraightLine(Offset(fileHandlingB.center.x, fileHandlingB.bottom), Offset(testingB.center.x, testingB.top))
            }

            // Testing -> Subtopics (tox, unittest, doctest, pytest)
            testingB?.let { b ->
                val rightAnchor = Offset(b.right, b.center.y)
                listOf(
                    node("node_tox").id,
                    node("node_unittest").id,
                    node("node_doctest").id,
                    node("node_pytest").id
                ).forEach { id ->
                    getBounds(id)?.let { targetB ->
                        drawFanningDottedCurve(rightAnchor, Offset(targetB.left, targetB.center.y), isLeft = false)
                    }
                }
            }

            // Concurrency (glob) / Testing -> Related Roadmaps Card
            val relatedCardB = getBounds("related_roadmaps_card")
            if (testingB != null && relatedCardB != null) {
                drawOrthogonalPath(Offset(testingB.left, testingB.center.y), Offset(relatedCardB.right, relatedCardB.center.y), isDashed = true)
            }
        }

        // --- 2. FOREGROUND NODES & SECTIONS ---
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(vertical = 12.dp),
            horizontalAlignment = Alignment.CenterHorizontally
        ) {
            // Top Row: Related Info Cards
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(bottom = 16.dp),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.Top
            ) {
                // Left Related Info Card
                Surface(
                    shape = RoundedCornerShape(8.dp),
                    color = Color.White,
                    border = BorderStroke(1.dp, Color(0xFFD4E5E1)),
                    shadowElevation = 1.dp,
                    modifier = Modifier.width(160.dp)
                ) {
                    Column(modifier = Modifier.padding(8.dp)) {
                        Text(
                            text = "Related Roadmaps",
                            style = MaterialTheme.typography.labelSmall,
                            fontWeight = FontWeight.Bold,
                            color = EduNovaTextPrimary
                        )
                        Spacer(modifier = Modifier.height(4.dp))
                        listOf("Backend Roadmap", "DevOps Roadmap", "Django Roadmap", "Python for Data Analysis").forEach { title ->
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                modifier = Modifier.padding(vertical = 1.dp)
                            ) {
                                Icon(
                                    imageVector = Icons.Default.CheckCircle,
                                    contentDescription = null,
                                    tint = EduNovaSecondaryConnectorColor,
                                    modifier = Modifier.size(10.dp)
                                )
                                Spacer(modifier = Modifier.width(4.dp))
                                Text(
                                    text = title,
                                    style = MaterialTheme.typography.labelSmall.copy(fontSize = 9.sp),
                                    color = EduNovaTextSecondary
                                )
                            }
                        }
                    }
                }

                // Right Roadmap.sh Info Card
                Surface(
                    shape = RoundedCornerShape(8.dp),
                    color = Color.White,
                    border = BorderStroke(1.dp, Color(0xFFD4E5E1)),
                    shadowElevation = 1.dp,
                    modifier = Modifier.width(160.dp)
                ) {
                    Column(
                        modifier = Modifier.padding(8.dp),
                        horizontalAlignment = Alignment.CenterHorizontally
                    ) {
                        Text(
                            text = "Find the detailed version of this roadmap along with others",
                            style = MaterialTheme.typography.labelSmall.copy(fontSize = 9.sp),
                            color = EduNovaTextSecondary,
                            textAlign = androidx.compose.ui.text.style.TextAlign.Center
                        )
                        Spacer(modifier = Modifier.height(6.dp))
                        Surface(
                            shape = RoundedCornerShape(4.dp),
                            color = Color(0xFFF0F5F3),
                            border = BorderStroke(1.dp, Color(0xFFD4E5E1))
                        ) {
                            Text(
                                text = "roadmap.sh",
                                style = MaterialTheme.typography.labelSmall.copy(fontSize = 10.sp),
                                fontWeight = FontWeight.Bold,
                                color = EduNovaTextPrimary,
                                modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp)
                            )
                        }
                    }
                }
            }

            // Top Root Title Node
            Surface(
                shape = RoundedCornerShape(8.dp),
                color = EduNovaMilestoneBoxBg,
                border = BorderStroke(1.5.dp, EduNovaMilestoneBoxBorder),
                modifier = Modifier
                    .onGloballyPositioned { nodeCoords["python_root_pill"] = it }
                    .padding(bottom = 20.dp)
            ) {
                Text(
                    text = "Python",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold,
                    color = Color.White,
                    modifier = Modifier.padding(horizontal = 24.dp, vertical = 6.dp)
                )
            }

            // MILESTONE 1: Learn the Basics with Left and Right Branches
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                // Left Branch: Fundamentals
                Column(
                    modifier = Modifier.width(180.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                    horizontalAlignment = Alignment.End
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("node_syntax"),
                        isSelected = selectedNodeId == node("node_syntax").id,
                        isCompleted = completedTopicIds.contains(node("node_syntax").id),
                        onClick = { onSelectNode(node("node_syntax")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_syntax").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_variables"),
                        isSelected = selectedNodeId == node("node_variables").id,
                        isCompleted = completedTopicIds.contains(node("node_variables").id),
                        onClick = { onSelectNode(node("node_variables")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_variables").id] = it }
                    )
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(4.dp)
                    ) {
                        EduNovaRoadmapNodeBox(
                            node = node("node_operators"),
                            isSelected = selectedNodeId == node("node_operators").id,
                            isCompleted = completedTopicIds.contains(node("node_operators").id),
                            onClick = { onSelectNode(node("node_operators")) },
                            modifier = Modifier
                                .weight(1f)
                                .onGloballyPositioned { nodeCoords[node("node_operators").id] = it }
                        )
                        EduNovaRoadmapNodeBox(
                            node = node("node_operators_at"),
                            isSelected = selectedNodeId == node("node_operators_at").id,
                            isCompleted = completedTopicIds.contains(node("node_operators_at").id),
                            onClick = { onSelectNode(node("node_operators_at")) },
                            compact = true,
                            modifier = Modifier
                                .width(36.dp)
                                .onGloballyPositioned { nodeCoords[node("node_operators_at").id] = it }
                        )
                    }
                    EduNovaRoadmapNodeBox(
                        node = node("node_strings"),
                        isSelected = selectedNodeId == node("node_strings").id,
                        isCompleted = completedTopicIds.contains(node("node_strings").id),
                        onClick = { onSelectNode(node("node_strings")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_strings").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_conditionals"),
                        isSelected = selectedNodeId == node("node_conditionals").id,
                        isCompleted = completedTopicIds.contains(node("node_conditionals").id),
                        onClick = { onSelectNode(node("node_conditionals")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_conditionals").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_loops"),
                        isSelected = selectedNodeId == node("node_loops").id,
                        isCompleted = completedTopicIds.contains(node("node_loops").id),
                        onClick = { onSelectNode(node("node_loops")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_loops").id] = it }
                    )
                }

                // Center Milestone: Learn the Basics
                EduNovaRoadmapNodeBox(
                    node = node("basics_center"),
                    isSelected = selectedNodeId == node("basics_center").id,
                    isCompleted = completedTopicIds.contains(node("basics_center").id),
                    onClick = { onSelectNode(node("basics_center")) },
                    modifier = Modifier
                        .width(160.dp)
                        .onGloballyPositioned { nodeCoords[node("basics_center").id] = it }
                )

                // Right Branch: Data Types & Control
                Column(
                    modifier = Modifier.width(180.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                    horizontalAlignment = Alignment.Start
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(4.dp)
                    ) {
                        EduNovaRoadmapNodeBox(
                            node = node("node_lists"),
                            isSelected = selectedNodeId == node("node_lists").id,
                            isCompleted = completedTopicIds.contains(node("node_lists").id),
                            onClick = { onSelectNode(node("node_lists")) },
                            compact = true,
                            modifier = Modifier
                                .weight(1f)
                                .onGloballyPositioned { nodeCoords[node("node_lists").id] = it }
                        )
                        EduNovaRoadmapNodeBox(
                            node = node("node_tuples"),
                            isSelected = selectedNodeId == node("node_tuples").id,
                            isCompleted = completedTopicIds.contains(node("node_tuples").id),
                            onClick = { onSelectNode(node("node_tuples")) },
                            compact = true,
                            modifier = Modifier
                                .weight(1f)
                                .onGloballyPositioned { nodeCoords[node("node_tuples").id] = it }
                        )
                        EduNovaRoadmapNodeBox(
                            node = node("node_sets"),
                            isSelected = selectedNodeId == node("node_sets").id,
                            isCompleted = completedTopicIds.contains(node("node_sets").id),
                            onClick = { onSelectNode(node("node_sets")) },
                            compact = true,
                            modifier = Modifier
                                .weight(1f)
                                .onGloballyPositioned { nodeCoords[node("node_sets").id] = it }
                        )
                    }
                    EduNovaRoadmapNodeBox(
                        node = node("node_dicts"),
                        isSelected = selectedNodeId == node("node_dicts").id,
                        isCompleted = completedTopicIds.contains(node("node_dicts").id),
                        onClick = { onSelectNode(node("node_dicts")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_dicts").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_casting"),
                        isSelected = selectedNodeId == node("node_casting").id,
                        isCompleted = completedTopicIds.contains(node("node_casting").id),
                        onClick = { onSelectNode(node("node_casting")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_casting").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_functions"),
                        isSelected = selectedNodeId == node("node_functions").id,
                        isCompleted = completedTopicIds.contains(node("node_functions").id),
                        onClick = { onSelectNode(node("node_functions")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_functions").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_exceptions"),
                        isSelected = selectedNodeId == node("node_exceptions").id,
                        isCompleted = completedTopicIds.contains(node("node_exceptions").id),
                        onClick = { onSelectNode(node("node_exceptions")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_exceptions").id] = it }
                    )
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(4.dp)
                    ) {
                        EduNovaRoadmapNodeBox(
                            node = node("node_comments"),
                            isSelected = selectedNodeId == node("node_comments").id,
                            isCompleted = completedTopicIds.contains(node("node_comments").id),
                            onClick = { onSelectNode(node("node_comments")) },
                            compact = true,
                            modifier = Modifier
                                .weight(1f)
                                .onGloballyPositioned { nodeCoords[node("node_comments").id] = it }
                        )
                        EduNovaRoadmapNodeBox(
                            node = node("node_scope_annot"),
                            isSelected = selectedNodeId == node("node_scope_annot").id,
                            isCompleted = completedTopicIds.contains(node("node_scope_annot").id),
                            onClick = { onSelectNode(node("node_scope_annot")) },
                            compact = true,
                            modifier = Modifier
                                .weight(1.1f)
                                .onGloballyPositioned { nodeCoords[node("node_scope_annot").id] = it }
                        )
                    }
                }
            }

            Spacer(modifier = Modifier.height(28.dp))

            // MILESTONE 2: Data Structures & Algorithms
            EduNovaRoadmapNodeBox(
                node = node("dsa_center"),
                isSelected = selectedNodeId == node("dsa_center").id,
                isCompleted = completedTopicIds.contains(node("dsa_center").id),
                onClick = { onSelectNode(node("dsa_center")) },
                modifier = Modifier
                    .width(220.dp)
                    .onGloballyPositioned { nodeCoords[node("dsa_center").id] = it }
            )

            Spacer(modifier = Modifier.height(16.dp))

            // Middle Section: Left Package Managers, Center DSA Subtopics, Right Modules
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.Top
            ) {
                // Left Column: Package Managers & Environments
                Column(
                    modifier = Modifier.width(180.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    // Package Managers Tool Grid
                    Column(
                        modifier = Modifier.fillMaxWidth(),
                        verticalArrangement = Arrangement.spacedBy(4.dp)
                    ) {
                        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                            EduNovaRoadmapNodeBox(
                                node = node("node_pypi"),
                                isSelected = selectedNodeId == node("node_pypi").id,
                                isCompleted = completedTopicIds.contains(node("node_pypi").id),
                                onClick = { onSelectNode(node("node_pypi")) },
                                compact = true,
                                modifier = Modifier
                                    .weight(1f)
                                    .onGloballyPositioned { nodeCoords[node("node_pypi").id] = it }
                            )
                            EduNovaRoadmapNodeBox(
                                node = node("node_pip"),
                                isSelected = selectedNodeId == node("node_pip").id,
                                isCompleted = completedTopicIds.contains(node("node_pip").id),
                                onClick = { onSelectNode(node("node_pip")) },
                                compact = true,
                                modifier = Modifier
                                    .weight(1f)
                                    .onGloballyPositioned { nodeCoords[node("node_pip").id] = it }
                            )
                        }
                        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                            EduNovaRoadmapNodeBox(
                                node = node("node_conda"),
                                isSelected = selectedNodeId == node("node_conda").id,
                                isCompleted = completedTopicIds.contains(node("node_conda").id),
                                onClick = { onSelectNode(node("node_conda")) },
                                compact = true,
                                modifier = Modifier
                                    .weight(1f)
                                    .onGloballyPositioned { nodeCoords[node("node_conda").id] = it }
                            )
                            EduNovaRoadmapNodeBox(
                                node = node("node_uv"),
                                isSelected = selectedNodeId == node("node_uv").id,
                                isCompleted = completedTopicIds.contains(node("node_uv").id),
                                onClick = { onSelectNode(node("node_uv")) },
                                compact = true,
                                modifier = Modifier
                                    .weight(1f)
                                    .onGloballyPositioned { nodeCoords[node("node_uv").id] = it }
                            )
                        }
                        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                            EduNovaRoadmapNodeBox(
                                node = node("node_poetry"),
                                isSelected = selectedNodeId == node("node_poetry").id,
                                isCompleted = completedTopicIds.contains(node("node_poetry").id),
                                onClick = { onSelectNode(node("node_poetry")) },
                                compact = true,
                                modifier = Modifier
                                    .weight(1f)
                                    .onGloballyPositioned { nodeCoords[node("node_poetry").id] = it }
                            )
                            EduNovaRoadmapNodeBox(
                                node = node("node_pdm"),
                                isSelected = selectedNodeId == node("node_pdm").id,
                                isCompleted = completedTopicIds.contains(node("node_pdm").id),
                                onClick = { onSelectNode(node("node_pdm")) },
                                compact = true,
                                modifier = Modifier
                                    .weight(1f)
                                    .onGloballyPositioned { nodeCoords[node("node_pdm").id] = it }
                            )
                        }
                    }

                    // Package Managers Milestone Node
                    EduNovaRoadmapNodeBox(
                        node = node("node_pkg_managers"),
                        isSelected = selectedNodeId == node("node_pkg_managers").id,
                        isCompleted = completedTopicIds.contains(node("node_pkg_managers").id),
                        onClick = { onSelectNode(node("node_pkg_managers")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_pkg_managers").id] = it }
                    )

                    // Packaging & Language Features Sub-chain
                    EduNovaRoadmapNodeBox(
                        node = node("node_common_packages"),
                        isSelected = selectedNodeId == node("node_common_packages").id,
                        isCompleted = completedTopicIds.contains(node("node_common_packages").id),
                        onClick = { onSelectNode(node("node_common_packages")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_common_packages").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_pyproject"),
                        isSelected = selectedNodeId == node("node_pyproject").id,
                        isCompleted = completedTopicIds.contains(node("node_pyproject").id),
                        onClick = { onSelectNode(node("node_pyproject")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_pyproject").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_comprehensions"),
                        isSelected = selectedNodeId == node("node_comprehensions").id,
                        isCompleted = completedTopicIds.contains(node("node_comprehensions").id),
                        onClick = { onSelectNode(node("node_comprehensions")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_comprehensions").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_generator_expressions"),
                        isSelected = selectedNodeId == node("node_generator_expressions").id,
                        isCompleted = completedTopicIds.contains(node("node_generator_expressions").id),
                        onClick = { onSelectNode(node("node_generator_expressions")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_generator_expressions").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_paradigms"),
                        isSelected = selectedNodeId == node("node_paradigms").id,
                        isCompleted = completedTopicIds.contains(node("node_paradigms").id),
                        onClick = { onSelectNode(node("node_paradigms")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_paradigms").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_context_managers"),
                        isSelected = selectedNodeId == node("node_context_managers").id,
                        isCompleted = completedTopicIds.contains(node("node_context_managers").id),
                        onClick = { onSelectNode(node("node_context_managers")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_context_managers").id] = it }
                    )
                }

                // Center Column: DSA Core Subtopics
                Column(
                    modifier = Modifier.width(180.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("node_arrays_lists"),
                        isSelected = selectedNodeId == node("node_arrays_lists").id,
                        isCompleted = completedTopicIds.contains(node("node_arrays_lists").id),
                        onClick = { onSelectNode(node("node_arrays_lists")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_arrays_lists").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_hash_maps"),
                        isSelected = selectedNodeId == node("node_hash_maps").id,
                        isCompleted = completedTopicIds.contains(node("node_hash_maps").id),
                        onClick = { onSelectNode(node("node_hash_maps")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_hash_maps").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_stacks_queues"),
                        isSelected = selectedNodeId == node("node_stacks_queues").id,
                        isCompleted = completedTopicIds.contains(node("node_stacks_queues").id),
                        onClick = { onSelectNode(node("node_stacks_queues")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_stacks_queues").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_bst"),
                        isSelected = selectedNodeId == node("node_bst").id,
                        isCompleted = completedTopicIds.contains(node("node_bst").id),
                        onClick = { onSelectNode(node("node_bst")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_bst").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_recursion"),
                        isSelected = selectedNodeId == node("node_recursion").id,
                        isCompleted = completedTopicIds.contains(node("node_recursion").id),
                        onClick = { onSelectNode(node("node_recursion")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_recursion").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_sorting_searching"),
                        isSelected = selectedNodeId == node("node_sorting_searching").id,
                        isCompleted = completedTopicIds.contains(node("node_sorting_searching").id),
                        onClick = { onSelectNode(node("node_sorting_searching")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_sorting_searching").id] = it }
                    )
                }

                // Right Column: Modules & Advanced Python
                Column(
                    modifier = Modifier.width(180.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    // Builtin & Custom Modules
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(4.dp)
                    ) {
                        EduNovaRoadmapNodeBox(
                            node = node("node_builtin"),
                            isSelected = selectedNodeId == node("node_builtin").id,
                            isCompleted = completedTopicIds.contains(node("node_builtin").id),
                            onClick = { onSelectNode(node("node_builtin")) },
                            compact = true,
                            modifier = Modifier
                                .weight(1f)
                                .onGloballyPositioned { nodeCoords[node("node_builtin").id] = it }
                        )
                        EduNovaRoadmapNodeBox(
                            node = node("node_custom"),
                            isSelected = selectedNodeId == node("node_custom").id,
                            isCompleted = completedTopicIds.contains(node("node_custom").id),
                            onClick = { onSelectNode(node("node_custom")) },
                            compact = true,
                            modifier = Modifier
                                .weight(1f)
                                .onGloballyPositioned { nodeCoords[node("node_custom").id] = it }
                        )
                    }
                    EduNovaRoadmapNodeBox(
                        node = node("node_modules"),
                        isSelected = selectedNodeId == node("node_modules").id,
                        isCompleted = completedTopicIds.contains(node("node_modules").id),
                        onClick = { onSelectNode(node("node_modules")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_modules").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_error_handling"),
                        isSelected = selectedNodeId == node("node_error_handling").id,
                        isCompleted = completedTopicIds.contains(node("node_error_handling").id),
                        onClick = { onSelectNode(node("node_error_handling")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_error_handling").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_lambdas"),
                        isSelected = selectedNodeId == node("node_lambdas").id,
                        isCompleted = completedTopicIds.contains(node("node_lambdas").id),
                        onClick = { onSelectNode(node("node_lambdas")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_lambdas").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_decorators"),
                        isSelected = selectedNodeId == node("node_decorators").id,
                        isCompleted = completedTopicIds.contains(node("node_decorators").id),
                        onClick = { onSelectNode(node("node_decorators")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_decorators").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_iterators"),
                        isSelected = selectedNodeId == node("node_iterators").id,
                        isCompleted = completedTopicIds.contains(node("node_iterators").id),
                        onClick = { onSelectNode(node("node_iterators")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_iterators").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_regex"),
                        isSelected = selectedNodeId == node("node_regex").id,
                        isCompleted = completedTopicIds.contains(node("node_regex").id),
                        onClick = { onSelectNode(node("node_regex")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_regex").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_variable_scope"),
                        isSelected = selectedNodeId == node("node_variable_scope").id,
                        isCompleted = completedTopicIds.contains(node("node_variable_scope").id),
                        onClick = { onSelectNode(node("node_variable_scope")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_variable_scope").id] = it }
                    )
                }
            }

            Spacer(modifier = Modifier.height(28.dp))

            // MILESTONE 3: Object Oriented Programming
            EduNovaRoadmapNodeBox(
                node = node("oop_center"),
                isSelected = selectedNodeId == node("oop_center").id,
                isCompleted = completedTopicIds.contains(node("oop_center").id),
                onClick = { onSelectNode(node("oop_center")) },
                modifier = Modifier
                    .width(220.dp)
                    .onGloballyPositioned { nodeCoords[node("oop_center").id] = it }
            )

            Spacer(modifier = Modifier.height(16.dp))

            // OOP Subtopics & Right-wing Environments + Static Typing
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.Top
            ) {
                // Left Spacer (matching 180dp column)
                Spacer(modifier = Modifier.width(180.dp))

                // Center Column: OOP Subtopics
                Column(
                    modifier = Modifier.width(180.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                        EduNovaRoadmapNodeBox(
                            node = node("node_classes"),
                            isSelected = selectedNodeId == node("node_classes").id,
                            isCompleted = completedTopicIds.contains(node("node_classes").id),
                            onClick = { onSelectNode(node("node_classes")) },
                            compact = true,
                            modifier = Modifier
                                .weight(1f)
                                .onGloballyPositioned { nodeCoords[node("node_classes").id] = it }
                        )
                        EduNovaRoadmapNodeBox(
                            node = node("node_methods"),
                            isSelected = selectedNodeId == node("node_methods").id,
                            isCompleted = completedTopicIds.contains(node("node_methods").id),
                            onClick = { onSelectNode(node("node_methods")) },
                            compact = true,
                            modifier = Modifier
                                .weight(1f)
                                .onGloballyPositioned { nodeCoords[node("node_methods").id] = it }
                        )
                    }
                    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                        EduNovaRoadmapNodeBox(
                            node = node("node_inheritance"),
                            isSelected = selectedNodeId == node("node_inheritance").id,
                            isCompleted = completedTopicIds.contains(node("node_inheritance").id),
                            onClick = { onSelectNode(node("node_inheritance")) },
                            compact = true,
                            modifier = Modifier
                                .weight(1f)
                                .onGloballyPositioned { nodeCoords[node("node_inheritance").id] = it }
                        )
                        EduNovaRoadmapNodeBox(
                            node = node("node_encapsulation"),
                            isSelected = selectedNodeId == node("node_encapsulation").id,
                            isCompleted = completedTopicIds.contains(node("node_encapsulation").id),
                            onClick = { onSelectNode(node("node_encapsulation")) },
                            compact = true,
                            modifier = Modifier
                                .weight(1f)
                                .onGloballyPositioned { nodeCoords[node("node_encapsulation").id] = it }
                        )
                    }
                }

                // Right Column: Environments & Static Typing
                Column(
                    modifier = Modifier.width(180.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    // Environments Group Container
                    Surface(
                        shape = RoundedCornerShape(8.dp),
                        color = Color.White,
                        border = BorderStroke(1.dp, Color(0xFFD4E5E1)),
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Column(
                            modifier = Modifier.padding(6.dp),
                            verticalArrangement = Arrangement.spacedBy(4.dp),
                            horizontalAlignment = Alignment.CenterHorizontally
                        ) {
                            EduNovaRoadmapNodeBox(
                                node = node("node_pipenv"),
                                isSelected = selectedNodeId == node("node_pipenv").id,
                                isCompleted = completedTopicIds.contains(node("node_pipenv").id),
                                onClick = { onSelectNode(node("node_pipenv")) },
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .onGloballyPositioned { nodeCoords[node("node_pipenv").id] = it }
                            )
                            EduNovaRoadmapNodeBox(
                                node = node("node_virtualenv"),
                                isSelected = selectedNodeId == node("node_virtualenv").id,
                                isCompleted = completedTopicIds.contains(node("node_virtualenv").id),
                                onClick = { onSelectNode(node("node_virtualenv")) },
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .onGloballyPositioned { nodeCoords[node("node_virtualenv").id] = it }
                            )
                            EduNovaRoadmapNodeBox(
                                node = node("node_pyenv"),
                                isSelected = selectedNodeId == node("node_pyenv").id,
                                isCompleted = completedTopicIds.contains(node("node_pyenv").id),
                                onClick = { onSelectNode(node("node_pyenv")) },
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .onGloballyPositioned { nodeCoords[node("node_pyenv").id] = it }
                            )
                            Text(
                                text = "Environments",
                                style = MaterialTheme.typography.labelSmall.copy(fontSize = 10.sp),
                                fontWeight = FontWeight.Bold,
                                color = EduNovaTextSecondary
                            )
                        }
                    }

                    // Static Typing Milestone
                    EduNovaRoadmapNodeBox(
                        node = node("node_static_typing"),
                        isSelected = selectedNodeId == node("node_static_typing").id,
                        isCompleted = completedTopicIds.contains(node("node_static_typing").id),
                        onClick = { onSelectNode(node("node_static_typing")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_static_typing").id] = it }
                    )

                    // Static Typing Subtopics
                    EduNovaRoadmapNodeBox(
                        node = node("node_typing"),
                        isSelected = selectedNodeId == node("node_typing").id,
                        isCompleted = completedTopicIds.contains(node("node_typing").id),
                        onClick = { onSelectNode(node("node_typing")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_typing").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_mypy"),
                        isSelected = selectedNodeId == node("node_mypy").id,
                        isCompleted = completedTopicIds.contains(node("node_mypy").id),
                        onClick = { onSelectNode(node("node_mypy")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_mypy").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_pyright"),
                        isSelected = selectedNodeId == node("node_pyright").id,
                        isCompleted = completedTopicIds.contains(node("node_pyright").id),
                        onClick = { onSelectNode(node("node_pyright")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_pyright").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_pyre"),
                        isSelected = selectedNodeId == node("node_pyre").id,
                        isCompleted = completedTopicIds.contains(node("node_pyre").id),
                        onClick = { onSelectNode(node("node_pyre")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_pyre").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_pydantic"),
                        isSelected = selectedNodeId == node("node_pydantic").id,
                        isCompleted = completedTopicIds.contains(node("node_pydantic").id),
                        onClick = { onSelectNode(node("node_pydantic")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_pydantic").id] = it }
                    )
                }
            }

            Spacer(modifier = Modifier.height(28.dp))

            // MILESTONE 4: Concurrency Center
            EduNovaRoadmapNodeBox(
                node = node("concurrency_center"),
                isSelected = selectedNodeId == node("concurrency_center").id,
                isCompleted = completedTopicIds.contains(node("concurrency_center").id),
                onClick = { onSelectNode(node("concurrency_center")) },
                modifier = Modifier
                    .width(220.dp)
                    .onGloballyPositioned { nodeCoords[node("concurrency_center").id] = it }
            )

            Spacer(modifier = Modifier.height(16.dp))

            // Lower Section: Left Frameworks, Center Concurrency Subtopics, Right Formatting & File Handling
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.Top
            ) {
                // Left Column: Web Frameworks
                Column(
                    modifier = Modifier.width(190.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("node_learn_framework"),
                        isSelected = selectedNodeId == node("node_learn_framework").id,
                        isCompleted = completedTopicIds.contains(node("node_learn_framework").id),
                        onClick = { onSelectNode(node("node_learn_framework")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_learn_framework").id] = it }
                    )

                    // Synchronous & Asynchronous Frameworks Container
                    Surface(
                        shape = RoundedCornerShape(8.dp),
                        color = Color.White,
                        border = BorderStroke(1.dp, Color(0xFFD4E5E1)),
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Column(
                            modifier = Modifier.padding(6.dp),
                            verticalArrangement = Arrangement.spacedBy(4.dp)
                        ) {
                            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                                EduNovaRoadmapNodeBox(
                                    node = node("node_plotly_dash"),
                                    isSelected = selectedNodeId == node("node_plotly_dash").id,
                                    isCompleted = completedTopicIds.contains(node("node_plotly_dash").id),
                                    onClick = { onSelectNode(node("node_plotly_dash")) },
                                    compact = true,
                                    modifier = Modifier
                                        .weight(1f)
                                        .onGloballyPositioned { nodeCoords[node("node_plotly_dash").id] = it }
                                )
                                EduNovaRoadmapNodeBox(
                                    node = node("node_gevent"),
                                    isSelected = selectedNodeId == node("node_gevent").id,
                                    isCompleted = completedTopicIds.contains(node("node_gevent").id),
                                    onClick = { onSelectNode(node("node_gevent")) },
                                    compact = true,
                                    modifier = Modifier
                                        .weight(1f)
                                        .onGloballyPositioned { nodeCoords[node("node_gevent").id] = it }
                                )
                            }
                            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                                EduNovaRoadmapNodeBox(
                                    node = node("node_pyramid"),
                                    isSelected = selectedNodeId == node("node_pyramid").id,
                                    isCompleted = completedTopicIds.contains(node("node_pyramid").id),
                                    onClick = { onSelectNode(node("node_pyramid")) },
                                    compact = true,
                                    modifier = Modifier
                                        .weight(1f)
                                        .onGloballyPositioned { nodeCoords[node("node_pyramid").id] = it }
                                )
                                EduNovaRoadmapNodeBox(
                                    node = node("node_aiohttp"),
                                    isSelected = selectedNodeId == node("node_aiohttp").id,
                                    isCompleted = completedTopicIds.contains(node("node_aiohttp").id),
                                    onClick = { onSelectNode(node("node_aiohttp")) },
                                    compact = true,
                                    modifier = Modifier
                                        .weight(1f)
                                        .onGloballyPositioned { nodeCoords[node("node_aiohttp").id] = it }
                                )
                            }
                            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                                EduNovaRoadmapNodeBox(
                                    node = node("node_tornado"),
                                    isSelected = selectedNodeId == node("node_tornado").id,
                                    isCompleted = completedTopicIds.contains(node("node_tornado").id),
                                    onClick = { onSelectNode(node("node_tornado")) },
                                    compact = true,
                                    modifier = Modifier
                                        .weight(1f)
                                        .onGloballyPositioned { nodeCoords[node("node_tornado").id] = it }
                                )
                                EduNovaRoadmapNodeBox(
                                    node = node("node_sanic"),
                                    isSelected = selectedNodeId == node("node_sanic").id,
                                    isCompleted = completedTopicIds.contains(node("node_sanic").id),
                                    onClick = { onSelectNode(node("node_sanic")) },
                                    compact = true,
                                    modifier = Modifier
                                        .weight(1f)
                                        .onGloballyPositioned { nodeCoords[node("node_sanic").id] = it }
                                )
                            }
                        }
                    }

                    // Bottom Row: Modern APIs (FastAPI, Django, Flask)
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(4.dp)
                    ) {
                        EduNovaRoadmapNodeBox(
                            node = node("node_fastapi"),
                            isSelected = selectedNodeId == node("node_fastapi").id,
                            isCompleted = completedTopicIds.contains(node("node_fastapi").id),
                            onClick = { onSelectNode(node("node_fastapi")) },
                            compact = true,
                            modifier = Modifier
                                .weight(1f)
                                .onGloballyPositioned { nodeCoords[node("node_fastapi").id] = it }
                        )
                        EduNovaRoadmapNodeBox(
                            node = node("node_django"),
                            isSelected = selectedNodeId == node("node_django").id,
                            isCompleted = completedTopicIds.contains(node("node_django").id),
                            onClick = { onSelectNode(node("node_django")) },
                            compact = true,
                            modifier = Modifier
                                .weight(1f)
                                .onGloballyPositioned { nodeCoords[node("node_django").id] = it }
                        )
                        EduNovaRoadmapNodeBox(
                            node = node("node_flask"),
                            isSelected = selectedNodeId == node("node_flask").id,
                            isCompleted = completedTopicIds.contains(node("node_flask").id),
                            onClick = { onSelectNode(node("node_flask")) },
                            compact = true,
                            modifier = Modifier
                                .weight(1f)
                                .onGloballyPositioned { nodeCoords[node("node_flask").id] = it }
                        )
                    }
                }

                // Center Column: Concurrency Subtopics
                Column(
                    modifier = Modifier.width(180.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("node_multiprocessing"),
                        isSelected = selectedNodeId == node("node_multiprocessing").id,
                        isCompleted = completedTopicIds.contains(node("node_multiprocessing").id),
                        onClick = { onSelectNode(node("node_multiprocessing")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_multiprocessing").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_asynchrony"),
                        isSelected = selectedNodeId == node("node_asynchrony").id,
                        isCompleted = completedTopicIds.contains(node("node_asynchrony").id),
                        onClick = { onSelectNode(node("node_asynchrony")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_asynchrony").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_gil"),
                        isSelected = selectedNodeId == node("node_gil").id,
                        isCompleted = completedTopicIds.contains(node("node_gil").id),
                        onClick = { onSelectNode(node("node_gil")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_gil").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_threading"),
                        isSelected = selectedNodeId == node("node_threading").id,
                        isCompleted = completedTopicIds.contains(node("node_threading").id),
                        onClick = { onSelectNode(node("node_threading")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_threading").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_glob"),
                        isSelected = selectedNodeId == node("node_glob").id,
                        isCompleted = completedTopicIds.contains(node("node_glob").id),
                        onClick = { onSelectNode(node("node_glob")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_glob").id] = it }
                    )
                }

                // Right Column: Code Formatting & File Handling
                Column(
                    modifier = Modifier.width(180.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("node_code_formatting"),
                        isSelected = selectedNodeId == node("node_code_formatting").id,
                        isCompleted = completedTopicIds.contains(node("node_code_formatting").id),
                        onClick = { onSelectNode(node("node_code_formatting")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_code_formatting").id] = it }
                    )

                    // Linters & Formatters
                    Column(
                        modifier = Modifier.fillMaxWidth(),
                        verticalArrangement = Arrangement.spacedBy(4.dp)
                    ) {
                        EduNovaRoadmapNodeBox(
                            node = node("node_yapf"),
                            isSelected = selectedNodeId == node("node_yapf").id,
                            isCompleted = completedTopicIds.contains(node("node_yapf").id),
                            onClick = { onSelectNode(node("node_yapf")) },
                            modifier = Modifier
                                .fillMaxWidth()
                                .onGloballyPositioned { nodeCoords[node("node_yapf").id] = it }
                        )
                        EduNovaRoadmapNodeBox(
                            node = node("node_black"),
                            isSelected = selectedNodeId == node("node_black").id,
                            isCompleted = completedTopicIds.contains(node("node_black").id),
                            onClick = { onSelectNode(node("node_black")) },
                            modifier = Modifier
                                .fillMaxWidth()
                                .onGloballyPositioned { nodeCoords[node("node_black").id] = it }
                        )
                        EduNovaRoadmapNodeBox(
                            node = node("node_ruff"),
                            isSelected = selectedNodeId == node("node_ruff").id,
                            isCompleted = completedTopicIds.contains(node("node_ruff").id),
                            onClick = { onSelectNode(node("node_ruff")) },
                            modifier = Modifier
                                .fillMaxWidth()
                                .onGloballyPositioned { nodeCoords[node("node_ruff").id] = it }
                        )
                    }

                    Spacer(modifier = Modifier.height(4.dp))

                    // File Handling & Documentation
                    EduNovaRoadmapNodeBox(
                        node = node("node_sphinx"),
                        isSelected = selectedNodeId == node("node_sphinx").id,
                        isCompleted = completedTopicIds.contains(node("node_sphinx").id),
                        onClick = { onSelectNode(node("node_sphinx")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_sphinx").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_file_handling"),
                        isSelected = selectedNodeId == node("node_file_handling").id,
                        isCompleted = completedTopicIds.contains(node("node_file_handling").id),
                        onClick = { onSelectNode(node("node_file_handling")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_file_handling").id] = it }
                    )
                }
            }

            Spacer(modifier = Modifier.height(28.dp))

            // MILESTONE 5: Testing with Right Branch
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                // Bottom Related Roadmaps Card (Left Side)
                Surface(
                    shape = RoundedCornerShape(8.dp),
                    color = Color.White,
                    border = BorderStroke(1.dp, Color(0xFFD4E5E1)),
                    shadowElevation = 1.dp,
                    modifier = Modifier
                        .width(220.dp)
                        .onGloballyPositioned { nodeCoords["related_roadmaps_card"] = it }
                ) {
                    Column(
                        modifier = Modifier.padding(10.dp),
                        horizontalAlignment = Alignment.CenterHorizontally
                    ) {
                        Text(
                            text = "Have a look at the following related roadmaps",
                            style = MaterialTheme.typography.labelSmall.copy(fontSize = 9.sp),
                            color = EduNovaTextSecondary,
                            textAlign = androidx.compose.ui.text.style.TextAlign.Center
                        )
                        Spacer(modifier = Modifier.height(6.dp))
                        Row(
                            horizontalArrangement = Arrangement.spacedBy(4.dp)
                        ) {
                            listOf("Backend", "Django", "Python for Data Analysis").forEach { badgeTitle ->
                                Surface(
                                    shape = RoundedCornerShape(4.dp),
                                    color = Color(0xFF24777B)
                                ) {
                                    Text(
                                        text = badgeTitle,
                                        style = MaterialTheme.typography.labelSmall.copy(fontSize = 8.sp),
                                        fontWeight = FontWeight.Bold,
                                        color = Color.White,
                                        modifier = Modifier.padding(horizontal = 6.dp, vertical = 3.dp)
                                    )
                                }
                            }
                        }
                    }
                }

                // Center Testing Milestone Node
                EduNovaRoadmapNodeBox(
                    node = node("testing_center"),
                    isSelected = selectedNodeId == node("testing_center").id,
                    isCompleted = completedTopicIds.contains(node("testing_center").id),
                    onClick = { onSelectNode(node("testing_center")) },
                    modifier = Modifier
                        .width(160.dp)
                        .onGloballyPositioned { nodeCoords[node("testing_center").id] = it }
                )

                // Right Branch: Testing Frameworks
                Column(
                    modifier = Modifier.width(180.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                    horizontalAlignment = Alignment.Start
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("node_tox"),
                        isSelected = selectedNodeId == node("node_tox").id,
                        isCompleted = completedTopicIds.contains(node("node_tox").id),
                        onClick = { onSelectNode(node("node_tox")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_tox").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_unittest"),
                        isSelected = selectedNodeId == node("node_unittest").id,
                        isCompleted = completedTopicIds.contains(node("node_unittest").id),
                        onClick = { onSelectNode(node("node_unittest")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_unittest").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_doctest"),
                        isSelected = selectedNodeId == node("node_doctest").id,
                        isCompleted = completedTopicIds.contains(node("node_doctest").id),
                        onClick = { onSelectNode(node("node_doctest")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_doctest").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("node_pytest"),
                        isSelected = selectedNodeId == node("node_pytest").id,
                        isCompleted = completedTopicIds.contains(node("node_pytest").id),
                        onClick = { onSelectNode(node("node_pytest")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("node_pytest").id] = it }
                    )
                }
            }
        }
    }
}
