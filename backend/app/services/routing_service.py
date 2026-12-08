"""Deterministic and context-aware routing service for RAG vs DIRECT decisions."""

import asyncio
from contextlib import aclosing
import contextvars
import logging
import re
from typing import Optional, Tuple
import httpx

from app.core.config import settings
from app.observability.tracing import (
    safe_get_current_run_tree,
    safe_traceable,
    safe_update_run,
    traceable_redact_inputs,
    traceable_redact_outputs,
)
from app.schemas.rag import AppMode, RAGRequestContext, RouteDecision
from app.services.domain_policy import DomainIntent, domain_policy_service
from app.services.route_header_parser import RouteHeaderParser

logger = logging.getLogger(__name__)

_route_outcome_var: contextvars.ContextVar[Optional[dict[str, Optional[str]]]] = (
    contextvars.ContextVar("routing_outcome", default=None)
)


def _format_app_mode(app_mode: object) -> str:
    return (
        app_mode.value.lower()
        if hasattr(app_mode, "value")
        else str(app_mode).lower()
    )


def _format_route(route: object) -> str:
    return route.value if hasattr(route, "value") else str(route)

# Rule patterns
GREETINGS_PATTERN = re.compile(
    r"^\s*(hi|hello|hey|good\s+(morning|afternoon|evening)|howdy|greetings|thanks|thank\s+you|bye|goodbye)\b[!\.\s]*$",
    re.IGNORECASE,
)
ARITHMETIC_PATTERN = re.compile(
    r"^\s*(?:what\s+is\s+)?(\d+(?:\.\d+)?)\s*([\+\-\*\/×÷])\s*(\d+(?:\.\d+)?)\s*\??\s*$",
    re.IGNORECASE,
)
APP_COMMAND_PATTERN = re.compile(
    r"^\s*(help|settings|clear\s+chat|reset|switch\s+to\s+.*|profile)\s*$",
    re.IGNORECASE,
)
CURRICULUM_KEYWORDS_PATTERN = re.compile(
    r"\b(chapter|exercise|ncert|cbse|icse|syllabus|curriculum|textbook|page|section|theorem|experiment|formula|definition|explain\s+topic)\b",
    re.IGNORECASE,
)


class RoutingService:
    """
    Decides between DIRECT response or RAG retrieval.
    
    Guarantees:
    - Fast deterministic classification for common non-RAG patterns (greetings, math, commands).
    - Curriculum-aware classification for Student Mode.
    - Context-aware fallback on LLM router timeout or malformed output (curriculum questions NEVER silently bypass RAG).
    - Strict deadline enforcement.
    """

    def __init__(self):
        self.last_diagnostic: Optional[dict] = None

    def _record_diagnostic(
        self,
        route: RouteDecision,
        rationale: str,
        context: RAGRequestContext,
        query: Optional[str] = None
    ) -> None:
        app_mode_val = (
            context.app_mode.value.lower()
            if hasattr(context.app_mode, "value")
            else str(context.app_mode).lower()
        )
        self.last_diagnostic = {
            "route": route.value if hasattr(route, "value") else str(route),
            "rationale": rationale,
            "app_mode": app_mode_val,
            "board": context.board,
            "class_grade": context.class_grade,
            "subject": context.subject,
            "query": query,
        }

    @safe_traceable(
        name="RoutingService.evaluate_deterministic_route",
        run_type="chain",
        process_inputs=traceable_redact_inputs,
        process_outputs=traceable_redact_outputs,
    )
    def evaluate_deterministic_route(
        self,
        prompt: str,
        context: RAGRequestContext
    ) -> Optional[Tuple[RouteDecision, Optional[str]]]:
        """
        Fast regex/rule-based evaluation before making any network calls.
        Returns (RouteDecision, standalone_query) if deterministic, or None if ambiguous.
        """
        run_tree = safe_get_current_run_tree()
        app_mode_str = _format_app_mode(context.app_mode)
        decision_route: Optional[str] = None
        rationale = "ambiguous_requires_llm"
        domain_intent: Optional[str] = None
        is_prohibited = False

        try:
            cleaned = prompt.strip()

            # 1. Greetings & Pleasantries -> DIRECT
            if GREETINGS_PATTERN.match(cleaned):
                rationale = "deterministic_greetings"
                decision_route = _format_route(RouteDecision.DIRECT)
                self._record_diagnostic(RouteDecision.DIRECT, rationale, context)
                return RouteDecision.DIRECT, None

            # 2. Simple Arithmetic -> DIRECT
            if ARITHMETIC_PATTERN.match(cleaned):
                rationale = "deterministic_arithmetic"
                decision_route = _format_route(RouteDecision.DIRECT)
                self._record_diagnostic(RouteDecision.DIRECT, rationale, context)
                return RouteDecision.DIRECT, None

            # 3. App Commands -> DIRECT
            if APP_COMMAND_PATTERN.match(cleaned):
                rationale = "deterministic_app_command"
                decision_route = _format_route(RouteDecision.DIRECT)
                self._record_diagnostic(RouteDecision.DIRECT, rationale, context)
                return RouteDecision.DIRECT, None

            # 4. Domain Policy & Scope Boundary Validation
            domain_res = domain_policy_service.classify_prompt(cleaned, app_mode=app_mode_str)
            domain_intent = domain_res.intent.value
            is_prohibited = domain_res.is_prohibited
            context.domain_classification = {
                "intent": domain_res.intent.value,
                "is_prohibited": domain_res.is_prohibited,
                "prohibited_category": domain_res.prohibited_category,
                "refusal_message": domain_res.refusal_message,
                "clarification_prompt": domain_res.clarification_prompt,
                "educational_subquery": domain_res.educational_subquery,
                "declined_subquery": domain_res.declined_subquery,
                "confidence": domain_res.confidence,
                "rationale": domain_res.rationale,
            }

            # 4a. Prohibited Out-of-Domain -> DIRECT (Deterministic refusal, bypasses LLM & retrieval)
            if domain_res.is_prohibited:
                rationale = (
                    f"domain_prohibited_{domain_res.prohibited_category.lower() if domain_res.prohibited_category else 'ood'}"
                )
                decision_route = _format_route(RouteDecision.DIRECT)
                self._record_diagnostic(RouteDecision.DIRECT, rationale, context)
                return RouteDecision.DIRECT, None

            # 4b. Ambiguous Queries requiring Clarification -> DIRECT (Deterministic clarification prompt)
            if domain_res.intent == DomainIntent.AMBIGUOUS_CLARIFICATION:
                rationale = "domain_ambiguous_clarification"
                decision_route = _format_route(RouteDecision.DIRECT)
                self._record_diagnostic(RouteDecision.DIRECT, rationale, context)
                return RouteDecision.DIRECT, None

            # 4c. Mixed-Intent Queries -> Decompose and route only educational subquery
            if domain_res.intent == DomainIntent.MIXED_INTENT and domain_res.educational_subquery:
                edu_sub = domain_res.educational_subquery
                if context.app_mode == AppMode.STUDENT and (
                    context.selected_chapter
                    or CURRICULUM_KEYWORDS_PATTERN.search(edu_sub)
                    or bool(context.board or context.class_grade or context.subject)
                ):
                    rationale = (
                        f"domain_mixed_intent_rag_{domain_res.prohibited_category.lower() if domain_res.prohibited_category else 'part'}"
                    )
                    decision_route = _format_route(RouteDecision.RAG)
                    self._record_diagnostic(RouteDecision.RAG, rationale, context, edu_sub)
                    return RouteDecision.RAG, edu_sub
                else:
                    rationale = (
                        f"domain_mixed_intent_direct_{domain_res.prohibited_category.lower() if domain_res.prohibited_category else 'part'}"
                    )
                    decision_route = _format_route(RouteDecision.DIRECT)
                    self._record_diagnostic(RouteDecision.DIRECT, rationale, context, edu_sub)
                    return RouteDecision.DIRECT, edu_sub

            # 5. Explicit Student Mode with selected chapter or curriculum keywords
            if context.app_mode == AppMode.STUDENT:
                if context.selected_chapter or CURRICULUM_KEYWORDS_PATTERN.search(cleaned):
                    rationale = "deterministic_curriculum_keyword"
                    decision_route = _format_route(RouteDecision.RAG)
                    self._record_diagnostic(RouteDecision.RAG, rationale, context, cleaned)
                    return RouteDecision.RAG, cleaned

            # 6. General Mode without curriculum indicators -> DIRECT
            # (General mode has no document corpus configured in this release)
            if context.app_mode == AppMode.GENERAL and not CURRICULUM_KEYWORDS_PATTERN.search(cleaned):
                rationale = "deterministic_general_mode"
                decision_route = _format_route(RouteDecision.DIRECT)
                self._record_diagnostic(RouteDecision.DIRECT, rationale, context)
                return RouteDecision.DIRECT, None

            return None
        finally:
            safe_update_run(
                run_tree,
                metadata={
                    "route": decision_route,
                    "rationale": rationale,
                    "app_mode": app_mode_str,
                    "board": context.board,
                    "class_grade": context.class_grade,
                    "subject": context.subject,
                    "domain_intent": domain_intent,
                    "is_prohibited": is_prohibited,
                },
            )

    def get_fallback_route(
        self,
        prompt: str,
        context: RAGRequestContext,
        reason: str
    ) -> Tuple[RouteDecision, Optional[str]]:
        """
        Context-aware fallback when router times out, network fails, or output is malformed.
        
        MANDATORY REQUIREMENT:
        Curriculum-dependent Student Mode questions must NOT silently bypass RAG.
        """
        logger.warning(
            f"Router fallback triggered (reason={reason}) for mode={context.app_mode}, "
            f"board={context.board}, class={context.class_grade}, subject={context.subject}"
        )

        is_student = context.app_mode == AppMode.STUDENT
        has_curriculum_context = bool(
            context.board or context.class_grade or context.subject or context.selected_chapter
        )
        has_curriculum_keywords = bool(CURRICULUM_KEYWORDS_PATTERN.search(prompt))

        if is_student or has_curriculum_context or has_curriculum_keywords:
            # Must invoke RAG with user's raw prompt rather than silently hallucinating generic text
            self._record_diagnostic(RouteDecision.RAG, f"fallback_{reason}", context, prompt.strip())
            return RouteDecision.RAG, prompt.strip()
        else:
            self._record_diagnostic(RouteDecision.DIRECT, f"fallback_{reason}", context)
            return RouteDecision.DIRECT, None

    @safe_traceable(
        name="RoutingService.route_query",
        run_type="chain",
        process_inputs=traceable_redact_inputs,
        process_outputs=traceable_redact_outputs,
    )
    async def route_query(
        self,
        prompt: str,
        context: RAGRequestContext
    ) -> Tuple[RouteDecision, Optional[str]]:
        """
        Evaluates the optimal route (DIRECT or RAG) for a user prompt.
        """
        run_tree = safe_get_current_run_tree()
        app_mode_str = _format_app_mode(context.app_mode)
        decision_route: Optional[str] = None
        fallback_used = False
        fallback_reason: Optional[str] = None
        outcome_slot: dict[str, Optional[str]] = {}
        token = _route_outcome_var.set(outcome_slot)

        try:
            # Step 1: Check deterministic rules
            deterministic = self.evaluate_deterministic_route(prompt, context)
            if deterministic is not None:
                decision_route = _format_route(deterministic[0])
                return deterministic

            # Step 2: For ambiguous cases, invoke LLM router with strict deadline
            try:
                result = await asyncio.wait_for(
                    self._llm_route(prompt, context),
                    timeout=settings.router_timeout_seconds
                )
                decision_route = _format_route(result[0])
                if outcome_slot.get("fallback_reason") is not None:
                    fallback_used = True
                    fallback_reason = outcome_slot["fallback_reason"]
                return result
            except asyncio.TimeoutError:
                fallback_used = True
                fallback_reason = "router_timeout"
                result = self.get_fallback_route(prompt, context, fallback_reason)
                decision_route = _format_route(result[0])
                return result
            except Exception as exc:
                fallback_used = True
                fallback_reason = f"router_error: {exc}"
                result = self.get_fallback_route(prompt, context, fallback_reason)
                decision_route = _format_route(result[0])
                return result
        finally:
            _route_outcome_var.reset(token)
            safe_update_run(
                run_tree,
                metadata={
                    "route": decision_route,
                    "app_mode": app_mode_str,
                    "board": context.board,
                    "class_grade": context.class_grade,
                    "subject": context.subject,
                    "fallback_used": fallback_used,
                    "fallback_reason": fallback_reason,
                },
            )

    @safe_traceable(
        name="RoutingService._llm_route",
        run_type="chain",
        process_inputs=traceable_redact_inputs,
        process_outputs=traceable_redact_outputs,
    )
    async def _llm_route(
        self,
        prompt: str,
        context: RAGRequestContext
    ) -> Tuple[RouteDecision, Optional[str]]:
        """LLM-based classifier using streaming line protocol."""
        from app.services.openrouter_service import openrouter_service

        run_tree = safe_get_current_run_tree()
        app_mode_str = _format_app_mode(context.app_mode)

        if not openrouter_service.is_configured:
            # Offline or unconfigured OpenRouter -> use context-aware fallback
            slot = _route_outcome_var.get()
            if slot is not None:
                slot["fallback_reason"] = "openrouter_not_configured"
            fallback_res = self.get_fallback_route(prompt, context, "openrouter_not_configured")
            safe_update_run(
                run_tree,
                metadata={
                    "route": _format_route(fallback_res[0]),
                    "rationale": "fallback_openrouter_not_configured",
                    "app_mode": app_mode_str,
                    "board": context.board,
                    "class_grade": context.class_grade,
                    "subject": context.subject,
                    "fallback_used": True,
                    "fallback_reason": "openrouter_not_configured",
                },
            )
            return fallback_res

        system_instruction = (
            "You are an educational query router. Output ONLY in one of two formats:\n"
            "Format 1 (if the query requires textbook/curriculum retrieval):\n"
            "ROUTE: RAG\n"
            "QUERY: <specific standalone retrieval query>\n\n"
            "Format 2 (if general conversation, coding, or can be answered directly):\n"
            "ROUTE: DIRECT\n"
            "<direct answer>"
        )

        messages = [
            {"role": "system", "content": system_instruction},
            {"role": "user", "content": f"Mode: {context.app_mode}\nQuery: {prompt}"}
        ]

        parser = RouteHeaderParser()

        # Enforce underlying HTTP client timeout matching router deadline and close stream deterministically
        async with aclosing(
            openrouter_service.generate_response_stream(
                messages=messages,
                temperature=0.0,
                seed=42,
                max_tokens=64,
            )
        ) as stream:
            async for chunk in stream:
                parser.feed(chunk)
                if parser.is_complete:
                    break

        parser.finalize()

        if parser.is_rag and parser.query:
            self._record_diagnostic(RouteDecision.RAG, "llm_rag", context, parser.query)
            safe_update_run(
                run_tree,
                metadata={
                    "route": _format_route(RouteDecision.RAG),
                    "rationale": "llm_rag",
                    "app_mode": app_mode_str,
                    "board": context.board,
                    "class_grade": context.class_grade,
                    "subject": context.subject,
                    "fallback_used": False,
                    "fallback_reason": None,
                },
            )
            return RouteDecision.RAG, parser.query
        elif parser.is_direct:
            self._record_diagnostic(RouteDecision.DIRECT, "llm_direct", context)
            safe_update_run(
                run_tree,
                metadata={
                    "route": _format_route(RouteDecision.DIRECT),
                    "rationale": "llm_direct",
                    "app_mode": app_mode_str,
                    "board": context.board,
                    "class_grade": context.class_grade,
                    "subject": context.subject,
                    "fallback_used": False,
                    "fallback_reason": None,
                },
            )
            return RouteDecision.DIRECT, None
        else:
            raise ValueError("Malformed header received from LLM router")


routing_service = RoutingService()
