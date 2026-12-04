package com.offline_First.ui.screens.roadmap

import com.offline_First.domain.model.EdgeRelationshipType
import com.offline_First.domain.model.NodeType
import com.offline_First.domain.model.PersonalizedRoadmapEdge
import com.offline_First.domain.model.PersonalizedRoadmapTopic
import com.offline_First.domain.model.PersonalizedTopicStatus
import com.offline_First.domain.model.TopicClassification
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class PersonalizedNavigableGraphLayoutTest {

    @Test
    fun computeRoadmapShLayout_places42NodesWithStrictPrerequisiteTiersAndSubtopicWings() {
        val topics = mutableListOf<PersonalizedRoadmapTopic>()
        val edges = mutableListOf<PersonalizedRoadmapEdge>()

        // Build 14 spine topics across phases + 2 subtopics per spine (42 nodes total)
        var prevSpineId: String? = null
        for (i in 1..14) {
            val spineId = "topic_$i"
            val nt = when (i) {
                7 -> NodeType.CHECKPOINT
                13 -> NodeType.PROJECT
                14 -> NodeType.CAREER_MILESTONE
                else -> NodeType.TOPIC
            }
            topics.add(
                PersonalizedRoadmapTopic(
                    id = spineId,
                    topicTag = spineId,
                    title = "Core Node $i",
                    nodeType = nt,
                    phaseTitle = if (i <= 7) "Phase 1" else "Phase 2",
                    recommendedOrder = i,
                    classification = if (i == 6) TopicClassification.OPTIONAL else TopicClassification.MANDATORY,
                    isOptional = (i == 6),
                    status = PersonalizedTopicStatus.UNLOCKED
                )
            )
            if (prevSpineId != null && i != 6) {
                edges.add(
                    PersonalizedRoadmapEdge(
                        fromTopicId = prevSpineId,
                        toTopicId = spineId,
                        relationshipType = EdgeRelationshipType.PREREQUISITE
                    )
                )
            } else if (i == 6 && prevSpineId != null) {
                edges.add(
                    PersonalizedRoadmapEdge(
                        fromTopicId = prevSpineId,
                        toTopicId = spineId,
                        relationshipType = EdgeRelationshipType.OPTIONAL_SPECIALIZATION
                    )
                )
            }
            prevSpineId = spineId

            for (s in 1..2) {
                val subId = "sub_${i}_$s"
                topics.add(
                    PersonalizedRoadmapTopic(
                        id = subId,
                        topicTag = subId,
                        title = "Subtopic ${i}.$s",
                        nodeType = NodeType.SUBTOPIC,
                        parentTopicId = spineId,
                        phaseTitle = if (i <= 7) "Phase 1" else "Phase 2",
                        recommendedOrder = i * 10 + s
                    )
                )
            }
        }

        val layout = computeRoadmapShLayout(topics, edges)
        assertEquals(42, layout.nodes.size)
        assertTrue(layout.canvasWidthDp > 420f)
        assertTrue(layout.canvasHeightDp > 480f)
        assertEquals(28, layout.parentChildLinks.size)

        // All nodes have strictly positive coordinates and fit inside canvas bounds
        layout.nodes.values.forEach { n ->
            assertTrue("xDp must be positive", n.xDp > 0f)
            assertTrue("yDp must be positive", n.yDp > 0f)
            assertTrue("Fits width", n.xDp + n.widthDp <= layout.canvasWidthDp)
            assertTrue("Fits height", n.yDp + n.heightDp <= layout.canvasHeightDp)
        }

        // Prerequisite targets sit strictly below their prerequisite sources
        edges.filter { it.relationshipType == EdgeRelationshipType.PREREQUISITE }.forEach { edge ->
            val from = layout.nodes[edge.fromTopicId]!!
            val to = layout.nodes[edge.toTopicId]!!
            assertTrue(
                "Dependent ${edge.toTopicId} (y=${to.yDp}) must sit below prerequisite ${edge.fromTopicId} (y=${from.yDp})",
                to.yDp > from.yDp
            )
        }

        // Subtopics match parent's topological tier
        layout.parentChildLinks.forEach { (parentId, subId) ->
            assertEquals(layout.nodes[parentId]!!.tier, layout.nodes[subId]!!.tier)
        }
    }

    @Test
    fun computeRoadmapShLayout_handlesCyclesWithoutHanging() {
        val topics = listOf(
            PersonalizedRoadmapTopic(id = "a", topicTag = "a", title = "Node A", recommendedOrder = 1),
            PersonalizedRoadmapTopic(id = "b", topicTag = "b", title = "Node B", recommendedOrder = 2)
        )
        val cyclicEdges = listOf(
            PersonalizedRoadmapEdge("a", "b", EdgeRelationshipType.PREREQUISITE),
            PersonalizedRoadmapEdge("b", "a", EdgeRelationshipType.PREREQUISITE)
        )

        val layout = computeRoadmapShLayout(topics, cyclicEdges)
        assertEquals(2, layout.nodes.size)
    }
}
