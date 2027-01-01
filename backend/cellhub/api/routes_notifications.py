"""REST routes for notification channel management (Feishu, Webhook, extensible registry)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from cellhub.notifications.channels import NOTIFIER_REGISTRY, list_supported_channels
from cellhub.notifications.dispatcher import SUBSCRIBED_EVENTS

from .deps import AppContainer, get_container, require_auth

router = APIRouter(
    prefix="/api/notifications",
    tags=["notifications"],
    dependencies=[Depends(require_auth)],
)

_ALLOWED_EVENTS = set(SUBSCRIBED_EVENTS)


def _validate_channel_and_events(channel_type: str | None, events: list[str] | None) -> None:
    if channel_type is not None and channel_type not in NOTIFIER_REGISTRY:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不支持的渠道类型: {channel_type!r}，可选: {sorted(NOTIFIER_REGISTRY)}",
        )
    if events is not None:
        invalid = [ev for ev in events if ev not in _ALLOWED_EVENTS]
        if invalid:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"不支持的事件类型: {invalid}",
            )


class NotificationCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    channel_type: str = Field(..., min_length=1, max_length=32)
    enabled: bool = True
    modem_imei: str | None = None
    events: list[str] = Field(default_factory=lambda: ["sms_received", "call_ringing", "modem_offline"])
    config: dict[str, Any] = Field(default_factory=dict)


class NotificationUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    channel_type: str | None = Field(default=None, min_length=1, max_length=32)
    enabled: bool | None = None
    modem_imei: str | None = None
    events: list[str] | None = None
    config: dict[str, Any] | None = None


@router.get("")
async def list_notifications(container: AppContainer = Depends(get_container)) -> dict[str, object]:
    items = container.notification_repo.list_all()
    return {
        "count": len(items),
        "supported_channels": list_supported_channels(),
        "supported_events": list(SUBSCRIBED_EVENTS),
        "feishu_app_status": container.feishu_bot.get_status(),
        "notifications": items,
    }


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_notification(
    body: NotificationCreateRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    _validate_channel_and_events(body.channel_type, body.events)
    if body.channel_type in ("feishu", "webhook") and not str(body.config.get("webhook_url", "")).strip():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="请填写 Webhook URL")
    if body.channel_type == "feishu_app":
        if not str(body.config.get("app_id", "")).strip() or not str(body.config.get("app_secret", "")).strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="请填写飞书自建应用的 App ID 和 App Secret",
            )
    item = container.notification_repo.create(
        name=body.name.strip(),
        channel_type=body.channel_type,
        enabled=body.enabled,
        modem_imei=body.modem_imei.strip() if body.modem_imei else None,
        events=body.events,
        config=body.config,
    )
    if body.channel_type == "feishu_app":
        await container.feishu_bot.reload()
    return {
        "ok": True,
        "notification": item,
        "feishu_app_status": container.feishu_bot.get_status(),
    }


@router.put("/{notification_id}")
async def update_notification(
    notification_id: int,
    body: NotificationUpdateRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    _validate_channel_and_events(body.channel_type, body.events)
    modem_imei_set = "modem_imei" in body.model_fields_set
    updated = container.notification_repo.update(
        notification_id,
        name=body.name.strip() if body.name is not None else None,
        channel_type=body.channel_type,
        enabled=body.enabled,
        modem_imei=body.modem_imei.strip() if body.modem_imei else None,
        modem_imei_set=modem_imei_set,
        events=body.events,
        config=body.config,
    )
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="通知配置不存在")
    await container.feishu_bot.reload()
    return {
        "ok": True,
        "notification": updated,
        "feishu_app_status": container.feishu_bot.get_status(),
    }


@router.delete("/{notification_id}")
async def delete_notification(
    notification_id: int,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    deleted = container.notification_repo.delete(notification_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="通知配置不存在")
    await container.feishu_bot.reload()
    return {"ok": True, "deleted_id": notification_id}


@router.post("/{notification_id}/test")
async def test_notification(
    notification_id: int,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    if container.notification_repo.get(notification_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="通知配置不存在")
    result = await container.notification_dispatcher.send_test(notification_id)
    return {
        "ok": result.ok,
        "status_code": result.status_code,
        "detail": result.detail,
        "elapsed_ms": result.elapsed_ms,
    }
