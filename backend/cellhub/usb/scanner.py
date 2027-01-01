"""USB bus scanning and physical topology (Bus + Port Path) discovery."""

from __future__ import annotations

from dataclasses import dataclass, field

import usb.core
import usb.util

from .backend import get_libusb_backend

_ENDPOINT_TYPE_NAMES = {
    usb.util.ENDPOINT_TYPE_CTRL: "CTRL",
    usb.util.ENDPOINT_TYPE_ISO: "ISO",
    usb.util.ENDPOINT_TYPE_BULK: "BULK",
    usb.util.ENDPOINT_TYPE_INTR: "INTR",
}


@dataclass(frozen=True)
class UsbEndpointInfo:
    address: int
    direction: str  # "IN" | "OUT"
    transfer_type: str  # "BULK" | "INTR" | "ISO" | "CTRL"
    max_packet_size: int


@dataclass(frozen=True)
class UsbInterfaceInfo:
    number: int
    alternate_setting: int
    interface_class: int
    interface_subclass: int
    interface_protocol: int
    endpoints: tuple[UsbEndpointInfo, ...] = field(default_factory=tuple)

    @property
    def bulk_in_address(self) -> int | None:
        for ep in self.endpoints:
            if ep.transfer_type == "BULK" and ep.direction == "IN":
                return ep.address
        return None

    @property
    def bulk_out_address(self) -> int | None:
        for ep in self.endpoints:
            if ep.transfer_type == "BULK" and ep.direction == "OUT":
                return ep.address
        return None


@dataclass(frozen=True)
class UsbDeviceInfo:
    usb_path: str
    vid: int
    pid: int
    bus: int
    address: int
    port_numbers: tuple[int, ...]
    num_interfaces: int
    interfaces: tuple[UsbInterfaceInfo, ...] = field(default_factory=tuple)


def build_usb_path(dev: usb.core.Device) -> str:
    """Build a stable physical topology identifier from USB bus and port path."""
    bus = getattr(dev, "bus", 0) or 0
    ports = getattr(dev, "port_numbers", None)
    if ports:
        port_str = ".".join(str(p) for p in ports)
        return f"{bus}:{port_str}"
    port_num = getattr(dev, "port_number", None)
    if port_num:
        return f"{bus}:{port_num}"
    addr = getattr(dev, "address", 0) or 0
    return f"{bus}:addr{addr}"


def describe_usb_device(dev: usb.core.Device) -> UsbDeviceInfo:
    """Extract descriptor metadata without claiming any interface."""
    interfaces: list[UsbInterfaceInfo] = []
    num_interfaces = 0
    try:
        cfg = dev.get_active_configuration()
    except usb.core.USBError:
        cfg = dev[0] if len(dev) > 0 else None

    if cfg is not None:
        num_interfaces = int(cfg.bNumInterfaces)
        for intf in cfg:
            eps: list[UsbEndpointInfo] = []
            for ep in intf:
                direction = (
                    "IN"
                    if usb.util.endpoint_direction(ep.bEndpointAddress) == usb.util.ENDPOINT_IN
                    else "OUT"
                )
                transfer_type = _ENDPOINT_TYPE_NAMES.get(
                    usb.util.endpoint_type(ep.bmAttributes), "UNKNOWN"
                )
                eps.append(
                    UsbEndpointInfo(
                        address=int(ep.bEndpointAddress),
                        direction=direction,
                        transfer_type=transfer_type,
                        max_packet_size=int(ep.wMaxPacketSize),
                    )
                )
            interfaces.append(
                UsbInterfaceInfo(
                    number=int(intf.bInterfaceNumber),
                    alternate_setting=int(intf.bAlternateSetting),
                    interface_class=int(intf.bInterfaceClass),
                    interface_subclass=int(intf.bInterfaceSubClass),
                    interface_protocol=int(intf.bInterfaceProtocol),
                    endpoints=tuple(eps),
                )
            )

    ports = tuple(getattr(dev, "port_numbers", None) or ())
    return UsbDeviceInfo(
        usb_path=build_usb_path(dev),
        vid=int(dev.idVendor),
        pid=int(dev.idProduct),
        bus=int(getattr(dev, "bus", 0) or 0),
        address=int(getattr(dev, "address", 0) or 0),
        port_numbers=ports,
        num_interfaces=num_interfaces,
        interfaces=tuple(interfaces),
    )


def scan_usb_devices(vid: int = 0x2C7C, pid: int = 0x0125) -> list[UsbDeviceInfo]:
    """Scan the USB bus for all matching devices and return topology metadata."""
    backend = get_libusb_backend()
    found = usb.core.find(find_all=True, idVendor=vid, idProduct=pid, backend=backend) or []
    results: list[UsbDeviceInfo] = []
    for dev in found:
        try:
            results.append(describe_usb_device(dev))
        finally:
            try:
                usb.util.dispose_resources(dev)
            except usb.core.USBError:
                pass
    results.sort(key=lambda item: item.usb_path)
    return results


def find_device_by_path(
    usb_path: str | None = None,
    vid: int = 0x2C7C,
    pid: int = 0x0125,
) -> tuple[usb.core.Device, UsbDeviceInfo] | None:
    """Locate a live pyusb Device handle matching usb_path (or the first matching device)."""
    backend = get_libusb_backend()
    found = list(usb.core.find(find_all=True, idVendor=vid, idProduct=pid, backend=backend) or [])
    matched_dev: usb.core.Device | None = None
    matched_info: UsbDeviceInfo | None = None

    for dev in found:
        info = describe_usb_device(dev)
        if matched_dev is None and (usb_path is None or info.usb_path == usb_path):
            matched_dev = dev
            matched_info = info
        else:
            try:
                usb.util.dispose_resources(dev)
            except usb.core.USBError:
                pass

    if matched_dev is None or matched_info is None:
        return None
    return matched_dev, matched_info
