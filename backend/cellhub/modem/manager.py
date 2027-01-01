"""ModemManager: USB bus hot-plug scanner and multi-modem worker pool."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from cellhub.config import Settings
from cellhub.db.repositories import ModemRepository, SimProfileRepository
from cellhub.event_bus import EventBus
from cellhub.usb.scanner import scan_usb_devices

from .worker import ModemWorker

if TYPE_CHECKING:
    from cellhub.sms.service import SmsService
    from cellhub.voice.call_service import VoiceCallService

logger = logging.getLogger(__name__)


class ModemManager:
    """Polls USB bus by physical path (Bus + Port Path) and manages independent ModemWorker instances."""

    def __init__(
        self,
        *,
        settings: Settings,
        modem_repo: ModemRepository,
        sms_service: "SmsService",
        event_bus: EventBus,
        sim_repo: SimProfileRepository | None = None,
        voice_service: "VoiceCallService | None" = None,
    ) -> None:
        self._settings = settings
        self._modem_repo = modem_repo
        self._sim_repo = sim_repo
        self._sms_service = sms_service
        self._voice_service = voice_service
        self._event_bus = event_bus

        self._workers_by_path: dict[str, ModemWorker] = {}
        self._workers_by_imei: dict[str, ModemWorker] = {}
        self._starting_paths: set[str] = set()
        self._backoff_until: dict[str, float] = {}
        self._fail_counts: dict[str, int] = {}

        self._scan_task: asyncio.Task[None] | None = None
        self._stopping = False

    def get_worker(self, imei: str) -> ModemWorker | None:
        worker = self._workers_by_imei.get(imei)
        if worker is not None and worker.is_online:
            return worker
        return None

    def online_count(self) -> int:
        return sum(1 for w in self._workers_by_imei.values() if w.is_online)

    def list_modems(self) -> list[dict[str, Any]]:
        """Return all known modems from SQLite merged with live online worker status and SIM profile."""
        rows = self._modem_repo.list_modems()
        sim_map = self._sim_repo.get_map() if self._sim_repo is not None else {}
        for row in rows:
            worker = self._workers_by_imei.get(row["imei"])
            row["connected"] = bool(worker and worker.is_online)
            iccid = (row.get("sim_iccid") or "").strip()
            prof = sim_map.get(iccid) if iccid else None
            row["sim_phone_number"] = prof["phone_number"] if prof else ""
            row["sim_alias"] = prof["alias"] if prof else ""
            row["sim_display_label"] = prof["display_label"] if prof else ""
            row["sim_profile_source"] = prof["source"] if prof else None
        return rows

    async def start(self) -> None:
        self._stopping = False
        self._modem_repo.mark_all_offline()
        self._scan_task = asyncio.create_task(self._scan_loop(), name="cellhub-usb-scanner")
        logger.info(
            "ModemManager started (VID=%#06x PID=%#06x scan=%.1fs poll=%.1fs)",
            self._settings.usb_vid,
            self._settings.usb_pid,
            self._settings.usb_scan_interval,
            self._settings.poll_interval,
        )

    async def stop(self) -> None:
        self._stopping = True
        if self._scan_task is not None and not self._scan_task.done():
            self._scan_task.cancel()
            try:
                await self._scan_task
            except asyncio.CancelledError:
                pass
        self._scan_task = None

        workers = list(self._workers_by_path.values())
        await asyncio.gather(*(w.stop(mark_offline=True) for w in workers), return_exceptions=True)
        self._workers_by_path.clear()
        self._workers_by_imei.clear()
        logger.info("ModemManager stopped")

    def _handle_worker_offline(self, worker: ModemWorker) -> None:
        if self._workers_by_path.get(worker.usb_path) is worker:
            self._workers_by_path.pop(worker.usb_path, None)
        if worker.imei and self._workers_by_imei.get(worker.imei) is worker:
            self._workers_by_imei.pop(worker.imei, None)

    async def _scan_loop(self) -> None:
        while not self._stopping:
            try:
                await self._scan_once()
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("USB bus scan error")
            try:
                await asyncio.sleep(self._settings.usb_scan_interval)
            except asyncio.CancelledError:
                break

    async def _scan_once(self) -> None:
        devices = await asyncio.to_thread(
            scan_usb_devices, self._settings.usb_vid, self._settings.usb_pid
        )
        present_paths = {d.usb_path for d in devices}

        # Clean backoff entries for unplugged paths
        for stale in list(self._backoff_until):
            if stale not in present_paths:
                self._backoff_until.pop(stale, None)
                self._fail_counts.pop(stale, None)

        # Trigger cleanup if an active worker's USB path vanished before read failed
        for path, worker in list(self._workers_by_path.items()):
            if path not in present_paths and worker.is_online:
                logger.info("USB path %s vanished from bus; stopping worker %s", path, worker.imei)
                asyncio.create_task(worker.stop(mark_offline=True))

        now = time.monotonic()
        for dev_info in devices:
            path = dev_info.usb_path
            if path in self._workers_by_path or path in self._starting_paths:
                continue
            if now < self._backoff_until.get(path, 0.0):
                continue
            self._starting_paths.add(path)
            asyncio.create_task(self._attach_device(path), name=f"cellhub-attach-{path}")

    async def _attach_device(self, usb_path: str) -> None:
        loop = asyncio.get_running_loop()
        worker = ModemWorker(
            usb_path=usb_path,
            settings=self._settings,
            modem_repo=self._modem_repo,
            sim_repo=self._sim_repo,
            sms_service=self._sms_service,
            voice_service=self._voice_service,
            event_bus=self._event_bus,
            loop=loop,
            on_offline=self._handle_worker_offline,
        )
        try:
            imei = await worker.start()
            if self._stopping:
                await worker.stop(mark_offline=False)
                return
            self._workers_by_path[usb_path] = worker
            self._workers_by_imei[imei] = worker
            self._fail_counts.pop(usb_path, None)
            self._backoff_until.pop(usb_path, None)
        except Exception as exc:
            fails = self._fail_counts.get(usb_path, 0) + 1
            self._fail_counts[usb_path] = fails
            delay = min(15.0, 2.0 * fails)
            self._backoff_until[usb_path] = time.monotonic() + delay
            logger.warning(
                "Failed to attach EC20 at USB %s (attempt %d, retry in %.0fs): %s",
                usb_path,
                fails,
                delay,
                exc,
            )
        finally:
            self._starting_paths.discard(usb_path)
