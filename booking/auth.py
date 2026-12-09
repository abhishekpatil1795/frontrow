import hashlib
import hmac
import secrets
import time
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer

from booking.config import secret

JWT_SECRET = secret("JWT_SECRET")
bearer = OAuth2PasswordBearer(tokenUrl="/auth/login")


def password_hash(password, salt=None):
    salt = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)
    return salt.hex() + ":" + digest.hex()


DUMMY_PASSWORD_HASH = password_hash("unused-dummy-password", bytes(16))


def verify_password(password, stored):
    valid_hash = isinstance(stored, str) and len(stored) == len(DUMMY_PASSWORD_HASH)
    candidate = stored if valid_hash else DUMMY_PASSWORD_HASH
    salt = bytes.fromhex(candidate.split(":")[0])
    matches = hmac.compare_digest(password_hash(password, salt), candidate)
    return valid_hash and matches


def token(user_id, admin):
    return jwt.encode(
        {"sub": str(user_id), "admin": admin, "exp": int(time.time()) + 3600,
         "aud": "ticket-booking"}, JWT_SECRET, algorithm="HS256"
    )


def identity(encoded: Annotated[str, Depends(bearer)]):
    try:
        claims = jwt.decode(encoded, JWT_SECRET, algorithms=["HS256"], audience="ticket-booking",
                            options={"require": ["sub", "exp", "aud", "admin"]})
        return {"id": int(claims["sub"]), "admin": claims["admin"] is True}
    except (jwt.InvalidTokenError, ValueError):
        raise HTTPException(401, "Invalid or expired token") from None


def admin_only(user: Annotated[dict, Depends(identity)]):
    if not user["admin"]:
        raise HTTPException(403, "Admin required")
    return user
