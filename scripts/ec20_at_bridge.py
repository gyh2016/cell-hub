#!/usr/bin/env python3
"""Bridge a Quectel EC20 USB AT interface (via libusb) to a local PTY symlink."""

from __future__ import annotations

import argparse
import errno
import os
import pty
import select
import signal
import sys
import threading
import time
import tty
import usb.backend.libusb1
import usb.core
import usb.util

DEFAULT_VID = 0x2C7C
DEFAULT_PID = 0x0125
DEFAULT_INTF = 2
DEFAULT_LINK = "/tmp/ec20-at"

# CDC ACM SET_CONTROL_LINE_STATE (DTR=bit0, RTS=bit1)
CDC_REQ_TYPE_CLASS_IFACE = 0x21
CDC_SET_CONTROL_LINE_STATE = 0x22
LINE_STATE_DTR_RTS = 0x0003


def get_libusb_backend():
    backend = usb.backend.libusb1.get_backend()
    if backend is not None:
        return backend
    for candidate in (
        "/opt/homebrew/lib/libusb-1.0.dylib",
        "/usr/local/lib/libusb-1.0.dylib",
    ):
        if os.path.exists(candidate):
            return usb.backend.libusb1.get_backend(find_library=lambda _name, p=candidate: p)
    return None


def find_bulk_endpoint(intf, direction: int):
    return usb.util.find_descriptor(
        intf,
        custom_match=lambda e: (
            usb.util.endpoint_direction(e.bEndpointAddress) == direction
            and usb.util.endpoint_type(e.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK
        ),
    )


def set_line_state(dev, intf_num: int, value: int) -> None:
    try:
        dev.ctrl_transfer(
            CDC_REQ_TYPE_CLASS_IFACE,
            CDC_SET_CONTROL_LINE_STATE,
            value,
            intf_num,
            None,
            timeout=1000,
        )
    except usb.core.USBError:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Bridge Quectel EC20 USB AT interface to a PTY.")
    parser.add_argument("--vid", type=lambda s: int(s, 0), default=DEFAULT_VID, help="USB Vendor ID (default: 0x2C7C)")
    parser.add_argument("--pid", type=lambda s: int(s, 0), default=DEFAULT_PID, help="USB Product ID (default: 0x0125)")
    parser.add_argument("-i", "--interface", type=int, default=DEFAULT_INTF, help="USB interface number (default: 2)")
    parser.add_argument("-l", "--link", default=DEFAULT_LINK, help="PTY symlink path (default: /tmp/ec20-at)")
    args = parser.parse_args()

    backend = get_libusb_backend()
    dev = usb.core.find(idVendor=args.vid, idProduct=args.pid, backend=backend)
    if dev is None:
        print(f"未找到 USB 设备 VID={args.vid:#06x} PID={args.pid:#06x}", file=sys.stderr, flush=True)
        return 1

    try:
        if dev.is_kernel_driver_active(args.interface):
            dev.detach_kernel_driver(args.interface)
    except (NotImplementedError, usb.core.USBError):
        pass

    cfg = dev.get_active_configuration()
    intf = cfg[(args.interface, 0)]
    usb.util.claim_interface(dev, args.interface)

    ep_out = find_bulk_endpoint(intf, usb.util.ENDPOINT_OUT)
    ep_in = find_bulk_endpoint(intf, usb.util.ENDPOINT_IN)
    if ep_out is None or ep_in is None:
        usb.util.release_interface(dev, args.interface)
        print(f"Interface {args.interface} 未找到 Bulk IN/OUT 端点", file=sys.stderr, flush=True)
        return 1

    # Assert DTR/RTS so EC20 serial endpoints actively emit responses and URCs.
    set_line_state(dev, args.interface, LINE_STATE_DTR_RTS)

    master, slave = pty.openpty()
    # Put slave in raw mode so idle PTY doesn't echo modem output back to USB.
    tty.setraw(slave)
    slave_name = os.ttyname(slave)

    if os.path.islink(args.link) or os.path.exists(args.link):
        os.unlink(args.link)
    os.symlink(slave_name, args.link)

    print(
        f"AT 端口已就绪: {args.link} -> {slave_name} "
        f"(Interface {args.interface}, BULK IN={ep_in.bEndpointAddress:#04x}, OUT={ep_out.bEndpointAddress:#04x})",
        flush=True,
    )

    stop_event = threading.Event()

    def handle_signal(signum, _frame):
        print(f"收到信号 {signum}，准备停止桥接...", flush=True)
        stop_event.set()

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    def reopen_slave() -> None:
        nonlocal slave
        try:
            os.close(slave)
        except OSError:
            pass
        new_slave = os.open(slave_name, os.O_RDWR | os.O_NOCTTY)
        tty.setraw(new_slave)
        slave = new_slave

    def usb_to_pty() -> None:
        read_size = max(ep_in.wMaxPacketSize, 512)
        while not stop_event.is_set():
            try:
                data = ep_in.read(read_size, timeout=200)
                if data:
                    os.write(master, bytes(data))
            except usb.core.USBTimeoutError:
                continue
            except usb.core.USBError as exc:
                if not stop_event.is_set():
                    print(f"USB 读取异常: {exc}", file=sys.stderr, flush=True)
                    stop_event.set()
                break
            except OSError as exc:
                if exc.errno == errno.EIO:
                    # Slave temporarily hung up while a client (e.g. screen) disconnected.
                    time.sleep(0.05)
                    continue
                if not stop_event.is_set():
                    print(f"PTY 写入异常: {exc}", file=sys.stderr, flush=True)
                    stop_event.set()
                break

    reader = threading.Thread(target=usb_to_pty, name="usb-to-pty", daemon=True)
    reader.start()

    try:
        while not stop_event.is_set():
            readable, _, _ = select.select([master], [], [], 0.2)
            if not readable:
                continue
            try:
                data = os.read(master, 512)
            except OSError as exc:
                if exc.errno == errno.EIO:
                    data = b""
                else:
                    print(f"PTY 读取异常: {exc}", file=sys.stderr, flush=True)
                    break
            if not data:
                # On macOS, screen revokes/hangs up the slave PTY on exit, causing EOF on master.
                try:
                    reopen_slave()
                    print("客户端已断开，PTY 已重置等待重连", flush=True)
                except OSError as exc:
                    print(f"PTY 重置失败: {exc}", file=sys.stderr, flush=True)
                    time.sleep(0.1)
                continue
            try:
                ep_out.write(data, timeout=2000)
            except usb.core.USBError as exc:
                print(f"USB 写入异常: {exc}", file=sys.stderr, flush=True)
                stop_event.set()
                break
    finally:
        stop_event.set()
        reader.join(timeout=1.0)
        set_line_state(dev, args.interface, 0x0000)
        try:
            usb.util.release_interface(dev, args.interface)
        except usb.core.USBError:
            pass
        try:
            usb.util.dispose_resources(dev)
        except usb.core.USBError:
            pass
        for fd in (master, slave):
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            if os.path.islink(args.link) and os.readlink(args.link) == slave_name:
                os.unlink(args.link)
        except OSError:
            pass
        print("AT 桥接已停止并释放 USB 接口", flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
