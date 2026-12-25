"""Phase 2 tests: Asymmetric RS256/ES256 JWTs, JWKS key rotation, outbox atomicity, and identity-only /auth/me."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from httpx import ASGITransport, AsyncClient
import jwt
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, settings
from app.core.database import Base, get_db
from app.core.rate_limit import limiter
from app.core.security import (
    clear_jwt_caches,
    create_access_token,
    decode_access_token,
    get_jwks_document,
    validate_jwt_configuration,
)
from app.main import app
from app.models.outbox import OutboxEvent
from app.models.profile import UserProfile
from app.models.user import User
from app.services.auth_service import AuthService


def _generate_rsa_pem_pair() -> tuple[str, str]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    pub_pem = priv.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return priv_pem, pub_pem


def _generate_ec_pem_pair() -> tuple[str, str]:
    priv = ec.generate_private_key(ec.SECP256R1())
    priv_pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    pub_pem = priv.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return priv_pem, pub_pem


@pytest.fixture(autouse=True)
def _reset_caches_and_rate_limit():
    limiter.enabled = False
    clear_jwt_caches()
    yield
    clear_jwt_caches()
    limiter.enabled = True


@pytest_asyncio.fixture
async def isolated_db() -> AsyncSession:
    eng = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(eng, expire_on_commit=False)
    async with factory() as session:
        yield session
    await eng.dispose()


@pytest.mark.asyncio
async def test_jwks_rs256_es256_rotation_and_transitional_hs256():
    old_priv, old_pub = _generate_rsa_pem_pair()
    new_priv, new_pub = _generate_rsa_pem_pair()
    ec_priv, ec_pub = _generate_ec_pem_pair()

    # 1. Sign token with old RS256 key
    with (
        patch.object(settings, "jwt_signing_algorithm", "RS256"),
        patch.object(settings, "jwt_key_id", "rsa-key-v1"),
        patch.object(settings, "jwt_private_key_pem", old_priv),
        patch.object(settings, "jwt_public_key_pem", old_pub),
    ):
        old_token = create_access_token(user_id="user-rot-1", email="rot@example.com")
        header = jwt.get_unverified_header(old_token)
        assert header["alg"] == "RS256"
        assert header["kid"] == "rsa-key-v1"

    # 2. Rotate active key to new RS256 key while publishing old_pub in JWKS
    rotated = json.dumps(
        [{"kid": "rsa-key-v1", "alg": "RS256", "public_key_pem": old_pub}]
    )
    with (
        patch.object(settings, "jwt_signing_algorithm", "RS256"),
        patch.object(settings, "jwt_key_id", "rsa-key-v2"),
        patch.object(settings, "jwt_private_key_pem", new_priv),
        patch.object(settings, "jwt_public_key_pem", new_pub),
        patch.object(settings, "jwt_additional_public_keys_json", rotated),
    ):
        new_token = create_access_token(user_id="user-rot-1", email="rot@example.com")
        assert decode_access_token(old_token)["sub"] == "user-rot-1"
        assert decode_access_token(new_token)["sub"] == "user-rot-1"

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            jwks_resp = await client.get("/.well-known/jwks.json")
            assert jwks_resp.status_code == 200
            keys = jwks_resp.json()["keys"]
            kids = {k["kid"]: k for k in keys}
            assert set(kids.keys()) == {"rsa-key-v2", "rsa-key-v1"}
            for k in keys:
                assert k["use"] == "sig"
                assert "d" not in k
                assert "p" not in k

    # 3. ES256 signing & verification
    with (
        patch.object(settings, "jwt_signing_algorithm", "ES256"),
        patch.object(settings, "jwt_key_id", "ec-key-v1"),
        patch.object(settings, "jwt_private_key_pem", ec_priv),
        patch.object(settings, "jwt_public_key_pem", ec_pub),
    ):
        ec_token = create_access_token(user_id="user-ec-1", email="ec@example.com")
        assert jwt.get_unverified_header(ec_token)["alg"] == "ES256"
        decoded_ec = decode_access_token(ec_token)
        assert decoded_ec is not None and decoded_ec["sub"] == "user-ec-1"

    # 4. Transitional HS256 verification and rejection when disabled
    now = datetime.now(timezone.utc)
    hs_token = jwt.encode(
        {
            "sub": "legacy-user",
            "email": "legacy@example.com",
            "type": "access",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=10)).timestamp()),
        },
        settings.jwt_secret_key,
        algorithm="HS256",
    )
    assert decode_access_token(hs_token)["sub"] == "legacy-user"
    with patch.object(settings, "jwt_accept_legacy_hs256", False):
        assert decode_access_token(hs_token) is None

    # 5. Unsigned 'none' tokens are always rejected
    none_token = jwt.encode(
        {
            "sub": "attacker",
            "type": "access",
            "exp": int((now + timedelta(minutes=10)).timestamp()),
        },
        None,
        algorithm="none",
    )
    assert decode_access_token(none_token) is None


@pytest.mark.asyncio
async def test_auth_register_writes_display_name_and_outbox_without_profile_row_when_deferred(
    isolated_db: AsyncSession,
):
    db_session = isolated_db
    async def override_db():
        yield db_session

    app.dependency_overrides[get_db] = override_db
    try:
        with patch.object(settings, "outbox_inline_dispatch", False):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.post(
                    "/api/v1/auth/register",
                    json={
                        "fullName": "Kavya Menon",
                        "email": "kavya_phase2@example.com",
                        "mobile": "+919000011111",
                        "password": "Password123!",
                    },
                )
                assert resp.status_code == 201, resp.text
                data = resp.json()
                user_id = data["user"]["id"]
                assert data["user"]["fullName"] == "Kavya Menon"
                access_token = data["accessToken"]

                # Auth DB stores display_name and PENDING outbox event; Learning profile not created synchronously
                user = await db_session.scalar(select(User).where(User.id == user_id))
                assert user is not None and user.display_name == "Kavya Menon"
                prof = await db_session.scalar(
                    select(UserProfile).where(UserProfile.user_id == user_id)
                )
                assert prof is None

                outbox = await db_session.scalar(
                    select(OutboxEvent).where(
                        OutboxEvent.aggregate_id == user_id,
                        OutboxEvent.event_type == "IDENTITY_USER_CREATED",
                    )
                )
                assert outbox is not None
                assert outbox.status == "PENDING"
                assert outbox.payload_json["payload"]["display_name"] == "Kavya Menon"

                # /api/v1/auth/me works identity-only even when profile does not exist yet
                me_resp = await client.get(
                    "/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {access_token}"},
                )
                assert me_resp.status_code == 200
                me_json = me_resp.json()
                assert me_json == {
                    "id": user_id,
                    "email": "kavya_phase2@example.com",
                    "mobile": "+919000011111",
                    "fullName": "Kavya Menon",
                    "isActive": True,
                }
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_auth_disable_and_delete_emit_outbox_events(isolated_db: AsyncSession):
    db_session = isolated_db
    with patch.object(settings, "outbox_inline_dispatch", False):
        svc = AuthService(db_session)
        from app.schemas.auth import RegisterRequest

        reg1 = await svc.register(
            RegisterRequest(
                fullName="Disable User",
                email="disable_target@example.com",
                password="Password123!",
            )
        )
        uid1 = reg1.user.id
        assert await svc.disable_user(uid1, reason="policy_violation") is True
        dis_event = await db_session.scalar(
            select(OutboxEvent).where(
                OutboxEvent.aggregate_id == uid1,
                OutboxEvent.event_type == "IDENTITY_USER_DISABLED",
            )
        )
        assert dis_event is not None
        assert dis_event.payload_json["payload"]["reason"] == "policy_violation"

        reg2 = await svc.register(
            RegisterRequest(
                fullName="Delete User",
                email="delete_target@example.com",
                password="Password123!",
            )
        )
        uid2 = reg2.user.id
        assert await svc.delete_user(uid2) is True
        del_event = await db_session.scalar(
            select(OutboxEvent).where(
                OutboxEvent.aggregate_id == uid2,
                OutboxEvent.event_type == "IDENTITY_USER_DELETED",
            )
        )
        assert del_event is not None
        assert await db_session.scalar(select(User).where(User.id == uid2)) is None


@pytest.mark.asyncio
async def test_non_development_rejects_ephemeral_jwt_keys_and_fails_closed():
    # 1. Settings constructor fails closed in non-development without asymmetric keys
    with pytest.raises(ValueError, match="JWT_PRIVATE_KEY_PEM"):
        Settings(
            environment="production",
            database_url="sqlite+aiosqlite:///:memory:",
            jwt_secret_key="prod-secret-key-at-least-32-bytes-long-value",
        )

    # Verify-only service succeeds in non-development with JWKS URL or public key
    verify_only_cfg = Settings(
        environment="production",
        service_domain="learning",
        database_url="sqlite+aiosqlite:///:memory:",
        jwt_secret_key="prod-secret-key-at-least-32-bytes-long-value",
        jwt_jwks_url="https://auth.internal/.well-known/jwks.json",
    )
    assert verify_only_cfg.jwt_jwks_url == "https://auth.internal/.well-known/jwks.json"

    # 2. Runtime helpers never generate _EPHEMERAL_DEV_KEYS outside development
    with (
        patch.object(settings, "environment", "production"),
        patch.object(settings, "jwt_signing_algorithm", "RS256"),
        patch.object(settings, "jwt_private_key_pem", None),
        patch.object(settings, "jwt_public_key_pem", None),
        patch.object(settings, "jwt_additional_public_keys_json", None),
        patch.object(settings, "jwt_jwks_url", None),
    ):
        with pytest.raises(RuntimeError, match="JWT_PRIVATE_KEY_PEM"):
            validate_jwt_configuration(require_signing_key=True)
        with pytest.raises(RuntimeError, match="JWT_JWKS_URL"):
            validate_jwt_configuration(require_signing_key=False)
        with pytest.raises(RuntimeError, match="JWT_PRIVATE_KEY_PEM"):
            create_access_token(user_id="prod-user", email="prod@example.com")
        assert get_jwks_document() == {"keys": []}
