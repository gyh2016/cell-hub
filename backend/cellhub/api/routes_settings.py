"""Global application settings REST routes (timezone persistence)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from cellhub.timezone_util import COMMON_TIMEZONES, DEFAULT_TIMEZONE, is_valid_timezone

from .deps import AppContainer, get_container, require_auth

router = APIRouter(
    prefix="/api/settings",
    tags=["settings"],
    dependencies=[Depends(require_auth)],
)


class SettingsUpdateRequest(BaseModel):
    timezone: str = Field(..., min_length=1, max_length=64)


@router.get("")
async def get_settings(container: AppContainer = Depends(get_container)) -> dict[str, object]:
    tz = container.settings_repo.get("timezone", DEFAULT_TIMEZONE) or DEFAULT_TIMEZONE
    if not is_valid_timezone(tz):
        tz = DEFAULT_TIMEZONE
    return {
        "timezone": tz,
        "supported_timezones": COMMON_TIMEZONES,
    }


@router.put("")
async def update_settings(
    body: SettingsUpdateRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    tz = body.timezone.strip()
    if not is_valid_timezone(tz):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"无效的 IANA 时区: {tz!r}",
        )
    container.settings_repo.set("timezone", tz)
    await container.event_bus.publish("settings_updated", payload={"timezone": tz})
    return {
        "ok": True,
        "timezone": tz,
        "supported_timezones": COMMON_TIMEZONES,
    }
