"""In-process asynchronous Event Bus decoupling modem events from WebSocket & notifiers."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

EventCallback = Callable[["Event"], Awaitable[None]]


@dataclass(frozen=True)
class Event:
    type: str
    modem_imei: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "modem_imei": self.modem_imei,
            "payload": self.payload,
            "timestamp": self.timestamp,
        }


class EventBus:
    """Lightweight async pub/sub bus with per-subscriber error isolation."""

    def __init__(self) -> None:
        self._subscribers: dict[str, list[EventCallback]] = defaultdict(list)

    def subscribe(self, event_type: str, callback: EventCallback) -> Callable[[], None]:
        """Subscribe to a specific event type or '*' for all events. Returns an unsubscribe fn."""
        self._subscribers[event_type].append(callback)

        def unsubscribe() -> None:
            handlers = self._subscribers.get(event_type)
            if handlers and callback in handlers:
                handlers.remove(callback)

        return unsubscribe

    async def publish(
        self,
        event_type: str,
        modem_imei: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> Event:
        event = Event(type=event_type, modem_imei=modem_imei, payload=payload or {})
        handlers = list(self._subscribers.get(event_type, ())) + list(self._subscribers.get("*", ()))
        if not handlers:
            return event

        async def _invoke(cb: EventCallback) -> None:
            try:
                await cb(event)
            except Exception:
                logger.exception("EventBus subscriber %r failed for event %s", cb, event_type)

        await asyncio.gather(*(_invoke(h) for h in handlers))
        return event
