"""EduNova LangChain integration adapters, prompt templates, retrievers, and tools."""

from app.ai.models import (
    EduNovaChatModel,
    create_openrouter_chat_openai,
    extract_json_any,
    extract_json_dict,
)
from app.ai.prompts import (
    ADAPTIVE_ASSESSMENT_PROMPT,
    CHAT_PROMPT_TEMPLATE,
    CURRICULUM_BLUEPRINT_PROMPT,
    CURRICULUM_NODE_ENRICHMENT_PROMPT,
    CURRICULUM_REPAIR_PROMPT,
    RAG_CHAT_PROMPT_TEMPLATE,
    ROUTING_PROMPT,
    SYSTEM_INSTRUCTIONS,
    TITLE_GENERATION_PROMPT,
    build_chat_system_instruction,
    messages_to_openrouter_dicts,
)
from app.ai.retrievers import (
    SupabaseRetriever,
    chunk_to_document,
    documents_to_retrieve_response,
)
from app.ai.tools import (
    assemble_learner_context,
    build_edunova_tools,
    retrieve_curriculum_chunks,
    retrieve_learning_resources,
    retrieve_user_memories,
)

__all__ = [
    "ADAPTIVE_ASSESSMENT_PROMPT",
    "CHAT_PROMPT_TEMPLATE",
    "CURRICULUM_BLUEPRINT_PROMPT",
    "CURRICULUM_NODE_ENRICHMENT_PROMPT",
    "CURRICULUM_REPAIR_PROMPT",
    "EduNovaChatModel",
    "RAG_CHAT_PROMPT_TEMPLATE",
    "ROUTING_PROMPT",
    "SYSTEM_INSTRUCTIONS",
    "SupabaseRetriever",
    "TITLE_GENERATION_PROMPT",
    "assemble_learner_context",
    "build_chat_system_instruction",
    "build_edunova_tools",
    "chunk_to_document",
    "create_openrouter_chat_openai",
    "documents_to_retrieve_response",
    "extract_json_any",
    "extract_json_dict",
    "messages_to_openrouter_dicts",
    "retrieve_curriculum_chunks",
    "retrieve_learning_resources",
    "retrieve_user_memories",
]
