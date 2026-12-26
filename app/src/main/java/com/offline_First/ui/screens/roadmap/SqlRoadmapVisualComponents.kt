package com.offline_First.ui.screens.roadmap

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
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

/**
 * Connected Visual Diagram for SQL Roadmap.
 * Strictly reflects Screenshot 2 learning flow and connections while adopting
 * Screenshot 5's EduNova Java visual language (mint/teal palette, compact boxes, orthogonal lines).
 */
@Composable
fun SqlVisualRoadmapDiagram(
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

            // Top root -> Learn the Basics
            val rootB = getBounds(node("sql_root").id)
            val basicsB = getBounds(node("sql_basics").id)
            if (rootB != null && basicsB != null) {
                drawStraightLine(Offset(rootB.center.x, rootB.bottom), Offset(basicsB.center.x, basicsB.top))
            }

            // Learn the Basics -> Right wing (RDBMS concepts)
            basicsB?.let { b ->
                val rightAnchor = Offset(b.right, b.center.y)
                listOf(
                    node("sql_what_are_rdbms").id,
                    node("sql_rdbms_benefits").id,
                    node("sql_vs_nosql").id
                ).forEach { id ->
                    getBounds(id)?.let { targetB ->
                        drawFanningDottedCurve(rightAnchor, Offset(targetB.left, targetB.center.y), isLeft = false)
                    }
                }
            }

            // Basics -> Basic SQL Syntax
            val syntaxB = getBounds(node("sql_basic_syntax").id)
            if (basicsB != null && syntaxB != null) {
                drawStraightLine(Offset(basicsB.center.x, basicsB.bottom), Offset(syntaxB.center.x, syntaxB.top))
            }

            // Syntax -> Left wing (Keywords, Data Types, Operators)
            syntaxB?.let { b ->
                val leftAnchor = Offset(b.left, b.center.y)
                listOf(
                    node("sql_keywords").id,
                    node("sql_data_types").id,
                    node("sql_operators").id
                ).forEach { id ->
                    getBounds(id)?.let { targetB ->
                        drawFanningDottedCurve(leftAnchor, Offset(targetB.right, targetB.center.y), isLeft = true)
                    }
                }
            }

            // Syntax -> DDL
            val ddlB = getBounds(node("sql_ddl").id)
            if (syntaxB != null && ddlB != null) {
                drawStraightLine(Offset(syntaxB.right, syntaxB.center.y), Offset(ddlB.left, ddlB.center.y))
            }

            // DDL -> Right branch (Truncate, Alter, Create, Drop)
            ddlB?.let { b ->
                getBounds(node("sql_create_table").id)?.let { targetB ->
                    drawStraightLine(Offset(b.center.x, b.bottom), Offset(targetB.center.x, targetB.top), isDashed = true)
                }
            }

            // Syntax / DDL -> DML
            val dmlB = getBounds(node("sql_dml").id)
            if (syntaxB != null && dmlB != null) {
                drawStraightLine(Offset(syntaxB.center.x, syntaxB.bottom), Offset(dmlB.center.x, dmlB.top))
            }

            // DML -> Aggregate Queries (Left)
            val aggB = getBounds(node("sql_aggregates").id)
            if (dmlB != null && aggB != null) {
                drawOrthogonalPath(Offset(dmlB.left, dmlB.center.y), Offset(aggB.right, aggB.center.y))
            }

            // Aggregates -> subtopics
            aggB?.let { b ->
                val leftAnchor = Offset(b.left, b.center.y)
                listOf(
                    node("sql_sum").id,
                    node("sql_count").id,
                    node("sql_avg").id,
                    node("sql_min_max").id,
                    node("sql_group_by").id,
                    node("sql_having").id
                ).forEach { id ->
                    getBounds(id)?.let { targetB ->
                        drawFanningDottedCurve(leftAnchor, Offset(targetB.right, targetB.center.y), isLeft = true)
                    }
                }
            }

            // DML -> Data Constraints (Right)
            val constrB = getBounds(node("sql_constraints").id)
            if (dmlB != null && constrB != null) {
                drawStraightLine(Offset(dmlB.center.x, dmlB.bottom), Offset(constrB.center.x, constrB.top))
            }

            // Constraints -> Subqueries (Left) and JOINs (Right)
            val subqB = getBounds(node("sql_subqueries").id)
            val joinsB = getBounds(node("sql_joins").id)
            if (constrB != null && subqB != null) {
                drawOrthogonalPath(Offset(constrB.left, constrB.center.y), Offset(subqB.right, subqB.center.y))
            }
            if (constrB != null && joinsB != null) {
                drawStraightLine(Offset(constrB.right, constrB.center.y), Offset(joinsB.left, joinsB.center.y))
            }

            // Subqueries & JOINs -> Advanced Functions & Views
            val advFuncB = getBounds(node("sql_adv_functions").id)
            val viewsB = getBounds(node("sql_views").id)
            if (subqB != null && advFuncB != null) {
                drawStraightLine(Offset(subqB.center.x, subqB.bottom), Offset(advFuncB.center.x, advFuncB.top))
            }
            if (advFuncB != null && viewsB != null) {
                drawStraightLine(Offset(advFuncB.center.x, advFuncB.bottom), Offset(viewsB.center.x, viewsB.top))
            }

            // Views -> Indexes & Transactions & Stored Procedures
            val idxB = getBounds(node("sql_indexes").id)
            val transB = getBounds(node("sql_transactions").id)
            val secB = getBounds(node("sql_data_integrity_sec").id)
            val spB = getBounds(node("sql_stored_procs").id)
            if (viewsB != null && secB != null) {
                drawStraightLine(Offset(viewsB.center.x, viewsB.bottom), Offset(secB.center.x, secB.top))
            }
            if (secB != null && spB != null) {
                drawStraightLine(Offset(secB.left, secB.center.y), Offset(spB.right, spB.center.y))
            }
            if (secB != null && transB != null) {
                drawStraightLine(Offset(secB.right, secB.center.y), Offset(transB.left, transB.center.y))
            }
            if (transB != null && idxB != null) {
                drawStraightLine(Offset(transB.center.x, transB.top), Offset(idxB.center.x, idxB.bottom))
            }

            // Stored Procs -> Performance Optimization
            val perfB = getBounds(node("sql_performance_opt").id)
            if (spB != null && perfB != null) {
                drawStraightLine(Offset(spB.center.x, spB.bottom), Offset(perfB.center.x, perfB.top))
            }

            // Performance Opt & Sec -> Advanced SQL
            val advSqlB = getBounds(node("sql_advanced").id)
            if (perfB != null && advSqlB != null) {
                drawOrthogonalPath(Offset(perfB.right, perfB.bottom), Offset(advSqlB.left, advSqlB.center.y))
            }

            // Advanced SQL -> Window Functions, CTEs, etc.
            advSqlB?.let { b ->
                val rightAnchor = Offset(b.right, b.center.y)
                listOf(
                    node("sql_window_funcs").id,
                    node("sql_recursive_queries").id,
                    node("sql_pivot_unpivot").id,
                    node("sql_ctes").id
                ).forEach { id ->
                    getBounds(id)?.let { targetB ->
                        drawFanningDottedCurve(rightAnchor, Offset(targetB.left, targetB.center.y), isLeft = false)
                    }
                }
            }
        }

        // --- 2. FOREGROUND COMPOSE NODE BOXES ---
        Column(
            modifier = Modifier.fillMaxWidth(),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(16.dp)
        ) {
            // Root Node: SQL
            Surface(
                shape = RoundedCornerShape(8.dp),
                color = EduNovaMilestoneBoxBg,
                modifier = Modifier
                    .padding(top = 16.dp)
                    .onGloballyPositioned { nodeCoords[node("sql_root").id] = it }
            ) {
                Text(
                    text = "SQL",
                    fontWeight = FontWeight.ExtraBold,
                    fontSize = 15.sp,
                    color = Color.White,
                    modifier = Modifier.padding(horizontal = 24.dp, vertical = 8.dp)
                )
            }

            // =================================================================
            // MILESTONE 1: Learn the Basics (Right branch RDBMS)
            // =================================================================
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Spacer(modifier = Modifier.width(160.dp))

                EduNovaRoadmapNodeBox(
                    node = node("sql_basics"),
                    isSelected = selectedNodeId == node("sql_basics").id,
                    isCompleted = completedTopicIds.contains(node("sql_basics").id),
                    onClick = { onSelectNode(node("sql_basics")) },
                    modifier = Modifier
                        .width(170.dp)
                        .onGloballyPositioned { nodeCoords[node("sql_basics").id] = it }
                )

                // Right Wing: Relational DB Concepts
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    listOf(
                        node("sql_what_are_rdbms"),
                        node("sql_rdbms_benefits"),
                        node("sql_vs_nosql")
                    ).forEach { node ->
                        EduNovaRoadmapNodeBox(
                            node = node,
                            isSelected = selectedNodeId == node.id,
                            isCompleted = completedTopicIds.contains(node.id),
                            onClick = { onSelectNode(node) },
                            compact = true,
                            modifier = Modifier
                                .fillMaxWidth()
                                .onGloballyPositioned { nodeCoords[node.id] = it }
                        )
                    }
                }
            }

            // =================================================================
            // MILESTONE 2: Basic SQL Syntax & DDL
            // =================================================================
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                // Left Wing: Keywords, Data Types, Operators
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    listOf(
                        node("sql_keywords"),
                        node("sql_data_types"),
                        node("sql_operators")
                    ).forEach { node ->
                        EduNovaRoadmapNodeBox(
                            node = node,
                            isSelected = selectedNodeId == node.id,
                            isCompleted = completedTopicIds.contains(node.id),
                            onClick = { onSelectNode(node) },
                            compact = true,
                            modifier = Modifier
                                .fillMaxWidth()
                                .onGloballyPositioned { nodeCoords[node.id] = it }
                        )
                    }
                }

                // Center: Basic SQL Syntax
                EduNovaRoadmapNodeBox(
                    node = node("sql_basic_syntax"),
                    isSelected = selectedNodeId == node("sql_basic_syntax").id,
                    isCompleted = completedTopicIds.contains(node("sql_basic_syntax").id),
                    onClick = { onSelectNode(node("sql_basic_syntax")) },
                    modifier = Modifier
                        .width(170.dp)
                        .onGloballyPositioned { nodeCoords[node("sql_basic_syntax").id] = it }
                )

                // Right: DDL
                EduNovaRoadmapNodeBox(
                    node = node("sql_ddl"),
                    isSelected = selectedNodeId == node("sql_ddl").id,
                    isCompleted = completedTopicIds.contains(node("sql_ddl").id),
                    onClick = { onSelectNode(node("sql_ddl")) },
                    modifier = Modifier
                        .width(160.dp)
                        .onGloballyPositioned { nodeCoords[node("sql_ddl").id] = it }
                )
            }

            // Statements & DDL Columns
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.Top
            ) {
                // Statements (Left)
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(4.dp)
                    ) {
                        listOf(node("sql_select"), node("sql_insert")).forEach { node ->
                            EduNovaRoadmapNodeBox(
                                node = node,
                                isSelected = selectedNodeId == node.id,
                                isCompleted = completedTopicIds.contains(node.id),
                                onClick = { onSelectNode(node) },
                                compact = true,
                                modifier = Modifier.weight(1f).onGloballyPositioned { nodeCoords[node.id] = it }
                            )
                        }
                    }
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(4.dp)
                    ) {
                        listOf(node("sql_update"), node("sql_delete")).forEach { node ->
                            EduNovaRoadmapNodeBox(
                                node = node,
                                isSelected = selectedNodeId == node.id,
                                isCompleted = completedTopicIds.contains(node.id),
                                onClick = { onSelectNode(node) },
                                compact = true,
                                modifier = Modifier.weight(1f).onGloballyPositioned { nodeCoords[node.id] = it }
                            )
                        }
                    }
                }

                // DML (Center)
                EduNovaRoadmapNodeBox(
                    node = node("sql_dml"),
                    isSelected = selectedNodeId == node("sql_dml").id,
                    isCompleted = completedTopicIds.contains(node("sql_dml").id),
                    onClick = { onSelectNode(node("sql_dml")) },
                    modifier = Modifier
                        .width(170.dp)
                        .onGloballyPositioned { nodeCoords[node("sql_dml").id] = it }
                )

                // DDL Subtopics (Right)
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    listOf(
                        node("sql_create_table"),
                        node("sql_alter_table"),
                        node("sql_drop_table"),
                        node("sql_truncate_table")
                    ).forEach { node ->
                        EduNovaRoadmapNodeBox(
                            node = node,
                            isSelected = selectedNodeId == node.id,
                            isCompleted = completedTopicIds.contains(node.id),
                            onClick = { onSelectNode(node) },
                            compact = true,
                            modifier = Modifier
                                .fillMaxWidth()
                                .onGloballyPositioned { nodeCoords[node.id] = it }
                        )
                    }
                }
            }

            Spacer(modifier = Modifier.height(8.dp))

            // =================================================================
            // MILESTONE 3: Aggregate Queries & Data Constraints
            // =================================================================
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                // Aggregate Queries (Left)
                EduNovaRoadmapNodeBox(
                    node = node("sql_aggregates"),
                    isSelected = selectedNodeId == node("sql_aggregates").id,
                    isCompleted = completedTopicIds.contains(node("sql_aggregates").id),
                    onClick = { onSelectNode(node("sql_aggregates")) },
                    modifier = Modifier
                        .width(160.dp)
                        .onGloballyPositioned { nodeCoords[node("sql_aggregates").id] = it }
                )

                // Center Spacer
                Spacer(modifier = Modifier.width(170.dp))

                // Data Constraints (Right)
                EduNovaRoadmapNodeBox(
                    node = node("sql_constraints"),
                    isSelected = selectedNodeId == node("sql_constraints").id,
                    isCompleted = completedTopicIds.contains(node("sql_constraints").id),
                    onClick = { onSelectNode(node("sql_constraints")) },
                    modifier = Modifier
                        .width(160.dp)
                        .onGloballyPositioned { nodeCoords[node("sql_constraints").id] = it }
                )
            }

            // Aggregate Tools & Constraints Tools
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.Top
            ) {
                // Aggregates subtopics (Left)
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(4.dp)
                    ) {
                        listOf(node("sql_sum"), node("sql_count")).forEach { node ->
                            EduNovaRoadmapNodeBox(
                                node = node,
                                isSelected = selectedNodeId == node.id,
                                isCompleted = completedTopicIds.contains(node.id),
                                onClick = { onSelectNode(node) },
                                compact = true,
                                modifier = Modifier.weight(1f).onGloballyPositioned { nodeCoords[node.id] = it }
                            )
                        }
                    }
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(4.dp)
                    ) {
                        listOf(node("sql_avg"), node("sql_min_max")).forEach { node ->
                            EduNovaRoadmapNodeBox(
                                node = node,
                                isSelected = selectedNodeId == node.id,
                                isCompleted = completedTopicIds.contains(node.id),
                                onClick = { onSelectNode(node) },
                                compact = true,
                                modifier = Modifier.weight(1f).onGloballyPositioned { nodeCoords[node.id] = it }
                            )
                        }
                    }
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(4.dp)
                    ) {
                        listOf(node("sql_group_by"), node("sql_having")).forEach { node ->
                            EduNovaRoadmapNodeBox(
                                node = node,
                                isSelected = selectedNodeId == node.id,
                                isCompleted = completedTopicIds.contains(node.id),
                                onClick = { onSelectNode(node) },
                                compact = true,
                                modifier = Modifier.weight(1f).onGloballyPositioned { nodeCoords[node.id] = it }
                            )
                        }
                    }
                }

                // Subqueries (Center) & JOINs (Right)
                EduNovaRoadmapNodeBox(
                    node = node("sql_subqueries"),
                    isSelected = selectedNodeId == node("sql_subqueries").id,
                    isCompleted = completedTopicIds.contains(node("sql_subqueries").id),
                    onClick = { onSelectNode(node("sql_subqueries")) },
                    modifier = Modifier
                        .width(170.dp)
                        .onGloballyPositioned { nodeCoords[node("sql_subqueries").id] = it }
                )

                // Constraints list (Right)
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    listOf(
                        node("sql_primary_key"),
                        node("sql_foreign_key"),
                        node("sql_unique"),
                        node("sql_not_null"),
                        node("sql_check")
                    ).forEach { node ->
                        EduNovaRoadmapNodeBox(
                            node = node,
                            isSelected = selectedNodeId == node.id,
                            isCompleted = completedTopicIds.contains(node.id),
                            onClick = { onSelectNode(node) },
                            compact = true,
                            modifier = Modifier
                                .fillMaxWidth()
                                .onGloballyPositioned { nodeCoords[node.id] = it }
                        )
                    }
                }
            }

            Spacer(modifier = Modifier.height(8.dp))

            // =================================================================
            // MILESTONE 4: JOIN Queries & Advanced Functions & Views
            // =================================================================
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.Top
            ) {
                // Advanced Functions (Left)
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("sql_adv_functions"),
                        isSelected = selectedNodeId == node("sql_adv_functions").id,
                        isCompleted = completedTopicIds.contains(node("sql_adv_functions").id),
                        onClick = { onSelectNode(node("sql_adv_functions")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("sql_adv_functions").id] = it }
                    )
                    listOf(
                        node("sql_string_funcs"),
                        node("sql_datetime_funcs"),
                        node("sql_numeric_funcs"),
                        node("sql_coalesce")
                    ).forEach { node ->
                        EduNovaRoadmapNodeBox(
                            node = node,
                            isSelected = selectedNodeId == node.id,
                            isCompleted = completedTopicIds.contains(node.id),
                            onClick = { onSelectNode(node) },
                            compact = true,
                            modifier = Modifier
                                .fillMaxWidth()
                                .onGloballyPositioned { nodeCoords[node.id] = it }
                        )
                    }
                }

                // Views (Center)
                Column(
                    modifier = Modifier.width(170.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                    horizontalAlignment = Alignment.CenterHorizontally
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("sql_views"),
                        isSelected = selectedNodeId == node("sql_views").id,
                        isCompleted = completedTopicIds.contains(node("sql_views").id),
                        onClick = { onSelectNode(node("sql_views")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("sql_views").id] = it }
                    )
                }

                // JOIN Queries & Types (Right)
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("sql_joins"),
                        isSelected = selectedNodeId == node("sql_joins").id,
                        isCompleted = completedTopicIds.contains(node("sql_joins").id),
                        onClick = { onSelectNode(node("sql_joins")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("sql_joins").id] = it }
                    )
                    listOf(
                        node("sql_inner_join"),
                        node("sql_left_join"),
                        node("sql_right_join"),
                        node("sql_full_outer_join"),
                        node("sql_self_join")
                    ).forEach { node ->
                        EduNovaRoadmapNodeBox(
                            node = node,
                            isSelected = selectedNodeId == node.id,
                            isCompleted = completedTopicIds.contains(node.id),
                            onClick = { onSelectNode(node) },
                            compact = true,
                            modifier = Modifier
                                .fillMaxWidth()
                                .onGloballyPositioned { nodeCoords[node.id] = it }
                        )
                    }
                }
            }

            Spacer(modifier = Modifier.height(8.dp))

            // =================================================================
            // MILESTONE 5: Stored Procs + Security + Transactions + Indexes
            // =================================================================
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                // Stored Procedures (Left)
                EduNovaRoadmapNodeBox(
                    node = node("sql_stored_procs"),
                    isSelected = selectedNodeId == node("sql_stored_procs").id,
                    isCompleted = completedTopicIds.contains(node("sql_stored_procs").id),
                    onClick = { onSelectNode(node("sql_stored_procs")) },
                    modifier = Modifier
                        .width(160.dp)
                        .onGloballyPositioned { nodeCoords[node("sql_stored_procs").id] = it }
                )

                // Data Integrity & Security (Center)
                EduNovaRoadmapNodeBox(
                    node = node("sql_data_integrity_sec"),
                    isSelected = selectedNodeId == node("sql_data_integrity_sec").id,
                    isCompleted = completedTopicIds.contains(node("sql_data_integrity_sec").id),
                    onClick = { onSelectNode(node("sql_data_integrity_sec")) },
                    modifier = Modifier
                        .width(170.dp)
                        .onGloballyPositioned { nodeCoords[node("sql_data_integrity_sec").id] = it }
                )

                // Transactions (Right)
                EduNovaRoadmapNodeBox(
                    node = node("sql_transactions"),
                    isSelected = selectedNodeId == node("sql_transactions").id,
                    isCompleted = completedTopicIds.contains(node("sql_transactions").id),
                    onClick = { onSelectNode(node("sql_transactions")) },
                    modifier = Modifier
                        .width(160.dp)
                        .onGloballyPositioned { nodeCoords[node("sql_transactions").id] = it }
                )
            }

            // Indexes row right under Transactions
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.End
            ) {
                EduNovaRoadmapNodeBox(
                    node = node("sql_indexes"),
                    isSelected = selectedNodeId == node("sql_indexes").id,
                    isCompleted = completedTopicIds.contains(node("sql_indexes").id),
                    onClick = { onSelectNode(node("sql_indexes")) },
                    modifier = Modifier
                        .width(160.dp)
                        .onGloballyPositioned { nodeCoords[node("sql_indexes").id] = it }
                )
            }

            Spacer(modifier = Modifier.height(8.dp))

            // =================================================================
            // MILESTONE 6: Performance Optimization & Advanced SQL
            // =================================================================
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.Top
            ) {
                // Performance Optimization (Left)
                EduNovaRoadmapNodeBox(
                    node = node("sql_performance_opt"),
                    isSelected = selectedNodeId == node("sql_performance_opt").id,
                    isCompleted = completedTopicIds.contains(node("sql_performance_opt").id),
                    onClick = { onSelectNode(node("sql_performance_opt")) },
                    modifier = Modifier
                        .width(160.dp)
                        .onGloballyPositioned { nodeCoords[node("sql_performance_opt").id] = it }
                )

                // Advanced SQL (Center)
                EduNovaRoadmapNodeBox(
                    node = node("sql_advanced"),
                    isSelected = selectedNodeId == node("sql_advanced").id,
                    isCompleted = completedTopicIds.contains(node("sql_advanced").id),
                    onClick = { onSelectNode(node("sql_advanced")) },
                    modifier = Modifier
                        .width(170.dp)
                        .onGloballyPositioned { nodeCoords[node("sql_advanced").id] = it }
                )

                // Window Functions & CTEs (Right)
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    listOf(
                        node("sql_window_funcs"),
                        node("sql_recursive_queries"),
                        node("sql_pivot_unpivot"),
                        node("sql_ctes")
                    ).forEach { node ->
                        EduNovaRoadmapNodeBox(
                            node = node,
                            isSelected = selectedNodeId == node.id,
                            isCompleted = completedTopicIds.contains(node.id),
                            onClick = { onSelectNode(node) },
                            compact = true,
                            modifier = Modifier
                                .fillMaxWidth()
                                .onGloballyPositioned { nodeCoords[node.id] = it }
                        )
                    }
                }
            }

            Spacer(modifier = Modifier.height(24.dp))
        }
    }
}
