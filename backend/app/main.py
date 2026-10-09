import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routes import router
from app.api.payments import router as payments_router
from app.core.config import get_settings
from app.security import InMemoryRateLimiter

settings = get_settings()


def api_docs_enabled_for(config) -> bool:
    return config.api_docs_enabled if config.api_docs_enabled is not None else config.app_env in {"development", "test"}


docs_enabled = api_docs_enabled_for(settings)
app = FastAPI(
    title="Sydney Farms API",
    description="Single-farm commerce API for Sydney Farms with verified Razorpay payment integration.",
    version="1.0.0",
    debug=settings.app_env == "development",
    docs_url="/docs" if docs_enabled else None,
    redoc_url="/redoc" if docs_enabled else None,
    openapi_url="/openapi.json" if docs_enabled else None,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-CSRF-Token", "X-Razorpay-Signature", "X-Razorpay-Event-Id"],
)
app.include_router(router)
app.include_router(payments_router)
app.state.rate_limiter = InMemoryRateLimiter()


@app.middleware("http")
async def response_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if settings.app_env == "production":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


@app.exception_handler(RequestValidationError)
async def sanitized_validation_error(request: Request, exc: RequestValidationError):
    # Pydantic's default errors include submitted input, which can contain passwords.
    details = [{"loc": list(error.get("loc", ())), "type": error.get("type", "invalid"),
                "msg": "Invalid request field"} for error in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": details})


if not settings.app_env.casefold() == "development":
    @app.exception_handler(Exception)
    async def sanitized_internal_error(request: Request, exc: Exception):
        logging.getLogger("sydneyfarms.api").error(
            "request failed method=%s path=%s error_type=%s",
            request.method, request.url.path, type(exc).__name__,
        )
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})
