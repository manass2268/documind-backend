from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
import hashlib
import os
import secrets
import time
from typing import Optional

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, HTTPException, Request, Response
import pyotp
from sqlalchemy.orm import Session

from core.database import get_db
from core import models

ph = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4)

SESSION_COOKIE_NAME = "dm_sa_session"
CSRF_HEADER_NAME = "X-CSRF-Token"
SESSION_TTL_HOURS = int(os.getenv("SUPER_ADMIN_SESSION_HOURS", "8"))


_rate_buckets: dict[str, deque] = defaultdict(deque)


def check_rate_limit(
    key: str, max_requests: int = 10, window_seconds: int = 60
) -> None:
    now = time.time()
    bucket = _rate_buckets[key]
    while bucket and bucket[0] <= now - window_seconds:
        bucket.popleft()
    if len(bucket) >= max_requests:
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Please wait before retrying.",
        )
    bucket.append(now)


def hash_password(plain_password: str) -> str:
    return ph.hash(plain_password)


def verify_password(password_hash: str, plain_password: str) -> bool:
    try:
        return ph.verify(password_hash, plain_password)
    except VerifyMismatchError:
        return False


def verify_totp(secret: str, code: str) -> bool:
    clean_code = "".join(ch for ch in code if ch.isdigit())
    if len(clean_code) != 6:
        return False
    totp = pyotp.TOTP(secret)
    return totp.verify(clean_code, valid_window=1)


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def record_audit_log(
    db: Session,
    *,
    action: str,
    resource_type: str,
    status: str = "success",
    actor: Optional[models.User] = None,
    actor_email: Optional[str] = None,
    college_id: Optional[int] = None,
    resource_id: Optional[str] = None,
    ip_address: Optional[str] = None,
    details: Optional[str] = None,
) -> None:
    entry = models.AuditLog(
        actor_user_id=actor.id if actor else None,
        actor_email=actor.email if actor else actor_email,
        actor_role=actor.role if actor else None,
        college_id=college_id,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id) if resource_id is not None else None,
        status=status,
        ip_address=ip_address,
        details=details[:1000] if details else None,
    )
    db.add(entry)
    db.commit()


def create_super_admin_session(
    db: Session,
    response: Response,
    request: Request,
    user: models.User,
) -> tuple[str, str]:
    raw_token = secrets.token_urlsafe(48)
    csrf_token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=SESSION_TTL_HOURS)

    session_row = models.SuperAdminSession(
        session_token_hash=_hash_token(raw_token),
        csrf_token=csrf_token,
        user_id=user.id,
        ip_address=request.client.host if request.client else None,
        user_agent=(request.headers.get("user-agent") or "")[:300],
        expires_at=expires_at,
    )
    db.add(session_row)
    db.commit()

    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto") == "https"
    )

    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        secure=is_https,
        samesite="none" if is_https else "lax",
        max_age=SESSION_TTL_HOURS * 3600,
        path="/",
    )
    return raw_token, csrf_token


def require_super_admin(
    request: Request,
    db: Session = Depends(get_db),
) -> models.User:
    ip = request.client.host if request.client else "unknown"
    check_rate_limit(f"sa_api:{ip}", max_requests=120, window_seconds=60)

    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    if not raw_token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            raw_token = auth_header[7:].strip()

    if not raw_token:
        raise HTTPException(
            status_code=401, detail="Super Admin authentication required."
        )

    token_hash = _hash_token(raw_token)
    session_row = (
        db.query(models.SuperAdminSession)
        .filter(
            models.SuperAdminSession.session_token_hash == token_hash,
            models.SuperAdminSession.revoked_at.is_(None),
        )
        .first()
    )

    now = datetime.now(timezone.utc)
    if not session_row or session_row.expires_at <= now:
        raise HTTPException(status_code=401, detail="Session expired or revoked.")

    # Enforce CSRF token on all state-changing HTTP methods
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        header_csrf = request.headers.get(CSRF_HEADER_NAME, "")
        if not header_csrf or not secrets.compare_digest(
            header_csrf, session_row.csrf_token
        ):
            raise HTTPException(
                status_code=403, detail="Invalid or missing CSRF token."
            )

    user = db.query(models.User).filter(models.User.id == session_row.user_id).first()
    if not user or not user.is_active or user.role != "super_admin":
        raise HTTPException(status_code=403, detail="SUPER_ADMIN privileges required.")

    request.state.sa_session = session_row
    return user
