"""User-space libusb Bulk IN/OUT channel management for Quectel EC20 interfaces."""

from __future__ import annotations

import errno
import logging
import threading

import usb.core
import usb.util

from .scanner import UsbDeviceInfo, find_device_by_path

logger = logging.getLogger(__name__)

# USB CDC ACM SET_CONTROL_LINE_STATE (bit0=DTR, bit1=RTS)
_CDC_REQ_TYPE_CLASS_IFACE = 0x21
_CDC_SET_CONTROL_LINE_STATE = 0x22
_LINE_STATE_DTR_RTS = 0x0003
_LINE_STATE_OFF = 0x0000

_DISCONNECT_ERRNOS = {
    errno.ENODEV,
    errno.EIO,
    errno.ENOENT,
    errno.EPIPE,
    errno.ENXIO,
    errno.ESHUTDOWN if hasattr(errno, "ESHUTDOWN") else -1,
    errno.EPROTO if hasattr(errno, "EPROTO") else -1,
}


class UsbChannelError(RuntimeError):
    """Base error for USB channel operations."""


class UsbBusyError(UsbChannelError):
    """Raised when a USB interface is already claimed by another process or driver."""


class UsbDisconnectedError(UsbChannelError):
    """Raised when the underlying USB device has been unplugged or reset."""


def _is_timeout_error(exc: usb.core.USBError) -> bool:
    if isinstance(exc, usb.core.USBTimeoutError):
        return True
    if exc.errno == errno.ETIMEDOUT:
        return True
    # libusb LIBUSB_ERROR_TIMEOUT is -7
    if getattr(exc, "backend_error_code", None) == -7:
        return True
    return False


def _is_disconnect_error(exc: usb.core.USBError) -> bool:
    if exc.errno in _DISCONNECT_ERRNOS:
        return True
    # libusb error codes: -1 (IO), -4 (NO_DEVICE), -5 (NOT_FOUND), -9 (PIPE)
    if getattr(exc, "backend_error_code", None) in (-1, -4, -5, -9):
        return True
    return False


def _find_bulk_endpoint(intf: usb.core.Interface, direction: int) -> usb.core.Endpoint | None:
    """Explicitly filter by ENDPOINT_TYPE_BULK to skip EC20's leading Interrupt IN endpoints."""
    return usb.util.find_descriptor(
        intf,
        custom_match=lambda e: (
            usb.util.endpoint_direction(e.bEndpointAddress) == direction
            and usb.util.endpoint_type(e.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK
        ),
    )


class UsbBulkChannel:
    """Owns one claimed USB interface and its Bulk IN/OUT endpoints."""

    def __init__(
        self,
        dev: usb.core.Device,
        interface_num: int,
        usb_path: str = "",
        owner: "UsbModemDevice | None" = None,
    ) -> None:
        self._dev = dev
        self.interface_num = interface_num
        self.usb_path = usb_path
        self._owner = owner
        self._ep_in: usb.core.Endpoint | None = None
        self._ep_out: usb.core.Endpoint | None = None
        self._write_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._opened = False

    @property
    def is_open(self) -> bool:
        return self._opened

    @property
    def ep_in_address(self) -> int | None:
        return int(self._ep_in.bEndpointAddress) if self._ep_in is not None else None

    @property
    def ep_out_address(self) -> int | None:
        return int(self._ep_out.bEndpointAddress) if self._ep_out is not None else None

    @property
    def max_packet_size(self) -> int:
        if self._ep_in is None:
            return 512
        return max(int(self._ep_in.wMaxPacketSize), 512)

    def _set_line_state(self, value: int) -> None:
        try:
            self._dev.ctrl_transfer(
                _CDC_REQ_TYPE_CLASS_IFACE,
                _CDC_SET_CONTROL_LINE_STATE,
                value,
                self.interface_num,
                None,
                timeout=1000,
            )
        except usb.core.USBError:
            pass

    def open(self) -> "UsbBulkChannel":
        with self._state_lock:
            if self._opened:
                return self

            # Detach kernel serial driver (e.g., Linux `option`) when present; ignore on Synology/macOS.
            try:
                if self._dev.is_kernel_driver_active(self.interface_num):
                    logger.info(
                        "Detaching kernel driver from USB %s interface %d",
                        self.usb_path,
                        self.interface_num,
                    )
                    self._dev.detach_kernel_driver(self.interface_num)
            except (NotImplementedError, usb.core.USBError) as exc:
                logger.debug(
                    "detach_kernel_driver skipped on USB %s interface %d: %s",
                    self.usb_path,
                    self.interface_num,
                    exc,
                )

            try:
                cfg = self._dev.get_active_configuration()
            except usb.core.USBError:
                self._dev.set_configuration()
                cfg = self._dev.get_active_configuration()

            try:
                intf = cfg[(self.interface_num, 0)]
            except (KeyError, IndexError) as exc:
                raise UsbChannelError(
                    f"USB {self.usb_path} does not expose interface {self.interface_num}"
                ) from exc

            try:
                usb.util.claim_interface(self._dev, self.interface_num)
            except usb.core.USBError as exc:
                if exc.errno in (errno.EBUSY, errno.EACCES) or getattr(
                    exc, "backend_error_code", None
                ) in (-3, -6):
                    raise UsbBusyError(
                        f"Cannot claim USB {self.usb_path} interface {self.interface_num}: {exc}"
                    ) from exc
                if _is_disconnect_error(exc):
                    raise UsbDisconnectedError(
                        f"USB {self.usb_path} disconnected while claiming interface {self.interface_num}: {exc}"
                    ) from exc
                raise UsbChannelError(
                    f"Failed to claim USB {self.usb_path} interface {self.interface_num}: {exc}"
                ) from exc

            ep_in = _find_bulk_endpoint(intf, usb.util.ENDPOINT_IN)
            ep_out = _find_bulk_endpoint(intf, usb.util.ENDPOINT_OUT)
            if ep_in is None or ep_out is None:
                try:
                    usb.util.release_interface(self._dev, self.interface_num)
                except usb.core.USBError:
                    pass
                raise UsbChannelError(
                    f"USB {self.usb_path} interface {self.interface_num} missing Bulk IN/OUT endpoints"
                )

            self._ep_in = ep_in
            self._ep_out = ep_out
            self._set_line_state(_LINE_STATE_DTR_RTS)
            self._opened = True
            logger.info(
                "Opened USB %s interface %d (BULK IN=%#04x, OUT=%#04x)",
                self.usb_path,
                self.interface_num,
                self.ep_in_address,
                self.ep_out_address,
            )
            return self

    def read(self, size: int | None = None, timeout_ms: int = 200) -> bytes:
        ep_in = self._ep_in
        if not self._opened or ep_in is None:
            raise UsbDisconnectedError(f"Interface {self.interface_num} is closed")

        read_len = size or self.max_packet_size
        try:
            data = ep_in.read(read_len, timeout=timeout_ms)
            return bytes(data) if data else b""
        except usb.core.USBError as exc:
            if _is_timeout_error(exc):
                return b""
            if _is_disconnect_error(exc):
                raise UsbDisconnectedError(
                    f"USB {self.usb_path} interface {self.interface_num} read failed: {exc}"
                ) from exc
            raise UsbChannelError(
                f"USB {self.usb_path} interface {self.interface_num} read error: {exc}"
            ) from exc

    def write(self, data: bytes, timeout_ms: int = 2000) -> int:
        ep_out = self._ep_out
        if not self._opened or ep_out is None:
            raise UsbDisconnectedError(f"Interface {self.interface_num} is closed")

        with self._write_lock:
            try:
                written = ep_out.write(data, timeout=timeout_ms)
                return int(written)
            except usb.core.USBError as exc:
                if _is_disconnect_error(exc):
                    raise UsbDisconnectedError(
                        f"USB {self.usb_path} interface {self.interface_num} write failed: {exc}"
                    ) from exc
                raise UsbChannelError(
                    f"USB {self.usb_path} interface {self.interface_num} write error: {exc}"
                ) from exc

    def drain(self, max_reads: int = 8, timeout_ms: int = 50) -> bytes:
        """Drain any stale buffered bytes left in the modem Bulk IN FIFO."""
        chunks = bytearray()
        for _ in range(max_reads):
            chunk = self.read(timeout_ms=timeout_ms)
            if not chunk:
                break
            chunks.extend(chunk)
        return bytes(chunks)

    def close(self) -> None:
        with self._state_lock:
            if not self._opened:
                return
            self._opened = False
            self._set_line_state(_LINE_STATE_OFF)
            try:
                usb.util.release_interface(self._dev, self.interface_num)
            except usb.core.USBError:
                pass
            self._ep_in = None
            self._ep_out = None
            logger.info("Released USB %s interface %d", self.usb_path, self.interface_num)

        if self._owner is not None:
            self._owner._on_channel_closed(self.interface_num)


class UsbModemDevice:
    """Shared owner of a single physical EC20 pyusb Device across multiple claimed interfaces."""

    def __init__(self, dev: usb.core.Device, info: UsbDeviceInfo) -> None:
        self._dev = dev
        self.info = info
        self._lock = threading.Lock()
        self._channels: dict[int, UsbBulkChannel] = {}
        self._disposed = False

    @classmethod
    def open_device(
        cls,
        usb_path: str | None = None,
        vid: int = 0x2C7C,
        pid: int = 0x0125,
    ) -> "UsbModemDevice":
        found = find_device_by_path(usb_path=usb_path, vid=vid, pid=pid)
        if found is None:
            target = usb_path or f"{vid:#06x}:{pid:#06x}"
            raise UsbDisconnectedError(f"EC20 USB device not found ({target})")
        dev, info = found
        return cls(dev, info)

    def open_channel(self, interface_num: int) -> UsbBulkChannel:
        with self._lock:
            if self._disposed:
                raise UsbDisconnectedError(f"USB device {self.info.usb_path} already disposed")
            existing = self._channels.get(interface_num)
            if existing is not None and existing.is_open:
                return existing
            channel = UsbBulkChannel(
                dev=self._dev,
                interface_num=interface_num,
                usb_path=self.info.usb_path,
                owner=self,
            )
            channel.open()
            self._channels[interface_num] = channel
            return channel

    def _on_channel_closed(self, interface_num: int) -> None:
        with self._lock:
            self._channels.pop(interface_num, None)

    def close_all(self) -> None:
        with self._lock:
            channels = list(self._channels.values())
            self._channels.clear()
        for ch in channels:
            ch.close()
        with self._lock:
            if not self._disposed:
                self._disposed = True
                try:
                    usb.util.dispose_resources(self._dev)
                except usb.core.USBError:
                    pass
                logger.info("Disposed USB device resources for %s", self.info.usb_path)
