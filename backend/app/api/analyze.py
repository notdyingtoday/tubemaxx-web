"""Media analysis endpoint."""

import logging
import time

from fastapi import APIRouter, Request

from app.core.client import resolve_client_key
from app.core.errors import AppError
from app.core.timing import current_analysis_timing_id
from app.models.analysis import AnalyzeRequest, AnalyzeResponse
from app.services.analysis import analyze_playlist, analyze_video
from app.services.youtube import parse_youtube_url

logger = logging.getLogger(__name__)

router = APIRouter(tags=["analysis"])


@router.post("/analyze", response_model=AnalyzeResponse)
async def analyze_media(payload: AnalyzeRequest, request: Request) -> AnalyzeResponse:
    """Resolve real metadata and available formats for a video or playlist."""
    timing_id = current_analysis_timing_id()
    request_started = time.perf_counter()
    timing_state = request.scope.get("state")
    received_started = (
        timing_state.get("analysis_timing_started")
        if isinstance(timing_state, dict)
        else None
    )
    received_ms = (
        (request_started - received_started) * 1000.0
        if received_started is not None
        else 0.0
    )
    admission_ms = 0.0
    validation_ms = 0.0
    work_ms = 0.0
    outcome = "ok"

    try:
        settings = request.app.state.settings
        engine = request.app.state.media_engine
        tools = getattr(request.app.state, "tools", None)
        ffmpeg_available = bool(tools is not None and tools.ffmpeg.available)
        gate = request.app.state.analysis_gate

        stage_started = time.perf_counter()
        client_key = resolve_client_key(
            request.scope,
            settings.trusted_proxy_ips,
            settings.client_ipv6_prefix_length,
        )
        gate.check_client(client_key)
        admission_ms = (time.perf_counter() - stage_started) * 1000.0

        stage_started = time.perf_counter()
        parsed = parse_youtube_url(payload.url, require=payload.mode)
        validation_ms = (time.perf_counter() - stage_started) * 1000.0

        async with gate.slot(client_key):
            work_started = time.perf_counter()
            if payload.mode == "playlist":
                result = await analyze_playlist(
                    engine,
                    parsed.normalized_url,
                    limit=settings.playlist_entry_limit,
                    ffmpeg_available=ffmpeg_available,
                )
            else:
                result = await analyze_video(
                    engine,
                    parsed.normalized_url,
                    ffmpeg_available=ffmpeg_available,
                )
            work_ms = (time.perf_counter() - work_started) * 1000.0

        return result
    except AppError as exc:
        outcome = exc.code
        raise
    finally:
        logger.info(
            "analysis.endpoint id=%s mode=%s outcome=%s received_ms=%.2f "
            "admission_ms=%.2f validation_ms=%.2f work_ms=%.2f total_ms=%.2f",
            timing_id,
            payload.mode,
            outcome,
            received_ms,
            admission_ms,
            validation_ms,
            work_ms,
            (time.perf_counter() - request_started) * 1000.0,
        )
