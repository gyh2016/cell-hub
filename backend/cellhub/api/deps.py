"""Shared FastAPI application state and authentication dependencies."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from cellhub.auth import AuthManager
from cellhub.config import Settings
from cellhub.db.database import Database
from cellhub.db.repositories import (
    CallRepository,
    FeishuLinkRepository,
    ModemRepository,
    NotificationRepository,
    SettingsRepository,
    SimProfileRepository,
    SmsRepository,
)
from cellhub.esim.service import EsimService
from cellhub.event_bus import EventBus
from cellhub.modem.manager import ModemManager
from cellhub.notifications.dispatcher import NotificationDispatcher
from cellhub.notifications.feishu_app import FeishuAppBotService
from cellhub.sms.service import SmsService
from cellhub.voice.call_service import VoiceCallService

_bearer_scheme = HTTPBearer(auto_error=False)


@dataclass
class AppContainer:
    settings: Settings
    db: Database
    auth: AuthManager
    event_bus: EventBus
    modem_repo: ModemRepository
    sms_repo: SmsRepository
    notification_repo: NotificationRepository
    call_repo: CallRepository
    settings_repo: SettingsRepository
    sim_repo: SimProfileRepository
    feishu_link_repo: FeishuLinkRepository
    sms_service: SmsService
    voice_service: VoiceCallService
    modem_manager: ModemManager
    notification_dispatcher: NotificationDispatcher
    feishu_bot: FeishuAppBotService
    esim_service: EsimService


def get_container(request: Request) -> AppContainer:
    return request.app.state.container


def require_auth(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    if not container.auth.enabled:
        return {"sub": "anonymous", "auth_enabled": False}
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Authorization header",
        )
    payload = container.auth.verify_token(credentials.credentials)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )
    return {**payload, "auth_enabled": True}
