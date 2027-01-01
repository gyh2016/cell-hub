"""Tests for Phase 2.1 (Feishu & Webhook notifications) and Phase 2.2 (CLCC & VoiceCallService)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from cellhub.db.database import Database
from cellhub.db.repositories import CallRepository, ModemRepository, NotificationRepository
from cellhub.event_bus import Event, EventBus
from cellhub.modem.at_session import AtResponse
from cellhub.modem.parsers import parse_clcc
from cellhub.notifications.channels import (
    FeishuNotifier,
    WebhookNotifier,
    build_feishu_signature,
    list_supported_channels,
)
from cellhub.notifications.dispatcher import NotificationDispatcher
from cellhub.voice.call_service import VoiceCallService


def test_parse_clcc_filters_ecm_data_bearers() -> None:
    lines = [
        '+CLCC: 1,1,0,1,0,"",128',  # mode=1 data bearer (must be ignored for voice)
        '+CLCC: 2,1,0,1,0,"",128',
        '+CLCC: 4,0,3,0,0,"13800138000",129',  # mode=0 outgoing alerting voice call
    ]
    voice = parse_clcc(lines, voice_only=True)
    assert len(voice) == 1
    assert voice[0].call_idx == 4
    assert voice[0].direction == "out"
    assert voice[0].state == "alerting"
    assert voice[0].number == "13800138000"

    all_entries = parse_clcc(lines, voice_only=False)
    assert len(all_entries) == 3


@pytest.mark.asyncio
async def test_feishu_and_webhook_notifiers_and_dispatcher(tmp_path: Path) -> None:
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append({"url": str(request.url), "headers": dict(request.headers), "body": body})
        if "feishu" in str(request.url):
            return httpx.Response(200, json={"code": 0, "msg": "success"})
        return httpx.Response(200, json={"received": True})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        # 1. Direct FeishuNotifier with signing secret
        feishu = FeishuNotifier()
        ev = Event(
            type="sms_received",
            modem_imei="860000000000123",
            payload={
                "peer_number": "10001",
                "content": "测试验证码 654321",
                "sms_timestamp": "2027-01-01T01:00:00+08:00",
                "created_at": "2027-01-01T01:00:02+08:00",
            },
        )
        res = await feishu.send(
            ev,
            {"webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/test", "secret": "my-sec"},
            client=client,
        )
        assert res.ok is True
        feishu_body = captured[-1]["body"]
        assert feishu_body["msg_type"] == "interactive"
        assert feishu_body["sign"] == build_feishu_signature("my-sec", feishu_body["timestamp"])

        # 2. Direct WebhookNotifier with Bearer + HMAC signature
        wh = WebhookNotifier()
        res2 = await wh.send(
            ev,
            {"webhook_url": "https://example.local/hook", "secret": "tok-123"},
            client=client,
        )
        assert res2.ok is True
        assert captured[-1]["headers"]["authorization"] == "Bearer tok-123"
        assert captured[-1]["headers"]["x-cellhub-signature-256"].startswith("sha256=")
        assert captured[-1]["body"]["event"] == "sms_received"

        # 3. Dispatcher dynamic config + call_ringing dedup + test action
        db = Database(tmp_path / "notif.db").init()
        try:
            repo = NotificationRepository(db)
            bus = EventBus()
            ch = repo.create(
                name="飞书群",
                channel_type="feishu",
                enabled=True,
                events=["call_ringing", "sms_received"],
                config={"webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/live"},
            )
            dispatcher = NotificationDispatcher(bus, repo, http_client=client)
            dispatcher.start()

            before = len(captured)
            await bus.publish("call_ringing", modem_imei="860000000000123", payload={"number": "13800138000"})
            # Repeated RING burst within 20s must be deduplicated
            await bus.publish("call_ringing", modem_imei="860000000000123", payload={"number": "13800138000"})
            await asyncio.sleep(0.05)
            assert len(captured) == before + 1

            test_res = await dispatcher.send_test(ch["id"])
            assert test_res.ok is True
            dispatcher.stop()
        finally:
            db.close()

    channels = [c["channel_type"] for c in list_supported_channels()]
    assert channels == ["feishu_app", "feishu", "webhook"]


class _FakeAtPort:
    def __init__(self) -> None:
        self.commands: list[str] = []
        self.is_alive = True

    async def aexecute(
        self, command: str, timeout: float = 5.0, retries: int = 1, check: bool = False
    ) -> AtResponse:
        self.commands.append(command)
        return AtResponse(command=command, ok=True, status="OK", lines=[], elapsed_ms=1.0)


class _FakeAudioHook:
    def __init__(self) -> None:
        self.enabled = False
        self.enable_calls = 0
        self.disable_calls = 0

    @property
    def is_enabled(self) -> bool:
        return self.enabled

    async def enable_pcm(self, _main_at: Any) -> None:
        self.enabled = True
        self.enable_calls += 1

    async def disable_pcm(self, _main_at: Any = None) -> None:
        self.enabled = False
        self.disable_calls += 1


class _FakeWorker:
    def __init__(self, imei: str) -> None:
        self.imei = imei
        self.sim_iccid = "89860300000000000001"
        self.is_online = True
        self.main_port = _FakeAtPort()
        self.audio_hook = _FakeAudioHook()
        self.clcc_lines: list[str] = []

    async def send_raw_at(self, command: str, port: str = "aux", timeout: float = 5.0) -> AtResponse:
        return AtResponse(command=command, ok=True, status="OK", lines=list(self.clcc_lines), elapsed_ms=1.0)


@pytest.mark.asyncio
async def test_voice_call_lifecycle_dial_dtmf_hangup_and_missed(tmp_path: Path) -> None:
    db = Database(tmp_path / "voice.db").init()
    try:
        imei = "860000000000999"
        ModemRepository(db).upsert_modem(imei, {"status": "online"})
        call_repo = CallRepository(db)
        bus = EventBus()
        events: list[Event] = []

        async def record_ev(ev: Event) -> None:
            events.append(ev)

        bus.subscribe("*", record_ev)

        svc = VoiceCallService(call_repo=call_repo, event_bus=bus)
        worker = _FakeWorker(imei)

        # 1. Dial -> enable PCM -> ATD<num>; -> hangup -> disable PCM
        call = await svc.dial(worker, "138-0013-8000")  # type: ignore[arg-type]
        assert call["state"] == "dialing"
        assert call["peer_number"] == "13800138000"
        assert worker.audio_hook.enable_calls == 1
        assert "ATD13800138000;" in worker.main_port.commands

        idle = await svc.hangup(worker)  # type: ignore[arg-type]
        assert idle["state"] == "idle"
        assert worker.audio_hook.disable_calls == 1
        assert "AT+CHUP" in worker.main_port.commands

        # 2. Incoming RING + CLIP -> remote NO CARRIER -> missed call event & DB record
        await svc.on_urc_ring(worker)  # type: ignore[arg-type]
        await svc.on_urc_clip(worker, "18900001111")  # type: ignore[arg-type]
        assert svc.get_active_call(imei)["state"] == "ringing"
        assert svc.get_active_call(imei)["peer_number"] == "18900001111"

        await svc.on_urc_call_ended(worker, "NO CARRIER")  # type: ignore[arg-type]
        assert svc.get_active_call(imei)["state"] == "idle"

        ev_types = [e.type for e in events]
        assert "call_ringing" in ev_types
        assert "call_missed" in ev_types

        # 3. Incoming RING + CLIP -> answer -> DTMF -> hangup
        await svc.on_urc_ring(worker)  # type: ignore[arg-type]
        await svc.on_urc_clip(worker, "10000")  # type: ignore[arg-type]
        answered = await svc.answer(worker)  # type: ignore[arg-type]
        assert answered["state"] == "active"
        assert "ATA" in worker.main_port.commands

        await svc.send_dtmf(worker, "1")  # type: ignore[arg-type]
        assert 'AT+VTS="1"' in worker.main_port.commands

        await svc.hangup(worker)  # type: ignore[arg-type]
        history = call_repo.list_calls(imei)
        assert len(history) == 3
        assert history[0]["status"] == "completed"
        assert history[1]["status"] == "missed"
    finally:
        db.close()


@pytest.mark.asyncio
async def test_feishu_app_outbound_card_bind_command_and_quote_reply(tmp_path: Path) -> None:
    from cellhub.db.repositories import FeishuLinkRepository
    from cellhub.notifications.feishu_app import (
        FeishuAppBotService,
        FeishuAppNotifier,
        build_feishu_app_card,
        parse_sms_command,
    )

    # 1. Command parser coverage (explicit + prefix-free shortcut + non-phone guard)
    assert parse_sms_command("/sms 10001 108") == (None, "10001", "108")
    assert parse_sms_command("@_user_1 发短信 +86-13800138000 第一行\n第二行") == (
        None,
        "+8613800138000",
        "第一行\n第二行",
    )
    assert parse_sms_command("/sms @010819 10000 查询流量") == ("010819", "10000", "查询流量")
    assert parse_sms_command("10001 108") == (None, "10001", "108")
    assert parse_sms_command("13800138000 快递放门口") == (None, "13800138000", "快递放门口")
    assert parse_sms_command("2027 新年快乐") is None
    assert parse_sms_command("普通聊天内容") is None

    # 2. Outbound cards follow Feishu JSON 2.0 behaviors callback spec
    ev = Event(
        type="sms_received",
        modem_imei="860000000000123",
        payload={"id": 42, "peer_number": "10001", "content": "本月剩余流量 200GB"},
    )
    card = build_feishu_app_card(ev)
    assert card["schema"] == "2.0"
    reply_form = next(el for el in card["body"]["elements"] if el.get("tag") == "form")
    reply_btn = next(el for el in reply_form["elements"] if el.get("tag") == "button")
    assert reply_btn["behaviors"][0]["type"] == "callback"
    assert reply_btn["behaviors"][0]["value"]["action"] == "reply_sms"

    from cellhub.notifications.feishu_app import build_feishu_compose_card
    compose_card = build_feishu_compose_card("10001")
    compose_form = next(el for el in compose_card["body"]["elements"] if el.get("tag") == "form")
    compose_btn = next(el for el in compose_form["elements"] if el.get("tag") == "button")
    assert compose_btn["behaviors"][0]["type"] == "callback"
    assert compose_btn["behaviors"][0]["value"]["action"] == "compose_sms"

    # 3. End-to-end mock Feishu OpenAPI: send text -> save link -> /bind -> /sms -> quote-reply -> auth block
    api_calls: list[dict[str, Any]] = []
    msg_seq = {"n": 0}

    def feishu_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        api_calls.append({"path": request.url.path, "body": body})
        if request.url.path.endswith("/tenant_access_token/internal"):
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "t-demo", "expire": 7200})
        if request.url.path.endswith("/im/v1/messages"):
            msg_seq["n"] += 1
            return httpx.Response(200, json={"code": 0, "data": {"message_id": f"om_sms_{msg_seq['n']:03d}"}})
        if request.url.path.endswith("/reply"):
            msg_seq["n"] += 1
            return httpx.Response(200, json={"code": 0, "data": {"message_id": f"om_reply_{msg_seq['n']:03d}"}})
        if request.url.path.endswith("/reactions"):
            return httpx.Response(200, json={"code": 0, "data": {"reaction_id": "rx_1"}})
        return httpx.Response(404)

    class _FakeSmsWorker:
        def __init__(self, imei: str) -> None:
            self.imei = imei
            self.sent: list[tuple[str, str]] = []

        async def send_sms(self, to_number: str, content: str) -> dict[str, Any]:
            self.sent.append((to_number, content))
            return {"id": 99, "peer_number": to_number, "segment_count": 1}

    class _FakeManager:
        def __init__(self, w: _FakeSmsWorker) -> None:
            self._w = w

        def get_worker(self, imei: str) -> Any:
            return self._w if imei == self._w.imei else None

        def list_modems(self) -> list[dict[str, Any]]:
            return [{"imei": self._w.imei, "connected": True, "model": "EC20F"}]

    db = Database(tmp_path / "feishu_app.db").init()
    try:
        notif_repo = NotificationRepository(db)
        link_repo = FeishuLinkRepository(db)
        worker = _FakeSmsWorker("860000000000123")
        manager = _FakeManager(worker)

        row = notif_repo.create(
            name="飞书短信助手",
            channel_type="feishu_app",
            enabled=True,
            events=["sms_received"],
            config={"app_id": "cli_test", "app_secret": "sec_test", "allowed_open_ids": "ou_owner"},
        )

        async with httpx.AsyncClient(transport=httpx.MockTransport(feishu_handler)) as client:
            bot = FeishuAppBotService(
                notification_repo=notif_repo,
                link_repo=link_repo,
                modem_manager=manager,  # type: ignore[arg-type]
            )
            bot._http_client = client

            # Unauthorized user is rejected
            await bot.handle_inbound_message(
                message_id="om_in_0",
                parent_id="",
                root_id="",
                chat_id="oc_chat_1",
                message_type="text",
                raw_content=json.dumps({"text": "/sms 10001 108"}),
                sender_open_id="ou_stranger",
            )
            assert worker.sent == []

            # Authorized user runs /bind -> updates config.receive_id in DB
            await bot.handle_inbound_message(
                message_id="om_in_1",
                parent_id="",
                root_id="",
                chat_id="oc_chat_1",
                message_type="text",
                raw_content=json.dumps({"text": "/bind"}),
                sender_open_id="ou_owner",
            )
            updated = notif_repo.get(row["id"])
            assert updated is not None and updated["config"]["receive_id"] == "oc_chat_1"

            # Outbound notifier pushes incoming SMS as clean plain text (with optional sim_label) & saves anchor
            ev_with_sim = Event(
                type="sms_received",
                modem_imei="860000000000123",
                payload={
                    "id": 42,
                    "peer_number": "10001",
                    "content": "本月剩余流量 200GB",
                    "sim_label": "电信副卡 · 18900001111",
                    "sms_timestamp": "2027-01-01T08:00:00+00:00",
                    "created_at": "2027-01-01T08:02:15+00:00",
                    "_timezone": "Asia/Shanghai",
                },
            )
            notifier = FeishuAppNotifier(link_repo=link_repo)
            send_res = await notifier.send(ev_with_sim, updated["config"], client=client)
            assert send_res.ok is True
            assert api_calls[-1]["path"].endswith("/im/v1/messages")
            assert api_calls[-1]["body"]["msg_type"] == "text"
            assert "10001  [电信副卡 · 18900001111]" in api_calls[-1]["body"]["content"]
            assert "发信: 2027-01-01 16:00:00 · 送达: 16:02:15 (UTC+8)" in api_calls[-1]["body"]["content"]
            sms_10001_id = f"om_sms_{msg_seq['n']:03d}"
            assert link_repo.get_link(sms_10001_id)["peer_number"] == "10001"  # type: ignore[index]

            # Authorized user sends explicit /sms command -> quiet DONE reaction instead of noisy text reply
            await bot.handle_inbound_message(
                message_id="om_in_2",
                parent_id="",
                root_id="",
                chat_id="oc_chat_1",
                message_type="text",
                raw_content=json.dumps({"text": "/sms 10000 查询余额"}),
                sender_open_id="ou_owner",
            )
            assert api_calls[-1]["path"].endswith("/om_in_2/reactions")
            assert api_calls[-1]["body"]["reaction_type"]["emoji_type"] == "DONE"

            # Incoming reply from 10000 within 30 min quotes user's outbound message `om_in_2`
            ev_10000 = Event(
                type="sms_received",
                modem_imei="860000000000123",
                payload={"id": 43, "peer_number": "10000", "content": "当前余额 88.00 元"},
            )
            res_chain = await notifier.send(ev_10000, updated["config"], client=client)
            assert res_chain.ok is True
            assert api_calls[-1]["path"].endswith("/om_in_2/reply")

            # After >30 min inactivity, incoming SMS from 10000 starts a fresh top-level message
            with db.transaction() as conn:
                conn.execute(
                    "UPDATE feishu_message_links SET created_at = '2020-01-01T00:00:00+00:00' WHERE peer_number = '10000'"
                )
            res_fresh = await notifier.send(ev_10000, updated["config"], client=client)
            assert res_fresh.ok is True
            assert api_calls[-1]["path"].endswith("/im/v1/messages")

            # Authorized user quote-replies directly to the earlier 10001 SMS (works even after >30 min)
            await bot.handle_inbound_message(
                message_id="om_in_3",
                parent_id=sms_10001_id,
                root_id=sms_10001_id,
                chat_id="oc_chat_1",
                message_type="text",
                raw_content=json.dumps({"text": "13800138000 这是我的手机号"}),
                sender_open_id="ou_owner",
            )

            # Prefix-free shortcut `<number> <content>`
            await bot.handle_inbound_message(
                message_id="om_in_4",
                parent_id="",
                root_id="",
                chat_id="oc_chat_1",
                message_type="text",
                raw_content=json.dumps({"text": "10001 108"}),
                sender_open_id="ou_owner",
            )

            assert worker.sent == [
                ("10000", "查询余额"),
                ("10001", "13800138000 这是我的手机号"),
                ("10001", "108"),
            ]

            # Keyword `发` and standalone phone number push pinnable compose card; bot menu `send_sms` pushes card too
            msg_calls_before = sum(1 for c in api_calls if c["path"].endswith("/im/v1/messages"))
            await bot.handle_inbound_message(
                message_id="om_in_5",
                parent_id="",
                root_id="",
                chat_id="oc_chat_1",
                message_type="text",
                raw_content=json.dumps({"text": "发"}),
                sender_open_id="ou_owner",
            )
            await bot.handle_inbound_message(
                message_id="om_in_6",
                parent_id="",
                root_id="",
                chat_id="oc_chat_1",
                message_type="text",
                raw_content=json.dumps({"text": "13800138000"}),
                sender_open_id="ou_owner",
            )
            await bot.handle_bot_menu(open_id="ou_owner", event_key="send_sms")
            msg_calls_after = [c for c in api_calls if c["path"].endswith("/im/v1/messages")]
            assert len(msg_calls_after) == msg_calls_before + 3
            assert "13800138000" in msg_calls_after[-2]["body"]["content"]
    finally:
        db.close()


@pytest.mark.asyncio
async def test_modem_worker_concurrent_stop_emits_offline_once(tmp_path: Path) -> None:
    from cellhub.config import Settings
    from cellhub.modem.worker import ModemWorker

    db = Database(tmp_path / "worker_stop.db").init()
    try:
        modem_repo = ModemRepository(db)
        imei = "860000000000777"
        modem_repo.upsert_modem(imei, {"status": "online"})
        bus = EventBus()
        offline_events: list[Event] = []

        async def on_ev(ev: Event) -> None:
            offline_events.append(ev)

        bus.subscribe("modem_offline", on_ev)

        cfg = Settings(
            host="127.0.0.1",
            port=8000,
            password="",
            secret_key="k",
            db_path=tmp_path / "worker_stop.db",
            static_dir=None,
            usb_vid=0x2C7C,
            usb_pid=0x0125,
            usb_intf_audio=1,
            usb_intf_main=2,
            usb_intf_aux=3,
            usb_scan_interval=3.0,
            poll_interval=20.0,
            log_level="WARNING",
        )
        worker = ModemWorker(
            usb_path="1:1.2.1",
            settings=cfg,
            modem_repo=modem_repo,
            sms_service=None,  # type: ignore[arg-type]
            event_bus=bus,
            loop=asyncio.get_running_loop(),
        )
        worker.imei = imei
        worker._online = True

        # Simulate Interface 2 and Interface 3 firing disconnect simultaneously
        await asyncio.gather(worker.stop(mark_offline=True), worker.stop(mark_offline=True))
        assert len(offline_events) == 1
        assert modem_repo.get_modem(imei)["status"] == "offline"  # type: ignore[index]
    finally:
        db.close()


def test_sim_profile_iccid_isolation_swap_removal_and_cnum(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from cellhub.config import Settings
    from cellhub.main import create_app
    from cellhub.modem.parsers import parse_cnum

    assert parse_cnum(['+CNUM: "MySIM","+8613800138000",145']) == "+8613800138000"
    assert parse_cnum([]) is None

    cfg = Settings(
        host="127.0.0.1",
        port=8000,
        password="",
        secret_key="k",
        db_path=tmp_path / "sim_swap.db",
        static_dir=None,
        usb_vid=0x2C7C,
        usb_pid=0x0125,
        usb_intf_audio=1,
        usb_intf_main=2,
        usb_intf_aux=3,
        usb_scan_interval=60.0,
        poll_interval=60.0,
        log_level="WARNING",
    )
    app = create_app(cfg, start_modem_manager=False)

    with TestClient(app) as client:
        container = app.state.container
        imei = "860000000000555"
        iccid_1 = "89860300000000000001"
        iccid_2 = "89860100000000000002"

        # 1. Insert SIM 1 and configure phone number + alias via REST API
        container.modem_repo.upsert_modem(imei, {"status": "online", "sim_iccid": iccid_1, "sim_status": "READY"})
        put_resp = client.put(
            f"/api/sims/{iccid_1}",
            json={"phone_number": "18900001111", "alias": "电信主卡"},
        )
        assert put_resp.status_code == 200
        assert put_resp.json()["sim"]["display_label"] == "电信主卡 · 18900001111"

        m1 = client.get(f"/api/modems/{imei}").json()
        assert m1["sim_phone_number"] == "18900001111"
        assert m1["sim_display_label"] == "电信主卡 · 18900001111"

        # 2. Swap to SIM 2 -> automatically stops showing SIM 1's number!
        container.modem_repo.upsert_modem(imei, {"status": "online", "sim_iccid": iccid_2, "sim_status": "READY"})
        m2 = client.get(f"/api/modems/{imei}").json()
        assert m2["sim_iccid"] == iccid_2
        assert m2["sim_phone_number"] == ""
        assert m2["sim_display_label"] == ""

        # 3. Remove SIM completely -> sim_iccid is cleared (regression for old COALESCE bug)
        container.modem_repo.upsert_modem(imei, {"status": "online", "sim_iccid": None, "sim_status": "NOT INSERTED"})
        m_none = client.get(f"/api/modems/{imei}").json()
        assert m_none["sim_iccid"] is None
        assert m_none["sim_phone_number"] == ""

        # 4. Re-insert SIM 1 -> original alias & phone number automatically restored
        container.modem_repo.upsert_modem(imei, {"status": "online", "sim_iccid": iccid_1, "sim_status": "READY"})
        m1_again = client.get(f"/api/modems/{imei}").json()
        assert m1_again["sim_display_label"] == "电信主卡 · 18900001111"

        # 5. NotificationDispatcher enriches events with current SIM label
        enriched = container.notification_dispatcher._enrich_event_with_sim(
            Event(
                type="sms_received",
                modem_imei=imei,
                payload={"peer_number": "10001", "content": "测试"},
            )
        )
        assert enriched.payload["sim_label"] == "电信主卡 · 18900001111"

        # 6. Global timezone settings persistence & Feishu message timestamp conversion
        s0 = client.get("/api/settings").json()
        assert s0["timezone"] == "Asia/Shanghai"

        assert client.put("/api/settings", json={"timezone": "Invalid/Zone"}).status_code == 400
        s1 = client.put("/api/settings", json={"timezone": "Asia/Tokyo"})
        assert s1.status_code == 200
        assert s1.json()["timezone"] == "Asia/Tokyo"

        from cellhub.notifications.base import format_event_message
        ev_utc = Event(
            type="modem_online",
            modem_imei=imei,
            payload={"model": "EC20F", "operator_name": "CHN-CT"},
            timestamp="2027-01-01T00:00:00+00:00",
        )
        enriched_tz = container.notification_dispatcher._enrich_event_with_sim(ev_utc)
        assert enriched_tz.payload["_timezone"] == "Asia/Tokyo"
        formatted = format_event_message(enriched_tz)
        assert "2027-01-01 09:00:00 (UTC+9)" in formatted.markdown

        # Ensure every option in COMMON_TIMEZONES is a valid IANA zone
        from cellhub.timezone_util import COMMON_TIMEZONES, is_valid_timezone
        assert len(COMMON_TIMEZONES) >= 26
        assert all(is_valid_timezone(item["id"]) for item in COMMON_TIMEZONES)
