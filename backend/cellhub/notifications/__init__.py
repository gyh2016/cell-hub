"""Notification forwarding module (Feishu, generic Webhook, and pluggable registry)."""

from .base import FormattedMessage, LogNotifier, NotificationResult, Notifier, format_event_message
from .channels import (
    NOTIFIER_REGISTRY,
    FeishuNotifier,
    WebhookNotifier,
    build_feishu_signature,
    get_notifier,
    list_supported_channels,
    register_notifier,
)
from .dispatcher import SUBSCRIBED_EVENTS, NotificationDispatcher
from .feishu_app import FeishuAppBotService, FeishuAppNotifier, parse_sms_command

__all__ = [
    "FeishuAppBotService",
    "FeishuAppNotifier",
    "FeishuNotifier",
    "FormattedMessage",
    "LogNotifier",
    "NOTIFIER_REGISTRY",
    "NotificationDispatcher",
    "NotificationResult",
    "Notifier",
    "SUBSCRIBED_EVENTS",
    "WebhookNotifier",
    "build_feishu_signature",
    "format_event_message",
    "get_notifier",
    "list_supported_channels",
    "parse_sms_command",
    "register_notifier",
]
