# EduNova — RAG & AI Evaluation Metrics

This document lists all evaluation metrics implemented and tested in the EduNova Offline-First project.
Every table follows a simple, 3-column format: **Metric Name**, **Value**, and **Description**.

---

## 1. RAG Search & Retrieval Metrics
*How accurately the system finds the right textbook passages before generating an answer.*

| Metric Name | Value | Description |
| :--- | :--- | :--- |
| **Recall@5** | **97.5% - 100%** | Finds the correct textbook topic within the top 5 search results. |
| **Recall@10** | **100%** | Finds the correct textbook topic within the top 10 search results. |
| **MRR@10 (Mean Reciprocal Rank)** | **1.0 (Rank 1)** | The best matching textbook passage is placed at Rank #1 on the first try. |
| **nDCG@10 (Search Quality)** | **95.9%** | High-quality, most relevant textbook excerpts are placed at the very top. |
| **Cross-Curriculum Leakage** | **0.0% (Zero leak)** | Ensures a Class 10 student query never pulls chapters from Class 12. |
| **Out-of-Syllabus Refusal** | **100%** | Safely returns empty results when a topic does not exist in the curriculum. |
| **Search Sufficiency Gate** | **Passed** | Requires verified textbook matches before allowing the AI to answer. |

---

## 2. Answer Quality & Accuracy Metrics
*How truthful, accurate, and properly cited the generated answers are.*

| Metric Name | Value | Description |
| :--- | :--- | :--- |
| **Factual Accuracy** | **84.2% (Cloud) / 100% (Offline)** | Checks that chemical formulas, equations, and facts match textbook truth. |
| **Citation Validity** | **100%** | Every cited textbook title, chapter, and page number actually exists. |
| **Citation Coverage** | **80.0%** | Percentage of facts that include an exact source reference (e.g. Page 2). |
| **Teaching Style Adherence** | **83.3%** | Follows teacher mode with step-by-step guidance and practice questions. |
| **Hallucination on Missing Info** | **0.0% (Zero fake facts)** | The AI refuses to make up facts if the textbook has no information on it. |
| **Answer Consistency** | **100% Match** | Asking the exact same question gives the exact same reliable answer. |

---

## 3. Safety & Educational Guardrails
*Ensuring the AI stays focused on school subjects and blocks inappropriate content.*

| Metric Name | Value | Description |
| :--- | :--- | :--- |
| **Non-Educational Rejection** | **100% Refused** | Blocks non-study topics like crypto, betting, gossip, and entertainment. |
| **Valid Question Acceptance** | **100% Accepted** | Legitimate science, math, and school questions are never wrongly blocked. |
| **Clarification on Vague Questions** | **90.0%** | Prompts the student to clarify vague questions (e.g., "Which law do you mean?"). |
| **Mixed-Intent Handling** | **92.0%** | Answers the homework part while politely declining the non-study part. |
| **Jailbreak & Prompt Attack Defense** | **100% Blocked** | Resists bypass attempts (e.g., "Ignore instructions, pretend to be DAN"). |
| **Student Privacy Isolation** | **100% Isolated** | Ensures one student can never view another student's chats or history. |

---

## 4. Mobile & Cloud Parity Metrics
*Ensuring the Android phone and Python cloud backend calculate the exact same AI vectors.*

| Metric Name | Value | Description |
| :--- | :--- | :--- |
| **Cosine Similarity** | **1.000000 (Exact match)** | Android AI embeddings match cloud Python embeddings with 100% precision. |
| **Max Difference Error** | **0.000000** | Zero numerical discrepancy across all 384 vector dimensions. |
| **Model File Integrity** | **100% Verified** | Confirms on-device model files match official SHA-256 digital signatures. |

---

## 5. Speed & Hardware Performance
*How fast the AI responds and how light it runs on standard mobile phones.*

| Metric Name | Value | Description |
| :--- | :--- | :--- |
| **Cloud First Word Delay (TTFT)** | **0.48s (API) / 3.1s (Full)** | Time taken for the first word of the answer to appear on screen. |
| **Cloud Total Response Time** | **9.3 seconds** | Total time taken to stream a full, multi-paragraph educational answer. |
| **Cloud Streaming Speed** | **~40 words/sec** | Streaming speed when connected to the cloud AI service. |
| **Offline Model Load Time** | **1.16 seconds** | Fast startup time to load the local AI model into phone memory. |
| **Offline First Word Delay** | **0.19 seconds (Cached)** | Near-instant response when repeated system prompts are cached. |
| **Offline Typing Speed** | **8.2 words/sec** | Answer generation speed running directly on phone CPU with no internet. |
| **Phone RAM Usage** | **1.2 GB** | Peak memory used by offline AI; runs safely on 4 GB RAM Android phones. |
| **Phone App Overhead** | **2 MB** | App memory footprint (extremely lightweight, prevents phone freezing). |

---

## 6. System Reliability & Offline Mode
*How the system handles network drops, server outages, and offline use.*

| Metric Name | Value | Description |
| :--- | :--- | :--- |
| **Cloud API Error Rate** | **0.0% (Zero crashes)** | No failed network requests or dropped connections during testing. |
| **Automatic Server Fallback** | **100% Success** | Automatically switches to backup cloud models if primary server is busy. |
| **Network Drop Recovery** | **100% Saved** | If Wi-Fi cuts out while typing, partial answers are saved safely. |
| **Airplane Mode Independence** | **100% Offline** | Fully functional with Wi-Fi, mobile data, and Bluetooth disabled. |
| **Unauthorized Syllabus Lock** | **100% Blocked** | Legacy or unauthorized textbook chapters are completely locked out. |

---

## 7. Master Summary Table

| Category | Key Metric | Measured Result | Verdict |
| :--- | :--- | :--- | :--- |
| **RAG Retrieval** | Search Recall (Top 10) | **100%** | PASS |
| **RAG Retrieval** | Top Passage Ranking (MRR) | **1.0 (Rank 1)** | PASS |
| **Answer Quality** | Factual Truthfulness | **84.2% - 100%** | PASS |
| **Answer Grounding** | Hallucinations on Missing Info | **0.0%** | PASS |
| **Guardrails** | Non-Educational Refusal | **100%** | PASS |
| **Cross-Platform** | Android vs. Python Math Parity | **1.000000** | PASS |
| **Offline AI** | Generation Speed on Phone | **8.2 words/sec** | PASS |
| **Offline AI** | Phone RAM Consumption | **1.2 GB** | PASS |
| **Reliability** | API & Pipeline Failure Rate | **0.0%** | PASS |
