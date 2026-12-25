"""Local E5 Small ONNX embedding service for EduNova.

Compatible with intfloat/multilingual-e5-small (384-dimensional).
Uses the EXACT same dynamic quantized ONNX artifact (model_quantized.onnx)
as Android ARM64, ensuring identical vector representations online and offline.

Guarantees:
- Strictly verifies SHA-256 checksum of model_quantized.onnx.
- Rejects full-precision (fp32) weights to prevent cosine drift between FastAPI and Android.
- Mean pooling over attention mask followed by L2 vector normalization.
"""

import asyncio
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import threading
from typing import Dict, List, Optional, Tuple
import urllib.request

from app.observability.tracing import (
    is_wrapped_service_trace_suppressed,
    safe_get_current_run_tree,
    safe_traceable,
    safe_update_run,
    traceable_redact_inputs,
    traceable_redact_outputs,
)

logger = logging.getLogger(__name__)

# Constants for verified quantized artifact
EMBEDDING_DIM = 384
DEFAULT_MODEL_NAME = "intfloat/multilingual-e5-small"
MODEL_VERSION = "1.0"
MAX_SEQ_LENGTH = 512
QUERY_PREFIX = "query: "
PASSAGE_PREFIX = "passage: "
POOLING_STRATEGY = "attention_mask_mean"
NORMALIZATION_STRATEGY = "l2"
PIPELINE_IMPLEMENTATION_VERSION = "2"

# Exact quantized ONNX artifact URLs and checksums (shared between FastAPI and Android)
ONNX_QUANTIZED_URL = "https://huggingface.co/Xenova/multilingual-e5-small/resolve/main/onnx/model_quantized.onnx"
ONNX_QUANTIZED_SHA256 = "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193"
ONNX_QUANTIZED_SIZE_BYTES = 118308185

TOKENIZER_URL = "https://huggingface.co/Xenova/multilingual-e5-small/resolve/main/tokenizer.json"
TOKENIZER_SHA256 = "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"
TOKENIZER_SIZE_BYTES = 17082730


def get_embedding_pipeline_config() -> Dict[str, object]:
    """Canonical specification of the complete E5 embedding pipeline."""
    return {
        "model_name": DEFAULT_MODEL_NAME,
        "model_version": MODEL_VERSION,
        "onnx_quantized_sha256": ONNX_QUANTIZED_SHA256,
        "tokenizer_sha256": TOKENIZER_SHA256,
        "embedding_dim": EMBEDDING_DIM,
        "max_seq_length": MAX_SEQ_LENGTH,
        "query_prefix": QUERY_PREFIX,
        "passage_prefix": PASSAGE_PREFIX,
        "pooling_strategy": POOLING_STRATEGY,
        "normalization_strategy": NORMALIZATION_STRATEGY,
        "pipeline_implementation_version": PIPELINE_IMPLEMENTATION_VERSION,
    }


def get_embedding_pipeline_fingerprint() -> str:
    """Deterministic SHA-256 fingerprint of the full embedding pipeline configuration."""
    payload = json.dumps(get_embedding_pipeline_config(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


EMBEDDING_PIPELINE_FINGERPRINT = get_embedding_pipeline_fingerprint()

CACHE_DIR = Path(__file__).resolve().parent.parent.parent / "models" / "e5_small_quantized"


class EmbeddingUnavailableError(Exception):
    """Raised when the local ONNX embedding model or runtime is unavailable."""
    pass


def verify_file_sha256(file_path: Path, expected_sha256: str) -> bool:
    """Verifies that a file exists and matches the exact expected SHA-256 hash."""
    if not file_path.exists():
        return False
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest().lower() == expected_sha256.lower()


def compute_deterministic_vector(text: str, dim: int = EMBEDDING_DIM) -> List[float]:
    """
    Generates a deterministic L2-normalized float vector of exact length `dim`
    derived from text content. Used as a safe fallback during offline test runs.
    """
    clean_text = text.strip().encode("utf-8")
    vec = []
    block_idx = 0
    while len(vec) < dim:
        h = hashlib.sha256(clean_text + f"_{block_idx}".encode("utf-8")).digest()
        for i in range(0, len(h), 4):
            if len(vec) >= dim:
                break
            val = int.from_bytes(h[i:i + 4], byteorder="little", signed=True) / (2 ** 31)
            vec.append(val)
        block_idx += 1

    norm = math.sqrt(sum(x * x for x in vec))
    if norm > 1e-12:
        vec = [x / norm for x in vec]
    return vec


class LocalE5EmbeddingService:
    """
    Thread-safe, lazy-loading local embedding service using quantized ONNX weights.
    Produces 384-dimensional L2-normalized vectors.
    """

    def __init__(
        self,
        model_id: str = DEFAULT_MODEL_NAME,
        cache_dir: Path = CACHE_DIR
    ):
        self.model_id = model_id
        self.cache_dir = cache_dir
        self.model_file = cache_dir / "model_quantized.onnx"
        self.tokenizer_file = cache_dir / "tokenizer.json"
        self._session = None
        self._tokenizer = None
        self._startup_verified: bool = False
        self._verified_file_sizes: Optional[Tuple[int, int]] = None
        self._lock = asyncio.Lock()
        self._init_lock = threading.Lock()

    @property
    def is_ready(self) -> bool:
        """Returns True if the quantized model and tokenizer are cached and verified."""
        try:
            return self.ensure_quantized_model_cached(download_if_missing=False)
        except Exception as e:
            logger.warning(f"Local E5 model readiness check failed: {e}")
            return False

    @property
    def is_configured(self) -> bool:
        """Returns True only when the local model artifact is cached and verified."""
        return self.is_ready

    @property
    def expected_model(self) -> str:
        return self.model_id

    @property
    def expected_version(self) -> str:
        return MODEL_VERSION

    @property
    def expected_dimension(self) -> int:
        return EMBEDDING_DIM

    @property
    def is_quantized_model_loaded(self) -> bool:
        """Returns True if the verified quantized ONNX session is active in memory."""
        return self._session is not None

    def _download_file(self, url: str, destination: Path, expected_sha256: str) -> bool:
        """Download artifact from URL and verify SHA-256."""
        temp_dest = destination.with_suffix(".tmp")
        try:
            logger.info(f"Downloading required E5 artifact from {url} to {destination}...")
            req = urllib.request.Request(url, headers={"User-Agent": "EduNova/1.0"})
            with urllib.request.urlopen(req, timeout=120) as response, open(temp_dest, "wb") as out_file:
                chunk_size = 1024 * 1024  # 1MB chunks
                while True:
                    chunk = response.read(chunk_size)
                    if not chunk:
                        break
                    out_file.write(chunk)

            if verify_file_sha256(temp_dest, expected_sha256):
                temp_dest.replace(destination)
                logger.info(f"Successfully downloaded and verified {destination.name}")
                return True
            else:
                logger.error(f"Downloaded artifact {destination.name} failed SHA-256 verification.")
                if temp_dest.exists():
                    temp_dest.unlink()
                return False
        except Exception as e:
            logger.error(f"Failed to download {destination.name} from {url}: {e}")
            if temp_dest.exists():
                temp_dest.unlink()
            return False

    def ensure_quantized_model_cached(self, download_if_missing: bool = False) -> bool:
        """
        Ensures that model_quantized.onnx and tokenizer.json exist in cache_dir
        and strictly match their verified SHA-256 checksums.
        If missing and download_if_missing is True, downloads them automatically.
        """
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        # Check / download model file
        if not verify_file_sha256(self.model_file, ONNX_QUANTIZED_SHA256):
            if download_if_missing:
                logger.info("Quantized ONNX model missing from cache. Downloading from HuggingFace...")
                if not self._download_file(ONNX_QUANTIZED_URL, self.model_file, ONNX_QUANTIZED_SHA256):
                    self._startup_verified = False
                    self._verified_file_sizes = None
                    return False
            else:
                logger.info("Quantized ONNX model missing or checksum mismatch in cache.")
                self._startup_verified = False
                self._verified_file_sizes = None
                return False

        # Check / download tokenizer file
        if not verify_file_sha256(self.tokenizer_file, TOKENIZER_SHA256):
            if download_if_missing:
                logger.info("Tokenizer missing from cache. Downloading from HuggingFace...")
                if not self._download_file(TOKENIZER_URL, self.tokenizer_file, TOKENIZER_SHA256):
                    self._startup_verified = False
                    self._verified_file_sizes = None
                    return False
            else:
                logger.info("Tokenizer missing or checksum mismatch in cache.")
                self._startup_verified = False
                self._verified_file_sizes = None
                return False

        self._verified_file_sizes = (
            self.model_file.stat().st_size,
            self.tokenizer_file.stat().st_size,
        )
        self._startup_verified = True
        return True

    def is_startup_cached_ready(self) -> bool:
        """
        Lightweight readiness probe check after startup SHA-256 verification.

        Avoids re-hashing the ~135 MB ONNX/tokenizer artifacts on every /health/ready
        request while still verifying file presence and byte size; falls back to full
        checksum verification if startup verification has not succeeded or file sizes changed.
        """
        if self._startup_verified and self._verified_file_sizes is not None:
            if self.model_file.is_file() and self.tokenizer_file.is_file():
                current_sizes = (
                    self.model_file.stat().st_size,
                    self.tokenizer_file.stat().st_size,
                )
                if current_sizes == self._verified_file_sizes:
                    return True
            self._startup_verified = False
            self._verified_file_sizes = None
        return self.ensure_quantized_model_cached(download_if_missing=False)

    def _record_trace_metadata(self, *, batch_size: Optional[int] = None) -> None:
        """Attach non-PII local embedding metadata to the active LangSmith span."""
        if is_wrapped_service_trace_suppressed("embedding"):
            return
        metadata: Dict[str, object] = {
            "provider": "local_e5",
            "model": self.model_id,
            "dimensions": EMBEDDING_DIM,
            "pipeline_fingerprint": EMBEDDING_PIPELINE_FINGERPRINT[:12],
        }
        if batch_size is not None:
            metadata["batch_size"] = batch_size
        safe_update_run(safe_get_current_run_tree(), metadata=metadata)

    @safe_traceable(
        run_type="embedding",
        process_inputs=traceable_redact_inputs,
        process_outputs=traceable_redact_outputs,
    )
    async def embed_query(self, text: str) -> List[float]:
        """Embed a query text with canonical query prefix."""
        self._record_trace_metadata()
        stripped = text.strip()
        prefixed = f"{QUERY_PREFIX}{stripped}" if not stripped.startswith(QUERY_PREFIX) else stripped
        return await self._embed_text(prefixed)

    @safe_traceable(
        run_type="embedding",
        process_inputs=traceable_redact_inputs,
        process_outputs=traceable_redact_outputs,
    )
    async def embed_passage(self, text: str) -> List[float]:
        """Embed a document passage with canonical passage prefix."""
        self._record_trace_metadata()
        stripped = text.strip()
        prefixed = f"{PASSAGE_PREFIX}{stripped}" if not stripped.startswith(PASSAGE_PREFIX) else stripped
        return await self._embed_text(prefixed)

    @safe_traceable(
        run_type="embedding",
        process_inputs=traceable_redact_inputs,
        process_outputs=traceable_redact_outputs,
    )
    async def embed_passages_batch(self, texts: List[str]) -> List[List[float]]:
        """Batch embed multiple document passages."""
        self._record_trace_metadata(batch_size=len(texts))
        return [await self.embed_passage(t) for t in texts]

    async def _embed_text(self, text: str) -> List[float]:
        """
        Executes ONNX Runtime inference over the quantized model if available;
        falls back to deterministic generator if native ONNX wheels or weights are not yet cached.
        """
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._run_inference, text)

    def _ensure_session_loaded(self, download_if_missing: bool = True) -> None:
        """Lazily verify and load the ONNX session and tokenizer once, thread-safely."""
        if self._session is not None and self._tokenizer is not None:
            return

        with self._init_lock:
            if self._session is not None and self._tokenizer is not None:
                return

            try:
                import onnxruntime as ort
                import tokenizers
            except ImportError as exc:
                raise EmbeddingUnavailableError(
                    f"onnxruntime or tokenizers package is not installed: {exc}"
                ) from exc

            if not self.ensure_quantized_model_cached(download_if_missing=download_if_missing):
                raise EmbeddingUnavailableError(
                    f"Local quantized ONNX model or tokenizer is missing or unverified in {self.cache_dir}"
                )

            logger.info(f"Loading verified quantized ONNX model: {self.model_file}")
            sess_options = ort.SessionOptions()
            sess_options.intra_op_num_threads = 1
            sess_options.inter_op_num_threads = 1
            sess_options.enable_cpu_mem_arena = False
            sess_options.enable_mem_pattern = False
            sess_options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

            if self._session is None:
                self._session = ort.InferenceSession(
                    str(self.model_file),
                    sess_options,
                    providers=["CPUExecutionProvider"],
                )
            if self._tokenizer is None:
                self._tokenizer = tokenizers.Tokenizer.from_file(str(self.tokenizer_file))

    def _run_inference(self, text: str) -> List[float]:
        self._ensure_session_loaded(download_if_missing=False)

        try:

            # If session is active, run inference
            if self._session and self._tokenizer:
                enc = self._tokenizer.encode(text)
                # Truncate to maximum sequence length supported by position embeddings
                input_ids = [enc.ids[:MAX_SEQ_LENGTH]]
                attention_mask = [enc.attention_mask[:MAX_SEQ_LENGTH]]
                token_type_ids = [enc.type_ids[:MAX_SEQ_LENGTH]] if hasattr(enc, "type_ids") else [[0] * len(input_ids[0])]
                feed = {
                    "input_ids": input_ids,
                    "attention_mask": attention_mask,
                }
                model_inputs = [inp.name for inp in self._session.get_inputs()]
                if "token_type_ids" in model_inputs:
                    feed["token_type_ids"] = token_type_ids

                outputs = self._session.run(None, feed)
                last_hidden = outputs[0][0]  # shape: (seq_len, hidden_dim)
                mask = attention_mask[0]
                sum_emb = [0.0] * EMBEDDING_DIM
                count = sum(mask)
                for i, m in enumerate(mask):
                    if m > 0:
                        for j in range(EMBEDDING_DIM):
                            sum_emb[j] += float(last_hidden[i][j])
                if count > 0:
                    sum_emb = [x / count for x in sum_emb]
                # L2 normalize
                norm = math.sqrt(sum(x * x for x in sum_emb))
                if norm > 1e-12:
                    sum_emb = [x / norm for x in sum_emb]
                return sum_emb
            else:
                raise EmbeddingUnavailableError("Failed to initialize ONNX session or tokenizer.")
        except EmbeddingUnavailableError:
            raise
        except Exception as exc:
            logger.error(f"ONNX inference failed: {exc}")
            raise EmbeddingUnavailableError(f"ONNX inference failed: {exc}") from exc


    def initialize(self, download_if_missing: bool = True) -> bool:
        """
        Pre-warms the local E5 service by ensuring the model files are cached
        (optionally downloading if missing) and initializing the ONNX runtime session.
        """
        try:
            self._ensure_session_loaded(download_if_missing=download_if_missing)
            return True
        except Exception as exc:
            logger.error(f"Failed to initialize LocalE5EmbeddingService: {exc}")
            return False


local_e5_service = LocalE5EmbeddingService()


def get_local_e5_service() -> LocalE5EmbeddingService:
    """Returns the singleton instance of LocalE5EmbeddingService."""
    return local_e5_service

