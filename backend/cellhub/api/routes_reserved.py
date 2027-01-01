"""Phase 2+ reserved REST route skeleton: lpac eSIM management."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from .deps import AppContainer, get_container, require_auth

router = APIRouter(tags=["esim-reserved"], dependencies=[Depends(require_auth)])


@router.get("/api/modems/{imei}/esim/status")
async def esim_status(
    imei: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    """[Phase 2+ Reserved] eSIM management via lpac over temporary Interface 3 PTY."""
    try:
        eid = await container.esim_service.get_eid(imei)
        return {"modem_imei": imei, "eid": eid}
    except NotImplementedError as exc:
        raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc)) from exc
