"""Phase 2 reserved eSIM / lpac service interface and Interface 3 lock scheduling contract.

Scheduling contract for running `lpac` safely without kernel serial drivers:
1. Acquire the ModemWorker's exclusive Interface 3 lease (`aux_exclusive_lock`).
2. Pause the periodic Interface 3 status polling loop and wait for any in-flight poll to finish.
3. Call `aux_session.pause_reader()` so `AtPortSession` stops reading from Interface 3 Bulk IN.
4. Allocate a temporary dynamic PTY (`pty.openpty()` + `tty.setraw(slave)`), spawn bidirectional
   pump threads bridging the PTY master fd to `aux_session.channel` (Interface 3 Bulk IN/OUT).
5. Invoke the `lpac` binary with environment variable `LPAC_APDU_AT_DEVICE=<pty_slave_path>`.
6. In a guaranteed `finally` block: terminate pump threads, close PTY fds, call
   `aux_session.resume_reader()`, resume status polling, and release `aux_exclusive_lock`.
7. After a profile enable/disable switch, cycle radio state (`AT+CFUN=0` -> `AT+CFUN=1`) and
   refresh `AT+QCCID` so newly arrived SMS messages are archived under the new `sim_iccid`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class EsimProfile:
    iccid: str
    state: str  # "enabled" | "disabled"
    provider_name: str = ""
    nickname: str = ""
    isdp_aid: str = ""


class AuxPtyBridgeContract(Protocol):
    """Protocol implemented by ModemWorker to lease Interface 3 as a temporary PTY path for lpac."""

    def acquire_aux_pty_bridge(self) -> AbstractAsyncContextManager[str]:
        """Yield a temporary slave PTY path bridged to Interface 3 while polling is paused."""
        ...

    async def refresh_sim_after_profile_switch(self) -> str | None:
        """Execute AT+CFUN=0 / AT+CFUN=1 and return the refreshed SIM ICCID."""
        ...


class EsimService(ABC):
    """Abstract Phase 2 eSIM management service backed by `lpac`."""

    @abstractmethod
    async def get_eid(self, modem_imei: str) -> str:
        """Read eUICC EID via `lpac chip info`."""

    @abstractmethod
    async def list_profiles(self, modem_imei: str) -> list[EsimProfile]:
        """List installed eSIM profiles via `lpac profile list`."""

    @abstractmethod
    async def download_profile(
        self,
        modem_imei: str,
        smdp_address: str,
        matching_id: str,
        confirmation_code: str | None = None,
    ) -> None:
        """Download and install an eSIM profile via `lpac profile download`."""

    @abstractmethod
    async def enable_profile(self, modem_imei: str, iccid: str) -> str | None:
        """Enable profile by ICCID, cycle AT+CFUN=0/1, and return updated active ICCID."""

    @abstractmethod
    async def delete_profile(self, modem_imei: str, iccid: str) -> None:
        """Delete a disabled eSIM profile by ICCID."""


class PlaceholderEsimService(EsimService):
    """Phase 1 placeholder raising NotImplementedError until Phase 2 lpac integration."""

    async def get_eid(self, modem_imei: str) -> str:
        raise NotImplementedError("eSIM management via lpac is reserved for Phase 2")

    async def list_profiles(self, modem_imei: str) -> list[EsimProfile]:
        raise NotImplementedError("eSIM management via lpac is reserved for Phase 2")

    async def download_profile(
        self,
        modem_imei: str,
        smdp_address: str,
        matching_id: str,
        confirmation_code: str | None = None,
    ) -> None:
        raise NotImplementedError("eSIM management via lpac is reserved for Phase 2")

    async def enable_profile(self, modem_imei: str, iccid: str) -> str | None:
        raise NotImplementedError("eSIM management via lpac is reserved for Phase 2")

    async def delete_profile(self, modem_imei: str, iccid: str) -> None:
        raise NotImplementedError("eSIM management via lpac is reserved for Phase 2")
