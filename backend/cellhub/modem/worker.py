"""ModemWorker managing one physical EC20 device's dual AT ports, polling, URC dispatch, and self-healing."""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import pty
import select
import threading
import time
import tty
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable

from cellhub.config import Settings
from cellhub.db.repositories import ModemRepository, SimProfileRepository, utc_now_iso
from cellhub.event_bus import EventBus
from cellhub.usb.channel import UsbChannelError, UsbDisconnectedError, UsbModemDevice
from cellhub.voice.pcm_hook import PcmAudioHook

if TYPE_CHECKING:
    from cellhub.sms.service import SmsService
    from cellhub.voice.call_service import VoiceCallService

from .at_session import AtPortSession, AtResponse, ModemDisconnectedError
from .parsers import (
    parse_ati,
    parse_clip_urc,
    parse_cmti_urc,
    parse_cnum,
    parse_cops,
    parse_cpin,
    parse_csq,
    parse_ims_status,
    parse_qtemp,
    parse_reg_status,
    parse_serving_cell,
    parse_single_value,
)

logger = logging.getLogger(__name__)


class ModemWorker:
    """Owns a single EC20 USB device across Interface 2 (main AT/URC), Interface 3 (aux AT), and Interface 1 (voice)."""

    def __init__(
        self,
        *,
        usb_path: str,
        settings: Settings,
        modem_repo: ModemRepository,
        sms_service: "SmsService",
        event_bus: EventBus,
        loop: asyncio.AbstractEventLoop,
        sim_repo: SimProfileRepository | None = None,
        voice_service: "VoiceCallService | None" = None,
        on_offline: Callable[["ModemWorker"], None] | None = None,
    ) -> None:
        self.usb_path = usb_path
        self._settings = settings
        self._modem_repo = modem_repo
        self._sim_repo = sim_repo
        self._sms_service = sms_service
        self._voice_service = voice_service
        self._event_bus = event_bus
        self._loop = loop
        self._on_offline = on_offline

        self.imei: str | None = None
        self.sim_iccid: str = ""
        self._cnum_probed_iccids: set[str] = set()
        self.status: dict[str, Any] = {}

        self._usb_device: UsbModemDevice | None = None
        self.main_port: AtPortSession | None = None
        self.aux_port: AtPortSession | None = None
        self.audio_hook: PcmAudioHook | None = None

        # Exclusive lock on Interface 3 shared by status polling, AT console, and Phase 2 lpac PTY bridge.
        self._aux_exclusive_lock = asyncio.Lock()
        self._urc_queue: asyncio.Queue[str] = asyncio.Queue()
        self._poll_task: asyncio.Task[None] | None = None
        self._urc_task: asyncio.Task[None] | None = None
        self._closing = False
        self._closed = False
        self._online = False

    @property
    def is_online(self) -> bool:
        return self._online and not self._closing and not self._closed

    async def start(self) -> str:
        """Open dual USB interfaces, read IMEI/ICCID, initialize modem, sync SMS, and start polling."""
        try:
            usb_dev = await asyncio.to_thread(
                UsbModemDevice.open_device,
                self.usb_path,
                self._settings.usb_vid,
                self._settings.usb_pid,
            )
            self._usb_device = usb_dev

            ch_main = await asyncio.to_thread(usb_dev.open_channel, self._settings.usb_intf_main)
            ch_aux = await asyncio.to_thread(usb_dev.open_channel, self._settings.usb_intf_aux)

            # Reserve Interface 1 reference for Phase 2 PCM voice (does NOT claim it in Phase 1).
            self.audio_hook = PcmAudioHook(usb_dev, interface_num=self._settings.usb_intf_audio)

            self.main_port = AtPortSession(
                ch_main,
                name=f"{self.usb_path}-main",
                on_urc=self._enqueue_urc_from_thread,
                on_disconnect=self._on_port_disconnect_from_thread,
            ).start()

            self.aux_port = AtPortSession(
                ch_aux,
                name=f"{self.usb_path}-aux",
                on_urc=lambda line: logger.debug("[%s/aux] URC: %s", self.usb_path, line),
                on_disconnect=self._on_port_disconnect_from_thread,
            ).start()

            await self._initialize_modem()
            assert self.imei is not None

            self._online = True
            self._urc_task = asyncio.create_task(
                self._urc_loop(), name=f"cellhub-urc-{self.imei}"
            )

            # Initial full status collection & publish online event
            snapshot = await self.refresh_status(publish_status=False)
            await self._event_bus.publish("modem_online", modem_imei=self.imei, payload=snapshot)
            await self._event_bus.publish("modem_status", modem_imei=self.imei, payload=snapshot)

            # Sync existing SMS from ME/SM and clean storage to prevent overflow
            try:
                await self.sync_sms()
            except Exception:
                logger.exception("[%s] Initial SMS storage sync failed", self.imei)

            self._poll_task = asyncio.create_task(
                self._poll_loop(), name=f"cellhub-poll-{self.imei}"
            )
            logger.info("ModemWorker started for IMEI=%s on USB %s", self.imei, self.usb_path)
            return self.imei
        except Exception:
            await self.stop(mark_offline=False)
            raise

    async def _initialize_modem(self) -> None:
        assert self.main_port is not None and self.aux_port is not None

        # Handshake both AT interfaces and disable echo.
        await self.aux_port.aexecute("AT", timeout=4.0, retries=2, check=True)
        await self.main_port.aexecute("AT", timeout=4.0, retries=2, check=True)
        await self.aux_port.aexecute("ATE0", timeout=3.0, retries=1)
        await self.main_port.aexecute("ATE0", timeout=3.0, retries=1)

        # Read IMEI as business primary key (retry once if modem is still booting).
        imei: str | None = None
        for _ in range(3):
            gsn = await self.aux_port.aexecute("AT+GSN", timeout=4.0, retries=1)
            candidate = parse_single_value(gsn.lines)
            if candidate and candidate.isdigit() and len(candidate) >= 14:
                imei = candidate
                break
            await asyncio.sleep(0.5)
        if not imei:
            raise RuntimeError(f"Failed to read valid IMEI from USB {self.usb_path}")
        self.imei = imei

        # Critical EC20 USB initialization verified on real hardware:
        # Default urcport is "uart1"; must switch to "usbat" so Interface 2 receives +CMTI / RING / +CLIP.
        for cmd in (
            'AT+QURCCFG="urcport","usbat"',
            "AT+CMGF=0",
            "AT+CNMI=2,1,0,0,0",
            "AT+CLIP=1",
        ):
            resp = await self.main_port.aexecute(cmd, timeout=4.0, retries=1)
            if not resp.ok:
                logger.warning("[%s] Init command %r returned %s", self.imei, cmd, resp.status)

    def _enqueue_urc_from_thread(self, line: str) -> None:
        if self._closing or self._closed:
            return
        try:
            self._loop.call_soon_threadsafe(self._urc_queue.put_nowait, line)
        except RuntimeError:
            pass

    def _on_port_disconnect_from_thread(self, exc: Exception) -> None:
        if self._closing or self._closed:
            return
        logger.warning("[%s] USB port disconnected (%s): %s", self.imei or self.usb_path, self.usb_path, exc)
        try:
            self._loop.call_soon_threadsafe(self._schedule_disconnect)
        except RuntimeError:
            pass

    def _schedule_disconnect(self) -> None:
        if self._closing or self._closed:
            return
        asyncio.create_task(self.stop(mark_offline=True))

    async def _urc_loop(self) -> None:
        while not self._closing:
            try:
                line = await self._urc_queue.get()
            except asyncio.CancelledError:
                break

            try:
                await self._handle_urc(line)
            except ModemDisconnectedError:
                self._schedule_disconnect()
                break
            except Exception:
                logger.exception("[%s] Error handling URC %r", self.imei, line)

    async def _handle_urc(self, line: str) -> None:
        assert self.imei is not None and self.main_port is not None

        await self._event_bus.publish(
            "urc_raw", modem_imei=self.imei, payload={"line": line, "port": "main"}
        )

        cmti = parse_cmti_urc(line)
        if cmti is not None:
            mem, index = cmti
            logger.info("[%s] Incoming SMS URC: mem=%s index=%d", self.imei, mem, index)
            await self._sms_service.handle_cmti(
                modem_imei=self.imei,
                sim_iccid=self.sim_iccid,
                main_port=self.main_port,
                mem=mem,
                index=index,
            )
            return

        if line == "RING":
            if self._voice_service is not None:
                await self._voice_service.on_urc_ring(self)
            else:
                await self._event_bus.publish("call_ringing", modem_imei=self.imei, payload={"number": None})
            return

        clip = parse_clip_urc(line)
        if clip is not None:
            number, addr_type = clip
            if self._voice_service is not None:
                await self._voice_service.on_urc_clip(self, number)
            else:
                await self._event_bus.publish(
                    "call_ringing",
                    modem_imei=self.imei,
                    payload={"number": number, "addr_type": addr_type},
                )
            return

        if line in ("NO CARRIER", "BUSY", "NO ANSWER"):
            if self._voice_service is not None:
                await self._voice_service.on_urc_call_ended(self, line)
            else:
                await self._event_bus.publish(
                    "call_ended", modem_imei=self.imei, payload={"reason": line}
                )

    async def _poll_loop(self) -> None:
        fast_polls_remaining = 5
        while not self._closing:
            try:
                # Poll faster right after boot/reconnect until cellular + IMS registration settles.
                needs_fast = (
                    fast_polls_remaining > 0
                    and not self.status.get("airplane_mode")
                    and (
                        self.status.get("reg_status") not in ("registered_home", "registered_roaming")
                        or not self.status.get("ims_registered")
                    )
                )
                delay = min(4.0, self._settings.poll_interval) if needs_fast else self._settings.poll_interval
                if needs_fast:
                    fast_polls_remaining -= 1
                await asyncio.sleep(delay)
                if self._closing:
                    break
                await self.refresh_status(publish_status=True)
                if self.imei:
                    await self._sms_service.flush_stale_concat(self.imei, max_age_sec=60)
            except asyncio.CancelledError:
                break
            except ModemDisconnectedError:
                self._schedule_disconnect()
                break
            except Exception:
                logger.exception("[%s] Status polling cycle failed", self.imei)

    async def refresh_status(self, *, publish_status: bool = True) -> dict[str, Any]:
        """Query full modem/network/radio metrics over Interface 3 and persist to SQLite."""
        if self.aux_port is None or self.imei is None:
            raise ModemDisconnectedError("Modem worker is not initialized")

        async with self._aux_exclusive_lock:
            aux = self.aux_port
            ati = parse_ati((await aux.aexecute("ATI", timeout=3.0)).lines)
            qgmr = parse_single_value((await aux.aexecute("AT+QGMR", timeout=3.0)).lines)
            cpin = parse_cpin((await aux.aexecute("AT+CPIN?", timeout=3.0)).lines)
            iccid = parse_single_value(
                (await aux.aexecute("AT+QCCID", timeout=3.0)).lines, prefix="+QCCID:"
            )
            imsi = parse_single_value((await aux.aexecute("AT+CIMI", timeout=3.0)).lines)
            cfun_raw = parse_single_value(
                (await aux.aexecute("AT+CFUN?", timeout=3.0)).lines, prefix="+CFUN:"
            )
            qtemp = parse_qtemp((await aux.aexecute("AT+QTEMP", timeout=3.0)).lines)
            cops = parse_cops((await aux.aexecute("AT+COPS?", timeout=3.0)).lines)
            csq = parse_csq((await aux.aexecute("AT+CSQ", timeout=3.0)).lines)
            creg = parse_reg_status((await aux.aexecute("AT+CREG?", timeout=3.0)).lines, prefix="+CREG:")
            cereg = parse_reg_status((await aux.aexecute("AT+CEREG?", timeout=3.0)).lines, prefix="+CEREG:")
            ims = parse_ims_status((await aux.aexecute('AT+QCFG="ims"', timeout=3.0)).lines)
            qeng_resp = await aux.aexecute('AT+QENG="servingcell"', timeout=4.0)
            serving = parse_serving_cell(qeng_resp.lines)

            clean_iccid = (iccid or "").strip() if cpin == "READY" else ""
            # Probe AT+CNUM once per ICCID if no profile exists yet (never overwrites manual entry).
            if (
                clean_iccid
                and self._sim_repo is not None
                and clean_iccid not in self._cnum_probed_iccids
            ):
                self._cnum_probed_iccids.add(clean_iccid)
                existing_profile = self._sim_repo.get(clean_iccid)
                if existing_profile is None or not existing_profile["phone_number"]:
                    cnum_resp = await aux.aexecute("AT+CNUM", timeout=3.0, retries=0)
                    detected_num = parse_cnum(cnum_resp.lines) if cnum_resp.ok else None
                    if detected_num:
                        self._sim_repo.save_cnum_if_missing(clean_iccid, detected_num)

        self.sim_iccid = clean_iccid
        airplane_mode = cfun_raw in ("0", "4")

        network_type = cops.get("network_type")
        if serving and serving.rat == "LTE" and serving.duplex:
            network_type = f"LTE {serving.duplex}"
        elif serving and serving.rat:
            network_type = serving.rat

        reg_status = cereg["status"] if cereg["registered"] else creg["status"]

        snapshot_payload = {
            "collected_at": utc_now_iso(),
            "cfun": cfun_raw,
            "temp_sensors": qtemp.sensors,
            "csq": csq,
            "creg": creg,
            "cereg": cereg,
            "ims": ims,
            "cops": cops,
            "serving_cell": serving.to_dict() if serving else None,
            "ports": {
                "main_interface": self._settings.usb_intf_main,
                "main_alive": bool(self.main_port and self.main_port.is_alive),
                "aux_interface": self._settings.usb_intf_aux,
                "aux_alive": bool(self.aux_port and self.aux_port.is_alive),
                "audio_interface": self._settings.usb_intf_audio,
                "audio_enabled": bool(self.audio_hook and self.audio_hook.is_enabled),
            },
        }

        record = self._modem_repo.upsert_modem(
            self.imei,
            {
                "usb_path": self.usb_path,
                "status": "online",
                "manufacturer": ati.get("manufacturer"),
                "model": ati.get("model"),
                "firmware": qgmr or ati.get("revision"),
                "imsi": imsi,
                "sim_iccid": self.sim_iccid or None,
                "sim_status": cpin,
                "operator_name": cops.get("operator"),
                "network_type": network_type,
                "reg_status": reg_status,
                "ims_registered": ims["registered"],
                "csq": csq["rssi_raw"],
                "rsrp": serving.rsrp if serving else None,
                "rsrq": serving.rsrq if serving else None,
                "rssi": serving.rssi if serving else csq["rssi_dbm"],
                "sinr": serving.sinr if serving else None,
                "band": serving.band if serving else None,
                "temp_c": qtemp.temp_c,
                "airplane_mode": airplane_mode,
                "status_json": snapshot_payload,
            },
        )
        self._attach_sim_profile(record)
        self.status = record
        if publish_status:
            await self._event_bus.publish("modem_status", modem_imei=self.imei, payload=record)
        return record

    def _attach_sim_profile(self, record: dict[str, Any]) -> None:
        iccid = (record.get("sim_iccid") or "").strip()
        profile = self._sim_repo.get(iccid) if (self._sim_repo is not None and iccid) else None
        record["sim_phone_number"] = profile["phone_number"] if profile else ""
        record["sim_alias"] = profile["alias"] if profile else ""
        record["sim_display_label"] = profile["display_label"] if profile else ""
        record["sim_profile_source"] = profile["source"] if profile else None

    async def sync_sms(self) -> list[dict[str, Any]]:
        if self.main_port is None or self.imei is None:
            raise ModemDisconnectedError("Main AT port unavailable")
        return await self._sms_service.sync_storage(
            modem_imei=self.imei,
            sim_iccid=self.sim_iccid,
            main_port=self.main_port,
        )

    async def send_sms(self, to_number: str, content: str) -> dict[str, Any]:
        if self.main_port is None or self.imei is None:
            raise ModemDisconnectedError("Main AT port unavailable")
        return await self._sms_service.send_sms(
            modem_imei=self.imei,
            sim_iccid=self.sim_iccid,
            main_port=self.main_port,
            to_number=to_number,
            content=content,
        )

    async def reboot(self) -> None:
        """Trigger soft reboot via AT+CFUN=1,1; ModemManager will auto-reconnect once re-enumerated."""
        if self.aux_port is None or self.imei is None:
            raise ModemDisconnectedError("Modem unavailable")
        self._modem_repo.set_status(self.imei, "rebooting")
        await self._event_bus.publish(
            "modem_status",
            modem_imei=self.imei,
            payload={**self.status, "status": "rebooting"},
        )
        async with self._aux_exclusive_lock:
            try:
                await self.aux_port.aexecute("AT+CFUN=1,1", timeout=5.0, retries=0)
            except ModemDisconnectedError:
                pass

    async def set_airplane_mode(self, enabled: bool) -> dict[str, Any]:
        if self.aux_port is None or self.imei is None:
            raise ModemDisconnectedError("Modem unavailable")
        cmd = "AT+CFUN=0" if enabled else "AT+CFUN=1"
        async with self._aux_exclusive_lock:
            await self.aux_port.aexecute(cmd, timeout=10.0, retries=0, check=True)
        await asyncio.sleep(1.0)
        return await self.refresh_status(publish_status=True)

    async def send_raw_at(
        self, command: str, port: str = "aux", timeout: float = 5.0
    ) -> AtResponse:
        """Execute a raw AT command from the Web AT console (defaults to Interface 3)."""
        cmd = command.strip()
        if not cmd:
            raise ValueError("AT command cannot be empty")
        if port == "main":
            if self.main_port is None:
                raise ModemDisconnectedError("Main AT port unavailable")
            return await self.main_port.aexecute(cmd, timeout=timeout, retries=0)
        if self.aux_port is None:
            raise ModemDisconnectedError("Aux AT port unavailable")
        async with self._aux_exclusive_lock:
            return await self.aux_port.aexecute(cmd, timeout=timeout, retries=0)

    @asynccontextmanager
    async def acquire_aux_pty_bridge(self) -> AsyncIterator[str]:
        """[Phase 2 eSIM Contract] Exclusively lease Interface 3 as a dynamic PTY for `lpac`.

        Acquires `_aux_exclusive_lock` (pausing Interface 3 status polling and AT console),
        suspends `aux_port`'s reader thread, bridges Interface 3 Bulk IN/OUT to a temporary PTY,
        and yields the slave path suitable for `LPAC_APDU_AT_DEVICE`.
        """
        if self.aux_port is None:
            raise ModemDisconnectedError("Aux AT port unavailable")

        async with self._aux_exclusive_lock:
            await asyncio.to_thread(self.aux_port.pause_reader, 3.0)
            master_fd, slave_fd = pty.openpty()
            tty.setraw(slave_fd)
            slave_path = os.ttyname(slave_fd)
            stop_pump = threading.Event()
            channel = self.aux_port.channel

            def _usb_to_pty() -> None:
                while not stop_pump.is_set():
                    try:
                        data = channel.read(timeout_ms=150)
                        if data:
                            os.write(master_fd, data)
                    except UsbDisconnectedError:
                        stop_pump.set()
                        break
                    except (UsbChannelError, OSError):
                        time.sleep(0.05)

            def _pty_to_usb() -> None:
                while not stop_pump.is_set():
                    readable, _, _ = select.select([master_fd], [], [], 0.15)
                    if not readable:
                        continue
                    try:
                        data = os.read(master_fd, 512)
                    except OSError as exc:
                        if exc.errno == errno.EIO:
                            time.sleep(0.05)
                            continue
                        break
                    if not data:
                        time.sleep(0.05)
                        continue
                    try:
                        channel.write(data, timeout_ms=2000)
                    except UsbChannelError:
                        stop_pump.set()
                        break

            t_in = threading.Thread(target=_usb_to_pty, daemon=True)
            t_out = threading.Thread(target=_pty_to_usb, daemon=True)
            t_in.start()
            t_out.start()
            try:
                yield slave_path
            finally:
                stop_pump.set()
                t_in.join(timeout=1.0)
                t_out.join(timeout=1.0)
                for fd in (master_fd, slave_fd):
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                await asyncio.to_thread(self.aux_port.resume_reader)

    async def refresh_sim_after_profile_switch(self) -> str | None:
        """[Phase 2 eSIM Contract] Cycle AT+CFUN=0 -> AT+CFUN=1 and return refreshed ICCID."""
        await self.set_airplane_mode(True)
        await asyncio.sleep(1.0)
        record = await self.set_airplane_mode(False)
        return record.get("sim_iccid")

    async def stop(self, *, mark_offline: bool = True) -> None:
        if self._closing or self._closed:
            return
        self._closing = True
        self._online = False

        for task in (self._poll_task, self._urc_task):
            if task is not None and not task.done():
                task.cancel()
        for task in (self._poll_task, self._urc_task):
            if task is not None:
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        self._poll_task = None
        self._urc_task = None

        if self.audio_hook is not None:
            await self.audio_hook.disable_pcm(None)
        if self._voice_service is not None and self.imei:
            await self._voice_service.on_modem_offline(self.imei)

        if self.main_port is not None:
            await asyncio.to_thread(self.main_port.stop)
            self.main_port = None
        if self.aux_port is not None:
            await asyncio.to_thread(self.aux_port.stop)
            self.aux_port = None
        if self._usb_device is not None:
            await asyncio.to_thread(self._usb_device.close_all)
            self._usb_device = None

        self._closed = True
        if mark_offline and self.imei:
            self._modem_repo.set_status(self.imei, "offline")
            await self._event_bus.publish(
                "modem_offline",
                modem_imei=self.imei,
                payload={"imei": self.imei, "usb_path": self.usb_path},
            )
            logger.info("ModemWorker marked offline: IMEI=%s USB=%s", self.imei, self.usb_path)

        if self._on_offline is not None:
            try:
                self._on_offline(self)
            except Exception:
                logger.exception("Error in ModemWorker offline callback")
