from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError

from app.core.config import settings

ALGORITHM = "HS256"
hasher = PasswordHasher()  # Argon2id with a random salt


def hash_password(password: str) -> str:
    return hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return hasher.verify(password_hash, password)
    except (Argon2Error, InvalidHashError):
        return False


def create_access_token(user_id: int, token_version: int) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "ver": token_version,
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_expire_minutes),
    }
    key = settings.jwt_secret_key.get_secret_value()
    return jwt.encode(payload, key, algorithm=ALGORITHM)


def decode_access_token(token: str) -> dict:
    # Checks the signature and expiry; raises jwt.InvalidTokenError
    return jwt.decode(
        token,
        settings.jwt_secret_key.get_secret_value(),
        algorithms=[ALGORITHM],
        options={"require": ["sub", "ver", "exp"]},
    )