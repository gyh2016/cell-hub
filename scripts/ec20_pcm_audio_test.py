#!/usr/bin/env python3
"""Test bidirectional 8kHz 16-bit mono PCM voice over Quectel EC20 USB Interface 1."""

from __future__ import annotations

import argparse
import array
import math
import os
import signal
import sys
import threading
import time
import wave

import sounddevice as sd
import usb.backend.libusb1
import usb.core
import usb.util

DEFAULT_VID = 0x2C7C
DEFAULT_PID = 0x0125
DEFAULT_INTF = 1
DEFAULT_WAV = "/tmp/ec20_test_tx.wav"

SAMPLE_RATE = 8000
SAMPLE_WIDTH = 2  # 16-bit signed little-endian
CHANNELS = 1
BYTES_PER_SEC = SAMPLE_RATE * SAMPLE_WIDTH * CHANNELS  # 16000 B/s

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


def load_or_generate_tx_pcm(wav_path: str | None) -> tuple[bytes, str]:
    if wav_path and os.path.exists(wav_path):
        with wave.open(wav_path, "rb") as w:
            if (
                w.getnchannels() != CHANNELS
                or w.getsampwidth() != SAMPLE_WIDTH
                or w.getframerate() != SAMPLE_RATE
            ):
                raise ValueError(
                    f"WAV 格式不匹配: 需 {SAMPLE_RATE}Hz/16-bit/mono，实际 "
                    f"{w.getframerate()}Hz/{w.getsampwidth() * 8}-bit/{w.getnchannels()}ch"
                )
            raw = w.readframes(w.getnframes())
        # Append 1s silence between loop iterations
        return raw + b"\x00" * BYTES_PER_SEC, f"WAV 文件 {wav_path} ({len(raw) / BYTES_PER_SEC:.1f}s)"

    # Fallback: 440Hz + 880Hz alternating beep pattern (2s loop)
    samples = array.array("h")
    for i in range(SAMPLE_RATE * 2):
        t = i / SAMPLE_RATE
        if t < 0.5:
            val = int(12000 * math.sin(2 * math.pi * 440 * t))
        elif t < 1.0:
            val = 0
        elif t < 1.5:
            val = int(12000 * math.sin(2 * math.pi * 880 * t))
        else:
            val = 0
        samples.append(val)
    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes(), "内置 440Hz/880Hz 测试提示音 (2.0s)"


def pcm_rms(data: bytes) -> int:
    if len(data) < 2:
        return 0
    arr = array.array("h")
    arr.frombytes(data[: len(data) - (len(data) % 2)])
    if sys.byteorder != "little":
        arr.byteswap()
    acc = sum(x * x for x in arr)
    return int(math.sqrt(acc / len(arr)))


class AudioRingBuffer:
    """Thread-safe bounded PCM byte buffer for low-latency speaker playback."""

    def __init__(self, max_bytes: int = BYTES_PER_SEC // 3) -> None:
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._max_bytes = max_bytes - (max_bytes % SAMPLE_WIDTH)

    def push(self, data: bytes) -> None:
        if not data:
            return
        with self._lock:
            self._buf.extend(data)
            if len(self._buf) > self._max_bytes:
                drop = len(self._buf) - self._max_bytes
                drop += drop % SAMPLE_WIDTH
                del self._buf[:drop]

    def pop(self, nbytes: int) -> bytes:
        with self._lock:
            avail = len(self._buf)
            if avail >= nbytes:
                out = bytes(self._buf[:nbytes])
                del self._buf[:nbytes]
                return out
            out = bytes(self._buf) + b"\x00" * (nbytes - avail)
            self._buf.clear()
            return out


def main() -> int:
    parser = argparse.ArgumentParser(
        description="EC20 USB Interface 1 PCM 语音双向测试（上行循环播音 + 下行本机扬声器实时回放）"
    )
    parser.add_argument("--vid", type=lambda s: int(s, 0), default=DEFAULT_VID)
    parser.add_argument("--pid", type=lambda s: int(s, 0), default=DEFAULT_PID)
    parser.add_argument("-i", "--interface", type=int, default=DEFAULT_INTF, help="USB PCM 接口号 (默认: 1)")
    parser.add_argument("-w", "--wav", default=DEFAULT_WAV, help=f"上行测试 WAV 路径 (默认: {DEFAULT_WAV})")
    parser.add_argument("--chunk-ms", type=int, default=20, help="上行单次发送时长 ms (默认: 20ms=320B；可试 40/100)")
    parser.add_argument("--gain", type=float, default=1.0, help="下行播放增益倍数 (默认: 1.0)")
    parser.add_argument("--device", type=int, default=None, help="sounddevice 输出设备序号（默认系统输出）")
    parser.add_argument("--record", default=None, help="可选：将下行音频另存为 WAV 文件路径，例如 /tmp/ec20_rx.wav")
    parser.add_argument("--no-tx", action="store_true", help="仅测试下行播放（不发送上行音频）")
    parser.add_argument("--immediate-tx", action="store_true", help="启动后立即发送上行音频，不等待收到首包下行 PCM")
    args = parser.parse_args()

    chunk_bytes = int(BYTES_PER_SEC * args.chunk_ms / 1000)
    chunk_bytes -= chunk_bytes % SAMPLE_WIDTH
    if chunk_bytes <= 0:
        print("无效的 --chunk-ms", file=sys.stderr)
        return 1

    tx_pcm, tx_desc = load_or_generate_tx_pcm(args.wav)

    backend = get_libusb_backend()
    dev = usb.core.find(idVendor=args.vid, idProduct=args.pid, backend=backend)
    if dev is None:
        print(f"未找到 EC20 USB 设备 VID={args.vid:#06x} PID={args.pid:#06x}", file=sys.stderr)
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
        print(f"Interface {args.interface} 未找到 Bulk IN/OUT 端点", file=sys.stderr)
        return 1

    set_line_state(dev, args.interface, LINE_STATE_DTR_RTS)

    rec_wav = None
    if args.record:
        rec_wav = wave.open(args.record, "wb")
        rec_wav.setnchannels(CHANNELS)
        rec_wav.setsampwidth(SAMPLE_WIDTH)
        rec_wav.setframerate(SAMPLE_RATE)

    ring = AudioRingBuffer()
    stop_event = threading.Event()
    rx_started = threading.Event()
    if args.immediate_tx:
        rx_started.set()

    stats = {
        "rx_bytes": 0,
        "rx_pkts": 0,
        "rx_pkt_sizes": set(),
        "rx_rms": 0,
        "tx_bytes": 0,
        "tx_pkts": 0,
    }

    def handle_sig(_signum, _frame):
        stop_event.set()

    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)

    def apply_gain(data: bytes, gain: float) -> bytes:
        if abs(gain - 1.0) < 1e-3:
            return data
        arr = array.array("h")
        arr.frombytes(data)
        if sys.byteorder != "little":
            arr.byteswap()
        for idx, v in enumerate(arr):
            nv = int(v * gain)
            arr[idx] = 32767 if nv > 32767 else (-32768 if nv < -32768 else nv)
        if sys.byteorder != "little":
            arr.byteswap()
        return arr.tobytes()

    def audio_callback(outdata, frames, _time_info, _status):
        nbytes = frames * SAMPLE_WIDTH * CHANNELS
        outdata[:] = ring.pop(nbytes)

    def rx_worker() -> None:
        leftover = b""
        while not stop_event.is_set():
            try:
                raw = ep_in.read(2048, timeout=200)
                if not raw:
                    continue
                chunk = leftover + bytes(raw)
                rem = len(chunk) % SAMPLE_WIDTH
                if rem:
                    leftover = chunk[-rem:]
                    chunk = chunk[:-rem]
                else:
                    leftover = b""
                if not chunk:
                    continue

                if not rx_started.is_set():
                    rx_started.set()
                    print(f"\n[检测到下行 PCM 音频流！首包 {len(raw)} 字节，已同步开启扬声器回放与上行播音]", flush=True)

                stats["rx_bytes"] += len(chunk)
                stats["rx_pkts"] += 1
                stats["rx_pkt_sizes"].add(len(raw))
                stats["rx_rms"] = pcm_rms(chunk)

                played = apply_gain(chunk, args.gain)
                ring.push(played)
                if rec_wav is not None:
                    rec_wav.writeframes(chunk)
            except usb.core.USBTimeoutError:
                continue
            except usb.core.USBError as exc:
                if not stop_event.is_set():
                    print(f"\nUSB 下行读取异常: {exc}", file=sys.stderr, flush=True)
                    stop_event.set()
                break

    def tx_worker() -> None:
        if args.no_tx:
            return
        while not stop_event.is_set() and not rx_started.is_set():
            rx_started.wait(timeout=0.2)
        if stop_event.is_set():
            return

        offset = 0
        total_len = len(tx_pcm)
        interval = chunk_bytes / BYTES_PER_SEC
        next_ts = time.monotonic()

        while not stop_event.is_set():
            end = offset + chunk_bytes
            if end <= total_len:
                frame = tx_pcm[offset:end]
                offset = 0 if end == total_len else end
            else:
                part1 = tx_pcm[offset:]
                need = chunk_bytes - len(part1)
                frame = part1 + tx_pcm[:need]
                offset = need

            try:
                ep_out.write(frame, timeout=1000)
                stats["tx_bytes"] += len(frame)
                stats["tx_pkts"] += 1
            except usb.core.USBTimeoutError:
                pass
            except usb.core.USBError as exc:
                if not stop_event.is_set():
                    print(f"\nUSB 上行写入异常: {exc}", file=sys.stderr, flush=True)
                    stop_event.set()
                break

            next_ts += interval
            sleep_for = next_ts - time.monotonic()
            if sleep_for > 0:
                time.sleep(sleep_for)
            elif sleep_for < -0.5:
                next_ts = time.monotonic()

    print(
        f"EC20 PCM 语音测试已就绪 (Interface {args.interface}, BULK IN={ep_in.bEndpointAddress:#04x}, OUT={ep_out.bEndpointAddress:#04x})",
        flush=True,
    )
    print(f"上行音源: {'关闭 (--no-tx)' if args.no_tx else tx_desc} | 上行分片: {args.chunk_ms}ms ({chunk_bytes}B)", flush=True)
    if args.record:
        print(f"下行录音保存至: {args.record}", flush=True)
    if not args.immediate_tx:
        print("等待电话接通产生下行 PCM 流（按 Ctrl+C 结束测试）...", flush=True)
    else:
        print("已立即开始收发 PCM 音频流（按 Ctrl+C 结束测试）...", flush=True)

    stream = sd.RawOutputStream(
        samplerate=SAMPLE_RATE,
        channels=CHANNELS,
        dtype="int16",
        blocksize=160,  # 20ms playback block
        device=args.device,
        callback=audio_callback,
    )

    t_rx = threading.Thread(target=rx_worker, name="pcm-rx", daemon=True)
    t_tx = threading.Thread(target=tx_worker, name="pcm-tx", daemon=True)

    try:
        with stream:
            t_rx.start()
            t_tx.start()
            while not stop_event.is_set():
                time.sleep(1.0)
                if stop_event.is_set():
                    break
                bar_len = min(20, stats["rx_rms"] // 400)
                bar = "#" * bar_len + "." * (20 - bar_len)
                sizes = sorted(stats["rx_pkt_sizes"])[:5]
                print(
                    f"\rRX: {stats['rx_bytes']:8d}B ({stats['rx_pkts']:5d}pkts, sizes={sizes}) "
                    f"VU:[{bar}] | TX: {stats['tx_bytes']:8d}B ({stats['tx_pkts']:5d}pkts)   ",
                    end="",
                    flush=True,
                )
    finally:
        stop_event.set()
        t_rx.join(timeout=1.0)
        t_tx.join(timeout=1.0)
        if rec_wav is not None:
            rec_wav.close()
        set_line_state(dev, args.interface, 0x0000)
        try:
            usb.util.release_interface(dev, args.interface)
        except usb.core.USBError:
            pass
        try:
            usb.util.dispose_resources(dev)
        except usb.core.USBError:
            pass
        print("\n已停止 PCM 语音测试并释放 Interface 1。", flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
