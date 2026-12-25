"""Security, password hashing, asymmetric JWT/JWKS, and internal service auth helpers."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import bcrypt
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from app.core.config import settings

SUPPORTED_ASYMMETRIC_ALGS = ("RS256", "ES256")
_NON_AUTH_DOMAINS = frozenset({"learning", "ai", "roadmap", "roadmap-worker", "roadmap_worker", "worker"})
_EPHEMERAL_DEV_KEYS: Dict[Tuple[str, str], Any] = {}
_JWKS_CLIENTS: Dict[str, jwt.PyJWKClient] = {}
_OIDC_TOKEN_VERIFIER: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None


def clear_jwt_caches() -> None:
    """Reset ephemeral keypair and JWKS client caches (useful in rotation tests)."""
    _EPHEMERAL_DEV_KEYS.clear()
    _JWKS_CLIENTS.clear()


def register_oidc_token_verifier(
    verifier: Optional[Callable[[str], Optional[Dict[str, Any]]]],
) -> None:
    """Register a custom OIDC ID-token verifier callback (useful for offline tests)."""
    global _OIDC_TOKEN_VERIFIER
    _OIDC_TOKEN_VERIFIER = verifier


def get_oidc_token_verifier() -> Optional[Callable[[str], Optional[Dict[str, Any]]]]:
    return _OIDC_TOKEN_VERIFIER


def _normalize_pem(raw: Optional[str]) -> Optional[str]:
    if not raw or not raw.strip():
        return None
    return raw.strip().replace("\\n", "\n")


def _infer_key_alg(public_key: Any, configured_alg: Optional[str] = None) -> str:
    if configured_alg in SUPPORTED_ASYMMETRIC_ALGS:
        return configured_alg
    if isinstance(public_key, ec.EllipticCurvePublicKey):
        return "ES256"
    return "RS256"


def _public_key_to_jwk(public_key: Any, kid: str, alg: str) -> Dict[str, Any]:
    if alg == "ES256" or isinstance(public_key, ec.EllipticCurvePublicKey):
        jwk_dict = ECAlgorithm.to_jwk(public_key, as_dict=True)
    else:
        jwk_dict = RSAAlgorithm.to_jwk(public_key, as_dict=True)
    jwk_dict.update({"use": "sig", "alg": alg, "kid": kid})
    return jwk_dict


def _get_or_create_dev_private_key(alg: str, kid: str) -> Any:
    cache_key = (alg, kid)
    if cache_key not in _EPHEMERAL_DEV_KEYS:
        if alg == "ES256":
            _EPHEMERAL_DEV_KEYS[cache_key] = ec.generate_private_key(ec.SECP256R1())
        else:
            _EPHEMERAL_DEV_KEYS[cache_key] = rsa.generate_private_key(
                public_exponent=65537,
                key_size=2048,
            )
    return _EPHEMERAL_DEV_KEYS[cache_key]


def _resolve_signing_material(
    key_id: Optional[str] = None,
) -> Tuple[Any, Any, str, str]:
    """Return (private_key, public_key, alg, kid) for JWT signing."""
    alg = (settings.jwt_signing_algorithm or "RS256").strip().upper()
    kid = (key_id or settings.jwt_key_id or "edunova-key-1").strip()

    if alg == "HS256":
        return settings.jwt_secret_key, settings.jwt_secret_key, "HS256", kid

    if alg not in SUPPORTED_ASYMMETRIC_ALGS:
        raise ValueError(f"Unsupported jwt_signing_algorithm: {alg!r}")

    domain_norm = (settings.service_domain or "").strip().lower()
    if settings.environment != "development" and domain_norm in _NON_AUTH_DOMAINS:
        raise RuntimeError(
            f"SERVICE_DOMAIN={domain_norm!r} cannot sign access tokens in {settings.environment!r}"
        )

    priv_pem = _normalize_pem(settings.jwt_private_key_pem)
    if priv_pem:
        private_key = serialization.load_pem_private_key(
            priv_pem.encode("utf-8"), password=None
        )
        public_key = private_key.public_key()
        inferred_alg = _infer_key_alg(public_key, alg)
        return private_key, public_key, inferred_alg, kid

    private_key = _get_or_create_dev_private_key(alg, kid)
    if settings.environment != "development":
        raise RuntimeError(
            f"JWT_PRIVATE_KEY_PEM must be configured for {alg} signing in "
            f"non-development environment ({settings.environment!r})"
        )
    return private_key, private_key.public_key(), alg, kid


def _collect_verification_entries() -> List[Tuple[str, str, Any, Dict[str, Any]]]:
    """
    Collect all known local public verification keys as
    (kid, alg, public_key_obj, public_jwk_dict).
    """
    entries: List[Tuple[str, str, Any, Dict[str, Any]]] = []
    seen_kids: set[str] = set()

    # 1. Explicit public key (verify-only deployments) or active signing keypair
    pub_pem = _normalize_pem(settings.jwt_public_key_pem)
    signing_alg = (settings.jwt_signing_algorithm or "RS256").strip().upper()
    active_kid = (settings.jwt_key_id or "edunova-key-1").strip()

    if pub_pem:
        pub_key = serialization.load_pem_public_key(pub_pem.encode("utf-8"))
        alg = _infer_key_alg(pub_key, signing_alg if signing_alg in SUPPORTED_ASYMMETRIC_ALGS else None)
        entries.append((active_kid, alg, pub_key, _public_key_to_jwk(pub_key, active_kid, alg)))
        seen_kids.add(active_kid)
    elif signing_alg in SUPPORTED_ASYMMETRIC_ALGS and (
        settings.environment == "development" or bool(_normalize_pem(settings.jwt_private_key_pem))
    ):
        _, pub_key, alg, kid = _resolve_signing_material()
        entries.append((kid, alg, pub_key, _public_key_to_jwk(pub_key, kid, alg)))
        seen_kids.add(kid)

    # 2. Additional rotated public keys configured via JSON
    extra_raw = settings.jwt_additional_public_keys_json
    if extra_raw and extra_raw.strip():
        parsed = json.loads(extra_raw)
        items = (
            [{"kid": k, **(v if isinstance(v, dict) else {"public_key_pem": v})} for k, v in parsed.items()]
            if isinstance(parsed, dict)
            else list(parsed)
        )
        for item in items:
            if not isinstance(item, dict):
                continue
            item_kid = str(item.get("kid") or "").strip()
            if not item_kid or item_kid in seen_kids:
                continue
            if "public_key_pem" in item or "pem" in item:
                pem_str = _normalize_pem(item.get("public_key_pem") or item.get("pem"))
                if not pem_str:
                    continue
                pub_obj = serialization.load_pem_public_key(pem_str.encode("utf-8"))
                item_alg = _infer_key_alg(pub_obj, item.get("alg"))
                jwk_dict = _public_key_to_jwk(pub_obj, item_kid, item_alg)
                entries.append((item_kid, item_alg, pub_obj, jwk_dict))
                seen_kids.add(item_kid)
            elif "kty" in item:
                jwk_obj = jwt.PyJWK.from_dict(item)
                item_alg = str(item.get("alg") or ("ES256" if item.get("kty") == "EC" else "RS256"))
                jwk_dict = {**item, "use": item.get("use", "sig"), "alg": item_alg, "kid": item_kid}
                entries.append((item_kid, item_alg, jwk_obj.key, jwk_dict))
                seen_kids.add(item_kid)

    return entries


def validate_jwt_configuration(*, require_signing_key: bool = True) -> None:
    """Fail closed at startup if non-development deployments violate JWT/JWKS domain rules."""
    alg = (settings.jwt_signing_algorithm or "RS256").strip().upper()
    if alg == "HS256" and not settings.jwt_accept_legacy_hs256:
        raise RuntimeError(
            "jwt_accept_legacy_hs256 cannot be False when jwt_signing_algorithm is HS256"
        )

    if settings.environment == "development":
        return

    if alg == "HS256":
        return
    if alg not in SUPPORTED_ASYMMETRIC_ALGS:
        raise RuntimeError(f"Unsupported jwt_signing_algorithm: {alg!r}")

    priv_pem = _normalize_pem(settings.jwt_private_key_pem)
    domain_norm = (settings.service_domain or "").strip().lower()
    if (not require_signing_key or domain_norm in _NON_AUTH_DOMAINS) and priv_pem:
        raise RuntimeError(
            f"Non-auth service ({domain_norm or 'verify-only'}) must not hold "
            f"JWT_PRIVATE_KEY_PEM in {settings.environment!r}"
        )

    if require_signing_key:
        if not priv_pem:
            raise RuntimeError(
                f"JWT_PRIVATE_KEY_PEM must be set in {settings.environment!r} environment"
            )
        serialization.load_pem_private_key(priv_pem.encode("utf-8"), password=None)
        return

    has_jwks = bool(settings.jwt_jwks_url and settings.jwt_jwks_url.strip())
    if not has_jwks and not _collect_verification_entries():
        raise RuntimeError(
            f"Explicit public keys or JWT_JWKS_URL must be configured in {settings.environment!r} environment"
        )


def verify_cloud_run_oidc_token(bearer_token: str) -> Optional[Dict[str, Any]]:
    """
    Validate a Google-signed Cloud Run OIDC ID token supplied in `X-Serverless-Authorization`.
    """
    if not bearer_token or not isinstance(bearer_token, str):
        return None
    if _OIDC_TOKEN_VERIFIER is not None:
        return _OIDC_TOKEN_VERIFIER(bearer_token)

    expected_aud = (
        settings.cloud_run_oidc_audience or settings.internal_oidc_audience or ""
    ).strip()
    if not expected_aud:
        return None

    jwks_url = (settings.cloud_run_oidc_jwks_url or "").strip()
    if not jwks_url:
        return None
    if jwks_url not in _JWKS_CLIENTS:
        _JWKS_CLIENTS[jwks_url] = jwt.PyJWKClient(jwks_url, cache_keys=True)

    try:
        signing_key = _JWKS_CLIENTS[jwks_url].get_signing_key_from_jwt(bearer_token)
        claims = jwt.decode(
            bearer_token,
            signing_key.key,
            algorithms=["RS256"],
            audience=expected_aud,
            options={"require": ["exp", "iss", "aud"]},
        )
    except Exception:
        return None

    allowed_issuers = {i.strip() for i in (settings.cloud_run_oidc_issuers or []) if i.strip()}
    if allowed_issuers and claims.get("iss") not in allowed_issuers:
        return None

    allowed_emails = {
        e.strip().lower() for e in (settings.cloud_run_oidc_allowed_emails or []) if e.strip()
    }
    if allowed_emails:
        token_email = str(claims.get("email") or "").strip().lower()
        if not token_email or token_email not in allowed_emails:
            return None

    return claims


def get_jwks_document() -> Dict[str, Any]:
    """Return RFC 7517 JWKS payload containing active and rotated verification keys."""
    entries = _collect_verification_entries()
    return {"keys": [entry[3] for entry in entries]}


def get_password_hash(password: str) -> str:
    """Hash a password using bcrypt."""
    salt = bcrypt.gensalt()
    hashed = bcrypt.hashpw(password.encode("utf-8"), salt)
    return hashed.decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plain password against a bcrypt hash."""
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8"),
            hashed_password.encode("utf-8"),
        )
    except Exception:
        return False


def hash_token(token: str) -> str:
    """Compute SHA-256 hash of a sensitive token for secure storage."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_access_token(
    user_id: str,
    email: str,
    role: str = "user",
    expires_delta: Optional[timedelta] = None,
    key_id: Optional[str] = None,
) -> str:
    """Create a signed JWT access token (asymmetric RS256/ES256 by default)."""
    now = datetime.now(timezone.utc)
    expire = now + expires_delta if expires_delta else now + timedelta(
        minutes=settings.access_token_expire_minutes
    )

    payload = {
        "sub": user_id,
        "email": email,
        "role": role,
        "type": "access",
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
    }
    signing_key, _, alg, kid = _resolve_signing_material(key_id=key_id)
    headers = {"kid": kid} if alg in SUPPORTED_ASYMMETRIC_ALGS else None
    return jwt.encode(payload, signing_key, algorithm=alg, headers=headers)


def _decode_asymmetric(token: str, alg: str, kid: Optional[str]) -> Optional[dict]:
    entries = _collect_verification_entries()
    candidates: List[Any] = []
    if kid:
        for entry_kid, entry_alg, pub_key, _ in entries:
            if entry_kid == kid:
                if entry_alg != alg:
                    return None
                candidates.append(pub_key)
                break
    else:
        candidates = [pub_key for _, entry_alg, pub_key, _ in entries if entry_alg == alg]

    for pub_key in candidates:
        try:
            return jwt.decode(
                token,
                pub_key,
                algorithms=[alg],
                issuer=settings.jwt_issuer,
                audience=settings.jwt_audience,
                options={"require": ["exp", "sub", "type", "iss", "aud"]},
            )
        except jwt.PyJWTError:
            continue

    # Optional remote JWKS lookup (e.g. Learning/AI verify-only services in Phase 7)
    if settings.jwt_jwks_url and settings.jwt_jwks_url.strip():
        jwks_url = settings.jwt_jwks_url.strip()
        if jwks_url not in _JWKS_CLIENTS:
            _JWKS_CLIENTS[jwks_url] = jwt.PyJWKClient(
                jwks_url,
                cache_keys=True,
                cooldown_duration=float(settings.jwt_jwks_cooldown_seconds),
                timeout=max(5, int(settings.internal_http_timeout_seconds)),
            )
        try:
            signing_key = _JWKS_CLIENTS[jwks_url].get_signing_key_from_jwt(token)
            return jwt.decode(
                token,
                signing_key.key,
                algorithms=[alg],
                issuer=settings.jwt_issuer,
                audience=settings.jwt_audience,
                options={"require": ["exp", "sub", "type", "iss", "aud"]},
            )
        except Exception:
            return None

    return None


def decode_access_token(token: str) -> Optional[dict]:
    """Decode and validate an access JWT against JWKS/public keys or transitional HS256."""
    if not token or not isinstance(token, str):
        return None
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        return None

    alg = str(header.get("alg") or "").upper()
    kid = header.get("kid")
    payload: Optional[dict] = None

    if alg in SUPPORTED_ASYMMETRIC_ALGS:
        payload = _decode_asymmetric(token, alg=alg, kid=kid)
    elif alg == "HS256" and settings.jwt_accept_legacy_hs256:
        try:
            decoded = jwt.decode(
                token,
                settings.jwt_secret_key,
                algorithms=["HS256"],
                options={"require": ["exp", "sub", "type"], "verify_aud": False},
            )
            if "iss" in decoded and decoded["iss"] != settings.jwt_issuer:
                return None
            if "aud" in decoded:
                aud_val = decoded["aud"]
                valid_aud = (
                    settings.jwt_audience in aud_val
                    if isinstance(aud_val, list)
                    else aud_val == settings.jwt_audience
                )
                if not valid_aud:
                    return None
            payload = decoded
        except jwt.PyJWTError:
            return None
    else:
        return None

    if not payload or payload.get("type") != "access":
        return None
    return payload


def verify_internal_service_token(provided_token: Optional[str]) -> bool:
    """Fail-closed verification for service-to-service /internal/v1/* calls."""
    expected = settings.get_internal_service_token()
    if not expected or not provided_token:
        return False
    return hmac.compare_digest(provided_token.strip(), expected)


def create_refresh_token(
    user_id: str, session_family_id: str | None = None
) -> tuple[str, str, datetime, str]:
    """
    Generate a cryptographically secure random refresh token.
    Returns: (raw_token, token_hash, expires_at, session_family_id)
    """
    import uuid as _uuid

    if session_family_id is None:
        session_family_id = str(_uuid.uuid4())
    raw_token = f"rt_{secrets.token_urlsafe(48)}"
    token_hashed = hash_token(raw_token)
    expires_at = datetime.now(timezone.utc) + timedelta(
        days=settings.refresh_token_expire_days
    )
    return raw_token, token_hashed, expires_at, session_family_id


def create_reset_token(user_id: str) -> tuple[str, str, datetime]:
    """
    Generate a cryptographically secure password reset token.
    Returns: (raw_token, token_hash, expires_at)
    """
    raw_token = f"prt_{secrets.token_urlsafe(32)}"
    token_hashed = hash_token(raw_token)
    expires_at = datetime.now(timezone.utc) + timedelta(
        minutes=settings.reset_token_expire_minutes
    )
    return raw_token, token_hashed, expires_at
