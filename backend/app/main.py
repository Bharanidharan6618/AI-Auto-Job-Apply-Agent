import logging
from app.core.logging import setup_logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import health
from app.core.config import settings

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.routes import auth
from app.api.routes import profile

from app.api.routes import resumes
from app.core.exceptions import AppError

from app.api.routes import jobs
from app.api.routes import matches
from app.api.routes import documents
from app.api.routes import workflows
from app.api.routes import analytics,tracking

setup_logging(settings.log_level)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Application starting (%s)", settings.environment)
    yield
    logger.info("Application stopping")  # runs at shutdown


app = FastAPI(
    title=settings.app_name,
    description="AI-assisted job search and application API",
    version=settings.app_version,
    docs_url="/docs",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router)

app.include_router(auth.router)

app.include_router(profile.router)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    errors = [{"field": e["loc"], "message": e["msg"]} for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": errors})


app.include_router(resumes.router)


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": {"code": exc.code, "message": exc.message}},
    )


app.include_router(jobs.router)

app.include_router(matches.router)

app.include_router(documents.router)

app.include_router(workflows.router)

app.include_router(tracking.saved_router)
app.include_router(tracking.router)
app.include_router(analytics.router)