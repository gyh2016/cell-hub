"""Unit tests for AtPortSession command locking, URC separation, and two-stage PDU submit."""

from __future__ import annotations

import queue
import threading
import time
from typing import Callable

import pytest

from cellhub.modem.at_session import (
    AtCommandError,
    AtPortSession,
    AtTimeoutError,
    ModemDisconnectedError,
)
from cellhub.usb.channel import UsbDisconnectedError


class FakeByteChannel:
    """In-memory ByteChannel stub simulating EC20 Bulk IN/OUT behavior."""

    def __init__(self, responder: Callable[[bytes, "FakeByteChannel"], None] | None = None) -> None:
        self.interface_num = 2
        self._open = True
        self._rx: queue.Queue[bytes | Exception] = queue.Queue()
        self._responder = responder
        self.written: list[bytes] = []

    @property
    def is_open(self) -> bool:
        return self._open

    def push_rx(self, payload: bytes | Exception) -> None:
        self._rx.put(payload)

    def read(self, size: int | None = None, timeout_ms: int = 200) -> bytes:
        if not self._open:
            raise UsbDisconnectedError("channel closed")
        try:
            item = self._rx.get(timeout=timeout_ms / 1000.0)
        except queue.Empty:
            return b""
        if isinstance(item, Exception):
            raise item
        return item

    def write(self, data: bytes, timeout_ms: int = 2000) -> int:
        if not self._open:
            raise UsbDisconnectedError("channel closed")
        self.written.append(data)
        if self._responder is not None:
            self._responder(data, self)
        return len(data)

    def drain(self, max_reads: int = 8, timeout_ms: int = 50) -> bytes:
        return b""

    def close(self) -> None:
        self._open = False


def test_urc_separation_during_inflight_command() -> None:
    urcs: list[str] = []

    def respond(data: bytes, ch: FakeByteChannel) -> None:
        if data.startswith(b'AT+QENG="servingcell"'):
            # Interleave echo, async URCs (+CMTI, RING, +CLIP, +CEREG), and actual response
            ch.push_rx(b'AT+QENG="servingcell"\r\r\n')
            ch.push_rx(b'+CMTI: "ME",5\r\n')
            ch.push_rx(b'+QENG: "servingcell","NOCONN","LTE","FDD",460,11,1,1,1650,3,5,5,1,-100,-10,-75,10,5\r\n')
            ch.push_rx(b"RING\r\n")
            ch.push_rx(b'+CLIP: "13800138000",129,"",0,"",0\r\n')
            ch.push_rx(b"+CEREG: 1\r\n")
            ch.push_rx(b"\r\nOK\r\n")
        elif data.startswith(b"AT+CEREG?"):
            # Explicit query response must NOT be classified as URC
            ch.push_rx(b"+CEREG: 0,1\r\n\r\nOK\r\n")

    ch = FakeByteChannel(respond)
    session = AtPortSession(ch, name="test-main", on_urc=urcs.append).start()
    try:
        resp = session.execute('AT+QENG="servingcell"', timeout=2.0)
        assert resp.ok is True
        assert resp.status == "OK"
        assert len(resp.lines) == 1
        assert resp.lines[0].startswith('+QENG: "servingcell"')

        cereg_resp = session.execute("AT+CEREG?", timeout=2.0)
        assert cereg_resp.ok is True
        assert cereg_resp.lines == ["+CEREG: 0,1"]
    finally:
        session.stop()

    assert urcs == [
        '+CMTI: "ME",5',
        "RING",
        '+CLIP: "13800138000",129,"",0,"",0',
        "+CEREG: 1",
    ]


def test_two_stage_pdu_command_and_concurrent_lock() -> None:
    def respond(data: bytes, ch: FakeByteChannel) -> None:
        if data == b"AT+CMGS=19\r":
            # Split prompt across chunks without trailing CRLF
            ch.push_rx(b"\r\n> ")
        elif data.endswith(b"\x1a"):
            ch.push_rx(b"\r\n+CMGS: 7\r\n\r\nOK\r\n")
        elif data.startswith(b"AT+CSQ"):
            time.sleep(0.05)
            ch.push_rx(b"+CSQ: 20,99\r\n\r\nOK\r\n")
        elif data.startswith(b"AT+BAD"):
            ch.push_rx(b"+CME ERROR: 3\r\n")

    ch = FakeByteChannel(respond)
    session = AtPortSession(ch, name="test-pdu").start()
    try:
        results: list[tuple[str, list[str]]] = []

        def run_csq() -> None:
            r = session.execute("AT+CSQ", timeout=2.0)
            results.append(("csq", r.lines))

        def run_cmgs() -> None:
            r = session.send_pdu_command(
                "AT+CMGS=19",
                "00110005810100F00008A70867E58BE26D4191CF",
                prompt_timeout=2.0,
                submit_timeout=2.0,
            )
            results.append(("cmgs", r.lines))

        t1 = threading.Thread(target=run_csq)
        t2 = threading.Thread(target=run_cmgs)
        t1.start()
        t2.start()
        t1.join(timeout=3.0)
        t2.join(timeout=3.0)

        by_key = dict(results)
        assert by_key["csq"] == ["+CSQ: 20,99"]
        assert by_key["cmgs"] == ["+CMGS: 7"]

        with pytest.raises(AtCommandError) as exc_info:
            session.execute("AT+BAD", timeout=2.0, check=True)
        assert exc_info.value.status == "+CME ERROR: 3"
    finally:
        session.stop()


def test_timeout_retry_disconnect_and_pause_resume() -> None:
    calls = {"count": 0}
    disconnected = threading.Event()

    def respond(data: bytes, ch: FakeByteChannel) -> None:
        if data.startswith(b"AT+FLAKY"):
            calls["count"] += 1
            if calls["count"] >= 2:
                ch.push_rx(b"OK\r\n")
        elif data.startswith(b"AT+DROP"):
            ch.push_rx(UsbDisconnectedError("unplugged"))

    ch = FakeByteChannel(respond)
    session = AtPortSession(
        ch,
        name="test-recover",
        on_disconnect=lambda _exc: disconnected.set(),
    ).start()
    try:
        # 1st attempt times out, retry succeeds
        r = session.execute("AT+FLAKY", timeout=0.25, retries=1)
        assert r.ok is True
        assert calls["count"] == 2

        # Pause/resume reader for Phase 2 lpac lease
        session.pause_reader(timeout=1.0)
        session.resume_reader()

        # Timeout without retries raises AtTimeoutError
        calls["count"] = -10
        with pytest.raises(AtTimeoutError):
            session.execute("AT+FLAKY", timeout=0.15, retries=0)

        # Disconnect wakes pending command immediately and triggers callback
        with pytest.raises(ModemDisconnectedError):
            session.execute("AT+DROP", timeout=2.0, retries=0)
        assert disconnected.wait(timeout=1.0)
        assert session.is_alive is False
    finally:
        session.stop()
