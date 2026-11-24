from datetime import datetime, timedelta, timezone
import hmac
import secrets

import jwt
from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.security import OAuth2PasswordBearer
from pwdlib import PasswordHash
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import get_db
from app.models import Role, User

password_hash = PasswordHash.recommended()
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login", auto_error=False)
SESSION_COOKIE = "sf_session"
CSRF_COOKIE = "sf_csrf"
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(password: str, encoded: str) -> bool:
    try:
        return password_hash.verify(password, encoded)
    except Exception:
        return False


def create_access_token(user: User) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {"sub": user.id, "role": user.role.value, "iat": now, "exp": now + timedelta(minutes=settings.access_token_expire_minutes)},
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )


def csrf_token() -> str:
    return secrets.token_urlsafe(32)


def csrf_cookie_options(request: Request | None = None) -> dict:
    settings = get_settings()
    secure = settings.app_env.casefold() not in {"development", "test"}
    if request is not None:
        origin = request.headers.get("origin", "").casefold()
        # Render's sibling *.onrender.com services are cross-site because
        # onrender.com is a public suffix. HTTPS browser requests need None;
        # Secure is mandatory for browsers to accept that cookie policy.
        secure = secure or request.url.scheme == "https" or origin.startswith("https://")
    return {"secure": secure, "samesite": "none" if secure else "lax", "path": "/",
            "max_age": settings.access_token_expire_minutes * 60}


def issue_session(request: Request, response: Response, user: User) -> None:
    settings = get_settings()
    response.set_cookie(SESSION_COOKIE, create_access_token(user), httponly=True,
                        **{**csrf_cookie_options(request), "max_age": settings.access_token_expire_minutes * 60})


def clear_session(request: Request, response: Response) -> None:
    options = csrf_cookie_options(request)
    response.delete_cookie(SESSION_COOKIE, path="/", secure=options["secure"], samesite=options["samesite"], httponly=True)
    response.delete_cookie(CSRF_COOKIE, path="/", secure=options["secure"], samesite=options["samesite"])


def require_csrf(request: Request) -> str:
    cookie = request.cookies.get(CSRF_COOKIE, "")
    header = request.headers.get("X-CSRF-Token", "")
    if not cookie or not header or not hmac.compare_digest(cookie, header):
        raise HTTPException(status_code=403, detail="CSRF validation failed")
    return cookie


def get_current_user(request: Request, token: str | None = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> User:
    unauthorized = HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired access token", headers={"WWW-Authenticate": "Bearer"})
    session_token = request.cookies.get(SESSION_COOKIE)
    token = session_token or token
    if not token:
        raise unauthorized
    try:
        payload = jwt.decode(token, get_settings().jwt_secret_key, algorithms=[get_settings().jwt_algorithm])
        user_id = payload.get("sub")
        if not user_id:
            raise unauthorized
    except jwt.PyJWTError:
        raise unauthorized
    user = db.get(User, user_id)
    if user is None:
        raise unauthorized
    if session_token and request.method in UNSAFE_METHODS:
        require_csrf(request)
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != Role.admin:
        raise HTTPException(status_code=403, detail="Administrator access required")
    return user
