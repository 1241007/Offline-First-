package com.offline_First.data.local

import com.offline_First.domain.model.EvidenceOutcome
import com.offline_First.domain.model.RetrievedChunk
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class OfflineRagCorrectnessUnitTest {

    @Test
    fun normalizeSubject_handlesCaseWhitespaceUnderscoresWithoutRemovingWords() {
        assertEquals("science", SyllabusDatabase.normalizeSubject("  SCIENCE  "))
        assertEquals("social science", SyllabusDatabase.normalizeSubject("Social_Science"))
        assertEquals("social science", SyllabusDatabase.normalizeSubject("  Social   Science "))
        assertEquals("computer science", SyllabusDatabase.normalizeSubject("computer__science"))
        assertEquals("computer science", SyllabusDatabase.normalizeSubject("Computer-Science"))
        assertEquals("mathematics", SyllabusDatabase.normalizeSubject("  Mathematics  "))
    }

    @Test
    fun containsWordOrStem_rejectsSubstringFalsePositives() {
        val mathText = "determining the roots of a quadratic equation by examining the discriminant."
        assertFalse(SyllabusDatabase.containsWordOrStem(mathText, "mining"))
        assertFalse(SyllabusDatabase.containsWordOrStem(mathText, "blockchain"))
        assertFalse(SyllabusDatabase.containsWordOrStem(mathText, "cryptocurrency"))
        assertFalse(SyllabusDatabase.containsWordOrStem(mathText, "consensus"))

        // Legitimate whole-word and word-start stem matches succeed
        assertTrue(SyllabusDatabase.containsWordOrStem(mathText, "quadratic"))
        assertTrue(SyllabusDatabase.containsWordOrStem(mathText, "equations"))
        assertTrue(SyllabusDatabase.containsWordOrStem(mathText, "roots"))
    }

    @Test
    fun checkLexicalCorroboration_enforcesWordBoundaries() {
        val distractor = "We are determining the area and examining the perimeter of triangles."
        assertFalse(
            OfflineSyllabusRepository.checkLexicalCorroboration(
                "cryptocurrency blockchain mining consensus",
                distractor
            )
        )

        val valid = "A quadratic equation in variable x has standard form ax^2 + bx + c = 0."
        assertTrue(
            OfflineSyllabusRepository.checkLexicalCorroboration(
                "What is a quadratic equation and its standard form?",
                valid
            )
        )
    }

    @Test
    fun assessEvidenceOutcome_preservesPolicyAndRejectsDenseOnlyDistractors() {
        val query = "cryptocurrency blockchain mining consensus"
        val denseDistractor = RetrievedChunk(
            chunkId = "math-1",
            content = "Determining the nature of roots by examining the discriminant b^2 - 4ac of a quadratic equation.",
            normalizedScore = 0.50f,
            vectorRank = 1,
            sparseRank = null,
            similarityScore = 0.89f
        )
        assertEquals(
            EvidenceOutcome.MISSING,
            OfflineSyllabusRepository.assessEvidenceOutcome(listOf(denseDistractor), query)
        )

        // Genuine dual-match (dense + sparse) >= 0.70 remains SUFFICIENT
        val mathQuery = "What is a quadratic equation and its standard form?"
        val genuineDual = RetrievedChunk(
            chunkId = "math-2",
            content = "The standard form of a quadratic equation is ax^2 + bx + c = 0 where a is not zero.",
            normalizedScore = 0.96f,
            vectorRank = 1,
            sparseRank = 1,
            similarityScore = 0.86f
        )
        assertEquals(
            EvidenceOutcome.SUFFICIENT,
            OfflineSyllabusRepository.assessEvidenceOutcome(listOf(genuineDual), mathQuery)
        )
    }
}
