"""VoLTE voice call state machine coordinating Interface 2 signaling, Interface 3 CLCC polling, and Interface 1 PCM."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from cellhub.db.repositories import CallRepository, utc_now_iso
from cellhub.event_bus import EventBus
from cellhub.modem.at_session import AtCommandError, ModemDisconnectedError
from cellhub.modem.parsers import parse_clcc

if TYPE_CHECKING:
    from cellhub.modem.worker import ModemWorker

logger = logging.getLogger(__name__)

_DIAL_NUMBER_RE = re.compile(r"^[0-9+*#]+$")
_VALID_DTMF = frozenset("0123456789*#ABCD")
_CLCC_POLL_INTERVAL_SEC = 1.0
_CLIP_WAIT_DELAY_SEC = 0.8


@dataclass
class ActiveCall:
    call_id: int
    modem_imei: str
    sim_iccid: str
    direction: str  # "in" | "out"
    peer_number: str
    state: str  # "dialing" | "alerting" | "ringing" | "active"
    started_at: str
    answered_at: str | None = None
    audio_ready: bool = False
    ring_notified: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "modem_imei": self.modem_imei,
            "sim_iccid": self.sim_iccid,
            "direction": self.direction,
            "peer_number": self.peer_number,
            "state": self.state,
            "started_at": self.started_at,
            "answered_at": self.answered_at,
            "audio_ready": self.audio_ready,
        }


def _idle_state(imei: str) -> dict[str, Any]:
    return {
        "call_id": None,
        "modem_imei": imei,
        "sim_iccid": "",
        "direction": None,
        "peer_number": "",
        "state": "idle",
        "started_at": None,
        "answered_at": None,
        "audio_ready": False,
    }


def _calc_duration_sec(answered_at: str | None, ended_at: str) -> int:
    if not answered_at:
        return 0
    try:
        t0 = datetime.fromisoformat(answered_at)
        t1 = datetime.fromisoformat(ended_at)
        return max(0, int((t1 - t0).total_seconds()))
    except Exception:
        return 0


class VoiceCallService:
    """Manages active voice call lifecycle per modem IMEI and persists history to `calls` table."""

    def __init__(self, call_repo: CallRepository, event_bus: EventBus) -> None:
        self._repo = call_repo
        self._event_bus = event_bus
        self._active: dict[str, ActiveCall] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._clcc_tasks: dict[str, asyncio.Task[None]] = {}
        self._clip_fallback_tasks: dict[str, asyncio.Task[None]] = {}

    def _lock(self, imei: str) -> asyncio.Lock:
        lock = self._locks.get(imei)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[imei] = lock
        return lock

    def get_active_call(self, imei: str) -> dict[str, Any]:
        call = self._active.get(imei)
        return call.to_dict() if call is not None else _idle_state(imei)

    async def dial(self, worker: "ModemWorker", raw_number: str) -> dict[str, Any]:
        if worker.imei is None or worker.main_port is None:
            raise ModemDisconnectedError("Modem is offline")
        imei = worker.imei

        number = re.sub(r"[\s\-()]", "", raw_number.strip())
        if not number or not _DIAL_NUMBER_RE.match(number):
            raise ValueError(f"无效的拨号号码: {raw_number!r}")

        async with self._lock(imei):
            if imei in self._active:
                raise RuntimeError("当前已有进行中的通话，请先挂断")

            audio_ready = False
            if worker.audio_hook is not None:
                await worker.audio_hook.enable_pcm(worker.main_port)
                audio_ready = True

            try:
                await worker.main_port.aexecute(f"ATD{number};", timeout=8.0, retries=0, check=True)
            except Exception:
                if worker.audio_hook is not None:
                    await worker.audio_hook.disable_pcm(worker.main_port)
                raise

            now = utc_now_iso()
            row = self._repo.create_call(
                modem_imei=imei,
                sim_iccid=worker.sim_iccid,
                direction="out",
                peer_number=number,
                status="dialing",
                started_at=now,
            )
            call = ActiveCall(
                call_id=int(row["id"]),
                modem_imei=imei,
                sim_iccid=worker.sim_iccid,
                direction="out",
                peer_number=number,
                state="dialing",
                started_at=now,
                audio_ready=audio_ready,
            )
            self._active[imei] = call
            self._start_clcc_monitor(worker)
            payload = call.to_dict()

        await self._event_bus.publish("call_state", modem_imei=imei, payload=payload)
        return payload

    async def answer(self, worker: "ModemWorker") -> dict[str, Any]:
        if worker.imei is None or worker.main_port is None:
            raise ModemDisconnectedError("Modem is offline")
        imei = worker.imei

        async with self._lock(imei):
            call = self._active.get(imei)
            if call is None or call.state != "ringing":
                raise RuntimeError("当前没有待接听的来电")

            self._cancel_clip_fallback(imei)

            audio_ready = False
            if worker.audio_hook is not None:
                await worker.audio_hook.enable_pcm(worker.main_port)
                audio_ready = True

            try:
                await worker.main_port.aexecute("ATA", timeout=6.0, retries=0, check=True)
            except Exception:
                if worker.audio_hook is not None:
                    await worker.audio_hook.disable_pcm(worker.main_port)
                raise

            now = utc_now_iso()
            call.state = "active"
            call.answered_at = now
            call.audio_ready = audio_ready
            self._repo.update_call(call.call_id, status="active", answered_at=now)
            self._start_clcc_monitor(worker)
            payload = call.to_dict()

        await self._event_bus.publish("call_state", modem_imei=imei, payload=payload)
        return payload

    async def hangup(self, worker: "ModemWorker") -> dict[str, Any]:
        if worker.imei is None or worker.main_port is None:
            raise ModemDisconnectedError("Modem is offline")
        imei = worker.imei

        try:
            resp = await worker.main_port.aexecute("AT+CHUP", timeout=5.0, retries=0)
            if not resp.ok:
                await worker.main_port.aexecute("ATH", timeout=5.0, retries=0)
        except Exception as exc:
            logger.debug("[%s] hangup AT error (continuing cleanup): %s", imei, exc)

        return await self._finish_call(worker, local_hangup=True, reason="LOCAL_HANGUP")

    async def send_dtmf(self, worker: "ModemWorker", digit: str) -> None:
        if worker.imei is None or worker.main_port is None:
            raise ModemDisconnectedError("Modem is offline")
        d = digit.strip().upper()
        if len(d) != 1 or d not in _VALID_DTMF:
            raise ValueError(f"无效的 DTMF 按键: {digit!r}")
        call = self._active.get(worker.imei)
        if call is None or call.state != "active":
            raise RuntimeError("仅在通话接通后可发送按键音")
        try:
            await worker.main_port.aexecute(f'AT+VTS="{d}"', timeout=4.0, retries=0, check=True)
        except AtCommandError:
            # Some firmware variants accept unquoted AT+VTS=<digit>
            await worker.main_port.aexecute(f"AT+VTS={d}", timeout=4.0, retries=0, check=True)

    async def on_urc_ring(self, worker: "ModemWorker") -> None:
        if worker.imei is None:
            return
        imei = worker.imei
        created_new = False

        async with self._lock(imei):
            call = self._active.get(imei)
            if call is None:
                now = utc_now_iso()
                row = self._repo.create_call(
                    modem_imei=imei,
                    sim_iccid=worker.sim_iccid,
                    direction="in",
                    peer_number="未知号码",
                    status="ringing",
                    started_at=now,
                )
                call = ActiveCall(
                    call_id=int(row["id"]),
                    modem_imei=imei,
                    sim_iccid=worker.sim_iccid,
                    direction="in",
                    peer_number="未知号码",
                    state="ringing",
                    started_at=now,
                )
                self._active[imei] = call
                created_new = True
                self._start_clcc_monitor(worker)
                self._schedule_clip_fallback(imei)
                payload = call.to_dict()
            else:
                payload = call.to_dict()

        if created_new:
            await self._event_bus.publish("call_state", modem_imei=imei, payload=payload)

    async def on_urc_clip(self, worker: "ModemWorker", number: str) -> None:
        if worker.imei is None:
            return
        imei = worker.imei
        clean_num = number.strip() or "未知号码"
        should_notify_ring = False

        async with self._lock(imei):
            call = self._active.get(imei)
            if call is None:
                now = utc_now_iso()
                row = self._repo.create_call(
                    modem_imei=imei,
                    sim_iccid=worker.sim_iccid,
                    direction="in",
                    peer_number=clean_num,
                    status="ringing",
                    started_at=now,
                )
                call = ActiveCall(
                    call_id=int(row["id"]),
                    modem_imei=imei,
                    sim_iccid=worker.sim_iccid,
                    direction="in",
                    peer_number=clean_num,
                    state="ringing",
                    started_at=now,
                )
                self._active[imei] = call
                self._start_clcc_monitor(worker)
            elif call.peer_number != clean_num and clean_num != "未知号码":
                call.peer_number = clean_num
                self._repo.update_call(call.call_id, peer_number=clean_num)

            self._cancel_clip_fallback(imei)
            if not call.ring_notified:
                call.ring_notified = True
                should_notify_ring = True
            payload = call.to_dict()

        await self._event_bus.publish("call_state", modem_imei=imei, payload=payload)
        if should_notify_ring:
            await self._event_bus.publish(
                "call_ringing",
                modem_imei=imei,
                payload={"call_id": payload["call_id"], "number": clean_num},
            )

    async def on_urc_call_ended(self, worker: "ModemWorker", reason: str) -> None:
        if worker.imei is None:
            return
        await self._finish_call(worker, local_hangup=False, reason=reason)

    async def on_modem_offline(self, imei: str) -> None:
        self._cancel_clcc_monitor(imei)
        self._cancel_clip_fallback(imei)
        async with self._lock(imei):
            call = self._active.pop(imei, None)
            if call is None:
                return
            now = utc_now_iso()
            dur = _calc_duration_sec(call.answered_at, now)
            final_status = "completed" if call.answered_at else "failed"
            self._repo.update_call(call.call_id, status=final_status, ended_at=now, duration_sec=dur)
        await self._event_bus.publish("call_state", modem_imei=imei, payload=_idle_state(imei))

    def _schedule_clip_fallback(self, imei: str) -> None:
        self._cancel_clip_fallback(imei)

        async def _delayed_notify() -> None:
            try:
                await asyncio.sleep(_CLIP_WAIT_DELAY_SEC)
                should_emit = False
                caller = "未知号码"
                call_id = None
                async with self._lock(imei):
                    call = self._active.get(imei)
                    if call is not None and call.state == "ringing" and not call.ring_notified:
                        call.ring_notified = True
                        should_emit = True
                        caller = call.peer_number
                        call_id = call.call_id
                if should_emit:
                    await self._event_bus.publish(
                        "call_ringing",
                        modem_imei=imei,
                        payload={"call_id": call_id, "number": caller},
                    )
            except asyncio.CancelledError:
                pass

        self._clip_fallback_tasks[imei] = asyncio.create_task(_delayed_notify())

    def _cancel_clip_fallback(self, imei: str) -> None:
        t = self._clip_fallback_tasks.pop(imei, None)
        if t is not None and not t.done():
            t.cancel()

    def _start_clcc_monitor(self, worker: "ModemWorker") -> None:
        if worker.imei is None:
            return
        imei = worker.imei
        existing = self._clcc_tasks.get(imei)
        if existing is not None and not existing.done():
            return
        self._clcc_tasks[imei] = asyncio.create_task(
            self._clcc_loop(worker), name=f"cellhub-clcc-{imei}"
        )

    def _cancel_clcc_monitor(self, imei: str) -> None:
        t = self._clcc_tasks.pop(imei, None)
        if t is not None and not t.done():
            t.cancel()

    async def _clcc_loop(self, worker: "ModemWorker") -> None:
        assert worker.imei is not None
        imei = worker.imei
        empty_polls = 0

        try:
            while imei in self._active and worker.is_online:
                await asyncio.sleep(_CLCC_POLL_INTERVAL_SEC)
                if imei not in self._active or not worker.is_online:
                    break
                try:
                    resp = await worker.send_raw_at("AT+CLCC", port="aux", timeout=3.0)
                except ModemDisconnectedError:
                    break
                except Exception as exc:
                    logger.debug("[%s] CLCC poll transient error: %s", imei, exc)
                    continue

                if not resp.ok:
                    continue

                voice_calls = parse_clcc(resp.lines, voice_only=True)
                if not voice_calls:
                    empty_polls += 1
                    # Require 2 consecutive empty polls (~2s) to avoid race immediately after ATD
                    if empty_polls >= 2:
                        await self._finish_call(worker, local_hangup=False, reason="REMOTE_ENDED")
                        break
                    continue

                empty_polls = 0
                vc = voice_calls[0]
                changed_payload: dict[str, Any] | None = None

                async with self._lock(imei):
                    call = self._active.get(imei)
                    if call is None:
                        break
                    if vc.number and (call.peer_number in ("", "未知号码")):
                        call.peer_number = vc.number
                        self._repo.update_call(call.call_id, peer_number=vc.number)
                    if vc.state in ("dialing", "alerting", "ringing", "active") and vc.state != call.state:
                        call.state = vc.state
                        if vc.state == "active" and call.answered_at is None:
                            call.answered_at = utc_now_iso()
                            self._repo.update_call(
                                call.call_id, status="active", answered_at=call.answered_at
                            )
                        else:
                            self._repo.update_call(call.call_id, status=vc.state)
                        changed_payload = call.to_dict()

                if changed_payload is not None:
                    await self._event_bus.publish("call_state", modem_imei=imei, payload=changed_payload)
        except asyncio.CancelledError:
            pass

    async def _finish_call(
        self, worker: "ModemWorker", *, local_hangup: bool, reason: str
    ) -> dict[str, Any]:
        assert worker.imei is not None
        imei = worker.imei
        self._cancel_clip_fallback(imei)

        # Cancel CLCC task only if not running inside the CLCC task itself
        current = asyncio.current_task()
        clcc_task = self._clcc_tasks.pop(imei, None)
        if clcc_task is not None and clcc_task is not current and not clcc_task.done():
            clcc_task.cancel()

        missed_record: dict[str, Any] | None = None
        ended_record: dict[str, Any] | None = None

        async with self._lock(imei):
            call = self._active.pop(imei, None)
            if worker.audio_hook is not None:
                await worker.audio_hook.disable_pcm(worker.main_port)

            if call is not None:
                now = utc_now_iso()
                dur = _calc_duration_sec(call.answered_at, now)
                if call.answered_at is not None:
                    final_status = "completed"
                elif call.direction == "in":
                    final_status = "rejected" if local_hangup else "missed"
                else:
                    final_status = "completed" if local_hangup else "failed"

                ended_record = self._repo.update_call(
                    call.call_id, status=final_status, ended_at=now, duration_sec=dur
                )
                if final_status == "missed":
                    missed_record = ended_record

        idle = _idle_state(imei)
        await self._event_bus.publish("call_state", modem_imei=imei, payload=idle)
        await self._event_bus.publish(
            "call_ended",
            modem_imei=imei,
            payload={"reason": reason, "call": ended_record},
        )
        if missed_record is not None:
            await self._event_bus.publish("call_missed", modem_imei=imei, payload=missed_record)
        return idle
