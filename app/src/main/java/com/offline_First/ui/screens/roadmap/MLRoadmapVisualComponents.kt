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
 * Connected Visual Diagram for Machine Learning Roadmap.
 * Strictly reflects Screenshots 3 & 4 learning sequence while adopting
 * Screenshot 5's EduNova Java visual language (mint/teal palette, compact boxes, orthogonal lines).
 */
@Composable
fun MLVisualRoadmapDiagram(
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

            // Root -> Intro
            val rootB = getBounds(node("ml_root").id)
            val introB = getBounds(node("ml_intro").id)
            if (rootB != null && introB != null) {
                drawStraightLine(Offset(rootB.center.x, rootB.bottom), Offset(introB.center.x, introB.top))
            }

            // Intro -> Right wing (What is ML Eng, ML vs AI, Skills)
            introB?.let { b ->
                val rightAnchor = Offset(b.right, b.center.y)
                listOf(
                    node("ml_what_is_ml_eng").id,
                    node("ml_vs_ai").id,
                    node("ml_skills_resp").id
                ).forEach { id ->
                    getBounds(id)?.let { targetB ->
                        drawFanningDottedCurve(rightAnchor, Offset(targetB.left, targetB.center.y), isLeft = false)
                    }
                }
            }

            // Intro -> Math Foundations
            val mathB = getBounds(node("ml_math_foundations").id)
            if (introB != null && mathB != null) {
                drawStraightLine(Offset(introB.center.x, introB.bottom), Offset(mathB.center.x, mathB.top))
            }

            // Math -> Linear Algebra & Calculus & Stats & Prob
            val laB = getBounds(node("ml_linear_algebra").id)
            val calcB = getBounds(node("ml_calculus").id)
            if (mathB != null && laB != null) {
                drawStraightLine(Offset(mathB.center.x, mathB.bottom), Offset(laB.center.x, laB.top))
            }
            if (laB != null && calcB != null) {
                drawOrthogonalPath(Offset(laB.left, laB.center.y), Offset(calcB.right, calcB.center.y))
            }

            // LA -> Right wing (matrix ops, vectors, SVD, etc.)
            laB?.let { b ->
                val rightAnchor = Offset(b.right, b.center.y)
                listOf(
                    node("ml_matrix_ops").id,
                    node("ml_scalars_vectors").id,
                    node("ml_svd").id,
                    node("ml_determinants").id,
                    node("ml_eigenvalues").id
                ).forEach { id ->
                    getBounds(id)?.let { targetB ->
                        drawFanningDottedCurve(rightAnchor, Offset(targetB.left, targetB.center.y), isLeft = false)
                    }
                }
            }

            // Calculus -> Discrete Math -> Statistics
            val discB = getBounds(node("ml_discrete_math").id)
            if (calcB != null && discB != null) {
                drawStraightLine(Offset(calcB.center.x, calcB.bottom), Offset(discB.center.x, discB.top))
            }

            val statsB = getBounds(node("ml_statistics").id)
            if (discB != null && statsB != null) {
                drawStraightLine(Offset(discB.center.x, discB.bottom), Offset(statsB.center.x, statsB.top))
            }

            // Stats -> Probability
            val probB = getBounds(node("ml_probability").id)
            if (statsB != null && probB != null) {
                drawStraightLine(Offset(statsB.right, statsB.center.y), Offset(probB.left, probB.center.y))
            }

            // Stats / Prob -> Programming Fundamentals
            val progB = getBounds(node("ml_prog_fund").id)
            if (probB != null && progB != null) {
                drawOrthogonalPath(Offset(probB.center.x, probB.bottom), Offset(progB.center.x, progB.top))
            }

            // Programming -> Python & OOP & Essential Libs
            val pyB = getBounds(node("ml_python").id)
            val oopB = getBounds(node("ml_oop").id)
            val libsB = getBounds(node("ml_essential_libs").id)
            if (progB != null && pyB != null) {
                drawStraightLine(Offset(progB.center.x, progB.bottom), Offset(pyB.center.x, pyB.top))
            }
            if (pyB != null && oopB != null) {
                drawOrthogonalPath(Offset(pyB.left, pyB.center.y), Offset(oopB.right, oopB.center.y))
            }
            if (oopB != null && libsB != null) {
                drawStraightLine(Offset(oopB.center.x, oopB.bottom), Offset(libsB.center.x, libsB.top))
            }

            // Programming / Libs -> Data Collection & Data Cleaning
            val dataColB = getBounds(node("ml_data_collection").id)
            if (libsB != null && dataColB != null) {
                drawStraightLine(Offset(libsB.center.x, libsB.bottom), Offset(dataColB.center.x, dataColB.top))
            }

            val preprocB = getBounds(node("ml_preprocessing").id)
            if (dataColB != null && preprocB != null) {
                drawOrthogonalPath(Offset(dataColB.right, dataColB.center.y), Offset(preprocB.left, preprocB.center.y))
            }

            // Data Prep -> Types of ML & Scikit-learn
            val typesMlB = getBounds(node("ml_types_of_ml").id)
            val sklB = getBounds(node("ml_scikit_learn").id)
            if (dataColB != null && typesMlB != null) {
                drawStraightLine(Offset(dataColB.center.x, dataColB.bottom), Offset(typesMlB.center.x, typesMlB.top))
            }
            if (typesMlB != null && sklB != null) {
                drawStraightLine(Offset(typesMlB.center.x, typesMlB.bottom), Offset(sklB.center.x, sklB.top))
            }

            // Scikit-learn -> Supervised & Unsupervised
            val supB = getBounds(node("ml_supervised").id)
            val unsupB = getBounds(node("ml_unsupervised").id)
            if (sklB != null && supB != null) {
                drawOrthogonalPath(Offset(sklB.left, sklB.bottom), Offset(supB.center.x, supB.top))
            }
            if (sklB != null && unsupB != null) {
                drawOrthogonalPath(Offset(sklB.right, sklB.bottom), Offset(unsupB.center.x, unsupB.top))
            }

            // Supervised -> Classification & Regression
            val classB = getBounds(node("ml_classification").id)
            val regB = getBounds(node("ml_regression").id)
            if (supB != null && classB != null) {
                drawStraightLine(Offset(supB.center.x, supB.bottom), Offset(classB.center.x, classB.top))
            }
            if (classB != null && regB != null) {
                drawStraightLine(Offset(classB.right, classB.center.y), Offset(regB.left, regB.center.y))
            }

            // Supervised & Unsupervised -> Model Evaluation
            val evalB = getBounds(node("ml_model_evaluation").id)
            if (regB != null && evalB != null) {
                drawOrthogonalPath(Offset(regB.center.x, regB.bottom), Offset(evalB.center.x, evalB.top))
            }

            // Evaluation -> Deep Learning
            val dlB = getBounds(node("ml_deep_learning").id)
            if (evalB != null && dlB != null) {
                drawStraightLine(Offset(evalB.center.x, evalB.bottom), Offset(dlB.center.x, dlB.top))
            }

            // Deep Learning -> CNN, RNN, Transformers, GANs
            val cnnB = getBounds(node("ml_cnn").id)
            val rnnB = getBounds(node("ml_rnn").id)
            val attB = getBounds(node("ml_attention").id)
            if (dlB != null && cnnB != null) {
                drawOrthogonalPath(Offset(dlB.left, dlB.bottom), Offset(cnnB.center.x, cnnB.top))
            }
            if (dlB != null && rnnB != null) {
                drawStraightLine(Offset(dlB.center.x, dlB.bottom), Offset(rnnB.center.x, rnnB.top))
            }
            if (dlB != null && attB != null) {
                drawOrthogonalPath(Offset(dlB.right, dlB.bottom), Offset(attB.center.x, attB.top))
            }

            // Deep Learning -> Advanced Concepts (Explainable AI & NLP)
            val advB = getBounds(node("ml_advanced").id)
            val nlpB = getBounds(node("ml_nlp").id)
            if (attB != null && advB != null) {
                drawStraightLine(Offset(attB.center.x, attB.bottom), Offset(advB.center.x, advB.top))
            }
            if (advB != null && nlpB != null) {
                drawStraightLine(Offset(advB.center.x, advB.bottom), Offset(nlpB.center.x, nlpB.top))
            }

            // NLP -> Subtopics
            nlpB?.let { b ->
                val rightAnchor = Offset(b.right, b.center.y)
                listOf(
                    node("ml_tokenization").id,
                    node("ml_lemmatization").id,
                    node("ml_embeddings").id,
                    node("ml_attention_models").id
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
            // Root Node
            Surface(
                shape = RoundedCornerShape(8.dp),
                color = EduNovaMilestoneBoxBg,
                modifier = Modifier
                    .padding(top = 16.dp)
                    .onGloballyPositioned { nodeCoords[node("ml_root").id] = it }
            ) {
                Text(
                    text = "Machine Learning",
                    fontWeight = FontWeight.ExtraBold,
                    fontSize = 15.sp,
                    color = Color.White,
                    modifier = Modifier.padding(horizontal = 24.dp, vertical = 8.dp)
                )
            }

            // =================================================================
            // MILESTONE 1: Introduction
            // =================================================================
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Spacer(modifier = Modifier.width(160.dp))

                EduNovaRoadmapNodeBox(
                    node = node("ml_intro"),
                    isSelected = selectedNodeId == node("ml_intro").id,
                    isCompleted = completedTopicIds.contains(node("ml_intro").id),
                    onClick = { onSelectNode(node("ml_intro")) },
                    modifier = Modifier
                        .width(170.dp)
                        .onGloballyPositioned { nodeCoords[node("ml_intro").id] = it }
                )

                // Right Wing: What is ML Eng?, etc.
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    listOf(
                        node("ml_what_is_ml_eng"),
                        node("ml_vs_ai"),
                        node("ml_skills_resp")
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
            // MILESTONE 2: Mathematical Foundations
            // =================================================================
            EduNovaRoadmapNodeBox(
                node = node("ml_math_foundations"),
                isSelected = selectedNodeId == node("ml_math_foundations").id,
                isCompleted = completedTopicIds.contains(node("ml_math_foundations").id),
                onClick = { onSelectNode(node("ml_math_foundations")) },
                modifier = Modifier
                    .width(220.dp)
                    .onGloballyPositioned { nodeCoords[node("ml_math_foundations").id] = it }
            )

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.Top
            ) {
                // Calculus & Discrete Math (Left)
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("ml_calculus"),
                        isSelected = selectedNodeId == node("ml_calculus").id,
                        isCompleted = completedTopicIds.contains(node("ml_calculus").id),
                        onClick = { onSelectNode(node("ml_calculus")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("ml_calculus").id] = it }
                    )

                    listOf(
                        node("ml_derivatives"),
                        node("ml_chain_rule"),
                        node("ml_gradient_hessian"),
                        node("ml_discrete_math")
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

                // Linear Algebra (Center)
                Column(
                    modifier = Modifier.width(170.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                    horizontalAlignment = Alignment.CenterHorizontally
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("ml_linear_algebra"),
                        isSelected = selectedNodeId == node("ml_linear_algebra").id,
                        isCompleted = completedTopicIds.contains(node("ml_linear_algebra").id),
                        onClick = { onSelectNode(node("ml_linear_algebra")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("ml_linear_algebra").id] = it }
                    )
                }

                // Linear Algebra Subtopics (Right)
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    listOf(
                        node("ml_matrix_ops"),
                        node("ml_scalars_vectors"),
                        node("ml_svd"),
                        node("ml_determinants"),
                        node("ml_eigenvalues")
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

            // Statistics & Probability Row
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("ml_statistics"),
                        isSelected = selectedNodeId == node("ml_statistics").id,
                        isCompleted = completedTopicIds.contains(node("ml_statistics").id),
                        onClick = { onSelectNode(node("ml_statistics")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("ml_statistics").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("ml_basic_stats"),
                        isSelected = selectedNodeId == node("ml_basic_stats").id,
                        isCompleted = completedTopicIds.contains(node("ml_basic_stats").id),
                        onClick = { onSelectNode(node("ml_basic_stats")) },
                        compact = true,
                        modifier = Modifier.fillMaxWidth().onGloballyPositioned { nodeCoords[node("ml_basic_stats").id] = it }
                    )
                }

                EduNovaRoadmapNodeBox(
                    node = node("ml_probability"),
                    isSelected = selectedNodeId == node("ml_probability").id,
                    isCompleted = completedTopicIds.contains(node("ml_probability").id),
                    onClick = { onSelectNode(node("ml_probability")) },
                    modifier = Modifier
                        .width(170.dp)
                        .onGloballyPositioned { nodeCoords[node("ml_probability").id] = it }
                )

                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    listOf(
                        node("ml_basics_prob"),
                        node("ml_bayes_theorem"),
                        node("ml_distributions")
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
            // MILESTONE 3: Programming Fundamentals
            // =================================================================
            EduNovaRoadmapNodeBox(
                node = node("ml_prog_fund"),
                isSelected = selectedNodeId == node("ml_prog_fund").id,
                isCompleted = completedTopicIds.contains(node("ml_prog_fund").id),
                onClick = { onSelectNode(node("ml_prog_fund")) },
                modifier = Modifier
                    .width(220.dp)
                    .onGloballyPositioned { nodeCoords[node("ml_prog_fund").id] = it }
            )

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.Top
            ) {
                // OOP & Essential Libraries (Left)
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("ml_oop"),
                        isSelected = selectedNodeId == node("ml_oop").id,
                        isCompleted = completedTopicIds.contains(node("ml_oop").id),
                        onClick = { onSelectNode(node("ml_oop")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("ml_oop").id] = it }
                    )

                    EduNovaRoadmapNodeBox(
                        node = node("ml_essential_libs"),
                        isSelected = selectedNodeId == node("ml_essential_libs").id,
                        isCompleted = completedTopicIds.contains(node("ml_essential_libs").id),
                        onClick = { onSelectNode(node("ml_essential_libs")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("ml_essential_libs").id] = it }
                    )

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(4.dp)
                    ) {
                        listOf(node("ml_numpy"), node("ml_pandas")).forEach { node ->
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
                        listOf(node("ml_matplotlib"), node("ml_seaborn")).forEach { node ->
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

                // Python Center
                EduNovaRoadmapNodeBox(
                    node = node("ml_python"),
                    isSelected = selectedNodeId == node("ml_python").id,
                    isCompleted = completedTopicIds.contains(node("ml_python").id),
                    onClick = { onSelectNode(node("ml_python")) },
                    modifier = Modifier
                        .width(170.dp)
                        .onGloballyPositioned { nodeCoords[node("ml_python").id] = it }
                )

                // Python Subtopics (Right)
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    listOf(
                        node("ml_py_syntax"),
                        node("ml_py_vars"),
                        node("ml_py_data_structs"),
                        node("ml_py_loops"),
                        node("ml_py_conditionals")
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
            // MILESTONE 4: Data Collection & Preparation
            // =================================================================
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                // Data Collection & Sources
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("ml_data_collection"),
                        isSelected = selectedNodeId == node("ml_data_collection").id,
                        isCompleted = completedTopicIds.contains(node("ml_data_collection").id),
                        onClick = { onSelectNode(node("ml_data_collection")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("ml_data_collection").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("ml_data_sources"),
                        isSelected = selectedNodeId == node("ml_data_sources").id,
                        isCompleted = completedTopicIds.contains(node("ml_data_sources").id),
                        onClick = { onSelectNode(node("ml_data_sources")) },
                        compact = true,
                        modifier = Modifier.fillMaxWidth().onGloballyPositioned { nodeCoords[node("ml_data_sources").id] = it }
                    )
                }

                // Data Formats (Center)
                EduNovaRoadmapNodeBox(
                    node = node("ml_data_formats"),
                    isSelected = selectedNodeId == node("ml_data_formats").id,
                    isCompleted = completedTopicIds.contains(node("ml_data_formats").id),
                    onClick = { onSelectNode(node("ml_data_formats")) },
                    modifier = Modifier
                        .width(170.dp)
                        .onGloballyPositioned { nodeCoords[node("ml_data_formats").id] = it }
                )

                // Preprocessing Techniques (Right)
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("ml_preprocessing"),
                        isSelected = selectedNodeId == node("ml_preprocessing").id,
                        isCompleted = completedTopicIds.contains(node("ml_preprocessing").id),
                        onClick = { onSelectNode(node("ml_preprocessing")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("ml_preprocessing").id] = it }
                    )
                    listOf(
                        node("ml_data_cleaning"),
                        node("ml_feature_eng"),
                        node("ml_scaling_norm")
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
            // MILESTONE 5: Machine Learning Core & Scikit-learn
            // =================================================================
            EduNovaRoadmapNodeBox(
                node = node("ml_types_of_ml"),
                isSelected = selectedNodeId == node("ml_types_of_ml").id,
                isCompleted = completedTopicIds.contains(node("ml_types_of_ml").id),
                onClick = { onSelectNode(node("ml_types_of_ml")) },
                modifier = Modifier
                    .width(220.dp)
                    .onGloballyPositioned { nodeCoords[node("ml_types_of_ml").id] = it }
            )

            EduNovaRoadmapNodeBox(
                node = node("ml_scikit_learn"),
                isSelected = selectedNodeId == node("ml_scikit_learn").id,
                isCompleted = completedTopicIds.contains(node("ml_scikit_learn").id),
                onClick = { onSelectNode(node("ml_scikit_learn")) },
                modifier = Modifier
                    .width(170.dp)
                    .onGloballyPositioned { nodeCoords[node("ml_scikit_learn").id] = it }
            )

            // Supervised vs Unsupervised Row
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.Top
            ) {
                // Classification
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("ml_classification"),
                        isSelected = selectedNodeId == node("ml_classification").id,
                        isCompleted = completedTopicIds.contains(node("ml_classification").id),
                        onClick = { onSelectNode(node("ml_classification")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("ml_classification").id] = it }
                    )
                    listOf(
                        node("ml_knn"),
                        node("ml_logistic_reg"),
                        node("ml_svm"),
                        node("ml_decision_trees"),
                        node("ml_gradient_boosting")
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

                // Supervised (Center) & Regression
                Column(
                    modifier = Modifier.width(170.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                    horizontalAlignment = Alignment.CenterHorizontally
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("ml_supervised"),
                        isSelected = selectedNodeId == node("ml_supervised").id,
                        isCompleted = completedTopicIds.contains(node("ml_supervised").id),
                        onClick = { onSelectNode(node("ml_supervised")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("ml_supervised").id] = it }
                    )

                    EduNovaRoadmapNodeBox(
                        node = node("ml_regression"),
                        isSelected = selectedNodeId == node("ml_regression").id,
                        isCompleted = completedTopicIds.contains(node("ml_regression").id),
                        onClick = { onSelectNode(node("ml_regression")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("ml_regression").id] = it }
                    )

                    listOf(
                        node("ml_lin_reg"),
                        node("ml_poly_reg"),
                        node("ml_ridge_lasso"),
                        node("ml_elasticnet")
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

                // Unsupervised & Clustering (Right)
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("ml_unsupervised"),
                        isSelected = selectedNodeId == node("ml_unsupervised").id,
                        isCompleted = completedTopicIds.contains(node("ml_unsupervised").id),
                        onClick = { onSelectNode(node("ml_unsupervised")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("ml_unsupervised").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("ml_clustering"),
                        isSelected = selectedNodeId == node("ml_clustering").id,
                        isCompleted = completedTopicIds.contains(node("ml_clustering").id),
                        onClick = { onSelectNode(node("ml_clustering")) },
                        compact = true,
                        modifier = Modifier.fillMaxWidth().onGloballyPositioned { nodeCoords[node("ml_clustering").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("ml_reinforcement"),
                        isSelected = selectedNodeId == node("ml_reinforcement").id,
                        isCompleted = completedTopicIds.contains(node("ml_reinforcement").id),
                        onClick = { onSelectNode(node("ml_reinforcement")) },
                        compact = true,
                        modifier = Modifier.fillMaxWidth().onGloballyPositioned { nodeCoords[node("ml_reinforcement").id] = it }
                    )
                }
            }

            Spacer(modifier = Modifier.height(8.dp))

            // =================================================================
            // MILESTONE 6: Model Evaluation
            // =================================================================
            EduNovaRoadmapNodeBox(
                node = node("ml_model_evaluation"),
                isSelected = selectedNodeId == node("ml_model_evaluation").id,
                isCompleted = completedTopicIds.contains(node("ml_model_evaluation").id),
                onClick = { onSelectNode(node("ml_model_evaluation")) },
                modifier = Modifier
                    .width(220.dp)
                    .onGloballyPositioned { nodeCoords[node("ml_model_evaluation").id] = it }
            )

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                EduNovaRoadmapNodeBox(
                    node = node("ml_validation_tech"),
                    isSelected = selectedNodeId == node("ml_validation_tech").id,
                    isCompleted = completedTopicIds.contains(node("ml_validation_tech").id),
                    onClick = { onSelectNode(node("ml_validation_tech")) },
                    modifier = Modifier
                        .width(160.dp)
                        .onGloballyPositioned { nodeCoords[node("ml_validation_tech").id] = it }
                )

                EduNovaRoadmapNodeBox(
                    node = node("ml_metrics"),
                    isSelected = selectedNodeId == node("ml_metrics").id,
                    isCompleted = completedTopicIds.contains(node("ml_metrics").id),
                    onClick = { onSelectNode(node("ml_metrics")) },
                    modifier = Modifier
                        .width(170.dp)
                        .onGloballyPositioned { nodeCoords[node("ml_metrics").id] = it }
                )

                Spacer(modifier = Modifier.width(160.dp))
            }

            Spacer(modifier = Modifier.height(8.dp))

            // =================================================================
            // MILESTONE 7: Deep Learning
            // =================================================================
            EduNovaRoadmapNodeBox(
                node = node("ml_deep_learning"),
                isSelected = selectedNodeId == node("ml_deep_learning").id,
                isCompleted = completedTopicIds.contains(node("ml_deep_learning").id),
                onClick = { onSelectNode(node("ml_deep_learning")) },
                modifier = Modifier
                    .width(220.dp)
                    .onGloballyPositioned { nodeCoords[node("ml_deep_learning").id] = it }
            )

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.Top
            ) {
                // CNN (Left)
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("ml_cnn"),
                        isSelected = selectedNodeId == node("ml_cnn").id,
                        isCompleted = completedTopicIds.contains(node("ml_cnn").id),
                        onClick = { onSelectNode(node("ml_cnn")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("ml_cnn").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("ml_cnn_apps"),
                        isSelected = selectedNodeId == node("ml_cnn_apps").id,
                        isCompleted = completedTopicIds.contains(node("ml_cnn_apps").id),
                        onClick = { onSelectNode(node("ml_cnn_apps")) },
                        compact = true,
                        modifier = Modifier.fillMaxWidth().onGloballyPositioned { nodeCoords[node("ml_cnn_apps").id] = it }
                    )
                }

                // RNN (Center)
                Column(
                    modifier = Modifier.width(170.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                    horizontalAlignment = Alignment.CenterHorizontally
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("ml_rnn"),
                        isSelected = selectedNodeId == node("ml_rnn").id,
                        isCompleted = completedTopicIds.contains(node("ml_rnn").id),
                        onClick = { onSelectNode(node("ml_rnn")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("ml_rnn").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("ml_autoencoders"),
                        isSelected = selectedNodeId == node("ml_autoencoders").id,
                        isCompleted = completedTopicIds.contains(node("ml_autoencoders").id),
                        onClick = { onSelectNode(node("ml_autoencoders")) },
                        compact = true,
                        modifier = Modifier.fillMaxWidth().onGloballyPositioned { nodeCoords[node("ml_autoencoders").id] = it }
                    )
                }

                // Attention & Transformers (Right)
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    EduNovaRoadmapNodeBox(
                        node = node("ml_attention"),
                        isSelected = selectedNodeId == node("ml_attention").id,
                        isCompleted = completedTopicIds.contains(node("ml_attention").id),
                        onClick = { onSelectNode(node("ml_attention")) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .onGloballyPositioned { nodeCoords[node("ml_attention").id] = it }
                    )
                    EduNovaRoadmapNodeBox(
                        node = node("ml_gans"),
                        isSelected = selectedNodeId == node("ml_gans").id,
                        isCompleted = completedTopicIds.contains(node("ml_gans").id),
                        onClick = { onSelectNode(node("ml_gans")) },
                        compact = true,
                        modifier = Modifier.fillMaxWidth().onGloballyPositioned { nodeCoords[node("ml_gans").id] = it }
                    )
                }
            }

            Spacer(modifier = Modifier.height(8.dp))

            // =================================================================
            // MILESTONE 8: Advanced Concepts in ML (Explainable AI & NLP)
            // =================================================================
            EduNovaRoadmapNodeBox(
                node = node("ml_advanced"),
                isSelected = selectedNodeId == node("ml_advanced").id,
                isCompleted = completedTopicIds.contains(node("ml_advanced").id),
                onClick = { onSelectNode(node("ml_advanced")) },
                modifier = Modifier
                    .width(220.dp)
                    .onGloballyPositioned { nodeCoords[node("ml_advanced").id] = it }
            )

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                EduNovaRoadmapNodeBox(
                    node = node("ml_explainable_ai"),
                    isSelected = selectedNodeId == node("ml_explainable_ai").id,
                    isCompleted = completedTopicIds.contains(node("ml_explainable_ai").id),
                    onClick = { onSelectNode(node("ml_explainable_ai")) },
                    modifier = Modifier
                        .width(160.dp)
                        .onGloballyPositioned { nodeCoords[node("ml_explainable_ai").id] = it }
                )

                EduNovaRoadmapNodeBox(
                    node = node("ml_nlp"),
                    isSelected = selectedNodeId == node("ml_nlp").id,
                    isCompleted = completedTopicIds.contains(node("ml_nlp").id),
                    onClick = { onSelectNode(node("ml_nlp")) },
                    modifier = Modifier
                        .width(170.dp)
                        .onGloballyPositioned { nodeCoords[node("ml_nlp").id] = it }
                )

                // NLP Subtopics (Right)
                Column(
                    modifier = Modifier.width(160.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    listOf(
                        node("ml_tokenization"),
                        node("ml_lemmatization"),
                        node("ml_embeddings"),
                        node("ml_attention_models")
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
