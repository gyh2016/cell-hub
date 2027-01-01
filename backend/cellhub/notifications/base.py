"""Abstract Notifier base class and shared event formatting for notification channels."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from cellhub.event_bus import Event
from cellhub.timezone_util import DEFAULT_TIMEZONE, format_iso_in_timezone

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class NotificationResult:
    ok: bool
    status_code: int | None
    detail: str
    elapsed_ms: float = 0.0


@dataclass(frozen=True)
class FormattedMessage:
    title: str
    markdown: str
    plain: str
    color: str = "blue"  # Feishu card header template: blue | green | red | orange


def format_event_message(event: Event, tz_name: str | None = None) -> FormattedMessage:
    """Format a CellHub Event into human-readable title, markdown, and plain text."""
    imei = event.modem_imei or "未知模组"
    p = event.payload
    tz = tz_name or str(p.get("_timezone") or DEFAULT_TIMEZONE)
    ev_time_fmt = format_iso_in_timezone(event.timestamp, tz, include_tz=True)
    sim_label = str(p.get("sim_label") or p.get("sim_display_label") or "").strip()
    sim_md_line = f"**本机 SIM**：`{sim_label}`\n" if sim_label else ""
    sim_plain_tag = f" [{sim_label}]" if sim_label else ""

    if event.type == "sms_received":
        sender = str(p.get("peer_number") or p.get("raw_number") or "未知号码")
        content = str(p.get("content") or "")
        sms_ts = format_iso_in_timezone(str(p.get("sms_timestamp") or ""), tz, include_tz=True)
        recv_ts = format_iso_in_timezone(str(p.get("created_at") or event.timestamp), tz, include_tz=True)
        title = f"📩 新短信 · {sender}{sim_plain_tag}"
        md = (
            f"**发件人**：`{sender}`\n"
            f"{sim_md_line}"
            f"**模组 IMEI**：`{imei}`\n"
            f"**短信内容**：\n{content}\n\n"
            f"**发信时间**：{sms_ts}\n"
            f"**送达时间**：{recv_ts}"
        )
        plain = f"[{title}] (IMEI: {imei})\n{content}\n发信: {sms_ts} | 送达: {recv_ts}"
        return FormattedMessage(title=title, markdown=md, plain=plain, color="blue")

    if event.type == "call_ringing":
        caller = str(p.get("number") or "未知号码")
        title = f"📞 来电提醒 · {caller}{sim_plain_tag}"
        md = (
            f"**主叫号码**：`{caller}`\n"
            f"{sim_md_line}"
            f"**模组 IMEI**：`{imei}`\n"
            f"**时间**：{ev_time_fmt}\n"
            f"请登录 CellHub 网页端接听或挂断。"
        )
        plain = f"[{title}] (IMEI: {imei}) 时间: {ev_time_fmt}"
        return FormattedMessage(title=title, markdown=md, plain=plain, color="green")

    if event.type == "call_missed":
        caller = str(p.get("peer_number") or p.get("number") or "未知号码")
        started_fmt = format_iso_in_timezone(str(p.get("started_at") or event.timestamp), tz, include_tz=True)
        title = f"📵 未接来电 · {caller}{sim_plain_tag}"
        md = (
            f"**主叫号码**：`{caller}`\n"
            f"{sim_md_line}"
            f"**模组 IMEI**：`{imei}`\n"
            f"**来电时间**：{started_fmt}"
        )
        plain = f"[{title}] (IMEI: {imei}) 来电时间: {started_fmt}"
        return FormattedMessage(title=title, markdown=md, plain=plain, color="orange")

    if event.type == "modem_offline":
        usb_path = str(p.get("usb_path") or "--")
        title = f"⚠️ 模组离线告警{sim_plain_tag}"
        md = (
            f"{sim_md_line}"
            f"**模组 IMEI**：`{imei}`\n"
            f"**USB 路径**：`{usb_path}`\n"
            f"**时间**：{ev_time_fmt}\n"
            f"CellHub 将在后台持续扫描并尝试自动重连。"
        )
        plain = f"[{title}] IMEI: {imei} USB: {usb_path} 时间: {ev_time_fmt}"
        return FormattedMessage(title=title, markdown=md, plain=plain, color="red")

    if event.type == "modem_online":
        model = str(p.get("model") or "EC20")
        op = str(p.get("operator_name") or "--")
        title = f"✅ 模组已上线{sim_plain_tag}"
        md = (
            f"{sim_md_line}"
            f"**模组**：{model} (`{imei}`)\n"
            f"**运营商**：{op}\n"
            f"**时间**：{ev_time_fmt}"
        )
        plain = f"[{title}] {model} ({imei}) 运营商: {op}"
        return FormattedMessage(title=title, markdown=md, plain=plain, color="green")

    if event.type == "notification_test":
        channel_name = str(p.get("channel_name") or "CellHub")
        title = "🔔 CellHub 通知通道测试"
        md = (
            f"**通道名称**：{channel_name}\n"
            f"**状态**：连接正常，已就绪接收新短信、来电和模组告警。\n"
            f"**测试时间**：{ev_time_fmt}"
        )
        plain = f"[{title}] 通道 {channel_name} 测试推送成功 ({ev_time_fmt})"
        return FormattedMessage(title=title, markdown=md, plain=plain, color="blue")

    title = f"CellHub 事件 · {event.type}"
    md = f"**事件**：`{event.type}`\n**模组**：`{imei}`\n**详情**：`{p}`"
    plain = f"[{title}] IMEI: {imei} {p}"
    return FormattedMessage(title=title, markdown=md, plain=plain, color="blue")


class Notifier(ABC):
    """Base contract for pluggable notification channels (Feishu, Webhook, future bots)."""

    channel_type: str = "base"
    display_name: str = "Base Notifier"
    description: str = ""

    @abstractmethod
    async def send(self, event: Event, config: dict[str, Any]) -> NotificationResult:
        """Forward a CellHub internal event to the external channel."""


class LogNotifier(Notifier):
    """Built-in lightweight logger notifier."""

    channel_type = "log"
    display_name = "系统日志"
    description = "将订阅事件输出到后端日志"

    async def send(self, event: Event, config: dict[str, Any]) -> NotificationResult:
        logger.info(
            "[Notifier/Log] event=%s modem=%s payload_keys=%s",
            event.type,
            event.modem_imei,
            list(event.payload.keys()),
        )
        return NotificationResult(ok=True, status_code=200, detail="Logged")
