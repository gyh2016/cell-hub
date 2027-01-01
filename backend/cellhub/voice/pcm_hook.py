"""USB Interface 1 (8kHz 16-bit mono PCM) full-duplex audio bridge for Quectel EC20.

Hardware contract verified on EC20CEFAGR08A03M4G (2c7c:0125):
- Interface 1 is shared between GNSS NMEA and USB PCM voice (Bulk IN=0x82, Bulk OUT=0x02).
- Before opening Interface 1 for voice, the AT port must issue:
    1) AT+QGPSCFG="outport","none"   (free Interface 1 from NMEA)
    2) AT+QPCMV=1,0                  (enable volatile USB PCM voice; must be reapplied after reboot)
- Audio format is fixed at 8000 Hz, 16-bit signed little-endian linear PCM, mono (16,000 B/s).
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import TYPE_CHECKING

from cellhub.usb.channel import UsbChannelError, UsbDisconnectedError

if TYPE_CHECKING:
    from cellhub.modem.at_session import AtPortSession
    from cellhub.usb.channel import UsbBulkChannel, UsbModemDevice

logger = logging.getLogger(__name__)

PCM_SAMPLE_RATE = 8000
PCM_SAMPLE_WIDTH = 2  # 16-bit signed little-endian
PCM_CHANNELS = 1
PCM_BYTES_PER_SEC = PCM_SAMPLE_RATE * PCM_SAMPLE_WIDTH * PCM_CHANNELS  # 16,000 B/s
PCM_FRAME_MS = 20
PCM_FRAME_BYTES = int(PCM_BYTES_PER_SEC * PCM_FRAME_MS / 1000)  # 320 bytes
_MAX_TX_BUFFER_BYTES = PCM_FRAME_BYTES * 12  # ~240ms cap to keep voice latency tight


class PcmAudioHook:
    """Manages on-demand Interface 1 PCM voice streaming and single-client WebSocket attachment."""

    def __init__(self, usb_device: "UsbModemDevice", interface_num: int = 1) -> None:
        self._usb_device = usb_device
        self.interface_num = interface_num
        self._channel: "UsbBulkChannel | None" = None
        self._enabled = False

        self._op_lock = asyncio.Lock()
        self._stop_event = threading.Event()
        self._rx_thread: threading.Thread | None = None
        self._tx_thread: threading.Thread | None = None

        self._ws_lock = threading.Lock()
        self._ws_loop: asyncio.AbstractEventLoop | None = None
        self._ws_rx_queue: asyncio.Queue[bytes | None] | None = None

        self._tx_lock = threading.Lock()
        self._tx_buf = bytearray()
        self._tx_leftover = b""
        self._tx_has_streamed = False

    @property
    def is_enabled(self) -> bool:
        return self._enabled and self._channel is not None and self._channel.is_open

    async def enable_pcm(self, main_at: "AtPortSession") -> "UsbBulkChannel":
        """Switch modem to USB PCM voice mode, claim Interface 1, and start I/O threads."""
        async with self._op_lock:
            if self.is_enabled and self._channel is not None:
                return self._channel

            resp_gps = await main_at.aexecute('AT+QGPSCFG="outport","none"', timeout=4.0, retries=1)
            if not resp_gps.ok:
                logger.debug("AT+QGPSCFG outport=none returned %s (continuing)", resp_gps.status)

            await main_at.aexecute("AT+QPCMV=1,0", timeout=4.0, retries=1, check=True)

            channel = await asyncio.to_thread(self._usb_device.open_channel, self.interface_num)
            await asyncio.to_thread(channel.drain, 6, 30)

            self._channel = channel
            self._enabled = True
            self._stop_event.clear()
            with self._tx_lock:
                self._tx_buf.clear()
                self._tx_leftover = b""
                self._tx_has_streamed = False

            self._rx_thread = threading.Thread(
                target=self._rx_loop, name=f"cellhub-pcm-rx-if{self.interface_num}", daemon=True
            )
            self._tx_thread = threading.Thread(
                target=self._tx_loop, name=f"cellhub-pcm-tx-if{self.interface_num}", daemon=True
            )
            self._rx_thread.start()
            self._tx_thread.start()
            logger.info("Enabled EC20 USB PCM audio on Interface %d", self.interface_num)
            return channel

    async def disable_pcm(self, main_at: "AtPortSession | None" = None) -> None:
        """Stop PCM I/O threads, detach any WebSocket listener, release Interface 1, and send AT+QPCMV=0,0."""
        async with self._op_lock:
            was_enabled = self._enabled or self._channel is not None
            self._enabled = False
            self._stop_event.set()
            self._notify_ws_eof()

            for t in (self._rx_thread, self._tx_thread):
                if t is not None and t.is_alive():
                    await asyncio.to_thread(t.join, 1.5)
            self._rx_thread = None
            self._tx_thread = None

            if self._channel is not None:
                ch = self._channel
                self._channel = None
                await asyncio.to_thread(ch.close)

            with self._tx_lock:
                self._tx_buf.clear()
                self._tx_leftover = b""
                self._tx_has_streamed = False

            if was_enabled and main_at is not None and main_at.is_alive:
                try:
                    await main_at.aexecute("AT+QPCMV=0,0", timeout=3.0, retries=0)
                except Exception:
                    pass
            if was_enabled:
                logger.info("Disabled EC20 USB PCM audio on Interface %d", self.interface_num)

    def attach_ws_queue(
        self, loop: asyncio.AbstractEventLoop, rx_queue: asyncio.Queue[bytes | None]
    ) -> None:
        """Attach one exclusive WebSocket audio client; gracefully closes any prior listener."""
        prev_loop: asyncio.AbstractEventLoop | None = None
        prev_queue: asyncio.Queue[bytes | None] | None = None
        with self._ws_lock:
            prev_loop = self._ws_loop
            prev_queue = self._ws_rx_queue
            self._ws_loop = loop
            self._ws_rx_queue = rx_queue

        if prev_loop is not None and prev_queue is not None and prev_queue is not rx_queue:
            self._push_to_queue_threadsafe(prev_loop, prev_queue, None)

        with self._tx_lock:
            self._tx_buf.clear()
            self._tx_leftover = b""
            self._tx_has_streamed = False

    def detach_ws_queue(self, rx_queue: asyncio.Queue[bytes | None]) -> None:
        with self._ws_lock:
            if self._ws_rx_queue is rx_queue:
                self._ws_rx_queue = None
                self._ws_loop = None
        with self._tx_lock:
            self._tx_buf.clear()
            self._tx_leftover = b""
            self._tx_has_streamed = False

    def feed_uplink_pcm(self, data: bytes) -> None:
        """Push browser-captured 8kHz s16le mono PCM bytes into the bounded uplink buffer."""
        if not data or not self._enabled:
            return
        with self._tx_lock:
            chunk = self._tx_leftover + data
            rem = len(chunk) % PCM_SAMPLE_WIDTH
            if rem:
                self._tx_leftover = chunk[-rem:]
                chunk = chunk[:-rem]
            else:
                self._tx_leftover = b""
            if not chunk:
                return
            self._tx_buf.extend(chunk)
            self._tx_has_streamed = True
            if len(self._tx_buf) > _MAX_TX_BUFFER_BYTES:
                drop = len(self._tx_buf) - _MAX_TX_BUFFER_BYTES
                drop += drop % PCM_SAMPLE_WIDTH
                del self._tx_buf[:drop]

    def _notify_ws_eof(self) -> None:
        with self._ws_lock:
            loop = self._ws_loop
            q = self._ws_rx_queue
            self._ws_loop = None
            self._ws_rx_queue = None
        if loop is not None and q is not None:
            self._push_to_queue_threadsafe(loop, q, None)

    @staticmethod
    def _push_to_queue_threadsafe(
        loop: asyncio.AbstractEventLoop,
        q: asyncio.Queue[bytes | None],
        item: bytes | None,
    ) -> None:
        def _put() -> None:
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(item)
            except asyncio.QueueFull:
                pass

        try:
            loop.call_soon_threadsafe(_put)
        except RuntimeError:
            pass

    def _rx_loop(self) -> None:
        leftover = b""
        while not self._stop_event.is_set():
            ch = self._channel
            if ch is None or not ch.is_open:
                break
            try:
                raw = ch.read(size=1024, timeout_ms=150)
            except UsbDisconnectedError:
                logger.warning("USB PCM Interface %d disconnected during RX", self.interface_num)
                self._notify_ws_eof()
                break
            except UsbChannelError as exc:
                if not self._stop_event.is_set():
                    logger.warning("USB PCM Interface %d RX error: %s", self.interface_num, exc)
                break

            if not raw:
                continue

            chunk = leftover + raw
            rem = len(chunk) % PCM_SAMPLE_WIDTH
            if rem:
                leftover = chunk[-rem:]
                chunk = chunk[:-rem]
            else:
                leftover = b""
            if not chunk:
                continue

            with self._ws_lock:
                loop = self._ws_loop
                q = self._ws_rx_queue
            if loop is not None and q is not None:
                self._push_to_queue_threadsafe(loop, q, chunk)

    def _tx_loop(self) -> None:
        interval = PCM_FRAME_BYTES / PCM_BYTES_PER_SEC  # 0.02s
        next_ts = time.monotonic()

        while not self._stop_event.is_set():
            ch = self._channel
            if ch is None or not ch.is_open:
                break

            frame: bytes | None = None
            with self._tx_lock:
                avail = len(self._tx_buf)
                if avail >= PCM_FRAME_BYTES:
                    frame = bytes(self._tx_buf[:PCM_FRAME_BYTES])
                    del self._tx_buf[:PCM_FRAME_BYTES]
                elif avail > 0:
                    frame = bytes(self._tx_buf) + b"\x00" * (PCM_FRAME_BYTES - avail)
                    self._tx_buf.clear()
                elif self._tx_has_streamed:
                    # Keep modem uplink audio clock smooth during brief network jitter
                    frame = b"\x00" * PCM_FRAME_BYTES

            if frame is not None:
                try:
                    ch.write(frame, timeout_ms=500)
                except UsbDisconnectedError:
                    logger.warning("USB PCM Interface %d disconnected during TX", self.interface_num)
                    break
                except UsbChannelError as exc:
                    if not self._stop_event.is_set():
                        logger.debug("USB PCM Interface %d TX write skipped: %s", self.interface_num, exc)

            next_ts += interval
            sleep_for = next_ts - time.monotonic()
            if sleep_for > 0:
                time.sleep(sleep_for)
            elif sleep_for < -0.25:
                next_ts = time.monotonic()
