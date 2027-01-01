"""CellHub FastAPI application factory, lifecycle management, and static SPA hosting."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from cellhub import __version__
from cellhub.api.deps import AppContainer
from cellhub.api.routes_auth import router as auth_router
from cellhub.api.routes_calls import router as calls_router
from cellhub.api.routes_modems import router as modems_router
from cellhub.api.routes_notifications import router as notifications_router
from cellhub.api.routes_reserved import router as reserved_router
from cellhub.api.routes_settings import router as settings_router
from cellhub.api.routes_sims import router as sims_router
from cellhub.api.routes_sms import router as sms_router
from cellhub.api.routes_ws import WebSocketHub, router as ws_router
from cellhub.auth import AuthManager
from cellhub.config import Settings
from cellhub.db.database import Database
from cellhub.db.repositories import (
    CallRepository,
    FeishuLinkRepository,
    ModemRepository,
    NotificationRepository,
    SettingsRepository,
    SimProfileRepository,
    SmsRepository,
)
from cellhub.esim.service import PlaceholderEsimService
from cellhub.event_bus import EventBus
from cellhub.modem.manager import ModemManager
from cellhub.notifications.dispatcher import NotificationDispatcher
from cellhub.notifications.feishu_app import FeishuAppBotService
from cellhub.sms.service import SmsService
from cellhub.voice.call_service import VoiceCallService


def create_app(
    settings: Settings | None = None,
    *,
    start_modem_manager: bool = True,
) -> FastAPI:
    cfg = settings or Settings.from_env()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = Database(cfg.db_path).init()
        secret_dir = cfg.db_path.parent if str(cfg.db_path) != ":memory:" else Path("/tmp/cellhub")
        auth = AuthManager(
            password=cfg.password,
            secret_key=cfg.secret_key,
            secret_file_dir=secret_dir,
        )
        event_bus = EventBus()
        modem_repo = ModemRepository(db)
        sms_repo = SmsRepository(db)
        notification_repo = NotificationRepository(db)
        call_repo = CallRepository(db)
        settings_repo = SettingsRepository(db)
        sim_repo = SimProfileRepository(db)
        feishu_link_repo = FeishuLinkRepository(db)

        sms_service = SmsService(sms_repo=sms_repo, event_bus=event_bus)
        voice_service = VoiceCallService(call_repo=call_repo, event_bus=event_bus)
        modem_manager = ModemManager(
            settings=cfg,
            modem_repo=modem_repo,
            sim_repo=sim_repo,
            sms_service=sms_service,
            voice_service=voice_service,
            event_bus=event_bus,
        )
        notification_dispatcher = NotificationDispatcher(
            event_bus=event_bus,
            repo=notification_repo,
            link_repo=feishu_link_repo,
            sim_repo=sim_repo,
            modem_repo=modem_repo,
            settings_repo=settings_repo,
        )
        feishu_bot = FeishuAppBotService(
            notification_repo=notification_repo,
            link_repo=feishu_link_repo,
            modem_manager=modem_manager,
        )
        ws_hub = WebSocketHub(event_bus=event_bus)

        app.state.container = AppContainer(
            settings=cfg,
            db=db,
            auth=auth,
            event_bus=event_bus,
            modem_repo=modem_repo,
            sms_repo=sms_repo,
            notification_repo=notification_repo,
            call_repo=call_repo,
            settings_repo=settings_repo,
            sim_repo=sim_repo,
            feishu_link_repo=feishu_link_repo,
            sms_service=sms_service,
            voice_service=voice_service,
            modem_manager=modem_manager,
            notification_dispatcher=notification_dispatcher,
            feishu_bot=feishu_bot,
            esim_service=PlaceholderEsimService(),
        )
        app.state.ws_hub = ws_hub

        notification_dispatcher.start()
        ws_hub.start()
        if start_modem_manager:
            await modem_manager.start()
            await feishu_bot.start()

        try:
            yield
        finally:
            if start_modem_manager:
                await feishu_bot.stop()
                await modem_manager.stop()
            ws_hub.stop()
            notification_dispatcher.stop()
            db.close()

    app = FastAPI(
        title="CellHub",
        version=__version__,
        description="Dockerized Quectel EC20 4G Modem Web Management Portal",
        lifespan=lifespan,
    )

    @app.get("/api/health", tags=["system"])
    async def health() -> dict[str, object]:
        container: AppContainer = app.state.container
        return {
            "status": "ok",
            "service": "cellhub",
            "version": __version__,
            "online_modems": container.modem_manager.online_count(),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    app.include_router(auth_router)
    app.include_router(modems_router)
    app.include_router(sms_router)
    app.include_router(calls_router)
    app.include_router(notifications_router)
    app.include_router(sims_router)
    app.include_router(settings_router)
    app.include_router(ws_router)
    app.include_router(reserved_router)

    # Host built static SPA directly from FastAPI (no extra Nginx container required).
    if cfg.static_dir and cfg.static_dir.is_dir():
        assets_dir = cfg.static_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        index_html = cfg.static_dir / "index.html"
        if index_html.is_file():
            static_root = cfg.static_dir.resolve()

            @app.get("/{full_path:path}", include_in_schema=False)
            async def spa_fallback(full_path: str):
                if full_path.startswith("api/") or full_path.startswith("ws/"):
                    raise HTTPException(status_code=404, detail="Not Found")
                candidate = (static_root / full_path).resolve()
                if full_path and candidate.is_file() and static_root in candidate.parents:
                    return FileResponse(candidate)
                return FileResponse(index_html)

    return app


app = create_app()
