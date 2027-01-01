"""Feishu enterprise custom app bot: outbound interactive reply cards & WebSocket long-connection SMS commands."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from typing import TYPE_CHECKING, Any

import httpx

from cellhub.db.repositories import FeishuLinkRepository, NotificationRepository
from cellhub.event_bus import Event
from cellhub.timezone_util import DEFAULT_TIMEZONE, format_iso_in_timezone, get_timezone_offset_tag

from .base import NotificationResult, Notifier, format_event_message

if TYPE_CHECKING:
    from cellhub.modem.manager import ModemManager
    from cellhub.modem.worker import ModemWorker

logger = logging.getLogger(__name__)

_FEISHU_API_BASE = "https://open.feishu.cn/open-apis"
_HTTP_TIMEOUT_SEC = 10.0
_SMS_CHAIN_WINDOW_SEC = 1800  # 30 minutes active dialogue window for auto quote-reply chaining

# Strip Feishu group @mention placeholder tokens such as "@_user_1"
_MENTION_RE = re.compile(r"@_user_\d+\s*")
_SMS_CMD_RE = re.compile(
    r"^(?:/sms|sms|发短信)\s+(?:@([0-9]{4,15})\s+)?([0-9+*#\-]+)\s+(.+)$",
    re.IGNORECASE | re.DOTALL,
)
# Conservative phone-number matcher for prefix-free `<number> <content>` (avoids triggering on "2027 新年快乐")
_SAFE_PHONE_RE = re.compile(
    r"^(?:\+\d{7,15}|1[3-9]\d{9}|100\d{2,3}|95\d{3,4}|106\d{5,15}|123\d{2})$"
)
_BARE_SMS_RE = re.compile(r"^([0-9+\-]+)\s+(.+)$", re.DOTALL)


def infer_receive_id_type(receive_id: str, configured: str | None = None) -> str:
    if configured in ("chat_id", "open_id", "user_id", "union_id", "email"):
        return configured
    rid = receive_id.strip()
    if rid.startswith("ou_"):
        return "open_id"
    if rid.startswith("oc_"):
        return "chat_id"
    return "chat_id"


def parse_allowed_open_ids(raw: Any) -> set[str]:
    if not raw:
        return set()
    if isinstance(raw, (list, tuple, set)):
        return {str(x).strip() for x in raw if str(x).strip()}
    return {part.strip() for part in re.split(r"[\s,;]+", str(raw)) if part.strip()}


def is_shortcut_phone_number(candidate: str) -> bool:
    compact = candidate.replace("-", "").strip()
    return bool(_SAFE_PHONE_RE.match(compact))


def parse_sms_command(text: str, *, allow_prefix_free: bool = True) -> tuple[str | None, str, str] | None:
    """Parse explicit `/sms [@imei] <number> <content>` or prefix-free `<number> <content>`.

    Returns (imei_hint_or_none, recipient_number, message_content) or None.
    """
    cleaned = _MENTION_RE.sub("", text).strip()
    m = _SMS_CMD_RE.match(cleaned)
    if m:
        imei_hint = m.group(1) or None
        recipient = m.group(2).replace("-", "").strip()
        content = m.group(3).strip()
        if recipient and content:
            return imei_hint, recipient, content
        return None

    if allow_prefix_free:
        m2 = _BARE_SMS_RE.match(cleaned)
        if m2:
            recipient = m2.group(1).replace("-", "").strip()
            content = m2.group(2).strip()
            if is_shortcut_phone_number(recipient) and content:
                return None, recipient, content
    return None


def build_feishu_compose_card(prefill_recipient: str = "") -> dict[str, Any]:
    """Build a reusable (pinnable) Feishu Schema 2.0 interactive card for composing outbound SMS."""
    recipient_input: dict[str, Any] = {
        "tag": "input",
        "name": "recipient",
        "placeholder": {"tag": "plain_text", "content": "收件号码，如 10001 或 13800138000"},
        "width": "fill",
    }
    if prefill_recipient:
        recipient_input["default_value"] = prefill_recipient

    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "blue",
            "title": {"tag": "plain_text", "content": "✉️ 发送短信（可置顶反复使用）"},
        },
        "body": {
            "elements": [
                {
                    "tag": "form",
                    "name": "sms_compose_form",
                    "direction": "vertical",
                    "vertical_spacing": "8px",
                    "elements": [
                        {**recipient_input, "required": True},
                        {
                            "tag": "input",
                            "name": "sms_content",
                            "required": True,
                            "placeholder": {
                                "tag": "plain_text",
                                "content": "输入短信正文（支持中英文与超长短信自动拆分）",
                            },
                            "width": "fill",
                        },
                        {
                            "tag": "button",
                            "name": "compose_submit",
                            "text": {"tag": "plain_text", "content": "发送短信"},
                            "type": "primary",
                            "form_action_type": "submit",
                            "behaviors": [
                                {
                                    "type": "callback",
                                    "value": {"action": "compose_sms"},
                                }
                            ],
                        },
                    ],
                },
                {
                    "tag": "markdown",
                    "content": "<font color='grey'>提示：长按本卡片选「置顶」即可随时发短信；也可直接输入「号码 内容」如 `10001 108` 快捷发送</font>",
                },
            ]
        },
    }


def build_feishu_app_card(event: Event) -> dict[str, Any]:
    """Build a Feishu Schema 2.0 interactive card (with inline reply form for incoming SMS)."""
    formatted = format_event_message(event)
    elements: list[dict[str, Any]] = [
        {"tag": "markdown", "content": formatted.markdown},
    ]

    if event.type == "sms_received" and event.modem_imei:
        peer = str(event.payload.get("peer_number") or event.payload.get("raw_number") or "").strip()
        if peer and not any(ch.isalpha() for ch in peer):
            elements.extend(
                [
                    {"tag": "hr"},
                    {
                        "tag": "form",
                        "name": "sms_reply_form",
                        "direction": "vertical",
                        "vertical_spacing": "8px",
                        "elements": [
                            {
                                "tag": "input",
                                "name": "reply_content",
                                "required": True,
                                "placeholder": {
                                    "tag": "plain_text",
                                    "content": f"输入内容直接回复 {peer} ...",
                                },
                                "width": "fill",
                            },
                            {
                                "tag": "button",
                                "name": "reply_submit",
                                "text": {"tag": "plain_text", "content": "回复短信"},
                                "type": "primary",
                                "form_action_type": "submit",
                                "behaviors": [
                                    {
                                        "type": "callback",
                                        "value": {
                                            "action": "reply_sms",
                                            "modem_imei": event.modem_imei,
                                            "peer_number": peer,
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "tag": "markdown",
                        "content": "<font color='grey'>提示：也可直接引用本消息回复，发「号码 内容」快捷发短信，或发「发」唤起发短信卡片</font>",
                    },
                ]
            )

    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {
            "template": formatted.color,
            "title": {"tag": "plain_text", "content": formatted.title},
        },
        "body": {"elements": elements},
    }


class FeishuTokenCache:
    """Thread-safe tenant_access_token cache keyed by app_id."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tokens: dict[str, tuple[str, float]] = {}

    async def get_token(
        self, app_id: str, app_secret: str, client: httpx.AsyncClient
    ) -> str:
        now = time.monotonic()
        with self._lock:
            cached = self._tokens.get(app_id)
            if cached and cached[1] > now + 300:
                return cached[0]

        resp = await client.post(
            f"{_FEISHU_API_BASE}/auth/v3/tenant_access_token/internal",
            json={"app_id": app_id, "app_secret": app_secret},
        )
        data = resp.json()
        if resp.status_code >= 400 or data.get("code", -1) != 0:
            raise RuntimeError(
                f"获取飞书 tenant_access_token 失败: {data.get('msg') or resp.text[:160]}"
            )
        token = str(data["tenant_access_token"])
        expire = float(data.get("expire", 7200))
        with self._lock:
            self._tokens[app_id] = (token, time.monotonic() + expire)
        return token


_TOKEN_CACHE = FeishuTokenCache()


async def send_feishu_app_message(
    *,
    app_id: str,
    app_secret: str,
    receive_id: str,
    receive_id_type: str,
    msg_type: str,
    content_obj: dict[str, Any],
    client: httpx.AsyncClient,
) -> tuple[bool, int | None, str, str | None]:
    """Send a message via Feishu OpenAPI im/v1/messages. Returns (ok, status_code, detail, message_id)."""
    token = await _TOKEN_CACHE.get_token(app_id, app_secret, client)
    resp = await client.post(
        f"{_FEISHU_API_BASE}/im/v1/messages",
        params={"receive_id_type": receive_id_type},
        headers={"Authorization": f"Bearer {token}"},
        json={
            "receive_id": receive_id,
            "msg_type": msg_type,
            "content": json.dumps(content_obj, ensure_ascii=False),
        },
    )
    data = resp.json() if resp.content else {}
    if resp.status_code >= 400 or data.get("code", -1) != 0:
        msg = data.get("msg") or resp.text[:200]
        return False, resp.status_code, f"飞书 API 错误 (code={data.get('code')}): {msg}", None
    msg_id = (data.get("data") or {}).get("message_id")
    return True, resp.status_code, "飞书应用推送成功", str(msg_id) if msg_id else None


async def reply_feishu_app_message(
    *,
    app_id: str,
    app_secret: str,
    message_id: str,
    text: str,
    client: httpx.AsyncClient,
) -> str | None:
    """Reply under an existing Feishu message thread and return the created message_id if successful."""
    try:
        token = await _TOKEN_CACHE.get_token(app_id, app_secret, client)
        resp = await client.post(
            f"{_FEISHU_API_BASE}/im/v1/messages/{message_id}/reply",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "msg_type": "text",
                "content": json.dumps({"text": text}, ensure_ascii=False),
            },
        )
        data = resp.json() if resp.content else {}
        if resp.status_code < 400 and data.get("code") == 0:
            rid = (data.get("data") or {}).get("message_id")
            return str(rid) if rid else None
        logger.warning("Failed to reply Feishu message %s: %s", message_id, data)
    except Exception:
        logger.exception("Error replying Feishu message %s", message_id)
    return None


async def add_feishu_reaction(
    *,
    app_id: str,
    app_secret: str,
    message_id: str,
    emoji_type: str = "DONE",
    client: httpx.AsyncClient,
) -> bool:
    """Attach an emoji reaction (e.g. DONE ✅) to a message for quiet delivery confirmation."""
    try:
        token = await _TOKEN_CACHE.get_token(app_id, app_secret, client)
        resp = await client.post(
            f"{_FEISHU_API_BASE}/im/v1/messages/{message_id}/reactions",
            headers={"Authorization": f"Bearer {token}"},
            json={"reaction_type": {"emoji_type": emoji_type}},
        )
        data = resp.json() if resp.content else {}
        if resp.status_code < 400 and data.get("code") == 0:
            return True
        logger.warning("Failed to add reaction to %s: %s", message_id, data)
    except Exception:
        logger.exception("Error adding reaction to %s", message_id)
    return False


class FeishuAppNotifier(Notifier):
    """Feishu enterprise custom app notifier: phone-like plain text SMS with 30-min reply chains."""

    channel_type = "feishu_app"
    display_name = "飞书应用机器人（双向收发短信）"
    description = "通过飞书自建应用长连接以纯文本气泡收发/引用回复短信（30分钟内自动串链，无需公网IP）"

    def __init__(self, link_repo: FeishuLinkRepository | None = None) -> None:
        self._link_repo = link_repo

    async def send(
        self,
        event: Event,
        config: dict[str, Any],
        *,
        client: httpx.AsyncClient | None = None,
    ) -> NotificationResult:
        app_id = str(config.get("app_id", "")).strip()
        app_secret = str(config.get("app_secret", "")).strip()
        receive_id = str(config.get("receive_id", "")).strip()

        if not app_id or not app_secret:
            return NotificationResult(ok=False, status_code=None, detail="缺少飞书 App ID 或 App Secret")
        if not receive_id:
            return NotificationResult(
                ok=False,
                status_code=None,
                detail="尚未绑定推送目标会话，请先在飞书给机器人发送 /bind 自动绑定或手动填写 chat_id",
            )

        rid_type = infer_receive_id_type(receive_id, config.get("receive_id_type"))

        start = time.monotonic()
        owns_client = client is None
        http = client or httpx.AsyncClient(timeout=_HTTP_TIMEOUT_SEC)
        try:
            # Incoming SMS uses clean phone-like plain text bubbles and chains via quote-reply within 30 min.
            if event.type == "sms_received":
                peer = str(event.payload.get("peer_number") or event.payload.get("raw_number") or "未知号码").strip()
                content = str(event.payload.get("content") or "")
                sim_label = str(
                    event.payload.get("sim_label") or event.payload.get("sim_display_label") or ""
                ).strip()
                tz = str(event.payload.get("_timezone") or DEFAULT_TIMEZONE)
                recv_iso = str(event.payload.get("created_at") or event.timestamp)
                sent_fmt = format_iso_in_timezone(str(event.payload.get("sms_timestamp") or ""), tz)
                recv_fmt = format_iso_in_timezone(recv_iso, tz)
                tz_tag = get_timezone_offset_tag(recv_iso, tz)
                if sent_fmt != "--" and recv_fmt != "--" and sent_fmt[:10] == recv_fmt[:10]:
                    recv_display = recv_fmt[11:]
                else:
                    recv_display = recv_fmt
                time_line = (
                    f"发信: {sent_fmt} · 送达: {recv_display} ({tz_tag})"
                    if sent_fmt != "--"
                    else f"送达: {recv_display} ({tz_tag})"
                )
                header_line = f"📩 {peer}  [{sim_label}]" if sim_label else f"📩 {peer}"
                sms_text = f"{header_line}\n{time_line}\n\n{content}"

                msg_id: str | None = None
                ok = False
                status_code: int | None = None
                detail = ""

                anchor_msg_id: str | None = None
                if self._link_repo is not None and event.modem_imei:
                    anchor_msg_id = self._link_repo.get_recent_anchor(
                        chat_id=receive_id,
                        modem_imei=event.modem_imei,
                        peer_number=peer,
                        within_sec=_SMS_CHAIN_WINDOW_SEC,
                    )

                if anchor_msg_id:
                    replied_id = await reply_feishu_app_message(
                        app_id=app_id,
                        app_secret=app_secret,
                        message_id=anchor_msg_id,
                        text=sms_text,
                        client=http,
                    )
                    if replied_id:
                        ok, status_code, detail, msg_id = True, 200, "飞书短信已引用回复至当前对话", replied_id

                if not ok:
                    ok, status_code, detail, msg_id = await send_feishu_app_message(
                        app_id=app_id,
                        app_secret=app_secret,
                        receive_id=receive_id,
                        receive_id_type=rid_type,
                        msg_type="text",
                        content_obj={"text": sms_text},
                        client=http,
                    )

                elapsed = round((time.monotonic() - start) * 1000.0, 1)
                if ok and msg_id and self._link_repo is not None and event.modem_imei and peer:
                    sms_id_raw = event.payload.get("id")
                    sms_id = int(sms_id_raw) if isinstance(sms_id_raw, int) else None
                    self._link_repo.save_link(
                        feishu_msg_id=msg_id,
                        chat_id=receive_id,
                        modem_imei=event.modem_imei,
                        peer_number=peer,
                        sms_id=sms_id,
                    )
                return NotificationResult(ok=ok, status_code=status_code, detail=detail, elapsed_ms=elapsed)

            # System events (calls, modem online/offline, test) remain interactive status cards.
            card = build_feishu_app_card(event)
            ok, status_code, detail, _msg_id = await send_feishu_app_message(
                app_id=app_id,
                app_secret=app_secret,
                receive_id=receive_id,
                receive_id_type=rid_type,
                msg_type="interactive",
                content_obj=card,
                client=http,
            )
            elapsed = round((time.monotonic() - start) * 1000.0, 1)
            return NotificationResult(ok=ok, status_code=status_code, detail=detail, elapsed_ms=elapsed)
        except Exception as exc:
            elapsed = round((time.monotonic() - start) * 1000.0, 1)
            return NotificationResult(ok=False, status_code=None, detail=str(exc), elapsed_ms=elapsed)
        finally:
            if owns_client:
                await http.aclose()


class FeishuAppBotService:
    """Runs the Feishu WebSocket long-connection listener for inbound SMS commands & card replies."""

    def __init__(
        self,
        *,
        notification_repo: NotificationRepository,
        link_repo: FeishuLinkRepository,
        modem_manager: "ModemManager",
    ) -> None:
        self._notif_repo = notification_repo
        self._link_repo = link_repo
        self._modem_manager = modem_manager

        self._main_loop: asyncio.AbstractEventLoop | None = None
        self._http_client: httpx.AsyncClient | None = None
        self._ws_thread: threading.Thread | None = None
        self._ws_loop: asyncio.AbstractEventLoop | None = None
        self._ws_client: Any = None
        self._ws_stop = threading.Event()

        self._active_channel_id: int | None = None
        self._active_creds: tuple[str, str] | None = None
        self._connected = False
        self._last_error: str | None = None

        self._dedup_lock = threading.Lock()
        self._seen_events: dict[str, float] = {}

    async def start(self) -> None:
        self._main_loop = asyncio.get_running_loop()
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(timeout=_HTTP_TIMEOUT_SEC)
        await self.reload()

    async def stop(self) -> None:
        await self._stop_ws()
        if self._http_client is not None:
            await self._http_client.aclose()
            self._http_client = None

    def get_status(self) -> dict[str, Any]:
        row = self._find_active_config_row()
        cfg = (row or {}).get("config") or {}
        return {
            "configured": row is not None,
            "channel_id": row["id"] if row else None,
            "channel_name": row["name"] if row else None,
            "app_id": cfg.get("app_id") if row else None,
            "bound_receive_id": cfg.get("receive_id") or None,
            "connected": self._connected,
            "last_error": self._last_error,
        }

    def _find_active_config_row(self) -> dict[str, Any] | None:
        for row in self._notif_repo.list_enabled():
            if row.get("channel_type") == "feishu_app":
                cfg = row.get("config") or {}
                if str(cfg.get("app_id", "")).strip() and str(cfg.get("app_secret", "")).strip():
                    return row
        return None

    async def reload(self) -> None:
        """Hot-reload WebSocket long connection whenever feishu_app config is added/edited/toggled."""
        if self._main_loop is None:
            return
        row = self._find_active_config_row()
        if row is None:
            await self._stop_ws()
            self._active_channel_id = None
            self._active_creds = None
            self._last_error = None
            return

        cfg = row.get("config") or {}
        creds = (str(cfg["app_id"]).strip(), str(cfg["app_secret"]).strip())
        self._active_channel_id = int(row["id"])

        if self._active_creds == creds and self._ws_thread is not None and self._ws_thread.is_alive():
            return

        await self._stop_ws()
        self._active_creds = creds
        self._last_error = None
        self._start_ws_thread(creds[0], creds[1])

    def _start_ws_thread(self, app_id: str, app_secret: str) -> None:
        self._ws_stop.clear()
        self._connected = False

        def _runner() -> None:
            import lark_oapi as lark
            import lark_oapi.ws.client as lwc

            ws_loop = asyncio.new_event_loop()
            asyncio.set_event_loop(ws_loop)
            self._ws_loop = ws_loop
            # lark_oapi.ws.client binds a module-level `loop`; point it at this dedicated thread's loop.
            lwc.loop = ws_loop

            handler = (
                lark.EventDispatcherHandler.builder("", "")
                .register_p2_im_message_receive_v1(self._on_message_receive_sync)
                .register_p2_card_action_trigger(self._on_card_action_sync)
                .register_p2_application_bot_menu_v6(self._on_bot_menu_sync)
                .build()
            )
            client = lark.ws.Client(
                app_id,
                app_secret,
                event_handler=handler,
                log_level=lark.LogLevel.WARNING,
                auto_reconnect=True,
            )
            self._ws_client = client

            async def _lifecycle() -> None:
                while not self._ws_stop.is_set():
                    try:
                        await client._connect()
                        self._connected = True
                        self._last_error = None
                        logger.info("Feishu app WebSocket long connection established (app_id=%s)", app_id)
                        ping_task = ws_loop.create_task(client._ping_loop())
                        try:
                            while not self._ws_stop.is_set() and client._conn is not None:
                                await asyncio.sleep(0.5)
                        finally:
                            ping_task.cancel()
                            try:
                                await ping_task
                            except (asyncio.CancelledError, Exception):
                                pass
                    except Exception as exc:
                        self._connected = False
                        self._last_error = str(exc)
                        if self._ws_stop.is_set():
                            break
                        logger.warning(
                            "Feishu app WS disconnected/failed (app_id=%s): %s; retrying in 5s",
                            app_id,
                            exc,
                        )
                        try:
                            await client._disconnect()
                        except Exception:
                            pass
                        for _ in range(10):
                            if self._ws_stop.is_set():
                                break
                            await asyncio.sleep(0.5)
                try:
                    await client._disconnect()
                except Exception:
                    pass
                self._connected = False

            try:
                ws_loop.run_until_complete(_lifecycle())
            except Exception as exc:
                self._connected = False
                self._last_error = str(exc)
                logger.exception("Feishu app WS thread exited unexpectedly")
            finally:
                try:
                    ws_loop.close()
                except Exception:
                    pass
                self._ws_loop = None
                self._ws_client = None

        self._ws_thread = threading.Thread(
            target=_runner, name="cellhub-feishu-ws", daemon=True
        )
        self._ws_thread.start()

    async def _stop_ws(self) -> None:
        self._ws_stop.set()
        self._connected = False
        ws_loop = self._ws_loop
        ws_client = self._ws_client
        if ws_loop is not None and ws_client is not None and not ws_loop.is_closed():
            try:
                ws_loop.call_soon_threadsafe(
                    lambda: ws_loop.create_task(ws_client._disconnect())
                )
            except RuntimeError:
                pass
        if self._ws_thread is not None and self._ws_thread.is_alive():
            await asyncio.to_thread(self._ws_thread.join, 3.0)
        self._ws_thread = None

    def _mark_seen(self, key: str) -> bool:
        """Return True if key was already processed within the last 5 minutes (idempotency guard)."""
        if not key:
            return False
        now = time.monotonic()
        with self._dedup_lock:
            stale = [k for k, ts in self._seen_events.items() if now - ts > 300.0]
            for k in stale:
                self._seen_events.pop(k, None)
            if key in self._seen_events:
                return True
            self._seen_events[key] = now
            return False

    def _check_authorized(self, row: dict[str, Any], open_id: str | None) -> bool:
        cfg = row.get("config") or {}
        allowed = parse_allowed_open_ids(cfg.get("allowed_open_ids"))
        if not allowed:
            return True
        return bool(open_id and open_id in allowed)

    def _resolve_worker(self, preferred_imei: str | None, channel_imei: str | None) -> "ModemWorker | None":
        target = preferred_imei or channel_imei
        if target:
            exact = self._modem_manager.get_worker(target)
            if exact is not None:
                return exact
            # Support short suffix match like @010819
            for m in self._modem_manager.list_modems():
                if m.get("connected") and str(m["imei"]).endswith(target):
                    return self._modem_manager.get_worker(str(m["imei"]))
            return None

        for m in self._modem_manager.list_modems():
            if m.get("connected"):
                w = self._modem_manager.get_worker(str(m["imei"]))
                if w is not None:
                    return w
        return None

    # --- Sync SDK callbacks (run in Feishu WS thread; dispatch async work to main loop) ---

    def _on_message_receive_sync(self, data: Any) -> None:
        header = getattr(data, "header", None)
        event_id = getattr(header, "event_id", None)
        event = getattr(data, "event", None)
        if event is None or event.message is None:
            return
        msg = event.message
        sender_id = getattr(getattr(event, "sender", None), "sender_id", None)
        open_id = getattr(sender_id, "open_id", None)
        dedup_key = f"msg:{event_id or msg.message_id}"
        if self._mark_seen(dedup_key):
            return

        if self._main_loop is None:
            return
        self._main_loop.call_soon_threadsafe(
            asyncio.create_task,
            self.handle_inbound_message(
                message_id=str(msg.message_id or ""),
                parent_id=str(msg.parent_id or ""),
                root_id=str(msg.root_id or ""),
                chat_id=str(msg.chat_id or ""),
                message_type=str(msg.message_type or ""),
                raw_content=str(msg.content or ""),
                sender_open_id=str(open_id or ""),
            ),
        )

    def _on_bot_menu_sync(self, data: Any) -> None:
        header = getattr(data, "header", None)
        event_id = getattr(header, "event_id", None)
        event = getattr(data, "event", None)
        if event is None:
            return
        op_id = getattr(getattr(event, "operator", None), "operator_id", None)
        open_id = str(getattr(op_id, "open_id", "") or "")
        event_key = str(getattr(event, "event_key", "") or "")
        if not open_id or not event_key:
            return
        if event_id and self._mark_seen(f"menu:{event_id}"):
            return
        if self._main_loop is not None:
            self._main_loop.call_soon_threadsafe(
                asyncio.create_task,
                self.handle_bot_menu(open_id=open_id, event_key=event_key),
            )

    def _on_card_action_sync(self, data: Any) -> Any:
        from lark_oapi.event.callback.model.p2_card_action_trigger import (
            CallBackToast,
            P2CardActionTriggerResponse,
        )

        event = getattr(data, "event", None)
        if event is None or event.action is None:
            return P2CardActionTriggerResponse()

        action = event.action
        val = action.value or {}
        form_val = action.form_value or {}
        action_name = val.get("action")
        if not action_name:
            if action.name == "compose_submit":
                action_name = "compose_sms"
            elif action.name == "reply_submit":
                action_name = "reply_sms"

        logger.info(
            "Feishu card action received: action=%r btn=%r form_keys=%s",
            action_name,
            action.name,
            list(form_val.keys()),
        )
        if action_name not in ("reply_sms", "compose_sms"):
            return P2CardActionTriggerResponse()

        row = self._find_active_config_row()
        if row is None:
            return P2CardActionTriggerResponse(
                {"toast": {"type": "error", "content": "CellHub 未启用飞书应用通道"}}
            )

        open_id = getattr(getattr(event, "operator", None), "open_id", None)
        if not self._check_authorized(row, open_id):
            return P2CardActionTriggerResponse(
                {"toast": {"type": "error", "content": "无权限发短信（不在白名单中）"}}
            )

        ctx = getattr(event, "context", None)
        open_msg_id = str(getattr(ctx, "open_message_id", "") or "")

        if action_name == "compose_sms":
            peer_number = re.sub(r"[\s\-()]", "", str(form_val.get("recipient") or "").strip())
            reply_text = str(form_val.get("sms_content") or "").strip()
            modem_imei = None
            if not peer_number:
                return P2CardActionTriggerResponse(
                    {"toast": {"type": "warning", "content": "请先输入收件号码"}}
                )
            if not re.match(r"^[0-9+*#]+$", peer_number):
                return P2CardActionTriggerResponse(
                    {"toast": {"type": "warning", "content": f"号码格式无效: {peer_number}"}}
                )
            if not reply_text:
                return P2CardActionTriggerResponse(
                    {"toast": {"type": "warning", "content": "请先输入短信正文"}}
                )
        else:
            reply_text = str(form_val.get("reply_content") or action.input_value or "").strip()
            peer_number = str(val.get("peer_number") or "").strip()
            modem_imei = str(val.get("modem_imei") or "").strip() or None
            if not reply_text:
                return P2CardActionTriggerResponse(
                    {"toast": {"type": "warning", "content": "请先输入回复内容"}}
                )
            if not peer_number:
                return P2CardActionTriggerResponse(
                    {"toast": {"type": "error", "content": "缺少目标手机号"}}
                )

        token_key = f"card:{getattr(event, 'token', '')}"
        if getattr(event, "token", None) and self._mark_seen(token_key):
            return P2CardActionTriggerResponse(
                {"toast": {"type": "info", "content": "请求已受理，请勿重复点击"}}
            )

        open_chat_id = str(getattr(ctx, "open_chat_id", "") or "")
        # Dispatch SMS sending asynchronously so Feishu receives callback ACK well within 3 seconds.
        if self._main_loop is not None:
            self._main_loop.call_soon_threadsafe(
                asyncio.create_task,
                self._send_sms_and_reply(
                    row=row,
                    chat_id=open_chat_id,
                    reply_to_msg_id=open_msg_id,
                    imei_hint=modem_imei,
                    recipient=peer_number,
                    content=reply_text,
                    use_reaction=False,
                ),
            )

        toast = CallBackToast({"type": "info", "content": f"⏳ 正在发送短信给 {peer_number}..."})
        resp = P2CardActionTriggerResponse()
        resp.toast = toast
        return resp

    # --- Async handlers executed on FastAPI's main event loop ---

    async def handle_inbound_message(
        self,
        *,
        message_id: str,
        parent_id: str,
        root_id: str,
        chat_id: str,
        message_type: str,
        raw_content: str,
        sender_open_id: str,
    ) -> None:
        row = self._find_active_config_row()
        if row is None or self._http_client is None:
            return
        cfg = row.get("config") or {}
        app_id = str(cfg.get("app_id", "")).strip()
        app_secret = str(cfg.get("app_secret", "")).strip()
        if not app_id or not app_secret:
            return

        if message_type != "text":
            return
        try:
            text = str(json.loads(raw_content).get("text", ""))
        except Exception:
            text = raw_content
        cleaned = _MENTION_RE.sub("", text).strip()
        if not cleaned:
            return

        async def _reply(reply_text: str) -> str | None:
            return await reply_feishu_app_message(
                app_id=app_id,
                app_secret=app_secret,
                message_id=message_id,
                text=reply_text,
                client=self._http_client,  # type: ignore[arg-type]
            )

        cmd_lower = cleaned.lower()
        if cmd_lower == "/whoami":
            await _reply(f"你的 open_id: {sender_open_id}\n当前会话 chat_id: {chat_id}")
            return

        if cmd_lower in ("/help", "帮助", "help"):
            await _reply(
                "CellHub 飞书短信用法：\n"
                "• 快捷发短信：直接发「号码 内容」，如 `10001 108` 或 `13800138000 你好`（发出后自动贴 ✅）\n"
                "• 回复短信：直接点飞书原生「回复」短信气泡打字即可（30 分钟内同号码自动引用串链，超时自动另起新消息）\n"
                "• 表单发短信：发「发」或单发一个号码，弹出可置顶卡片\n"
                "• 其他指令：/sms <号码> <内容> | /status（查状态）| /bind（绑会话）| /whoami"
            )
            return

        if not self._check_authorized(row, sender_open_id):
            await _reply("❌ 无操作权限（你的 open_id 不在允许发信白名单中）")
            return

        if cmd_lower in ("/bind", "绑定"):
            next_cfg = {**cfg, "receive_id": chat_id, "receive_id_type": "chat_id"}
            self._notif_repo.update(int(row["id"]), config=next_cfg)
            await _reply(f"✅ 已绑定当前会话 ({chat_id}) 作为 CellHub 通知推送目标！")
            return

        if cmd_lower in ("/status", "状态"):
            await _reply(self._format_status_text())
            return

        # 1. Explicit `/sms` or `发短信` command always takes precedence
        explicit = parse_sms_command(cleaned, allow_prefix_free=False)
        if explicit is not None:
            imei_hint, recipient, sms_body = explicit
            await self._send_sms_and_reply(
                row=row,
                chat_id=chat_id,
                reply_to_msg_id=message_id,
                imei_hint=imei_hint,
                recipient=recipient,
                content=sms_body,
                use_reaction=True,
            )
            return

        # 2. Native Feishu quote/reply to a previously pushed or sent SMS message
        # Checked BEFORE prefix-free `<number> <content>` so replying "13800138000 这是我号" goes to original sender.
        link = self._link_repo.get_link(parent_id) or self._link_repo.get_link(root_id)
        if link is not None:
            await self._send_sms_and_reply(
                row=row,
                chat_id=chat_id,
                reply_to_msg_id=message_id,
                imei_hint=str(link["modem_imei"]),
                recipient=str(link["peer_number"]),
                content=cleaned,
                use_reaction=True,
            )
            return

        # 3. Prefix-free shortcut: `<number> <content>` (e.g. `10001 108`)
        bare = parse_sms_command(cleaned, allow_prefix_free=True)
        if bare is not None:
            imei_hint, recipient, sms_body = bare
            await self._send_sms_and_reply(
                row=row,
                chat_id=chat_id,
                reply_to_msg_id=message_id,
                imei_hint=imei_hint,
                recipient=recipient,
                content=sms_body,
                use_reaction=True,
            )
            return

        # 4. Trigger pinnable compose card via keyword (`发`/`短信`/`发短信`/`/compose`) or standalone phone number
        if cmd_lower in ("发", "发短信", "短信", "/compose", "compose"):
            await send_feishu_app_message(
                app_id=app_id,
                app_secret=app_secret,
                receive_id=chat_id,
                receive_id_type="chat_id",
                msg_type="interactive",
                content_obj=build_feishu_compose_card(),
                client=self._http_client,
            )
            return

        compact_num = cleaned.replace("-", "").strip()
        if is_shortcut_phone_number(compact_num):
            await send_feishu_app_message(
                app_id=app_id,
                app_secret=app_secret,
                receive_id=chat_id,
                receive_id_type="chat_id",
                msg_type="interactive",
                content_obj=build_feishu_compose_card(prefill_recipient=compact_num),
                client=self._http_client,
            )
            return

    async def handle_bot_menu(self, *, open_id: str, event_key: str) -> None:
        """Handle optional Feishu bot custom bottom menu clicks (`application.bot.menu_v6`)."""
        row = self._find_active_config_row()
        if row is None or self._http_client is None:
            return
        cfg = row.get("config") or {}
        app_id = str(cfg.get("app_id", "")).strip()
        app_secret = str(cfg.get("app_secret", "")).strip()
        if not app_id or not app_secret:
            return

        if not self._check_authorized(row, open_id):
            await send_feishu_app_message(
                app_id=app_id,
                app_secret=app_secret,
                receive_id=open_id,
                receive_id_type="open_id",
                msg_type="text",
                content_obj={"text": "❌ 无操作权限（你的 open_id 不在允许发信白名单中）"},
                client=self._http_client,
            )
            return

        key = event_key.strip().lower()
        if "sms" in key or "compose" in key:
            await send_feishu_app_message(
                app_id=app_id,
                app_secret=app_secret,
                receive_id=open_id,
                receive_id_type="open_id",
                msg_type="interactive",
                content_obj=build_feishu_compose_card(),
                client=self._http_client,
            )
        elif "status" in key:
            await send_feishu_app_message(
                app_id=app_id,
                app_secret=app_secret,
                receive_id=open_id,
                receive_id_type="open_id",
                msg_type="text",
                content_obj={"text": self._format_status_text()},
                client=self._http_client,
            )
        else:
            await send_feishu_app_message(
                app_id=app_id,
                app_secret=app_secret,
                receive_id=open_id,
                receive_id_type="open_id",
                msg_type="text",
                content_obj={
                    "text": "CellHub 快捷操作：直接发送「号码 内容」（如 10001 108），或发「发」唤起发短信卡片。"
                },
                client=self._http_client,
            )

    def _format_status_text(self) -> str:
        modems = self._modem_manager.list_modems()
        if not modems:
            return "当前未检测到 EC20 模组。"
        lines = []
        for m in modems:
            st = "在线" if m.get("connected") else "离线"
            sim_tag = f" | 本机: {m['sim_display_label']}" if m.get("sim_display_label") else ""
            lines.append(
                f"• {m.get('model') or 'EC20'} ({m['imei']}) [{st}]{sim_tag}\n"
                f"  运营商: {m.get('operator_name') or '--'} {m.get('network_type') or ''} {m.get('band') or ''}\n"
                f"  信号: RSRP {m.get('rsrp') if m.get('rsrp') is not None else '--'} dBm / "
                f"CSQ {m.get('csq') if m.get('csq') is not None else '--'} | "
                f"温度: {m.get('temp_c') if m.get('temp_c') is not None else '--'}°C"
            )
        return "\n".join(lines)

    async def _send_sms_and_reply(
        self,
        *,
        row: dict[str, Any],
        chat_id: str,
        reply_to_msg_id: str,
        imei_hint: str | None,
        recipient: str,
        content: str,
        use_reaction: bool = True,
    ) -> None:
        cfg = row.get("config") or {}
        app_id = str(cfg.get("app_id", "")).strip()
        app_secret = str(cfg.get("app_secret", "")).strip()
        effective_chat_id = chat_id or str(cfg.get("receive_id", "")).strip()
        worker = self._resolve_worker(imei_hint, row.get("modem_imei"))

        if worker is None:
            if reply_to_msg_id and self._http_client is not None:
                await reply_feishu_app_message(
                    app_id=app_id,
                    app_secret=app_secret,
                    message_id=reply_to_msg_id,
                    text="❌ 发送失败：当前没有在线的 EC20 模组",
                    client=self._http_client,
                )
            return

        try:
            sent = await worker.send_sms(recipient, content)
            peer = str(sent["peer_number"])
            sms_id = int(sent["id"]) if sent.get("id") else None

            if use_reaction and reply_to_msg_id and self._http_client is not None:
                # Anchor the user's outbound message so incoming replies within 30 min quote it directly.
                if worker.imei:
                    self._link_repo.save_link(
                        feishu_msg_id=reply_to_msg_id,
                        chat_id=effective_chat_id,
                        modem_imei=worker.imei,
                        peer_number=peer,
                        sms_id=sms_id,
                    )
                reacted = await add_feishu_reaction(
                    app_id=app_id,
                    app_secret=app_secret,
                    message_id=reply_to_msg_id,
                    emoji_type="DONE",
                    client=self._http_client,
                )
                if not reacted:
                    await reply_feishu_app_message(
                        app_id=app_id,
                        app_secret=app_secret,
                        message_id=reply_to_msg_id,
                        text=f"✅ 已发送给 {peer}",
                        client=self._http_client,
                    )
            elif reply_to_msg_id and self._http_client is not None:
                preview = content if len(content) <= 80 else content[:80] + "..."
                seg_note = f"（{sent['segment_count']}段）" if sent.get("segment_count", 1) > 1 else ""
                ack_msg_id = await reply_feishu_app_message(
                    app_id=app_id,
                    app_secret=app_secret,
                    message_id=reply_to_msg_id,
                    text=f"✅ 已发送短信给 {peer}{seg_note}：\n{preview}",
                    client=self._http_client,
                )
                if ack_msg_id and worker.imei:
                    self._link_repo.save_link(
                        feishu_msg_id=ack_msg_id,
                        chat_id=effective_chat_id,
                        modem_imei=worker.imei,
                        peer_number=peer,
                        sms_id=sms_id,
                    )
        except Exception as exc:
            logger.exception("Feishu inbound SMS send failed (to=%s)", recipient)
            if reply_to_msg_id and self._http_client is not None:
                await reply_feishu_app_message(
                    app_id=app_id,
                    app_secret=app_secret,
                    message_id=reply_to_msg_id,
                    text=f"❌ 发送短信给 {recipient} 失败：{exc}",
                    client=self._http_client,
                )
