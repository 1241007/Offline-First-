"""Authoritative Curriculum Manifest Registry for EduNova AI.

Enforces strict manifest-based document authorization across both Online RAG
and Offline Syllabus Synchronization pipelines.

Requirements enforced:
1. Exact manifest document identity.
2. Exact matching of board, class_grade, subject, and source_url.
3. Permitted content type validation (curriculum_framework, syllabus, learning_outcomes).
4. Approved authorization status (AUTHORIZED_FOR_INGESTION, APPROVED).
5. Strict completion of ingestion (ingestion_status == 'completed'), unless explicitly exempted.
6. Rejection of null, empty, or unlinked provenance.
7. Rejection of unauthorized domains and unlisted documents (even if on an authorized domain).
8. Strict exclusion of copyrighted NCERT textbook chapter passages.
"""

import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

_CANONICAL_SUBJECTS = {
    "science": "Science",
    "mathematics": "Mathematics",
    "maths": "Mathematics",
    "social science": "Social Science",
    "english": "English",
    "physics": "Physics",
    "chemistry": "Chemistry",
    "biology": "Biology",
    "computer science": "Computer Science",
    "economics": "Economics",
    "business studies": "Business Studies",
    "accountancy": "Accountancy",
}


def normalize_subject(subject: Optional[str]) -> str:
    """Normalize subject key across spaces, underscores, hyphens, and case."""
    if not subject:
        return ""
    return re.sub(r"[\s_-]+", " ", subject.strip().lower()).strip()


def canonical_subject_name(subject: Optional[str]) -> str:
    """Return canonical database subject name (spaces, title case) for normalized lookup."""
    norm = normalize_subject(subject)
    if not norm:
        return ""
    return _CANONICAL_SUBJECTS.get(norm, " ".join(w.capitalize() for w in norm.split()))


@dataclass(frozen=True)
class ManifestDocument:
    board: str
    class_grade: str
    subject: str
    title: str
    source_url: str
    document_type: str = "curriculum_framework"
    authorization_status: str = "AUTHORIZED_FOR_INGESTION"
    allow_pending_ingestion: bool = False


class CurriculumManifestRegistry:
    """In-memory authoritative manifest registry loaded from authoritative_curriculum_manifest.json."""

    def __init__(self):
        self._entries: Dict[Tuple[str, str, str, str], ManifestDocument] = {}
        self._load_default_manifest()

    def _normalize_key(self, board: str, class_grade: str, subject: str, source_url: str) -> Tuple[str, str, str, str]:
        return (
            (board or "").strip().upper(),
            (class_grade or "").strip().lower(),
            normalize_subject(subject),
            (source_url or "").strip(),
        )

    def register(self, doc: ManifestDocument):
        """Registers an authorized curriculum document entry in the manifest."""
        key = self._normalize_key(doc.board, doc.class_grade, doc.subject, doc.source_url)
        self._entries[key] = doc

    def unregister(self, board: str, class_grade: str, subject: str, source_url: str):
        """Unregisters a curriculum document entry (used in tests)."""
        key = self._normalize_key(board, class_grade, subject, source_url)
        self._entries.pop(key, None)

    def clear(self):
        """Clears all manifest entries."""
        self._entries.clear()

    def reset_defaults(self):
        """Resets the registry to the default authoritative manifest."""
        self.clear()
        self._load_default_manifest()

    def _load_default_manifest(self):
        """Loads entries from syllabus_sources/authoritative_curriculum_manifest.json if present."""
        search_paths = [
            Path(__file__).parent.parent.parent / "syllabus_sources" / "authoritative_curriculum_manifest.json",
            Path("backend/syllabus_sources/authoritative_curriculum_manifest.json"),
            Path("syllabus_sources/authoritative_curriculum_manifest.json"),
        ]

        loaded = False
        for p in search_paths:
            if p.is_file():
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    curriculum_board = data.get("curriculum_board", "CBSE")
                    classes = data.get("classes", {})
                    for cls_grade, cls_info in classes.items():
                        for doc_info in cls_info.get("authorized_curriculum_documents", []):
                            doc = ManifestDocument(
                                board=curriculum_board,
                                class_grade=str(cls_grade),
                                subject=doc_info.get("subject", ""),
                                title=doc_info.get("title", ""),
                                source_url=doc_info.get("source_url", ""),
                                document_type=doc_info.get("document_type", "curriculum_framework"),
                                authorization_status=doc_info.get("authorization_status", "AUTHORIZED_FOR_INGESTION"),
                            )
                            self.register(doc)
                    loaded = True
                    logger.debug(f"Loaded {len(self._entries)} manifest documents from {p}")
                    break
                except Exception as e:
                    logger.warning(f"Failed to parse manifest file {p}: {e}")

        # Ensure core CBSE curriculum frameworks are registered as baseline
        baseline_docs = [
            # Class 10 Science
            ManifestDocument(
                board="CBSE",
                class_grade="10",
                subject="Science",
                title="CBSE Class 10 Science Curriculum 2026-27",
                source_url="https://cbseacademic.nic.in/web_material/CurriculumMain27/SecPart1/Science_SecP1_2026-27.pdf",
            ),
            ManifestDocument(
                board="CBSE",
                class_grade="10",
                subject="Science",
                title="CBSE Class 10 Science Curriculum 2026-27",
                source_url="https://cbseacademic.nic.in/curriculum/Science_SecP1_2026-27.pdf",
            ),
            ManifestDocument(
                board="CBSE",
                class_grade="10",
                subject="Science",
                title="CBSE Class 10 Science Curriculum 2026-27",
                source_url="https://cbseacademic.nic.in/curriculum_2026/sec_science.pdf",
            ),
            ManifestDocument(
                board="CBSE",
                class_grade="10",
                subject="Science",
                title="CBSE Class 10 Science Official Framework",
                source_url="https://cbseacademic.nic.in/curriculum_2026/framework.pdf",
            ),
            # Class 10 Mathematics
            ManifestDocument(
                board="CBSE",
                class_grade="10",
                subject="Mathematics",
                title="CBSE Class 10 Mathematics Curriculum 2026-27",
                source_url="https://cbseacademic.nic.in/curriculum_2026/sec_math.pdf",
            ),
            # Class 12 Physics
            ManifestDocument(
                board="CBSE",
                class_grade="12",
                subject="Physics",
                title="CBSE Class 12 Physics Curriculum 2026-27",
                source_url="https://cbseacademic.nic.in/curriculum_2026/sr_physics.pdf",
            ),
            # Class 12 Chemistry
            ManifestDocument(
                board="CBSE",
                class_grade="12",
                subject="Chemistry",
                title="CBSE Class 12 Chemistry Curriculum 2026-27",
                source_url="https://cbseacademic.nic.in/web_material/CurriculumMain27/SecPart2/Chemistry_SecP2_2026-27.pdf",
            ),
        ]
        for bdoc in baseline_docs:
            self.register(bdoc)

    def is_authorized(
        self,
        board: Optional[str],
        class_grade: Optional[str],
        subject: Optional[str],
        source_url: Optional[str],
        ingestion_status: Optional[str] = "completed",
        title: Optional[str] = None,
        permitted_content_types: Optional[Set[str]] = None,
    ) -> bool:
        """
        Validates whether a given document is explicitly authorized in the curriculum manifest.
        
        Enforces:
        - Non-null and non-empty provenance (source_url, board, class_grade, subject).
        - Non-null and non-empty metadata (title).
        - Exclusion of restricted textbook domains (ncert.nic.in).
        - Explicit completion of ingestion (ingestion_status == 'completed').
        - Presence of exact matching entry in the authoritative manifest.
        - Permitted content type (default: curriculum_framework).
        """
        if permitted_content_types is None:
            permitted_content_types = {"curriculum_framework", "syllabus", "learning_outcomes"}

        # 1. Reject null or empty provenance and metadata
        if not source_url or not source_url.strip():
            return False
        if not board or not board.strip():
            return False
        if not class_grade or not class_grade.strip():
            return False
        if not subject or not subject.strip():
            return False
        if title is not None and not title.strip():
            return False

        # 2. Strict rejection of copyrighted textbook domains
        url_clean = source_url.strip()
        if "ncert.nic.in" in url_clean.lower():
            return False

        # 3. Exact manifest lookup
        key = self._normalize_key(board, class_grade, subject, url_clean)
        manifest_doc = self._entries.get(key)
        if not manifest_doc:
            return False

        # 4. Require approved status
        if manifest_doc.authorization_status not in ("AUTHORIZED_FOR_INGESTION", "APPROVED"):
            return False

        # 5. Require permitted content type
        if manifest_doc.document_type not in permitted_content_types:
            return False

        # 6. Require completed ingestion (unless explicitly exempted)
        status_clean = (ingestion_status or "").strip().lower()
        if status_clean != "completed" and not manifest_doc.allow_pending_ingestion:
            return False

        return True

    def get_authorized_source_urls(
        self,
        board: Optional[str] = None,
        class_grade: Optional[str] = None,
        subject: Optional[str] = None,
    ) -> List[str]:
        """Returns all authorized source URLs matching the given filters."""
        urls = []
        b_norm = (board or "").strip().upper() if board else None
        c_norm = (class_grade or "").strip().lower() if class_grade else None
        s_norm = normalize_subject(subject) if subject else None

        for doc in self._entries.values():
            if b_norm and doc.board.upper() != b_norm:
                continue
            if c_norm and doc.class_grade.lower() != c_norm:
                continue
            if s_norm and normalize_subject(doc.subject) != s_norm:
                continue
            if doc.source_url not in urls:
                urls.append(doc.source_url)
        return urls


# Global singleton instance
curriculum_manifest_registry = CurriculumManifestRegistry()
