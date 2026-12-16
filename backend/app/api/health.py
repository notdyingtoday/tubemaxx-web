"""Health endpoint."""

from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.services.tools import ToolsStatus, detect_tools

router = APIRouter(tags=["system"])


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    service: str
    version: str
    environment: str
    tools: ToolsStatus


@router.get("/health", response_model=HealthResponse)
def health(request: Request) -> HealthResponse:
    """Report service health and media-tool availability."""
    settings = request.app.state.settings
    tools: ToolsStatus | None = getattr(request.app.state, "tools", None)
    if tools is None:
        # Allows the endpoint to work if it is exercised without the lifespan.
        tools = detect_tools(settings)

    return HealthResponse(
        status="ok" if tools.ready else "degraded",
        service=settings.service_name,
        version=settings.app_version,
        environment=settings.environment,
        tools=tools,
    )
