from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import User


def new_token() -> str:
    return secrets.token_urlsafe(24)


def hash_token(token: str) -> str:
    """SHA-256 hex. Tokens are 192 random bits, so a fast hash is enough: there is nothing to brute-force and no
    password to stretch. A leaked database cannot be turned back into working sign-in links."""
    return hashlib.sha256(token.encode()).hexdigest()


def get_by_token(session: Session, token: str) -> Optional[User]:
    if not token:
        return None
    digest = hash_token(token)
    user = session.scalar(select(User).where(User.token_hash == digest))
    return user if user is not None and hmac.compare_digest(user.token_hash, digest) else None


def rotate_token(session: Session, user: User) -> str:
    """Issue a new sign-in token. The old one stops working. This is the only way to see a token again."""
    token = new_token()
    user.token_hash = hash_token(token)
    user.token = token
    session.flush()
    return token


def get_by_telegram(session: Session, telegram_id: int) -> Optional[User]:
    return session.scalar(select(User).where(User.telegram_id == telegram_id))


def create_user(session: Session, telegram_id: Optional[int], name: str) -> User:
    token = new_token()
    user = User(telegram_id=telegram_id, name=name or "", token_hash=hash_token(token), interests={})
    user.token = token  # plaintext lives only on this instance
    session.add(user)
    session.flush()
    return user


def bump_interest(user: User, category: str, amount: float = 0.1) -> None:
    """Saving things in a category slowly raises that interest (cap 1.0)."""
    interests = dict(user.interests or {})
    interests[category] = round(min(interests.get(category, 0.0) + amount, 1.0), 3)
    user.interests = interests  # reassign so SQLAlchemy sees the change


def set_location(user: User, lat: float, lon: float) -> None:
    user.last_lat, user.last_lon = lat, lon
