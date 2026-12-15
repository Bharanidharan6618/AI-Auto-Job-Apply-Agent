from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import hash_password, verify_password
from app.models import User
from app.schemas.auth import UserRegister

# Used for unknown emails so both failures take similar time
DUMMY_HASH = hash_password("dummy-password")


class EmailAlreadyRegistered(Exception):
    pass


def register_user(db: Session, data: UserRegister) -> User:
    user = User(
        email=data.email.lower(),
        full_name=data.full_name,
        password_hash=hash_password(data.password),
    )
    db.add(user)
    try:
        db.commit()  # the unique email constraint blocks duplicates
    except IntegrityError:
        db.rollback()
        raise EmailAlreadyRegistered
    return user


def authenticate_user(db: Session, email: str, password: str) -> User | None:
    user = db.scalar(select(User).where(User.email == email.lower()))
    if user is None:
        verify_password(password, DUMMY_HASH)
        return None
    if not verify_password(password, user.password_hash) or not user.is_active:
        return None
    return user


def revoke_tokens(db: Session, user: User) -> None:
    user.token_version += 1
    db.commit()