"""FastAPI application entry point."""

import asyncio
import logging
import time
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.analyze import router as analyze_router
from app.api.downloads import router as downloads_router
from app.api.health import router as health_router
from app.config import Settings, get_settings
from app.core.client import AnalysisGate
from app.core.errors import AppError
from app.core.http import (
    ProtectedDownloadCacheMiddleware,
    RequestBodyLimitMiddleware,
)
from app.core.timing import (
    reset_analysis_timing_id,
    set_analysis_timing_id,
)
from app.core.websocket import WebSocketConnectionRegistry
from app.services.download_executor import DownloadExecutor, YtDlpFfmpegExecutor
from app.services.downloads import DownloadManager
from app.services.tools import (
    ToolsStatus,
    detect_tools,
    validate_production_tools,
)
from app.services.ytdlp import MediaEngine, YtDlpEngine, ensure_system_ca_trusted

logger = logging.getLogger(__name__)


def _configure_app_logging(settings: Settings) -> None:
    """Make application logs visible under Uvicorn's default configuration.

    Uvicorn configures its own loggers but leaves the root logger untouched,
    so ``app.*`` INFO records would otherwise be dropped. Tests manage their
    own capture and are left alone. Deployments that already configure logging
    are left alone too.
    """
    if settings.environment == "test":
        return

    app_logger = logging.getLogger("app")
    if app_logger.handlers:
        return

    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    app_logger.addHandler(handler)
    app_logger.setLevel(settings.log_level.upper())
    # Keep application records out of any root handler the deployment adds, so
    # enabling these logs never duplicates lines.
    app_logger.propagate = False


class AnalysisTimingMiddleware:
    """Instrumentation-only timing for ``POST /api/analyze``.

    It records when the response is handed back to the server (which is after
    FastAPI has serialized the response model) and how long the body send
    itself took. Other paths pass through untouched.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http" or scope.get("path") != "/api/analyze":
            await self.app(scope, receive, send)
            return

        timing_id = uuid.uuid4().hex[:8]
        token = set_analysis_timing_id(timing_id)
        started = time.perf_counter()
        scope.setdefault("state", {})["analysis_timing_started"] = started
        status_code = 0
        response_start_ms = -1.0
        body_bytes = 0

        async def send_with_timing(message: Message) -> None:
            nonlocal status_code, response_start_ms, body_bytes
            if message["type"] == "http.response.start":
                status_code = int(message.get("status", 0))
                response_start_ms = (time.perf_counter() - started) * 1000.0
            elif message["type"] == "http.response.body":
                body_bytes += len(message.get("body", b""))
            await send(message)

        try:
            await self.app(scope, receive, send_with_timing)
        finally:
            total_ms = (time.perf_counter() - started) * 1000.0
            if response_start_ms < 0:
                response_start_ms = total_ms
            logger.info(
                "analysis.http id=%s status=%s response_start_ms=%.2f "
                "body_send_ms=%.2f body_bytes=%s",
                timing_id,
                status_code,
                response_start_ms,
                max(0.0, total_ms - response_start_ms),
                body_bytes,
            )
            reset_analysis_timing_id(token)


def create_app(
    settings: Settings | None = None,
    tool_detector: Callable[[Settings], ToolsStatus] = detect_tools,
    media_engine: MediaEngine | None = None,
    download_executor: DownloadExecutor | None = None,
) -> FastAPI:
    """Build the application, allowing settings and dependencies to be injected."""
    resolved_settings = settings or get_settings()
    resolved_settings.validate_runtime_safety()
    _configure_app_logging(resolved_settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # yt-dlp trusts certifi over SSL_CERT_FILE; sync the system CA in
        # before any extraction runs (see ensure_system_ca_trusted).
        ensure_system_ca_trusted()
        app.state.tools = await asyncio.to_thread(tool_detector, resolved_settings)
        validate_production_tools(resolved_settings, app.state.tools)
        app.state.downloads = DownloadManager(
            resolved_settings,
            app.state.media_engine,
            app.state.tools,
            download_executor
            or YtDlpFfmpegExecutor(
                resolved_settings.ytdlp_path,
                resolved_settings.ffmpeg_path,
                resolved_settings.ffprobe_path,
                rate_limit=resolved_settings.download_rate_limit,
            ),
        )
        await app.state.downloads.startup()
        try:
            yield
        finally:
            await app.state.websocket_registry.shutdown()
            await app.state.downloads.shutdown()

    app = FastAPI(
        title="TubeMax API",
        version=resolved_settings.app_version,
        lifespan=lifespan,
    )
    app.add_middleware(
        RequestBodyLimitMiddleware,
        max_body_bytes=resolved_settings.max_request_body_bytes,
    )
    # Added after the body limiter so it is outermost and can also mark the
    # early 413 response for /api/downloads as non-storable.
    app.add_middleware(ProtectedDownloadCacheMiddleware)
    # Instrumentation only: measures the analysis request end to end.
    app.add_middleware(AnalysisTimingMiddleware)
    # Added last so it is outermost: preflight requests are answered before the
    # body limiter, and every response (including errors) gets CORS headers.
    # Credentials require an exact origin; a wildcard must never be used here.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_allowed_origins,
        allow_credentials=True,
        # Only the methods and request headers used by the frontend API client.
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Accept", "Content-Type"],
    )
    app.state.settings = resolved_settings
    app.state.analysis_gate = AnalysisGate(resolved_settings)
    app.state.websocket_registry = WebSocketConnectionRegistry(
        max_connections=resolved_settings.websocket_max_connections,
        max_connections_per_client=(
            resolved_settings.websocket_max_connections_per_client
        ),
        max_connections_per_job=resolved_settings.websocket_max_connections_per_job,
    )
    app.state.media_engine = media_engine or YtDlpEngine(
        resolved_settings.ytdlp_path,
        timeout=resolved_settings.analysis_timeout_seconds,
        playlist_timeout=resolved_settings.playlist_timeout_seconds,
    )

    app.include_router(health_router, prefix="/api")
    app.include_router(analyze_router, prefix="/api")
    app.include_router(downloads_router, prefix="/api")

    @app.exception_handler(AppError)
    async def handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message}},
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        logger.info("Request validation failed: %s", exc.errors())
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "invalid_request",
                    "message": "The request was invalid.",
                }
            },
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error", exc_info=exc)
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "internal_error",
                    "message": "Something went wrong on the server.",
                }
            },
        )

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    _settings = get_settings()
    uvicorn.run(
        app,
        host=_settings.host,
        port=_settings.port,
        log_level=_settings.log_level,
        proxy_headers=False,
    )
