"""EventBus subscriber dispatching modem events to configured Feishu / Webhook notifiers."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable

import httpx

from cellhub.db.repositories import (
    FeishuLinkRepository,
    ModemRepository,
    NotificationRepository,
    SettingsRepository,
    SimProfileRepository,
)
from cellhub.event_bus import Event, EventBus
from cellhub.timezone_util import DEFAULT_TIMEZONE

from .base import NotificationResult
from .channels import get_notifier
from .feishu_app import FeishuAppNotifier

logger = logging.getLogger(__name__)

SUBSCRIBED_EVENTS = (
    "sms_received",
    "call_ringing",
    "call_missed",
    "modem_offline",
    "modem_online",
)

_RETRY_DELAYS = (0.5, 1.5)
_RING_DEDUP_WINDOW_SEC = 20.0


class NotificationDispatcher:
    """Dynamically reads enabled channels from SQLite and forwards matching events with retries."""

    def __init__(
        self,
        event_bus: EventBus,
        repo: NotificationRepository,
        link_repo: FeishuLinkRepository | None = None,
        sim_repo: SimProfileRepository | None = None,
        modem_repo: ModemRepository | None = None,
        settings_repo: SettingsRepository | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._event_bus = event_bus
        self._repo = repo
        self._link_repo = link_repo
        self._sim_repo = sim_repo
        self._modem_repo = modem_repo
        self._settings_repo = settings_repo
        self._external_client = http_client
        self._client: httpx.AsyncClient | None = None
        self._unsubscribers: list[Callable[[], None]] = []
        self._recent_rings: dict[tuple[str, str], float] = {}
        self._pending_tasks: set[asyncio.Task[None]] = set()

    def start(self) -> None:
        if self._external_client is None and self._client is None:
            self._client = httpx.AsyncClient(timeout=10.0)
        for ev_type in SUBSCRIBED_EVENTS:
            self._unsubscribers.append(self._event_bus.subscribe(ev_type, self._handle_event))

    def stop(self) -> None:
        for unsub in self._unsubscribers:
            unsub()
        self._unsubscribers.clear()
        for task in list(self._pending_tasks):
            task.cancel()
        self._pending_tasks.clear()
        if self._client is not None:
            client = self._client
            self._client = None
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(client.aclose())
            except RuntimeError:
                pass

    def _get_client(self) -> httpx.AsyncClient | None:
        return self._external_client or self._client

    def _is_duplicate_ring(self, event: Event) -> bool:
        if event.type != "call_ringing":
            return False
        caller = str(event.payload.get("number") or "")
        # Wait for +CLIP caller number if this is a bare RING without number when VoiceCallService handles dedup;
        # still guard bursts with a 20s sliding window per (imei, caller).
        key = (event.modem_imei or "", caller)
        now = time.monotonic()
        # Prune stale keys
        for k in [k for k, ts in self._recent_rings.items() if now - ts > _RING_DEDUP_WINDOW_SEC * 2]:
            self._recent_rings.pop(k, None)
        last = self._recent_rings.get(key)
        if last is not None and now - last < _RING_DEDUP_WINDOW_SEC:
            return True
        self._recent_rings[key] = now
        return False

    def _current_timezone(self) -> str:
        if self._settings_repo is None:
            return DEFAULT_TIMEZONE
        return self._settings_repo.get("timezone", DEFAULT_TIMEZONE) or DEFAULT_TIMEZONE

    def _enrich_event_with_sim(self, event: Event) -> Event:
        tz = self._current_timezone()
        enriched: dict[str, Any] = {**event.payload, "_timezone": tz}

        if self._sim_repo is not None and not (
            enriched.get("sim_label") or enriched.get("sim_display_label")
        ):
            iccid = str(enriched.get("sim_iccid") or "").strip()
            if not iccid and event.modem_imei and self._modem_repo is not None:
                modem = self._modem_repo.get_modem(event.modem_imei)
                if modem:
                    iccid = str(modem.get("sim_iccid") or "").strip()
            if iccid:
                prof = self._sim_repo.get(iccid)
                if prof and prof["display_label"]:
                    enriched.update(
                        {
                            "sim_iccid": iccid,
                            "sim_alias": prof["alias"],
                            "sim_phone_number": prof["phone_number"],
                            "sim_label": prof["display_label"],
                        }
                    )

        return Event(
            type=event.type,
            modem_imei=event.modem_imei,
            payload=enriched,
            timestamp=event.timestamp,
        )

    async def _handle_event(self, event: Event) -> None:
        if self._is_duplicate_ring(event):
            return

        channels = self._repo.list_enabled()
        if not channels:
            return

        enriched_event = self._enrich_event_with_sim(event)
        for row in channels:
            if row.get("modem_imei") and enriched_event.modem_imei and row["modem_imei"] != enriched_event.modem_imei:
                continue
            if enriched_event.type not in row.get("events", []):
                continue
            # Dispatch asynchronously so slow external webhooks never stall SMS/URC handling.
            task = asyncio.create_task(self._deliver_with_retry(row, enriched_event))
            self._pending_tasks.add(task)
            task.add_done_callback(self._pending_tasks.discard)

    def _build_notifier(self, channel_type: str):
        if channel_type == "feishu_app":
            return FeishuAppNotifier(link_repo=self._link_repo)
        return get_notifier(channel_type)

    async def _deliver_with_retry(self, row: dict[str, Any], event: Event) -> None:
        channel_type = str(row["channel_type"])
        notifier = self._build_notifier(channel_type)
        if notifier is None:
            logger.warning("Unknown notification channel_type=%r (id=%s)", channel_type, row["id"])
            return

        config = row.get("config") or {}
        client = self._get_client()
        attempts = 1 + len(_RETRY_DELAYS)

        for attempt in range(attempts):
            try:
                if client is not None:
                    result = await notifier.send(event, config, client=client)  # type: ignore[call-arg]
                else:
                    result = await notifier.send(event, config)
            except TypeError:
                result = await notifier.send(event, config)
            except Exception as exc:
                result = NotificationResult(ok=False, status_code=None, detail=str(exc))

            if result.ok:
                logger.info(
                    "Notification delivered: channel=%r (%s) event=%s (%.1fms)",
                    row["name"],
                    channel_type,
                    event.type,
                    result.elapsed_ms,
                )
                return

            if attempt < len(_RETRY_DELAYS):
                logger.warning(
                    "Notification channel=%r failed (attempt %d/%d): %s; retrying...",
                    row["name"],
                    attempt + 1,
                    attempts,
                    result.detail,
                )
                await asyncio.sleep(_RETRY_DELAYS[attempt])
            else:
                logger.error(
                    "Notification channel=%r gave up after %d attempts for %s: %s",
                    row["name"],
                    attempts,
                    event.type,
                    result.detail,
                )

    async def send_test(self, notification_id: int) -> NotificationResult:
        """Send a synchronous test notification for the given channel config (even if disabled)."""
        row = self._repo.get(notification_id)
        if row is None:
            return NotificationResult(ok=False, status_code=404, detail="通知配置不存在")
        notifier = self._build_notifier(str(row["channel_type"]))
        if notifier is None:
            return NotificationResult(
                ok=False, status_code=400, detail=f"不支持的渠道类型: {row['channel_type']}"
            )
        test_event = Event(
            type="notification_test",
            modem_imei=row.get("modem_imei"),
            payload={"channel_name": row["name"], "_timezone": self._current_timezone()},
        )
        client = self._get_client()
        try:
            if client is not None:
                return await notifier.send(test_event, row.get("config") or {}, client=client)  # type: ignore[call-arg]
            return await notifier.send(test_event, row.get("config") or {})
        except TypeError:
            return await notifier.send(test_event, row.get("config") or {})
