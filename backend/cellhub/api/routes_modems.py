"""Modem status monitoring, control actions, and raw AT debug console routes."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from cellhub.modem.at_session import AtCommandError, AtTimeoutError, ModemDisconnectedError

from .deps import AppContainer, get_container, require_auth

router = APIRouter(prefix="/api/modems", tags=["modems"], dependencies=[Depends(require_auth)])


class AirplaneRequest(BaseModel):
    enabled: bool


class RawAtRequest(BaseModel):
    command: str = Field(..., min_length=1, max_length=512)
    port: Literal["aux", "main"] = "aux"
    timeout: float = Field(default=5.0, ge=0.5, le=30.0)


@router.get("")
async def list_modems(container: AppContainer = Depends(get_container)) -> dict[str, object]:
    modems = container.modem_manager.list_modems()
    return {"count": len(modems), "modems": modems}


@router.get("/{imei}")
async def get_modem(imei: str, container: AppContainer = Depends(get_container)) -> dict[str, object]:
    record = container.modem_repo.get_modem(imei)
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Modem {imei} not found")
    worker = container.modem_manager.get_worker(imei)
    record["connected"] = bool(worker and worker.is_online)
    iccid = (record.get("sim_iccid") or "").strip()
    prof = container.sim_repo.get(iccid) if iccid else None
    record["sim_phone_number"] = prof["phone_number"] if prof else ""
    record["sim_alias"] = prof["alias"] if prof else ""
    record["sim_display_label"] = prof["display_label"] if prof else ""
    record["sim_profile_source"] = prof["source"] if prof else None
    return record


@router.post("/{imei}/refresh")
async def refresh_modem(imei: str, container: AppContainer = Depends(get_container)) -> dict[str, object]:
    worker = container.modem_manager.get_worker(imei)
    if worker is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"Modem {imei} is offline")
    try:
        record = await worker.refresh_status(publish_status=True)
        record["connected"] = True
        return record
    except (ModemDisconnectedError, AtTimeoutError) as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


@router.post("/{imei}/reboot")
async def reboot_modem(imei: str, container: AppContainer = Depends(get_container)) -> dict[str, object]:
    worker = container.modem_manager.get_worker(imei)
    if worker is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"Modem {imei} is offline")
    try:
        await worker.reboot()
        return {"ok": True, "imei": imei, "message": "已下发软重启指令 (AT+CFUN=1,1)，模组将自动重连"}
    except ModemDisconnectedError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


@router.post("/{imei}/airplane")
async def set_airplane_mode(
    imei: str,
    body: AirplaneRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    worker = container.modem_manager.get_worker(imei)
    if worker is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"Modem {imei} is offline")
    try:
        record = await worker.set_airplane_mode(body.enabled)
        record["connected"] = True
        return record
    except (ModemDisconnectedError, AtTimeoutError, AtCommandError) as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.post("/{imei}/at")
async def execute_raw_at(
    imei: str,
    body: RawAtRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    worker = container.modem_manager.get_worker(imei)
    if worker is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"Modem {imei} is offline")
    cmd_upper = body.command.strip().upper()
    if cmd_upper.startswith("AT+CMGS"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="交互式 AT+CMGS 请通过短信页面发送，避免原始控制台等待 Ctrl-Z 超时",
        )
    try:
        resp = await worker.send_raw_at(body.command, port=body.port, timeout=body.timeout)
        return {
            "imei": imei,
            "port": body.port,
            "interface": (
                container.settings.usb_intf_main
                if body.port == "main"
                else container.settings.usb_intf_aux
            ),
            "command": resp.command,
            "ok": resp.ok,
            "status": resp.status,
            "lines": resp.lines,
            "raw_text": resp.raw_text,
            "elapsed_ms": resp.elapsed_ms,
        }
    except ModemDisconnectedError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except AtTimeoutError as exc:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
