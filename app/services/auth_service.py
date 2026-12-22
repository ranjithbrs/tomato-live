from fastapi import status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.security import create_access_token, hash_password, verify_password
from app.models.user import User, UserRole
from app.repositories.user_repository import create_user, get_user_by_email
from app.schemas.auth import LoginRequest, RegisterRequest


def register_user(db: Session, payload: RegisterRequest) -> User:
    """Create a new user account after validating role and email uniqueness."""
    if payload.role == UserRole.ADMIN:
        raise AppError(
            status_code=status.HTTP_403_FORBIDDEN,
            code="ROLE_NOT_ALLOWED",
            message="Admin accounts cannot be self-registered.",
        )

    normalized_email = payload.email.lower().strip()
    if get_user_by_email(db, normalized_email) is not None:
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="EMAIL_ALREADY_EXISTS",
            message="An account with this email already exists.",
        )

    user = User(
        email=normalized_email,
        full_name=payload.full_name,
        password_hash=hash_password(payload.password),
        role=payload.role,
    )

    try:
        return create_user(db, user)
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="EMAIL_ALREADY_EXISTS",
            message="An account with this email already exists.",
        ) from exc


def authenticate_user(db: Session, payload: LoginRequest) -> tuple[str, User]:
    """Validate user credentials and issue a signed JWT access token."""
    normalized_email = payload.email.lower().strip()
    user = get_user_by_email(db, normalized_email)

    if user is None or not verify_password(payload.password, user.password_hash):
        raise AppError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="INVALID_CREDENTIALS",
            message="Invalid email or password.",
        )

    if not user.is_active:
        raise AppError(
            status_code=status.HTTP_403_FORBIDDEN,
            code="ACCOUNT_INACTIVE",
            message="This user account is inactive.",
        )

    token = create_access_token(subject=str(user.id), role=user.role.value)
    return token, user
