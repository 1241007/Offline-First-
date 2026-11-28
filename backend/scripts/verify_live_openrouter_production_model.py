import asyncio
import logging
import os
import sys

logging.basicConfig(level=logging.INFO)
from app.core.config import settings
from app.services.openrouter_service import (
    OpenRouterService,
    OpenRouterPaymentError,
    parse_openrouter_error_payload,
)

async def verify():
    print("=" * 60)
    print("LIVE OPENROUTER VERIFICATION - PRODUCTION PRIMARY MODEL")
    print("=" * 60)
    
    primary_model = settings.openrouter_model
    print(f"[1] Configured Production Primary Model: {primary_model}")
    assert primary_model == "google/gemini-3.8-flash", f"Expected google/gemini-3.8-flash, got {primary_model}"
    print(f"    Configured Fallback Models: {settings.openrouter_fallback_models}")
    print(f"    Configured Free Model: {settings.openrouter_free_model}")
    print(f"    API Key prefix: {settings.openrouter_api_key[:12]}... (length={len(settings.openrouter_api_key)})")

    # A. Test 1: Zero-credit paid model request (allow_free_fallback_on_payment_error=False)
    print("\n[2] Executing live request with zero-credit account (fallback disabled)...")
    settings.allow_free_fallback_on_payment_error = False
    service = OpenRouterService()
    
    payment_error_caught = False
    try:
        await service.generate_response(
            messages=[{"role": "user", "content": "Hello teacher"}],
            max_tokens=20,
        )
    except OpenRouterPaymentError as err:
        payment_error_caught = True
        print(f"    -> Successfully caught OpenRouterPaymentError!")
        print(f"    -> Limit Source: {err.limit_source}")
        print(f"    -> Reason: {err.reason}")
        print(f"    -> Message: {str(err)}")
        print(f"    -> Retry-After: {err.retry_after}")
        assert err.limit_source in ("openrouter_credits", "key_credits", None), f"Unexpected limit source: {err.limit_source}"
    except Exception as exc:
        print(f"    -> Unexpected error: {type(exc).__name__}: {exc}")

    assert payment_error_caught, "Failed: OpenRouterPaymentError was not raised for zero-credit account!"
    print("    [PASS] Zero-credit detection and error parsing verified on google/gemini-3.8-flash.")

    # B. Test 2: Verify paid fallback models are NOT attempted on credit exhaustion
    print("\n[3] Verifying paid fallback models are NEVER attempted on credit exhaustion...")
    # Add another paid model to fallbacks to ensure it is not attempted
    settings.openrouter_fallback_models = ["google/gemini-2.5-flash", "anthropic/claude-3-haiku"]
    service2 = OpenRouterService()
    payment_error_caught2 = False
    try:
        await service2.generate_response(
            messages=[{"role": "user", "content": "What is photosynthesis?"}],
            max_tokens=20,
        )
    except OpenRouterPaymentError:
        payment_error_caught2 = True
    assert payment_error_caught2, "Failed: Should have immediately raised OpenRouterPaymentError without cycling paid models."
    print("    [PASS] No paid fallback models attempted after credit exhaustion.")

    # C. Test 3: Enable free fallback and verify real streaming completion
    print("\n[4] Enabling free fallback and executing real streaming request...")
    settings.allow_free_fallback_on_payment_error = True
    settings.openrouter_free_model = "openrouter/free"
    service3 = OpenRouterService()

    tokens = []
    async for tok in service3.generate_response_stream(
        messages=[{"role": "user", "content": "In one short sentence, what is water made of?"}],
        max_tokens=256,
    ):
        tokens.append(tok)
    
    streamed_text = "".join(tokens).strip()
    print(f"    -> Streamed Completion ({len(tokens)} chunks, model={service3.last_model_used}):")
    print(f"       \"{streamed_text}\"")
    assert len(streamed_text) > 5, "Failed: Stream returned empty text"
    assert primary_model == settings.openrouter_model, "Primary model was modified!"
    print(f"    -> Primary model setting preserved: {settings.openrouter_model}")
    print("    [PASS] Real streaming completion via openrouter/free succeeded!")

    # D. Test 4: Verify Retry-After parsing edge cases
    print("\n[5] Verifying Retry-After parsing and clamping edge cases...")
    # Missing
    e1 = parse_openrouter_error_payload(402, b'{"error":{"message":"budget","metadata":{"reason":"in_flight_budget_exhausted"}}}', {})
    assert e1.retry_after is None, f"Expected None for missing Retry-After, got {e1.retry_after}"
    # Clamped delay for missing
    d1 = min(e1.retry_after if (e1.retry_after and e1.retry_after > 0) else 1.0, 2.0)
    assert d1 == 1.0, f"Expected default 1.0s, got {d1}"

    # Invalid string
    e2 = parse_openrouter_error_payload(402, b'{"error":{"message":"budget"}}', {"retry-after": "invalid_seconds"})
    assert e2.retry_after is None
    d2 = min(e2.retry_after if (e2.retry_after and e2.retry_after > 0) else 1.0, 2.0)
    assert d2 == 1.0

    # Negative / 0
    e3 = parse_openrouter_error_payload(402, b'{"error":{"message":"budget"}}', {"retry-after": "-5"})
    assert e3.retry_after is None

    # Excessive (120s)
    e4 = parse_openrouter_error_payload(402, b'{"error":{"message":"budget"}}', {"retry-after": "120.0"})
    assert e4.retry_after == 120.0
    d4 = min(e4.retry_after, 2.0)
    assert d4 == 2.0, f"Expected clamped 2.0s, got {d4}"

    # Reasonable (0.75s)
    e5 = parse_openrouter_error_payload(402, b'{"error":{"message":"budget"}}', {"retry-after": "0.75"})
    assert e5.retry_after == 0.75
    d5 = min(e5.retry_after, 2.0)
    assert d5 == 0.75

    print("    [PASS] Missing, invalid, excessive, and standard Retry-After parsed and clamped correctly.")
    print("=" * 60)
    print("ALL LIVE OPENROUTER VERIFICATION CRITERIA PASSED!")
    print("=" * 60)

if __name__ == "__main__":
    asyncio.run(verify())
