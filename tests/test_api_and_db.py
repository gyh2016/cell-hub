"""Integration tests for SQLite repositories, UDH reassembly, auth, REST API, and WebSockets."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from cellhub.config import Settings
from cellhub.main import create_app


def _make_test_settings(tmp_path: Path) -> Settings:
    return Settings(
        host="127.0.0.1",
        port=8000,
        password="test-secret-password",
        secret_key="unit-test-hmac-key",
        db_path=tmp_path / "cellhub_test.db",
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


def test_auth_modems_sms_concat_and_reserved_routes(tmp_path: Path) -> None:
    app = create_app(_make_test_settings(tmp_path), start_modem_manager=False)

    with TestClient(app) as client:
        # Health is public
        h = client.get("/api/health")
        assert h.status_code == 200
        assert h.json()["status"] == "ok"

        # Protected endpoints reject unauthenticated calls
        assert client.get("/api/modems").status_code == 401
        assert client.post("/api/auth/login", json={"password": "wrong"}).status_code == 401

        # Login succeeds and returns bearer token
        login = client.post("/api/auth/login", json={"password": "test-secret-password"})
        assert login.status_code == 200
        token = login.json()["token"]
        headers = {"Authorization": f"Bearer {token}"}

        assert client.get("/api/auth/me", headers=headers).json()["authenticated"] is True

        # Seed a modem and test out-of-order UDH concat reassembly via repository
        container = app.state.container
        imei = "860000000000123"
        container.modem_repo.upsert_modem(
            imei,
            {
                "usb_path": "1:1.2.1",
                "status": "online",
                "manufacturer": "Quectel",
                "model": "EC20F",
                "firmware": "EC20CEFAGR08A03M4G",
                "sim_iccid": "89860300000000000001",
                "operator_name": "CHN-CT",
                "network_type": "LTE FDD",
                "rsrp": -105,
                "temp_c": 41.0,
            },
        )

        # Insert Part 2 before Part 1; message must only appear once both arrive
        part2 = container.sms_repo.add_concat_part_and_maybe_reassemble(
            modem_imei=imei,
            sim_iccid="89860300000000000001",
            peer_number="10001",
            raw_number="10001",
            ref_id=0x17,
            total_parts=2,
            seq_num=2,
            encoding="ucs2",
            part_text="世界！",
            pdu_raw="PDU2",
            sms_timestamp="2026-12-31T23:37:27+08:00",
        )
        assert part2 is None

        merged = container.sms_repo.add_concat_part_and_maybe_reassemble(
            modem_imei=imei,
            sim_iccid="89860300000000000001",
            peer_number="10001",
            raw_number="10001",
            ref_id=0x17,
            total_parts=2,
            seq_num=1,
            encoding="ucs2",
            part_text="你好，",
            pdu_raw="PDU1",
            sms_timestamp="2026-12-31T23:37:27+08:00",
        )
        assert merged is not None
        assert merged["content"] == "你好，世界！"
        assert merged["segment_count"] == 2

        # Verify modem & SMS REST APIs
        modems_resp = client.get("/api/modems", headers=headers)
        assert modems_resp.status_code == 200
        assert modems_resp.json()["count"] == 1

        convs_resp = client.get(f"/api/modems/{imei}/sms/conversations", headers=headers)
        assert convs_resp.status_code == 200
        convs = convs_resp.json()["conversations"]
        assert len(convs) == 1
        assert convs[0]["peer_number"] == "10001"
        assert convs[0]["unread_count"] == 1
        assert convs[0]["last_content"] == "你好，世界！"

        # Opening conversation marks messages as read
        msgs_resp = client.get(f"/api/modems/{imei}/sms/conversations/10001", headers=headers)
        assert msgs_resp.status_code == 200
        assert len(msgs_resp.json()["messages"]) == 1
        convs_after = client.get(f"/api/modems/{imei}/sms/conversations", headers=headers).json()["conversations"]
        assert convs_after[0]["unread_count"] == 0

        # Search & delete
        search_hit = client.get(f"/api/modems/{imei}/sms/conversations?q=世界", headers=headers).json()
        assert search_hit["count"] == 1
        msg_id = msgs_resp.json()["messages"][0]["id"]
        assert client.delete(f"/api/modems/{imei}/sms/{msg_id}", headers=headers).status_code == 200
        assert client.get(f"/api/modems/{imei}/sms/conversations", headers=headers).json()["count"] == 0

        # Phase 2 notifications & calls REST routes + eSIM reserved
        notif_create = client.post(
            "/api/notifications",
            headers=headers,
            json={
                "name": "Feishu Ops",
                "channel_type": "feishu",
                "enabled": False,
                "config": {"webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/demo"},
            },
        )
        assert notif_create.status_code == 201
        notif_id = notif_create.json()["notification"]["id"]
        assert client.get("/api/notifications", headers=headers).json()["count"] == 1
        upd = client.put(
            f"/api/notifications/{notif_id}",
            headers=headers,
            json={"enabled": True, "name": "Feishu Updated"},
        )
        assert upd.status_code == 200
        assert upd.json()["notification"]["enabled"] is True
        assert client.delete(f"/api/notifications/{notif_id}", headers=headers).status_code == 200

        assert client.get(f"/api/modems/{imei}/calls", headers=headers).status_code == 200
        assert client.get(f"/api/modems/{imei}/esim/status", headers=headers).status_code == 501

        # WebSocket /ws/events + /ws/audio/{imei} (offline modem returns MODEM_OFFLINE)
        with client.websocket_connect(f"/ws/events?token={token}") as ws:
            hello = ws.receive_json()
            assert hello["type"] == "ws_connected"
            ws.send_text("ping")
            assert ws.receive_json() == {"type": "pong"}

        with client.websocket_connect(f"/ws/audio/{imei}?token={token}") as ws_audio:
            err = ws_audio.receive_json()
            assert err["code"] == "MODEM_OFFLINE"


def test_auth_disabled_when_password_empty(tmp_path: Path) -> None:
    cfg = _make_test_settings(tmp_path)
    cfg_no_auth = Settings(**{**cfg.__dict__, "password": ""})
    app = create_app(cfg_no_auth, start_modem_manager=False)

    with TestClient(app) as client:
        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["authenticated"] is True
        assert me.json()["auth_enabled"] is False

        assert client.get("/api/modems").status_code == 200

        with client.websocket_connect("/ws/events") as ws:
            hello = ws.receive_json()
            assert hello["type"] == "ws_connected"
