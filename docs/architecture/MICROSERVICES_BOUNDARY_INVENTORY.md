# EduNova Microservices Boundary Inventory (Phase 0 Baseline)

**Reference Design:** EduNova — Microservices Architecture Design v0.3.1  
**Verified Baseline Commit:** `13865bc` (branch `micro-service`)  
**Scope:** Authoritative table ownership, cross-database FK removal inventory, public/internal route map, cross-domain dependency audit, and per-service environment boundary.

---

## 1. Domain & Database Ownership Matrix

Every business entity and PostgreSQL table has exactly **one** owning domain. No service may query or mutate another domain's tables directly after extraction.

| Domain | Service(s) | Owned Tables (`24` existing + new outbox/inbox/projection) | Non-DB / In-Memory Registries |
|---|---|---|---|
| **Auth** | Auth Service | `users`, `refresh_tokens`, `password_reset_tokens` (+ Phase 2: `outbox_events`, `inbox_events`) | RSA/EC JWKS keyset |
| **Core Learning** | Core Learning Service | `user_profiles`, `course_categories`, `courses`, `course_modules`, `lessons`, `user_saved_courses`, `user_course_progress`, `user_lesson_progress`, `user_revision_items` (+ Phase 2: `outbox_events`, `inbox_events`) | `ANDROID_TRACK_SLUG_MAP` (`course_repository.py`) |
| **AI** | AI Service | `conversations`, `messages`, `user_memories`, `chat_generation_requests`, `syllabus_documents`, `syllabus_chunks` (LIST-partitioned `syllabus_chunks_class_9..12`), `syllabus_chunk_id_registry` (+ Phase 2/3/4: `outbox_events`, `inbox_events`, `learner_context_projections`, `ai_generation_jobs`) | `curriculum_manifest_registry` (`app/core/curriculum_manifest.py` — **in-memory Python singleton**, NOT a DB table), E5 quantized ONNX + tokenizer (`backend/models/e5_small_quantized/`) |
| **Roadmap** | Roadmap API + Roadmap Worker | `roadmaps`, `roadmap_items`, `user_saved_roadmaps`, `roadmap_assessment_sessions`, `roadmap_generation_jobs` (+ Phase 2: `outbox_events`, `inbox_events`) | `COURSE_KNOWLEDGE_GRAPHS` (`roadmap_knowledge_graph.py`) |

> **Important Schema Verification Note:** `curriculum_manifest_registry` is strictly an in-memory Python singleton loaded from `backend/syllabus_sources/authoritative_curriculum_manifest.json`. `syllabus_chunk_id_registry` is the PostgreSQL trigger-maintained global uniqueness table for partitioned `syllabus_chunks`.

---

## 2. Cross-Domain Foreign Keys to Remove

All intra-domain foreign keys are preserved. The following 5 database-level cross-domain FKs must be removed before splitting databases:

| Existing Foreign Key | Migration / Model Origin | Target Domain Behavior |
|---|---|---|
| `user_profiles.user_id -> users.id` (`fk_user_profiles_user_id`) | Migration `a1b2c3d4e5f6` (note: omitted in `app/models/profile.py` ORM) | Keep `user_profiles.user_id` (`VARCHAR(255) UNIQUE NOT NULL`) as opaque Auth subject ref; provision via `IDENTITY_USER_CREATED` outbox event. |
| `chat_generation_requests.user_id -> users.id` | `app/models/chat_generation_request.py`, migration `h4c5d6e7f8a9` | Keep opaque `user_id` (`VARCHAR(36) NOT NULL`); authorize via verified JWT + AI records; clean up on `IDENTITY_USER_DELETED`. |
| `roadmap_assessment_sessions.user_id -> users.id` | `app/models/roadmap_assessment.py`, migration `c4d5e6f7a8b9` | Keep opaque `user_id` (`VARCHAR(255) NOT NULL`); enforce ownership in Roadmap; clean up on `IDENTITY_USER_DELETED`. |
| `roadmap_generation_jobs.user_id -> users.id` | `app/models/roadmap_generation_job.py`, migration `e9f0a1b2c3d4` | Keep opaque `user_id` (`VARCHAR(255) NOT NULL`); enforce ownership in Roadmap. |
| `roadmap_items.course_id -> courses.id` | `app/models/roadmap.py`, migration `fd5a2e32997d` | Keep nullable indexed `course_id` (`VARCHAR(36)`) as external reference; resolve/snapshot course metadata via `GET /internal/v1/courses/{course_id}` without ORM `relationship("Course")`. |

---

## 3. Public & Internal Route Ownership

Public URL paths remain 100% backward-compatible for Android (`ChatApiConfig.BASE_URL`).

| Path Prefix | Phase 1–6 Deployment Host | Final Service Owner | Notes |
|---|---|---|---|
| `/api/v1/auth/*` | `core_api` | `auth_api` | `/auth/me` becomes identity-only in Phase 2 after Android profile hydration verification |
| `/.well-known/jwks.json` | `core_api` | `auth_api` | Added in Phase 2 alongside `pyjwt[crypto]` RS256/ES256 |
| `/api/v1/profile/*` | `core_api` | `learning_api` | Returns `202 PROFILE_PROVISIONING` when pending (only after Android client handles `202`) |
| `/api/v1/courses/*` | `core_api` | `learning_api` | Public catalog + user saved courses |
| `/api/v1/learning/*` | `core_api` | `learning_api` | Enrollment & lesson completion |
| `/api/v1/roadmaps/*` | `core_api` | `roadmap_api` | Standard + personalized roadmaps, assessment, job polling |
| `/api/v1/chat/*` | `ai_api` | `ai_api` | Request-lifetime SSE in Phase 5 |
| `/api/v1/retrieve/*` | `ai_api` | `ai_api` | Hybrid pgvector + FTS retrieval |
| `/api/v1/memory/*` | `ai_api` | `ai_api` | Long-term conversational memories |
| `/api/v1/syllabus/*` | `ai_api` | `ai_api` | Preserves `/api/v1/syllabus/packs*` path; fail-closed in Phase 3 |
| `/internal/v1/*` | Private origin only | Owning service | **Blocked at Cloudflare edge (`403`)**; protected by service auth / IAM |
| `/api/v1/health/live`, `/api/v1/health/ready` | Every service | All 5 units | Required observability & readiness probes |

---

## 4. Verified Cross-Domain Dependencies Inventory (Baseline `13865bc`)

| Source Module | Violating Dependency | Target Phase to Eliminate | Replacement Mechanism |
|---|---|---|---|
| `app/services/auth_service.py` | Imports/reads/writes `UserProfile` | Phase 2 | Store `display_name` on `users`; emit `IDENTITY_USER_CREATED` outbox event |
| `app/services/profile_service.py` | Reads `User` fallback (`L21-24`) & updates `User.mobile` (`L88-92`) | Phase 2 | Return `202 PROFILE_PROVISIONING` when missing; stop mutating `users.mobile` |
| `app/core/deps.py` | `get_current_user` queries `User` ORM (`L12, L41`) | Phase 2 / 7 | Keep `User` query strictly inside Auth; downstream uses JWT claims + disabled-user projection |
| `app/api/routes/syllabus_sync.py` | Imports `ProfileRepository` (`L20, L64, L264, L372`); fails open when `profile is None` (`L143, L186`) | Phase 3 | Replace with AI `learner_context_projections` + fail-closed `/internal/v1/learners/{id}/curriculum-context` (`409` / `503`) |
| `app/api/routes/retrieve.py` | Imports `ProfileRepository` (`L10, L70`) | Phase 3 | Replace with `LearnerContextResolver` |
| `app/services/chat_service.py` | Imports `ProfileRepository` (`L29, L559`); detached `asyncio.create_task` (`L1374`) + `0.15s` polling | Phase 3 (profile), Phase 5 (SSE) | `LearnerContextResolver`; request-lifetime SSE queue + throttled durable checkpoints |
| `app/services/personalized_roadmap_service.py` | Imports `CourseRepository`, `ProfileRepository`, `LearningRepository`, `MemoryRepository`, `LearnerContextAssembler`, `ResourceRetrievalService`, `openrouter_service`, `run_tutor_graph`, `User` (`L521`), `roadmap_job_worker.notify()` (`L1184, L1241`) | Phase 4 / Phase 6 | Persist `context_snapshot` via Learning internal API; call AI internal contracts (`/generations`, `/tutor/turns`, `/resources/discover`); dispatch worker via Cloud Tasks |
| `app/services/learner_context_assembler.py` | Reads `UserProfile`, `UserCourseProgress`, `UserLessonProgress`, `UserRevisionItem`, `UserMemory`, `Roadmap` across 3 domains | Phase 4 | Move Learning aggregation behind `GET /internal/v1/learners/{user_id}/context`; AI summary optional; Roadmap aggregates own prior roadmaps |
| `app/services/curriculum_composer.py` | Imports `EduNovaChatModel`, `ai.prompts`, `openrouter_service`, `ResourceRetrievalService` | Phase 4 | Call AI `POST /internal/v1/generations` (`202` + `AI_GENERATION_COMPLETED/FAILED`) & `POST /internal/v1/resources/discover` |
| `app/services/adaptive_assessment_engine.py` | Imports `EduNovaChatModel`, `ADAPTIVE_ASSESSMENT_PROMPT`, `openrouter_service` | Phase 4 | Call bounded sync AI `POST /internal/v1/tutor/turns` (~10–15s timeout + deterministic fallback) |
| `app/services/roadmap_graph_validator.py` | Imports `validate_and_pin_public_url` from `resource_retrieval_service.py` (`L11`) | Phase 0 | Extracted to `app/contracts/url_safety.py` |
| `app/graphs/learning_graph.py` | Imports `LearnerContextAssembler`, `openrouter_service` | Phase 4 | Consume mandatory `context_snapshot` + async AI generation contract |
| `app/graphs/tutor_graph.py` & `app/ai/tools.py` | Mixes AI tools (`SupabaseRetriever`, `MemoryService`, `ResourceRetrievalService`) with `LearnerContextAssembler` & `AdaptiveAssessmentEngine` | Phase 4 | `tutor_graph` & `ai/tools` stay AI-owned using AI projection/memory; Roadmap passes state via `/internal/v1/tutor/turns` |
| `app/graphs/state.py` | Single file defines both AI & Roadmap `TypedDict` states | Phase 4 | Split into AI state module and Roadmap state module |
| `app/services/gemini_service.py` | Legacy compatibility alias for `openrouter_service` | Phase 4 | Delete after callers migrate to `openrouter_service` |

---

## 5. Module Ownership & Retirement Map (Ambiguous Modules)

| Current File | Final Owner / Action |
|---|---|
| `app/graphs/chat_graph.py`, `app/graphs/rag_graph.py`, `app/graphs/tutor_graph.py` | **AI** |
| `app/graphs/learning_graph.py` | **Roadmap** (calls AI internal contracts) |
| `app/graphs/state.py` | **Split** (`ai` state vs `roadmap` state) |
| `app/ai/models.py`, `app/ai/prompts.py`, `app/ai/retrievers.py`, `app/ai/tools.py` | **AI only** |
| `app/services/resource_retrieval_service.py`, `app/services/routing_service.py`, `app/services/domain_policy.py`, `app/services/supabase_retrieval_service.py`, `app/services/embedding_service.py`, `app/services/local_e5_service.py`, `app/services/openrouter_service.py`, `app/services/route_header_parser.py` | **AI only** |
| `app/core/curriculum_manifest.py` | **AI only** (in-memory manifest) |
| `app/core/query_normalizer.py` | **AI initially** (pure helper; copy/utility if another service ever needs it) |
| `app/services/gemini_service.py` | **Retire** in Phase 4 |
| `app/services/curriculum_coverage_evaluator.py`, `app/services/roadmap_graph_validator.py`, `app/services/roadmap_knowledge_graph.py`, `app/services/roadmap_planner.py`, `app/services/curriculum_composer.py`, `app/services/adaptive_assessment_engine.py`, `app/services/roadmap_service.py`, `app/services/personalized_roadmap_service.py`, `app/services/roadmap_job_worker.py` | **Roadmap** |

---

## 6. Per-Service Environment Variable Boundary

| Variable Group | Auth | Learning | AI | Roadmap API | Roadmap Worker |
|---|---|---|---|---|---|
| `AUTH_DATABASE_URL` (+ `DIRECT_*`) | Required | Forbidden | Forbidden | Forbidden | Forbidden |
| `LEARNING_DATABASE_URL` (+ `DIRECT_*`) | Forbidden | Required | Forbidden | Forbidden | Forbidden |
| `AI_DATABASE_URL` (+ `DIRECT_*`) | Forbidden | Forbidden | Required | Forbidden | Forbidden |
| `ROADMAP_DATABASE_URL` (+ `DIRECT_*`) | Forbidden | Forbidden | Forbidden | Required | Required |
| `JWT_PRIVATE_KEY_PEM` | Required | Forbidden | Forbidden | Forbidden | Forbidden |
| `JWT_PUBLIC_JWKS_URL` / `JWT_PUBLIC_KEYS` | Required | Required | Required | Required | Internal |
| `OPENROUTER_API_KEY`, `EMBEDDING_*` | Forbidden | Forbidden | Required | Forbidden | Forbidden |
| `EMAIL_PROVIDER`, `EMAIL_API_KEY`, `SMTP_*` | Required | Forbidden | Forbidden | Forbidden | Forbidden |
| `LANGSMITH_*`, `OTEL_*`, `METRICS_AUTH_TOKEN` | Optional | Optional | Optional | Optional | Optional |
| `INTERNAL_SERVICE_TOKEN` / OIDC Audience | Required | Required | Required | Required | Required |
