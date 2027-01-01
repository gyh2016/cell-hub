"""REST routes for ICCID-bound SIM/eSIM phone number & alias management."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from .deps import AppContainer, get_container, require_auth

router = APIRouter(
    prefix="/api/sims",
    tags=["sims"],
    dependencies=[Depends(require_auth)],
)


class SimProfileUpdateRequest(BaseModel):
    phone_number: str = Field(default="", max_length=32)
    alias: str = Field(default="", max_length=64)


@router.get("")
async def list_sims(container: AppContainer = Depends(get_container)) -> dict[str, object]:
    items = container.sim_repo.list_all()
    return {"count": len(items), "sims": items}


@router.put("/{iccid}")
async def upsert_sim_profile(
    iccid: str,
    body: SimProfileUpdateRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    clean_iccid = iccid.strip()
    if not clean_iccid:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="ICCID 不能为空")

    profile = container.sim_repo.upsert(
        clean_iccid,
        phone_number=body.phone_number,
        alias=body.alias,
        source="manual",
    )

    # Immediately push updated modem_status for any modem currently holding this ICCID
    for m in container.modem_manager.list_modems():
        if (m.get("sim_iccid") or "").strip() == clean_iccid:
            worker = container.modem_manager.get_worker(str(m["imei"]))
            if worker is not None and worker.status:
                worker.status.update(
                    {
                        "sim_phone_number": profile["phone_number"],
                        "sim_alias": profile["alias"],
                        "sim_display_label": profile["display_label"],
                        "sim_profile_source": profile["source"],
                    }
                )
            await container.event_bus.publish(
                "modem_status", modem_imei=str(m["imei"]), payload=m
            )

    return {"ok": True, "sim": profile}
