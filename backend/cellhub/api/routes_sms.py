"""SMS conversation, sending, storage sync, and deletion routes (scoped by modem_imei)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from cellhub.modem.at_session import AtCommandError, AtTimeoutError, ModemDisconnectedError
from cellhub.sms.pdu import inspect_sms_encoding

from .deps import AppContainer, get_container, require_auth

router = APIRouter(
    prefix="/api/modems/{imei}/sms",
    tags=["sms"],
    dependencies=[Depends(require_auth)],
)


class SendSmsRequest(BaseModel):
    to: str = Field(..., min_length=1, max_length=32)
    content: str = Field(..., min_length=1, max_length=2000)


class PreviewSmsRequest(BaseModel):
    content: str = Field(default="", max_length=2000)


def _ensure_modem_exists(container: AppContainer, imei: str) -> None:
    if container.modem_repo.get_modem(imei) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Modem {imei} not found")


@router.get("/conversations")
async def list_conversations(
    imei: str,
    q: str | None = Query(default=None, description="Search by phone number or message content"),
    sim_iccid: str | None = Query(default=None, description="Filter by SIM/eSIM ICCID"),
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    _ensure_modem_exists(container, imei)
    conversations = container.sms_repo.list_conversations(imei, sim_iccid=sim_iccid, query=q)
    iccids = container.sms_repo.list_distinct_iccids(imei)
    sim_map = container.sim_repo.get_map()
    sim_profiles = {ic: sim_map[ic] for ic in iccids if ic in sim_map}
    return {
        "modem_imei": imei,
        "count": len(conversations),
        "available_iccids": iccids,
        "sim_profiles": sim_profiles,
        "conversations": conversations,
    }


@router.get("/conversations/{peer_number}")
async def get_conversation(
    imei: str,
    peer_number: str,
    sim_iccid: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    before_id: int | None = Query(default=None),
    mark_read: bool = Query(default=True),
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    _ensure_modem_exists(container, imei)
    messages = container.sms_repo.get_conversation_messages(
        imei,
        peer_number,
        sim_iccid=sim_iccid,
        limit=limit,
        before_id=before_id,
        mark_read=mark_read,
    )
    return {
        "modem_imei": imei,
        "peer_number": peer_number,
        "count": len(messages),
        "messages": messages,
    }


@router.post("/preview")
async def preview_sms(imei: str, body: PreviewSmsRequest) -> dict[str, object]:
    return {"modem_imei": imei, **inspect_sms_encoding(body.content)}


@router.post("/send")
async def send_sms(
    imei: str,
    body: SendSmsRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    worker = container.modem_manager.get_worker(imei)
    if worker is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"Modem {imei} is offline")
    try:
        msg = await worker.send_sms(body.to, body.content)
        return {"ok": True, "message": msg}
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ModemDisconnectedError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except (AtTimeoutError, AtCommandError) as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.post("/sync")
async def sync_sms(
    imei: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    worker = container.modem_manager.get_worker(imei)
    if worker is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"Modem {imei} is offline")
    try:
        new_msgs = await worker.sync_sms()
        return {"ok": True, "synced_count": len(new_msgs), "messages": new_msgs}
    except (ModemDisconnectedError, AtTimeoutError) as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


@router.delete("/conversations/{peer_number}")
async def delete_conversation(
    imei: str,
    peer_number: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    _ensure_modem_exists(container, imei)
    deleted = container.sms_repo.delete_conversation(imei, peer_number)
    return {"ok": True, "deleted_count": deleted}


@router.delete("/{message_id}")
async def delete_message(
    imei: str,
    message_id: int,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    _ensure_modem_exists(container, imei)
    deleted = container.sms_repo.delete_message(imei, message_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"SMS {message_id} not found")
    return {"ok": True, "deleted_id": message_id}
