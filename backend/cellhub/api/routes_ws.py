"""WebSocket real-time event broadcasting (/ws/events) and Phase 2 audio placeholder (/ws/audio/{imei})."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Callable

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from cellhub.event_bus import Event, EventBus
from cellhub.voice.pcm_hook import PCM_CHANNELS, PCM_FRAME_MS, PCM_SAMPLE_RATE, PCM_SAMPLE_WIDTH

from .deps import AppContainer

logger = logging.getLogger(__name__)

router = APIRouter(tags=["websocket"])


@dataclass(eq=False)
class _WsClient:
    websocket: WebSocket
    imei_filter: str | None = None


class WebSocketHub:
    """Subscribes to EventBus and broadcasts JSON events to authenticated browser clients."""

    def __init__(self, event_bus: EventBus) -> None:
        self._event_bus = event_bus
        self._clients: set[_WsClient] = set()
        self._lock = asyncio.Lock()
        self._unsub: Callable[[], None] | None = None

    def start(self) -> None:
        self._unsub = self._event_bus.subscribe("*", self._broadcast)

    def stop(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    async def register(self, ws: WebSocket, imei_filter: str | None = None) -> _WsClient:
        client = _WsClient(websocket=ws, imei_filter=imei_filter)
        async with self._lock:
            self._clients.add(client)
        return client

    async def unregister(self, client: _WsClient) -> None:
        async with self._lock:
            self._clients.discard(client)

    async def _broadcast(self, event: Event) -> None:
        async with self._lock:
            targets = list(self._clients)
        if not targets:
            return

        payload = event.to_dict()
        dead: list[_WsClient] = []
        for client in targets:
            if client.imei_filter and event.modem_imei and client.imei_filter != event.modem_imei:
                continue
            try:
                await client.websocket.send_json(payload)
            except Exception:
                dead.append(client)

        if dead:
            async with self._lock:
                for client in dead:
                    self._clients.discard(client)


def _get_container(ws: WebSocket) -> AppContainer:
    return ws.app.state.container


@router.websocket("/ws/events")
async def ws_events(
    websocket: WebSocket,
    token: str | None = Query(default=None),
    imei: str | None = Query(default=None),
) -> None:
    container = _get_container(websocket)
    if container.auth.enabled and (not token or container.auth.verify_token(token) is None):
        await websocket.close(code=4401, reason="Unauthorized")
        return

    hub: WebSocketHub = websocket.app.state.ws_hub
    await websocket.accept()
    client = await hub.register(websocket, imei_filter=imei)

    try:
        # Send initial hello snapshot so UI knows the live stream is ready.
        await websocket.send_json(
            {
                "type": "ws_connected",
                "modem_imei": imei,
                "payload": {"online_modems": container.modem_manager.online_count()},
            }
        )
        while True:
            msg = await websocket.receive_text()
            if msg.strip().lower() == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    finally:
        await hub.unregister(client)


@router.websocket("/ws/audio/{imei}")
async def ws_audio_stream(
    websocket: WebSocket,
    imei: str,
    token: str | None = Query(default=None),
) -> None:
    """Full-duplex 8kHz 16-bit signed LE mono PCM stream bridged to EC20 USB Interface 1."""
    container = _get_container(websocket)
    if container.auth.enabled and (not token or container.auth.verify_token(token) is None):
        await websocket.close(code=4401, reason="Unauthorized")
        return

    worker = container.modem_manager.get_worker(imei)
    if worker is None or worker.audio_hook is None or worker.main_port is None:
        await websocket.accept()
        await websocket.send_json(
            {"type": "error", "code": "MODEM_OFFLINE", "detail": f"模组 {imei} 不在线"}
        )
        await websocket.close(code=4404, reason="Modem offline")
        return

    audio_hook = worker.audio_hook
    if not audio_hook.is_enabled:
        active = container.voice_service.get_active_call(imei)
        if active.get("state") in ("dialing", "alerting", "active"):
            try:
                await audio_hook.enable_pcm(worker.main_port)
            except Exception as exc:
                await websocket.accept()
                await websocket.send_json(
                    {"type": "error", "code": "PCM_ENABLE_FAILED", "detail": str(exc)}
                )
                await websocket.close(code=4500, reason="PCM enable failed")
                return
        else:
            await websocket.accept()
            await websocket.send_json(
                {
                    "type": "error",
                    "code": "NO_ACTIVE_CALL",
                    "detail": "当前没有进行中的通话，请先拨号或接听来电",
                }
            )
            await websocket.close(code=4409, reason="No active call")
            return

    await websocket.accept()
    loop = asyncio.get_running_loop()
    rx_queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=20)
    audio_hook.attach_ws_queue(loop, rx_queue)

    await websocket.send_json(
        {
            "type": "audio_ready",
            "modem_imei": imei,
            "sample_rate": PCM_SAMPLE_RATE,
            "channels": PCM_CHANNELS,
            "bits": PCM_SAMPLE_WIDTH * 8,
            "frame_ms": PCM_FRAME_MS,
        }
    )

    async def _downlink_sender() -> None:
        while True:
            chunk = await rx_queue.get()
            if chunk is None:
                break
            await websocket.send_bytes(chunk)

    async def _uplink_receiver() -> None:
        while True:
            msg = await websocket.receive()
            if msg["type"] == "websocket.disconnect":
                break
            raw_bytes = msg.get("bytes")
            if raw_bytes:
                audio_hook.feed_uplink_pcm(raw_bytes)
            else:
                text = msg.get("text")
                if text and text.strip().lower() == "ping":
                    await websocket.send_json({"type": "pong"})

    sender = asyncio.create_task(_downlink_sender())
    receiver = asyncio.create_task(_uplink_receiver())
    try:
        done, pending = await asyncio.wait(
            {sender, receiver}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        for task in pending:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        for task in done:
            try:
                task.result()
            except (WebSocketDisconnect, asyncio.CancelledError):
                pass
            except Exception as exc:
                logger.debug("[%s] Audio WS closed with error: %s", imei, exc)
    finally:
        audio_hook.detach_ws_queue(rx_queue)
        try:
            await websocket.close()
        except Exception:
            pass
