"""VoLTE voice call control and call history REST routes (scoped by modem_imei)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from cellhub.modem.at_session import AtCommandError, AtTimeoutError, ModemDisconnectedError
from cellhub.usb.channel import UsbChannelError

from .deps import AppContainer, get_container, require_auth

router = APIRouter(
    prefix="/api/modems/{imei}/calls",
    tags=["voice"],
    dependencies=[Depends(require_auth)],
)


class DialRequest(BaseModel):
    number: str = Field(..., min_length=1, max_length=32)


class DtmfRequest(BaseModel):
    digit: str = Field(..., min_length=1, max_length=1)


@router.get("")
async def list_calls(
    imei: str,
    limit: int = Query(default=50, ge=1, le=200),
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    calls = container.call_repo.list_calls(imei, limit=limit)
    active = container.voice_service.get_active_call(imei)
    return {
        "modem_imei": imei,
        "count": len(calls),
        "active_call": active,
        "calls": calls,
    }


@router.get("/active")
async def get_active_call(
    imei: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    return container.voice_service.get_active_call(imei)


@router.post("/dial")
async def dial_call(
    imei: str,
    body: DialRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    worker = container.modem_manager.get_worker(imei)
    if worker is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"模组 {imei} 不在线")
    try:
        call = await container.voice_service.dial(worker, body.number)
        return {"ok": True, "call": call}
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (ModemDisconnectedError, UsbChannelError, AtTimeoutError, AtCommandError) as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.post("/answer")
async def answer_call(
    imei: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    worker = container.modem_manager.get_worker(imei)
    if worker is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"模组 {imei} 不在线")
    try:
        call = await container.voice_service.answer(worker)
        return {"ok": True, "call": call}
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (ModemDisconnectedError, UsbChannelError, AtTimeoutError, AtCommandError) as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.post("/hangup")
async def hangup_call(
    imei: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    worker = container.modem_manager.get_worker(imei)
    if worker is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"模组 {imei} 不在线")
    try:
        idle = await container.voice_service.hangup(worker)
        return {"ok": True, "call": idle}
    except ModemDisconnectedError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


@router.post("/dtmf")
async def send_dtmf(
    imei: str,
    body: DtmfRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    worker = container.modem_manager.get_worker(imei)
    if worker is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"模组 {imei} 不在线")
    try:
        await container.voice_service.send_dtmf(worker, body.digit)
        return {"ok": True, "digit": body.digit.upper()}
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (ModemDisconnectedError, AtTimeoutError, AtCommandError) as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.delete("/{call_id}")
async def delete_call(
    imei: str,
    call_id: int,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    deleted = container.call_repo.delete_call(imei, call_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="通话记录不存在")
    return {"ok": True, "deleted_id": call_id}
