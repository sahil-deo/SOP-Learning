import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import config, jobs
from .audio_cache import audio_cache
from .auth import hash_password
from .errors import AppError, UserError, report
from .learning import now
from .routes import admin_router, auth_router, employee_router, find_user, jobs_router
from .store import store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    jobs.fail_orphaned_jobs()
    if not find_user(config.ADMIN_EMAIL):
        store.put("users", "admin", {
            "email": config.ADMIN_EMAIL, "name": "Admin", "role": "admin",
            "password_hash": hash_password(config.ADMIN_PASSWORD), "created_at": now()})
    yield


app = FastAPI(title="SOP Learning", lifespan=lifespan)
app.include_router(auth_router)
app.include_router(admin_router)
app.include_router(employee_router)
app.include_router(jobs_router)


# ---------- error handling: every failure reaches the client as {"error": {...}} with a safe message ----------

def error_response(err: AppError) -> JSONResponse:
    return JSONResponse(status_code=err.status, content={"error": err.payload()})


@app.exception_handler(AppError)
async def handle_app_error(request: Request, exc: AppError):
    return error_response(report(exc))


@app.exception_handler(StarletteHTTPException)
async def handle_http_error(request: Request, exc: StarletteHTTPException):
    codes = {401: "unauthenticated", 403: "forbidden", 404: "not_found", 405: "method_not_allowed"}
    message = exc.detail if isinstance(exc.detail, str) and exc.status_code < 500 else None
    err = AppError(message or "Something went wrong.", retryable=False)
    err.hint = None  # framework-level errors (unknown route, wrong method) have nothing useful to suggest
    err.status = exc.status_code
    err.code = codes.get(exc.status_code, "error")
    return error_response(err)


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, exc: RequestValidationError):
    return error_response(report(UserError("Some required fields are missing or invalid.",
                                           hint="Fill in every field and try again.",
                                           detail=str(exc.errors())[:300])))


@app.exception_handler(Exception)
async def handle_unexpected_error(request: Request, exc: Exception):
    return error_response(report(exc))


@app.get("/healthz")
def healthz():
    return {
        "ok": True,
        "env": config.APP_ENV,
        "ai_provider": config.AI_PROVIDER,
        "audio_ai_provider": config.AUDIO_AI_PROVIDER,
        "store": type(store).__name__,
        "audio_cache": type(audio_cache).__name__,
    }


app.mount("/", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "..", "frontend"), html=True), name="frontend")
