"""SMS sync, UDH reassembly, SIM/ME storage cleanup (AT+CMGD), and outbound send service."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import TYPE_CHECKING, Any

from cellhub.db.repositories import SmsRepository
from cellhub.event_bus import EventBus
from cellhub.modem.parsers import parse_cmgl_pdu

from .pdu import DecodedSms, decode_sms_deliver, encode_sms_submit, normalize_peer_number

if TYPE_CHECKING:
    from cellhub.modem.at_session import AtPortSession

logger = logging.getLogger(__name__)

_CMGS_MR_RE = re.compile(r"^\+CMGS:\s*(\d+)", re.IGNORECASE)
_CMGR_HEADER_RE = re.compile(r"^\+CMGR:\s*(\d+)\s*,", re.IGNORECASE)


class SmsService:
    """Coordinates PDU SMS ingestion, UDH concat merging, AT+CMGD cleanup, and outbound sending."""

    def __init__(self, sms_repo: SmsRepository, event_bus: EventBus) -> None:
        self._repo = sms_repo
        self._event_bus = event_bus
        self._sync_locks: dict[str, asyncio.Lock] = {}

    def _get_lock(self, imei: str) -> asyncio.Lock:
        lock = self._sync_locks.get(imei)
        if lock is None:
            lock = asyncio.Lock()
            self._sync_locks[imei] = lock
        return lock

    async def _ingest_decoded(
        self,
        *,
        modem_imei: str,
        sim_iccid: str,
        decoded: DecodedSms,
    ) -> dict[str, Any] | None:
        """Persist a decoded PDU (directly or as a concat part); return complete message if ready."""
        if decoded.concat_total > 1 and decoded.concat_ref is not None:
            return self._repo.add_concat_part_and_maybe_reassemble(
                modem_imei=modem_imei,
                sim_iccid=sim_iccid,
                peer_number=decoded.peer_number,
                raw_number=decoded.sender,
                ref_id=decoded.concat_ref,
                total_parts=decoded.concat_total,
                seq_num=decoded.concat_seq,
                encoding=decoded.encoding,
                part_text=decoded.content,
                pdu_raw=decoded.pdu_hex,
                sms_timestamp=decoded.timestamp,
            )

        return self._repo.insert_message(
            modem_imei=modem_imei,
            sim_iccid=sim_iccid,
            direction="in",
            peer_number=decoded.peer_number,
            raw_number=decoded.sender,
            content=decoded.content,
            encoding=decoded.encoding,
            status="received",
            is_read=False,
            segment_count=1,
            pdu_raw=decoded.pdu_hex,
            sms_timestamp=decoded.timestamp,
        )

    async def sync_storage(
        self,
        *,
        modem_imei: str,
        sim_iccid: str,
        main_port: "AtPortSession",
        memories: tuple[str, ...] = ("SM", "ME"),
    ) -> list[dict[str, Any]]:
        """Scan SM then ME storages via AT+CMGL=4 (leaving active storage on higher-capacity ME),
        persist to SQLite, and immediately AT+CMGD each entry."""
        new_messages: list[dict[str, Any]] = []
        async with self._get_lock(modem_imei):
            await main_port.aexecute("AT+CMGF=0", timeout=4.0, retries=1)

            for mem in memories:
                cpms_resp = await main_port.aexecute(
                    f'AT+CPMS="{mem}","{mem}","{mem}"', timeout=4.0, retries=0
                )
                if not cpms_resp.ok:
                    logger.debug("[%s] Skipping SMS storage %s: %s", modem_imei, mem, cpms_resp.status)
                    continue

                cmgl_resp = await main_port.aexecute("AT+CMGL=4", timeout=10.0, retries=0)
                if not cmgl_resp.ok:
                    logger.warning("[%s] AT+CMGL=4 on %s failed: %s", modem_imei, mem, cmgl_resp.status)
                    continue

                entries = parse_cmgl_pdu(cmgl_resp.lines)
                for entry in entries:
                    try:
                        decoded = decode_sms_deliver(entry.pdu)
                    except Exception:
                        logger.exception(
                            "[%s] Failed to decode PDU index=%d in %s (pdu=%s)",
                            modem_imei,
                            entry.index,
                            mem,
                            entry.pdu[:64],
                        )
                        continue

                    saved = await self._ingest_decoded(
                        modem_imei=modem_imei,
                        sim_iccid=sim_iccid,
                        decoded=decoded,
                    )
                    # Delete immediately after SQLite persistence to prevent SIM/ME overflow.
                    del_resp = await main_port.aexecute(
                        f"AT+CMGD={entry.index}", timeout=4.0, retries=1
                    )
                    if not del_resp.ok:
                        logger.warning(
                            "[%s] AT+CMGD=%d on %s failed: %s",
                            modem_imei,
                            entry.index,
                            mem,
                            del_resp.status,
                        )
                    if saved is not None:
                        new_messages.append(saved)

        for msg in new_messages:
            await self._event_bus.publish("sms_received", modem_imei=modem_imei, payload=msg)
        return new_messages

    async def handle_cmti(
        self,
        *,
        modem_imei: str,
        sim_iccid: str,
        main_port: "AtPortSession",
        mem: str,
        index: int,
    ) -> list[dict[str, Any]]:
        """Read and delete a newly arrived message indicated by +CMTI: \"<mem>\",<index>."""
        new_messages: list[dict[str, Any]] = []
        fallback_full_sync = False

        async with self._get_lock(modem_imei):
            await main_port.aexecute("AT+CMGF=0", timeout=4.0, retries=1)
            cpms_resp = await main_port.aexecute(
                f'AT+CPMS="{mem}","{mem}","{mem}"', timeout=4.0, retries=0
            )
            if not cpms_resp.ok:
                fallback_full_sync = True
            else:
                cmgr_resp = await main_port.aexecute(f"AT+CMGR={index}", timeout=6.0, retries=0)
                pdu_line = self._extract_cmgr_pdu(cmgr_resp.lines) if cmgr_resp.ok else None
                if not pdu_line:
                    fallback_full_sync = True
                else:
                    try:
                        decoded = decode_sms_deliver(pdu_line)
                        saved = await self._ingest_decoded(
                            modem_imei=modem_imei,
                            sim_iccid=sim_iccid,
                            decoded=decoded,
                        )
                        await main_port.aexecute(f"AT+CMGD={index}", timeout=4.0, retries=1)
                        if saved is not None:
                            new_messages.append(saved)
                    except Exception:
                        logger.exception(
                            "[%s] Failed handling +CMTI %s,%d; falling back to storage scan",
                            modem_imei,
                            mem,
                            index,
                        )
                        fallback_full_sync = True

        for msg in new_messages:
            await self._event_bus.publish("sms_received", modem_imei=modem_imei, payload=msg)

        if fallback_full_sync:
            extra = await self.sync_storage(
                modem_imei=modem_imei,
                sim_iccid=sim_iccid,
                main_port=main_port,
                memories=(mem,),
            )
            new_messages.extend(extra)

        return new_messages

    async def flush_stale_concat(self, modem_imei: str, max_age_sec: int = 60) -> list[dict[str, Any]]:
        committed = self._repo.flush_stale_concat_parts(modem_imei, max_age_sec=max_age_sec)
        for msg in committed:
            await self._event_bus.publish("sms_received", modem_imei=modem_imei, payload=msg)
        return committed

    async def send_sms(
        self,
        *,
        modem_imei: str,
        sim_iccid: str,
        main_port: "AtPortSession",
        to_number: str,
        content: str,
    ) -> dict[str, Any]:
        """Encode (with auto GSM-7/UCS2 and UDH splitting), send over Interface 2, and persist."""
        if not content:
            raise ValueError("SMS content must not be empty")

        segments = encode_sms_submit(to_number, content)
        peer_number = normalize_peer_number(to_number)
        encoding = segments[0].encoding
        pdus = [seg.pdu_hex for seg in segments]
        last_mr: int | None = None

        try:
            await main_port.aexecute("AT+CMGF=0", timeout=4.0, retries=1, check=True)
            for seg in segments:
                resp = await main_port.asend_pdu_command(
                    f"AT+CMGS={seg.tpdu_len}",
                    seg.pdu_hex,
                    prompt_timeout=5.0,
                    submit_timeout=25.0,
                    check=True,
                )
                for line in resp.lines:
                    m = _CMGS_MR_RE.match(line.strip())
                    if m:
                        last_mr = int(m.group(1))
                        break
        except Exception:
            failed_msg = self._repo.insert_message(
                modem_imei=modem_imei,
                sim_iccid=sim_iccid,
                direction="out",
                peer_number=peer_number,
                raw_number=to_number.strip(),
                content=content,
                encoding=encoding,
                status="failed",
                mr=last_mr,
                is_read=True,
                segment_count=len(segments),
                pdu_raw=pdus,
            )
            await self._event_bus.publish("sms_sent", modem_imei=modem_imei, payload=failed_msg)
            raise

        sent_msg = self._repo.insert_message(
            modem_imei=modem_imei,
            sim_iccid=sim_iccid,
            direction="out",
            peer_number=peer_number,
            raw_number=to_number.strip(),
            content=content,
            encoding=encoding,
            status="sent",
            mr=last_mr,
            is_read=True,
            segment_count=len(segments),
            pdu_raw=pdus,
        )
        await self._event_bus.publish("sms_sent", modem_imei=modem_imei, payload=sent_msg)
        return sent_msg

    @staticmethod
    def _extract_cmgr_pdu(lines: list[str]) -> str | None:
        for idx, line in enumerate(lines):
            if _CMGR_HEADER_RE.match(line.strip()) and idx + 1 < len(lines):
                candidate = lines[idx + 1].strip()
                if candidate and all(c in "0123456789ABCDEFabcdef" for c in candidate):
                    return candidate
        return None
