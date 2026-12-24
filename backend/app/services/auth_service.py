"""Authentication service business logic"""

import logging
import uuid
from datetime import datetime, timezone

logger = logging.getLogger(__name__)
from typing import Optional
from fastapi import status
from sqlalchemy import select, or_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts.events import (
    DomainEventEnvelope,
    EventType,
    IdentityUserCreatedPayload,
    IdentityUserDeletedPayload,
    IdentityUserDisabledPayload,
)
from app.core.config import settings
from app.core.errors import (
    AuthException,
    INVALID_CREDENTIALS,
    ACCOUNT_EXISTS,
    ACCOUNT_DISABLED,
    INVALID_TOKEN,
    TOKEN_EXPIRED,
    SESSION_REVOKED,
    PASSWORD_RESET_INVALID,
)
from app.core.outbox import dispatch_after_commit, enqueue_outbox_event
from app.core.security import (
    get_password_hash,
    verify_password,
    create_access_token,
    create_refresh_token,
    create_reset_token,
    hash_token,
)
from app.middleware.correlation import correlation_id_var
from app.models.user import User, RefreshToken, PasswordResetToken
from app.schemas.auth import (
    RegisterRequest,
    LoginRequest,
    AuthTokensResponse,
    UserSummary,
    UserMeResponse,
)

from app.services.password_reset_delivery import (
    PasswordResetDeliveryService,
    default_delivery_service,
)


class AuthService:
    def __init__(
        self,
        db: AsyncSession,
        delivery_service: PasswordResetDeliveryService = default_delivery_service,
    ):
        self.db = db
        self.delivery_service = delivery_service

    @staticmethod
    def _resolve_display_name(user: User) -> str:
        return (getattr(user, "display_name", None) or "").strip() or user.email.split("@")[0]

    async def register(self, data: RegisterRequest) -> AuthTokensResponse:
        """Register a new user and emit IDENTITY_USER_CREATED into the transactional outbox."""
        email = data.email.strip().lower()
        mobile = data.mobile.strip() if data.mobile else None
        display_name = data.full_name.strip()

        # Check existing email
        existing_email = await self.db.scalar(
            select(User).where(User.email == email)
        )
        if existing_email:
            raise AuthException(
                status_code=status.HTTP_409_CONFLICT,
                code=ACCOUNT_EXISTS,
                message="An account with this email already exists",
            )

        # Check existing mobile if provided
        if mobile:
            existing_mobile = await self.db.scalar(
                select(User).where(User.mobile == mobile)
            )
            if existing_mobile:
                raise AuthException(
                    status_code=status.HTTP_409_CONFLICT,
                    code=ACCOUNT_EXISTS,
                    message="An account with this mobile number already exists",
                )

        hashed_password = get_password_hash(data.password)
        new_user = User(
            email=email,
            mobile=mobile,
            display_name=display_name,
            hashed_password=hashed_password,
            is_active=True,
            is_verified=False,
        )
        self.db.add(new_user)
        await self.db.flush()

        # Issue access & refresh tokens with a new session family
        access_token = create_access_token(user_id=new_user.id, email=email)
        session_family_id = str(uuid.uuid4())
        raw_refresh, token_hash_val, expires_at, session_family_id = create_refresh_token(
            user_id=new_user.id, session_family_id=session_family_id
        )

        refresh_entry = RefreshToken(
            user_id=new_user.id,
            token_hash=token_hash_val,
            session_family_id=session_family_id,
            expires_at=expires_at,
            revoked=False,
        )
        self.db.add(refresh_entry)

        cid = correlation_id_var.get() or str(uuid.uuid4())
        envelope = DomainEventEnvelope(
            event_type=EventType.IDENTITY_USER_CREATED,
            schema_version=1,
            aggregate_id=new_user.id,
            correlation_id=cid,
            idempotency_key=f"identity-created:{new_user.id}",
            payload=IdentityUserCreatedPayload(
                user_id=new_user.id,
                email=email,
                mobile=mobile,
                display_name=display_name,
            ),
        )
        outbox_row = await enqueue_outbox_event(self.db, envelope)
        await self.db.commit()
        await dispatch_after_commit(self.db, [outbox_row], monolith_db=self.db)

        logger.info(f"User registered: id={new_user.id} email={email}")

        return AuthTokensResponse(
            accessToken=access_token,
            refreshToken=raw_refresh,
            tokenType="Bearer",
            expiresIn=settings.access_token_expire_minutes * 60,
            user=UserSummary(
                id=new_user.id,
                email=new_user.email,
                mobile=new_user.mobile,
                fullName=self._resolve_display_name(new_user),
            ),
        )

    async def login(self, data: LoginRequest) -> AuthTokensResponse:
        """Authenticate user by email or mobile and issue tokens."""
        contact = data.contact.strip()
        contact_lower = contact.lower()

        stmt = select(User).where(
            or_(User.email == contact_lower, User.mobile == contact)
        )
        user = await self.db.scalar(stmt)

        if not user or not verify_password(data.password, user.hashed_password):
            raise AuthException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                code=INVALID_CREDENTIALS,
                message="Invalid email/mobile or password",
            )

        if not user.is_active:
            raise AuthException(
                status_code=status.HTTP_403_FORBIDDEN,
                code=ACCOUNT_DISABLED,
                message="User account is inactive",
            )

        full_name = self._resolve_display_name(user)

        access_token = create_access_token(user_id=user.id, email=user.email)
        session_family_id = str(uuid.uuid4())
        raw_refresh, token_hash_val, expires_at, session_family_id = create_refresh_token(
            user_id=user.id, session_family_id=session_family_id
        )

        refresh_entry = RefreshToken(
            user_id=user.id,
            token_hash=token_hash_val,
            session_family_id=session_family_id,
            expires_at=expires_at,
            revoked=False,
        )
        self.db.add(refresh_entry)
        await self.db.commit()

        logger.info(f"User logged in: id={user.id}")

        return AuthTokensResponse(
            accessToken=access_token,
            refreshToken=raw_refresh,
            tokenType="Bearer",
            expiresIn=settings.access_token_expire_minutes * 60,
            user=UserSummary(
                id=user.id,
                email=user.email,
                mobile=user.mobile,
                fullName=full_name,
            ),
        )

    async def refresh_tokens(self, raw_refresh_token: str) -> AuthTokensResponse:
        """Validate refresh token and issue new token pair (refresh token rotation)."""
        hashed = hash_token(raw_refresh_token)
        now = datetime.now(timezone.utc)

        # Look up by hash regardless of revoked status (to detect reuse)
        token_entry = await self.db.scalar(
            select(RefreshToken).where(RefreshToken.token_hash == hashed)
        )

        if not token_entry:
            raise AuthException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                code=INVALID_TOKEN,
                message="Invalid or expired refresh token",
            )

        # Token reuse detection: token was already revoked
        if token_entry.revoked:
            logger.warning(
                f"token_reuse_detected: user_id={token_entry.user_id} "
                f"session_family_id={token_entry.session_family_id}"
            )
            # Revoke ALL tokens in this session family
            await self.db.execute(
                update(RefreshToken)
                .where(
                    RefreshToken.session_family_id == token_entry.session_family_id,
                    RefreshToken.revoked.is_(False),
                )
                .values(revoked=True)
            )
            await self.db.commit()
            raise AuthException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                code=SESSION_REVOKED,
                message="Session revoked due to token reuse detected",
            )

        # Check expiry
        if token_entry.expires_at.replace(tzinfo=timezone.utc) <= now:
            raise AuthException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                code=TOKEN_EXPIRED,
                message="Refresh token has expired",
            )

        user = await self.db.scalar(
            select(User).where(User.id == token_entry.user_id)
        )
        if not user or not user.is_active:
            raise AuthException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                code=ACCOUNT_DISABLED,
                message="User account not found or disabled",
            )

        # Revoke old token
        token_entry.revoked = True

        # Issue new token pair inheriting the same session family
        access_token = create_access_token(user_id=user.id, email=user.email)
        raw_refresh, new_token_hash, new_expires, _ = create_refresh_token(
            user_id=user.id, session_family_id=token_entry.session_family_id
        )

        new_entry = RefreshToken(
            user_id=user.id,
            token_hash=new_token_hash,
            session_family_id=token_entry.session_family_id,
            expires_at=new_expires,
            revoked=False,
        )
        self.db.add(new_entry)
        await self.db.commit()

        full_name = self._resolve_display_name(user)

        return AuthTokensResponse(
            accessToken=access_token,
            refreshToken=raw_refresh,
            tokenType="Bearer",
            expiresIn=settings.access_token_expire_minutes * 60,
            user=UserSummary(
                id=user.id,
                email=user.email,
                mobile=user.mobile,
                fullName=full_name,
            ),
        )

    async def logout(self, user_id: str, refresh_token: str | None = None) -> None:
        """
        Revoke refresh tokens for the user.
        - If refresh_token is provided: revoke only that specific token (current-session logout).
        - If not provided: revoke ALL tokens for the user (all-sessions logout).
        """
        if refresh_token:
            hashed = hash_token(refresh_token)
            await self.db.execute(
                update(RefreshToken)
                .where(
                    RefreshToken.user_id == user_id,
                    RefreshToken.token_hash == hashed,
                    RefreshToken.revoked.is_(False),
                )
                .values(revoked=True)
            )
            logger.info(f"User logged out (single session): user_id={user_id}")
        else:
            await self.db.execute(
                update(RefreshToken)
                .where(
                    RefreshToken.user_id == user_id,
                    RefreshToken.revoked.is_(False),
                )
                .values(revoked=True)
            )
            logger.info(f"User logged out (all sessions): user_id={user_id}")
        await self.db.commit()

    async def forgot_password(self, contact: str) -> tuple[str, Optional[str]]:
        """
        Initiate password reset.
        Returns: (generic_message, dev_reset_token)
        """
        contact_clean = contact.strip()
        stmt = select(User).where(
            or_(User.email == contact_clean.lower(), User.mobile == contact_clean)
        )
        user = await self.db.scalar(stmt)

        dev_token: Optional[str] = None
        if user:
            raw_token, token_hash_val, expires_at = create_reset_token(user.id)
            reset_entry = PasswordResetToken(
                user_id=user.id,
                token_hash=token_hash_val,
                expires_at=expires_at,
                used=False,
            )
            self.db.add(reset_entry)
            await self.db.commit()

            logger.info(f"Password reset token generated for user_id={user.id}")
            await self.delivery_service.deliver(user, raw_token)
            dev_token = self.delivery_service.get_dev_token(raw_token)

        return (
            "If an account exists with these details, password reset instructions will be sent.",
            dev_token,
        )

    async def reset_password(self, token_str: str, new_password: str) -> None:
        """Reset password with a valid reset token."""
        hashed = hash_token(token_str)
        now = datetime.now(timezone.utc)

        stmt = select(PasswordResetToken).where(
            PasswordResetToken.token_hash == hashed,
            PasswordResetToken.used.is_(False),
            PasswordResetToken.expires_at > now,
        )
        reset_entry = await self.db.scalar(stmt)

        if not reset_entry:
            raise AuthException(
                status_code=status.HTTP_400_BAD_REQUEST,
                code=PASSWORD_RESET_INVALID,
                message="Invalid or expired password reset token",
            )

        user = await self.db.scalar(
            select(User).where(User.id == reset_entry.user_id)
        )
        if not user:
            raise AuthException(
                status_code=status.HTTP_400_BAD_REQUEST,
                code=PASSWORD_RESET_INVALID,
                message="User account not found",
            )

        user.hashed_password = get_password_hash(new_password)
        reset_entry.used = True

        # Invalidate all refresh tokens for safety after password change
        await self.db.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user.id, RefreshToken.revoked.is_(False))
            .values(revoked=True)
        )

        await self.db.commit()
        logger.info(f"Password reset successful for user_id={user.id}")

    async def get_me(self, user: User) -> UserMeResponse:
        """Get identity details for the authenticated user (no profile DB lookup)."""
        return UserMeResponse(
            id=user.id,
            email=user.email,
            mobile=user.mobile,
            fullName=self._resolve_display_name(user),
            isActive=user.is_active,
        )

    async def disable_user(self, user_id: str, reason: Optional[str] = None) -> bool:
        """Disable an account, revoke all sessions, and emit IDENTITY_USER_DISABLED."""
        user = await self.db.scalar(select(User).where(User.id == user_id))
        if not user:
            return False

        user.is_active = False
        await self.db.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked.is_(False))
            .values(revoked=True)
        )
        cid = correlation_id_var.get() or str(uuid.uuid4())
        envelope = DomainEventEnvelope(
            event_type=EventType.IDENTITY_USER_DISABLED,
            schema_version=1,
            aggregate_id=user_id,
            correlation_id=cid,
            idempotency_key=f"identity-disabled:{user_id}:{uuid.uuid4().hex}",
            payload=IdentityUserDisabledPayload(user_id=user_id, reason=reason),
        )
        outbox_row = await enqueue_outbox_event(self.db, envelope)
        await self.db.commit()
        await dispatch_after_commit(self.db, [outbox_row], monolith_db=self.db)
        logger.info("User disabled: user_id=%s", user_id)
        return True

    async def delete_user(self, user_id: str) -> bool:
        """Delete an account and emit IDENTITY_USER_DELETED for downstream domain cleanup."""
        user = await self.db.scalar(select(User).where(User.id == user_id))
        if not user:
            return False

        await self.db.delete(user)
        cid = correlation_id_var.get() or str(uuid.uuid4())
        envelope = DomainEventEnvelope(
            event_type=EventType.IDENTITY_USER_DELETED,
            schema_version=1,
            aggregate_id=user_id,
            correlation_id=cid,
            idempotency_key=f"identity-deleted:{user_id}",
            payload=IdentityUserDeletedPayload(user_id=user_id),
        )
        outbox_row = await enqueue_outbox_event(self.db, envelope)
        await self.db.commit()
        await dispatch_after_commit(self.db, [outbox_row], monolith_db=self.db)
        logger.info("User deleted: user_id=%s", user_id)
        return True
