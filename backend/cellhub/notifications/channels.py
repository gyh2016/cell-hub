"""Feishu (Lark) and generic Webhook notification adapters with an extensible channel registry.

To add a new bot channel in the future (e.g. WeCom / DingTalk / Telegram / Bark):
1. Subclass `Notifier` and implement `async def send(self, event, config) -> NotificationResult`.
2. Call `register_notifier(YourNotifier)` below.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

import httpx

from cellhub.event_bus import Event

from .base import LogNotifier, NotificationResult, Notifier, format_event_message
from .feishu_app import FeishuAppNotifier

_HTTP_TIMEOUT_SEC = 10.0


def build_feishu_signature(secret: str, timestamp: str) -> str:
    """Compute Feishu custom bot HMAC-SHA256 signature per official documentation."""
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


class FeishuNotifier(Notifier):
    """Feishu / Lark custom group bot webhook adapter (with optional signing secret)."""

    channel_type = "feishu"
    display_name = "飞书机器人"
    description = "通过飞书自定义机器人 Webhook 推送交互式卡片消息（支持加签校验）"

    async def send(
        self,
        event: Event,
        config: dict[str, Any],
        *,
        client: httpx.AsyncClient | None = None,
    ) -> NotificationResult:
        webhook_url = str(config.get("webhook_url", "")).strip()
        if not webhook_url:
            return NotificationResult(ok=False, status_code=None, detail="缺少飞书 Webhook URL")

        secret = str(config.get("secret", "")).strip()
        formatted = format_event_message(event)
        card_body: dict[str, Any] = {
            "msg_type": "interactive",
            "card": {
                "config": {"wide_screen_mode": True},
                "header": {
                    "template": formatted.color,
                    "title": {"tag": "plain_text", "content": formatted.title},
                },
                "elements": [
                    {
                        "tag": "div",
                        "text": {"tag": "lark_md", "content": formatted.markdown},
                    }
                ],
            },
        }
        if secret:
            ts = str(int(time.time()))
            card_body["timestamp"] = ts
            card_body["sign"] = build_feishu_signature(secret, ts)

        start = time.monotonic()
        owns_client = client is None
        http = client or httpx.AsyncClient(timeout=_HTTP_TIMEOUT_SEC)
        try:
            resp = await http.post(webhook_url, json=card_body)
            elapsed = round((time.monotonic() - start) * 1000.0, 1)
            if resp.status_code >= 400:
                return NotificationResult(
                    ok=False,
                    status_code=resp.status_code,
                    detail=f"HTTP {resp.status_code}: {resp.text[:200]}",
                    elapsed_ms=elapsed,
                )
            try:
                data = resp.json()
            except Exception:
                return NotificationResult(
                    ok=True, status_code=resp.status_code, detail="OK", elapsed_ms=elapsed
                )
            code = data.get("code", data.get("StatusCode", 0))
            if code != 0:
                msg = data.get("msg") or data.get("StatusMessage") or str(data)
                return NotificationResult(
                    ok=False,
                    status_code=resp.status_code,
                    detail=f"飞书返回错误 (code={code}): {msg}",
                    elapsed_ms=elapsed,
                )
            return NotificationResult(
                ok=True, status_code=resp.status_code, detail="飞书推送成功", elapsed_ms=elapsed
            )
        except Exception as exc:
            elapsed = round((time.monotonic() - start) * 1000.0, 1)
            return NotificationResult(ok=False, status_code=None, detail=str(exc), elapsed_ms=elapsed)
        finally:
            if owns_client:
                await http.aclose()


class WebhookNotifier(Notifier):
    """Generic HTTP POST JSON Webhook adapter (compatible with n8n / Home Assistant / custom bridges)."""

    channel_type = "webhook"
    display_name = "通用 Webhook"
    description = "向任意 HTTP/HTTPS 接口 POST 标准化 JSON 事件数据（可选 Bearer/HMAC 鉴权）"

    async def send(
        self,
        event: Event,
        config: dict[str, Any],
        *,
        client: httpx.AsyncClient | None = None,
    ) -> NotificationResult:
        webhook_url = str(config.get("webhook_url", "")).strip()
        if not webhook_url:
            return NotificationResult(ok=False, status_code=None, detail="缺少 Webhook URL")

        formatted = format_event_message(event)
        body = {
            "source": "cellhub",
            "event": event.type,
            "modem_imei": event.modem_imei,
            "timestamp": event.timestamp,
            "title": formatted.title,
            "message": formatted.plain,
            "payload": event.payload,
        }
        raw_bytes = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        headers: dict[str, str] = {"Content-Type": "application/json; charset=utf-8"}
        custom_headers = config.get("headers")
        if isinstance(custom_headers, dict):
            for k, v in custom_headers.items():
                if str(k).strip():
                    headers[str(k).strip()] = str(v)

        secret = str(config.get("secret", "")).strip()
        if secret:
            headers.setdefault("Authorization", f"Bearer {secret}")
            sig = hmac.new(secret.encode("utf-8"), raw_bytes, hashlib.sha256).hexdigest()
            headers["X-CellHub-Signature-256"] = f"sha256={sig}"

        start = time.monotonic()
        owns_client = client is None
        http = client or httpx.AsyncClient(timeout=_HTTP_TIMEOUT_SEC)
        try:
            resp = await http.post(webhook_url, content=raw_bytes, headers=headers)
            elapsed = round((time.monotonic() - start) * 1000.0, 1)
            ok = 200 <= resp.status_code < 300
            detail = "Webhook 推送成功" if ok else f"HTTP {resp.status_code}: {resp.text[:200]}"
            return NotificationResult(ok=ok, status_code=resp.status_code, detail=detail, elapsed_ms=elapsed)
        except Exception as exc:
            elapsed = round((time.monotonic() - start) * 1000.0, 1)
            return NotificationResult(ok=False, status_code=None, detail=str(exc), elapsed_ms=elapsed)
        finally:
            if owns_client:
                await http.aclose()


NOTIFIER_REGISTRY: dict[str, type[Notifier]] = {}


def register_notifier(notifier_cls: type[Notifier]) -> None:
    """Register a Notifier implementation by its channel_type key."""
    NOTIFIER_REGISTRY[notifier_cls.channel_type] = notifier_cls


def get_notifier(channel_type: str) -> Notifier | None:
    cls = NOTIFIER_REGISTRY.get(channel_type)
    return cls() if cls is not None else None


def list_supported_channels() -> list[dict[str, str]]:
    """Return metadata for UI-selectable notification adapters (excluding internal log fallback)."""
    return [
        {
            "channel_type": cls.channel_type,
            "display_name": cls.display_name,
            "description": cls.description,
        }
        for key, cls in NOTIFIER_REGISTRY.items()
        if key != "log"
    ]


# Register built-in channels; additional bots (e.g. WeCom, DingTalk, Telegram) can plug in here.
register_notifier(FeishuAppNotifier)
register_notifier(FeishuNotifier)
register_notifier(WebhookNotifier)
register_notifier(LogNotifier)
