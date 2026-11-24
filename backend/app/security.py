"""Small process-local limits for public form and authentication endpoints."""
from collections import defaultdict
from threading import Lock
import time

from fastapi import HTTPException, Request

from app.core.config import get_settings


class InMemoryRateLimiter:
    """Fixed-window limiter. Use edge limits as well when running multiple workers."""

    def __init__(self) -> None:
        self._hits: dict[tuple[str, str, int], int] = defaultdict(int)
        self._lock = Lock()

    def check(self, path: str, client: str, limit: int, window_seconds: int) -> int | None:
        now = int(time.time())
        window = now // window_seconds
        key = (path, client, window)
        with self._lock:
            self._hits[key] += 1
            count = self._hits[key]
            if len(self._hits) > 4096:
                active = {
                    item: hits for item, hits in self._hits.items()
                    if item[2] >= window - 1
                }
                if len(active) > 4096:
                    active = dict(list(active.items())[-4096:])
                self._hits = defaultdict(int, active)
        if count <= limit:
            return None
        return max(1, (window + 1) * window_seconds - now)

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()


def public_route_limit(endpoint: str):
    def enforce(request: Request) -> None:
        settings = get_settings()
        limit, window = {
            "login": (settings.login_rate_limit, settings.login_rate_window_seconds),
            "registration": (settings.registration_rate_limit, settings.registration_rate_window_seconds),
            "contact": (settings.contact_rate_limit, settings.contact_rate_window_seconds),
            "otp": (settings.otp_rate_limit, settings.otp_rate_window_seconds),
        }[endpoint]
        client = request.client.host if request.client else "unknown"
        retry_after = request.app.state.rate_limiter.check(request.url.path, client, limit, window)
        if retry_after is not None:
            raise HTTPException(status_code=429, detail="Too many requests. Please try again later.",
                                headers={"Retry-After": str(retry_after)})
    return enforce
