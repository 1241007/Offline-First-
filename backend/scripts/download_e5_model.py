"""
Script to pre-download the quantized intfloat/multilingual-e5-small ONNX model
and tokenizer files into the expected directory:
backend/models/e5_small_quantized/

Usage:
    python backend/scripts/download_e5_model.py
"""
import asyncio
import sys
from pathlib import Path

# Add backend directory to sys.path
backend_dir = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(backend_dir))

from app.services.local_e5_service import ensure_quantized_model_cached, get_local_e5_service


def main():
    print("=" * 60)
    print("EduNova Backend: Pre-downloading Local E5 ONNX Model & Tokenizer")
    print("=" * 60)

    success = ensure_quantized_model_cached(download_if_missing=True)
    if not success:
        print("[ERROR] Failed to ensure quantized model is cached.")
        sys.exit(1)

    print("[SUCCESS] Model files are present and verified.")
    print("Initializing embedding service to verify ONNX Runtime inference...")
    service = get_local_e5_service()
    if not service.is_ready:
        print(f"[ERROR] Service failed to initialize: {service.init_error}")
        sys.exit(1)

    # Test sample vector calculation
    vec = service.embed_query("test query")
    print(f"[SUCCESS] E5 service initialized successfully! Vector dimension: {len(vec)}")


if __name__ == "__main__":
    main()
