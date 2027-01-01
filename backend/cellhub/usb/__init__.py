"""User-space libusb transport layer for Quectel EC20 modems."""

from .backend import get_libusb_backend
from .channel import (
    UsbBulkChannel,
    UsbBusyError,
    UsbChannelError,
    UsbDisconnectedError,
    UsbModemDevice,
)
from .scanner import UsbDeviceInfo, UsbEndpointInfo, UsbInterfaceInfo, find_device_by_path, scan_usb_devices

__all__ = [
    "UsbBulkChannel",
    "UsbBusyError",
    "UsbChannelError",
    "UsbDeviceInfo",
    "UsbDisconnectedError",
    "UsbEndpointInfo",
    "UsbInterfaceInfo",
    "UsbModemDevice",
    "find_device_by_path",
    "get_libusb_backend",
    "scan_usb_devices",
]
