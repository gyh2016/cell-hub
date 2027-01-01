"""Threaded AT port session with strict command locking and URC/response separation."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Protocol

from cellhub.usb.channel import UsbChannelError, UsbDisconnectedError

logger = logging.getLogger(__name__)

# Prefixes that are ALWAYS asynchronous URCs regardless of any in-flight command.
_UNCONDITIONAL_URC_PREFIXES = (
    "+CMTI:",
    "+CDSI:",
    "+CRING:",
    "+CLIP:",
    "+QIND:",
    "+QUSIM:",
    "+CCWA:",
    "+CSSU:",
    "+QMTSTAT:",
)

_UNCONDITIONAL_URC_EXACT = frozenset(
    {
        "RING",
        "RDY",
        "PB DONE",
        "APP RDY",
        "POWERED DOWN",
        "NORMAL POWER DOWN",
    }
)

# Lines that act as URCs unless the in-flight command is a call-control command.
_CALL_STATE_URC_EXACT = frozenset({"NO CARRIER", "BUSY", "NO ANSWER", "NO DIALTONE"})

# Registration prefixes that are URCs unless the in-flight command explicitly queried them.
_REG_URC_PREFIXES = ("+CREG:", "+CEREG:", "+CGREG:")

# Final response terminators for standard AT commands.
_ERROR_PREFIXES = ("+CME ERROR:", "+CMS ERROR:")
_FINAL_SUCCESS = frozenset({"OK", "SEND OK"})
_FINAL_FAILURE = frozenset({"ERROR", "SEND FAIL", "COMMAND NOT SUPPORT"})


class ByteChannel(Protocol):
    """Minimal byte transport protocol satisfied by UsbBulkChannel and test fakes."""

    interface_num: int

    @property
    def is_open(self) -> bool: ...

    def read(self, size: int | None = None, timeout_ms: int = 200) -> bytes: ...

    def write(self, data: bytes, timeout_ms: int = 2000) -> int: ...

    def drain(self, max_reads: int = 8, timeout_ms: int = 50) -> bytes: ...

    def close(self) -> None: ...


class AtCommandError(RuntimeError):
    """Raised when an AT command terminates with ERROR / +CME ERROR / +CMS ERROR."""

    def __init__(self, command: str, status: str, lines: list[str] | None = None) -> None:
        self.command = command
        self.status = status
        self.lines = lines or []
        super().__init__(f"AT command {command!r} failed with {status!r}")


class AtTimeoutError(TimeoutError):
    """Raised when an AT command does not complete before the deadline."""


class ModemDisconnectedError(RuntimeError):
    """Raised when the underlying USB channel disconnects during operation."""


@dataclass(frozen=True)
class AtResponse:
    command: str
    ok: bool
    status: str
    lines: list[str]
    elapsed_ms: float

    @property
    def raw_text(self) -> str:
        parts = list(self.lines)
        if self.status:
            parts.append(self.status)
        return "\n".join(parts)


@dataclass
class _PendingCommand:
    command: str
    cmd_upper: str
    expect_prompt: bool = False
    prompt_received: bool = False
    lines: list[str] = field(default_factory=list)
    status: str = ""
    ok: bool = False
    error: Exception | None = None
    prompt_event: threading.Event = field(default_factory=threading.Event)
    done_event: threading.Event = field(default_factory=threading.Event)


def _is_final_terminator(line: str, pending: _PendingCommand) -> tuple[bool, bool]:
    """Return (is_final, is_success) for a response line."""
    if line in _FINAL_SUCCESS:
        return True, True
    if line in _FINAL_FAILURE or line.startswith(_ERROR_PREFIXES):
        return True, False
    if line in _CALL_STATE_URC_EXACT and (
        pending.cmd_upper.startswith("ATD") or pending.cmd_upper == "ATA"
    ):
        return True, False
    return False, False


def _is_urc_during_command(line: str, pending: _PendingCommand) -> bool:
    """Decide whether a line arriving while a command is in-flight is an async URC."""
    if line in _UNCONDITIONAL_URC_EXACT or line.startswith(_UNCONDITIONAL_URC_PREFIXES):
        return True

    if line in _CALL_STATE_URC_EXACT:
        # Only a command response when dialing/answering; otherwise it's an async hangup URC.
        return not (pending.cmd_upper.startswith("ATD") or pending.cmd_upper == "ATA")

    for prefix in _REG_URC_PREFIXES:
        if line.startswith(prefix):
            # e.g. AT+CEREG? expects "+CEREG: 0,1"; unsolicited URC arrives when not querying it.
            query_stem = f"AT{prefix[:-1]}"
            return not pending.cmd_upper.startswith(query_stem)

    if line.startswith("+CPIN:") and not pending.cmd_upper.startswith("AT+CPIN"):
        return True

    return False


class AtPortSession:
    """Manages one EC20 AT USB interface with background reading, command lock, and URC dispatch."""

    def __init__(
        self,
        channel: ByteChannel,
        name: str = "at",
        on_urc: Callable[[str], None] | None = None,
        on_disconnect: Callable[[Exception], None] | None = None,
    ) -> None:
        self.channel = channel
        self.name = name
        self._on_urc = on_urc
        self._on_disconnect = on_disconnect

        self._cmd_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: _PendingCommand | None = None

        self._stop_event = threading.Event()
        self._pause_requested = threading.Event()
        self._reader_paused = threading.Event()
        self._reader_paused.set()

        self._alive = False
        self._disconnect_notified = False
        self._reader_thread: threading.Thread | None = None

    @property
    def is_alive(self) -> bool:
        return self._alive and not self._stop_event.is_set() and self.channel.is_open

    def start(self, drain: bool = True) -> "AtPortSession":
        if self._alive:
            return self
        if drain:
            try:
                stale = self.channel.drain()
                if stale:
                    logger.debug("[%s] Drained %d stale bytes on start", self.name, len(stale))
            except UsbDisconnectedError as exc:
                self._handle_disconnect(exc)
                raise ModemDisconnectedError(str(exc)) from exc

        self._stop_event.clear()
        self._pause_requested.clear()
        self._reader_paused.clear()
        self._alive = True
        self._disconnect_notified = False
        self._reader_thread = threading.Thread(
            target=self._reader_loop,
            name=f"cellhub-at-reader-{self.name}",
            daemon=True,
        )
        self._reader_thread.start()
        return self

    def stop(self) -> None:
        self._stop_event.set()
        self._pause_requested.clear()
        self._alive = False
        self._fail_pending(ModemDisconnectedError(f"AT session {self.name} stopped"))
        if self._reader_thread is not None and self._reader_thread.is_alive():
            self._reader_thread.join(timeout=2.0)
        self._reader_thread = None

    def pause_reader(self, timeout: float = 3.0) -> None:
        """Suspend background USB reads so Phase 2 lpac PTY bridge can exclusively own the channel."""
        if not self._alive:
            return
        self._pause_requested.set()
        if not self._reader_paused.wait(timeout=timeout):
            self._pause_requested.clear()
            raise TimeoutError(f"Timed out pausing AT reader thread on {self.name}")

    def resume_reader(self) -> None:
        """Resume background USB reads after exclusive channel lease ends."""
        if not self._alive:
            return
        try:
            self.channel.drain(max_reads=4, timeout_ms=30)
        except UsbChannelError:
            pass
        self._reader_paused.clear()
        self._pause_requested.clear()

    def _dispatch_urc(self, line: str) -> None:
        logger.debug("[%s] URC: %s", self.name, line)
        if self._on_urc is not None:
            try:
                self._on_urc(line)
            except Exception:
                logger.exception("[%s] Error in URC handler for line %r", self.name, line)

    def _fail_pending(self, exc: Exception) -> None:
        with self._pending_lock:
            pending = self._pending
            if pending is not None:
                pending.error = exc
                pending.prompt_event.set()
                pending.done_event.set()

    def _handle_disconnect(self, exc: Exception) -> None:
        self._alive = False
        self._fail_pending(ModemDisconnectedError(str(exc)))
        notify = False
        with self._pending_lock:
            if not self._disconnect_notified:
                self._disconnect_notified = True
                notify = True
        if notify and self._on_disconnect is not None:
            try:
                self._on_disconnect(exc)
            except Exception:
                logger.exception("[%s] Error in disconnect callback", self.name)

    def _process_line(self, line: str) -> None:
        if not line:
            return

        with self._pending_lock:
            pending = self._pending
            if pending is None:
                dispatch_as_urc = True
            elif _is_urc_during_command(line, pending):
                dispatch_as_urc = True
            else:
                dispatch_as_urc = False
                # Ignore command echo if modem currently has ATE1 enabled.
                if not pending.lines and line == pending.command:
                    return
                is_final, is_ok = _is_final_terminator(line, pending)
                if is_final:
                    pending.status = line
                    pending.ok = is_ok
                    pending.prompt_event.set()
                    pending.done_event.set()
                else:
                    pending.lines.append(line)

        if dispatch_as_urc:
            self._dispatch_urc(line)

    def _check_prompt(self, buf: bytearray) -> bool:
        """Detect AT+CMGS `> ` prompt that arrives without a trailing CRLF."""
        with self._pending_lock:
            pending = self._pending
            if pending is None or not pending.expect_prompt or pending.prompt_received:
                return False
            stripped = bytes(buf).lstrip(b"\r\n")
            if stripped in (b">", b"> "):
                pending.prompt_received = True
                pending.prompt_event.set()
                buf.clear()
                return True
        return False

    def _reader_loop(self) -> None:
        buf = bytearray()
        while not self._stop_event.is_set():
            if self._pause_requested.is_set():
                self._reader_paused.set()
                time.sleep(0.05)
                continue

            try:
                chunk = self.channel.read(timeout_ms=150)
            except UsbDisconnectedError as exc:
                if not self._stop_event.is_set():
                    logger.warning("[%s] USB disconnected: %s", self.name, exc)
                    self._handle_disconnect(exc)
                break
            except UsbChannelError as exc:
                if not self._stop_event.is_set():
                    logger.error("[%s] USB read error: %s", self.name, exc)
                    self._handle_disconnect(exc)
                break

            if not chunk:
                continue

            buf.extend(chunk)

            while True:
                # Split on \n or \r\n; keep partial trailing line in buf.
                nl_idx = buf.find(b"\n")
                if nl_idx == -1:
                    # Handle pure CR-terminated echo lines when waiting for prompt (e.g. "AT+CMGS=19\r> ").
                    cr_idx = buf.find(b"\r")
                    if cr_idx != -1 and cr_idx < len(buf) - 1:
                        raw_line = bytes(buf[:cr_idx])
                        del buf[: cr_idx + 1]
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if line:
                            self._process_line(line)
                        continue
                    self._check_prompt(buf)
                    break

                raw_line = bytes(buf[:nl_idx])
                del buf[: nl_idx + 1]
                line = raw_line.decode("utf-8", errors="replace").strip("\r \t")
                if line:
                    self._process_line(line)

        self._reader_paused.set()

    def execute(
        self,
        command: str,
        timeout: float = 5.0,
        retries: int = 1,
        check: bool = False,
    ) -> AtResponse:
        """Send a synchronous AT command with exclusive port locking and optional timeout retry."""
        cmd = command.strip()
        if not cmd:
            raise ValueError("AT command must not be empty")

        attempts = max(1, retries + 1)
        last_exc: Exception | None = None

        for attempt in range(attempts):
            if not self.is_alive:
                raise ModemDisconnectedError(f"AT session {self.name} is not connected")

            try:
                resp = self._execute_once(cmd, timeout=timeout)
                if check and not resp.ok:
                    raise AtCommandError(cmd, resp.status, resp.lines)
                return resp
            except AtTimeoutError as exc:
                last_exc = exc
                if attempt + 1 < attempts and self.is_alive:
                    logger.warning(
                        "[%s] Command %r timed out (attempt %d/%d), retrying...",
                        self.name,
                        cmd,
                        attempt + 1,
                        attempts,
                    )
                    time.sleep(0.15)
                    continue
                raise

        assert last_exc is not None
        raise last_exc

    def _execute_once(self, cmd: str, timeout: float) -> AtResponse:
        start_ts = time.monotonic()
        with self._cmd_lock:
            if not self.is_alive:
                raise ModemDisconnectedError(f"AT session {self.name} is disconnected")

            pending = _PendingCommand(command=cmd, cmd_upper=cmd.upper())
            with self._pending_lock:
                self._pending = pending

            try:
                self.channel.write((cmd + "\r\n").encode("ascii"), timeout_ms=2000)
                if not pending.done_event.wait(timeout=timeout):
                    raise AtTimeoutError(f"[{self.name}] Timed out waiting for {cmd!r} ({timeout:.1f}s)")
                if pending.error is not None:
                    raise pending.error
                elapsed_ms = (time.monotonic() - start_ts) * 1000.0
                return AtResponse(
                    command=cmd,
                    ok=pending.ok,
                    status=pending.status,
                    lines=list(pending.lines),
                    elapsed_ms=round(elapsed_ms, 2),
                )
            except UsbDisconnectedError as exc:
                self._handle_disconnect(exc)
                raise ModemDisconnectedError(str(exc)) from exc
            finally:
                with self._pending_lock:
                    if self._pending is pending:
                        self._pending = None

    def send_pdu_command(
        self,
        cmgs_command: str,
        pdu_hex: str,
        prompt_timeout: float = 5.0,
        submit_timeout: float = 25.0,
        check: bool = True,
    ) -> AtResponse:
        """Execute a two-stage AT+CMGS=<len> -> '>' prompt -> <pdu> + Ctrl-Z submission."""
        cmd = cmgs_command.strip()
        payload = pdu_hex.strip().upper()
        start_ts = time.monotonic()

        with self._cmd_lock:
            if not self.is_alive:
                raise ModemDisconnectedError(f"AT session {self.name} is disconnected")

            pending = _PendingCommand(command=cmd, cmd_upper=cmd.upper(), expect_prompt=True)
            with self._pending_lock:
                self._pending = pending

            try:
                self.channel.write((cmd + "\r").encode("ascii"), timeout_ms=2000)
                if not pending.prompt_event.wait(timeout=prompt_timeout):
                    # Abort potential stuck prompt state with ESC
                    try:
                        self.channel.write(b"\x1b", timeout_ms=500)
                    except UsbChannelError:
                        pass
                    raise AtTimeoutError(f"[{self.name}] Timed out waiting for '>' prompt on {cmd!r}")

                if pending.error is not None:
                    raise pending.error

                # Modem rejected AT+CMGS before prompt (e.g. +CMS ERROR)
                if pending.done_event.is_set() and not pending.prompt_received:
                    elapsed_ms = (time.monotonic() - start_ts) * 1000.0
                    resp = AtResponse(cmd, pending.ok, pending.status, list(pending.lines), round(elapsed_ms, 2))
                    if check and not resp.ok:
                        raise AtCommandError(cmd, resp.status, resp.lines)
                    return resp

                self.channel.write(payload.encode("ascii") + b"\x1a", timeout_ms=3000)
                if not pending.done_event.wait(timeout=submit_timeout):
                    try:
                        self.channel.write(b"\x1b", timeout_ms=500)
                    except UsbChannelError:
                        pass
                    raise AtTimeoutError(
                        f"[{self.name}] Timed out waiting for SMS submit confirmation ({submit_timeout:.1f}s)"
                    )

                if pending.error is not None:
                    raise pending.error

                elapsed_ms = (time.monotonic() - start_ts) * 1000.0
                resp = AtResponse(
                    command=cmd,
                    ok=pending.ok,
                    status=pending.status,
                    lines=list(pending.lines),
                    elapsed_ms=round(elapsed_ms, 2),
                )
                if check and not resp.ok:
                    raise AtCommandError(cmd, resp.status, resp.lines)
                return resp
            except UsbDisconnectedError as exc:
                self._handle_disconnect(exc)
                raise ModemDisconnectedError(str(exc)) from exc
            finally:
                with self._pending_lock:
                    if self._pending is pending:
                        self._pending = None

    async def aexecute(
        self,
        command: str,
        timeout: float = 5.0,
        retries: int = 1,
        check: bool = False,
    ) -> AtResponse:
        """Async wrapper around execute() using the default executor thread pool."""
        return await asyncio.to_thread(self.execute, command, timeout, retries, check)

    async def asend_pdu_command(
        self,
        cmgs_command: str,
        pdu_hex: str,
        prompt_timeout: float = 5.0,
        submit_timeout: float = 25.0,
        check: bool = True,
    ) -> AtResponse:
        """Async wrapper around send_pdu_command()."""
        return await asyncio.to_thread(
            self.send_pdu_command,
            cmgs_command,
            pdu_hex,
            prompt_timeout,
            submit_timeout,
            check,
        )
