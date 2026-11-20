"""
app/auth.py
-----------
Demo authentication.

Credentials come from DEMO_USER / DEMO_PASSWORD (default Admin / Admin) so
the demo works out of the box. This is deliberately simple and it is NOT
production auth:

  * a single shared account, no user store, no password rotation
  * credentials in an environment file rather than a secrets manager
  * no MFA, no lockout, no audit trail of who did what

That is acceptable for a sales demo running on synthetic data. Before any
real client inventory passes through this system, replace it with Cognito
or your existing identity provider. The README says the same thing, and it
is worth saying twice.
"""

from __future__ import annotations

import hmac
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt

from core.config import settings

logger = logging.getLogger(__name__)

bearer = HTTPBearer(auto_error=False)

_INSECURE_DEFAULTS = {"Admin", "admin", "password", "changeme"}


def warn_if_default_credentials() -> None:
    if settings.demo_password in _INSECURE_DEFAULTS:
        logger.warning(
            "Demo credentials are at their default value (%s / %s). "
            "Do not expose this deployment publicly or feed it real client data.",
            settings.demo_user, settings.demo_password,
        )
    if "change-me" in settings.jwt_secret:
        logger.warning(
            "JWT_SECRET is still the shipped default. Set a long random value "
            "before deploying anywhere reachable."
        )


def verify_credentials(username: str, password: str) -> bool:
    """Constant-time comparison to avoid leaking length via timing."""
    u = hmac.compare_digest(username.strip(), settings.demo_user)
    p = hmac.compare_digest(password, settings.demo_password)
    return u and p


def create_token(username: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": username,
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_expiry_minutes),
        "iss": "gsaralcloud-mra",
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_token(token: str) -> dict:
    return jwt.decode(
        token, settings.jwt_secret,
        algorithms=[settings.jwt_algorithm],
        issuer="gsaralcloud-mra",
    )


async def current_user(
    request: Request,
    creds: Optional[HTTPAuthorizationCredentials] = Depends(bearer),
) -> str:
    """Accepts a bearer header or the gsc_token cookie the UI sets."""
    token = creds.credentials if creds else request.cookies.get("gsc_token")
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        payload = decode_token(token)
    except JWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid or expired session: {exc}",
            headers={"WWW-Authenticate": "Bearer"},
        )
    sub = payload.get("sub")
    if not sub:
        raise HTTPException(status_code=401, detail="Malformed token")
    return sub
