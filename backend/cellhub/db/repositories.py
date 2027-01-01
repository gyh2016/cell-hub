"""SQLite repositories for modems, SMS messages, concat parts, calls, and notifications."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from .database import Database


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {k: row[k] for k in row.keys()}


class ModemRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def upsert_modem(self, imei: str, data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        status_json = data.get("status_json")
        if isinstance(status_json, dict):
            status_json = json.dumps(status_json, ensure_ascii=False)

        fields = {
            "usb_path": data.get("usb_path"),
            "status": data.get("status", "online"),
            "manufacturer": data.get("manufacturer"),
            "model": data.get("model"),
            "firmware": data.get("firmware"),
            "imsi": data.get("imsi"),
            "sim_iccid": data.get("sim_iccid"),
            "sim_status": data.get("sim_status"),
            "operator_name": data.get("operator_name"),
            "network_type": data.get("network_type"),
            "reg_status": data.get("reg_status"),
            "ims_registered": int(bool(data.get("ims_registered", False))),
            "csq": data.get("csq"),
            "rsrp": data.get("rsrp"),
            "rsrq": data.get("rsrq"),
            "rssi": data.get("rssi"),
            "sinr": data.get("sinr"),
            "band": data.get("band"),
            "temp_c": data.get("temp_c"),
            "airplane_mode": int(bool(data.get("airplane_mode", False))),
            "status_json": status_json,
            "last_seen_at": data.get("last_seen_at", now),
            "updated_at": now,
        }

        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO modems (
                    imei, usb_path, status, manufacturer, model, firmware, imsi, sim_iccid,
                    sim_status, operator_name, network_type, reg_status, ims_registered,
                    csq, rsrp, rsrq, rssi, sinr, band, temp_c, airplane_mode, status_json,
                    last_seen_at, created_at, updated_at
                ) VALUES (
                    :imei, :usb_path, :status, :manufacturer, :model, :firmware, :imsi, :sim_iccid,
                    :sim_status, :operator_name, :network_type, :reg_status, :ims_registered,
                    :csq, :rsrp, :rsrq, :rssi, :sinr, :band, :temp_c, :airplane_mode, :status_json,
                    :last_seen_at, :created_at, :updated_at
                )
                ON CONFLICT(imei) DO UPDATE SET
                    usb_path=COALESCE(excluded.usb_path, modems.usb_path),
                    status=excluded.status,
                    manufacturer=COALESCE(excluded.manufacturer, modems.manufacturer),
                    model=COALESCE(excluded.model, modems.model),
                    firmware=COALESCE(excluded.firmware, modems.firmware),
                    imsi=excluded.imsi,
                    sim_iccid=excluded.sim_iccid,
                    sim_status=COALESCE(excluded.sim_status, modems.sim_status),
                    operator_name=excluded.operator_name,
                    network_type=excluded.network_type,
                    reg_status=excluded.reg_status,
                    ims_registered=excluded.ims_registered,
                    csq=excluded.csq,
                    rsrp=excluded.rsrp,
                    rsrq=excluded.rsrq,
                    rssi=excluded.rssi,
                    sinr=excluded.sinr,
                    band=excluded.band,
                    temp_c=excluded.temp_c,
                    airplane_mode=excluded.airplane_mode,
                    status_json=COALESCE(excluded.status_json, modems.status_json),
                    last_seen_at=excluded.last_seen_at,
                    updated_at=excluded.updated_at
                """,
                {"imei": imei, "created_at": now, **fields},
            )
            row = conn.execute("SELECT * FROM modems WHERE imei = ?", (imei,)).fetchone()
        return self._format_modem_row(row)

    def set_status(self, imei: str, status: str) -> None:
        now = utc_now_iso()
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE modems SET status = ?, updated_at = ? WHERE imei = ?",
                (status, now, imei),
            )

    def mark_all_offline(self) -> None:
        now = utc_now_iso()
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE modems SET status = 'offline', updated_at = ? WHERE status != 'offline'",
                (now,),
            )

    def get_modem(self, imei: str) -> dict[str, Any] | None:
        with self._db.transaction() as conn:
            row = conn.execute("SELECT * FROM modems WHERE imei = ?", (imei,)).fetchone()
        return self._format_modem_row(row) if row else None

    def list_modems(self) -> list[dict[str, Any]]:
        with self._db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM modems
                ORDER BY CASE WHEN status = 'online' THEN 0 ELSE 1 END, updated_at DESC
                """
            ).fetchall()
        return [self._format_modem_row(r) for r in rows]

    @staticmethod
    def _format_modem_row(row: sqlite3.Row) -> dict[str, Any]:
        d = _row_to_dict(row)
        d["ims_registered"] = bool(d.get("ims_registered"))
        d["airplane_mode"] = bool(d.get("airplane_mode"))
        raw_snap = d.pop("status_json", None)
        if raw_snap:
            try:
                d["snapshot"] = json.loads(raw_snap)
            except Exception:
                d["snapshot"] = None
        else:
            d["snapshot"] = None
        return d


class SmsRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def insert_message(
        self,
        *,
        modem_imei: str,
        sim_iccid: str,
        direction: str,
        peer_number: str,
        raw_number: str,
        content: str,
        encoding: str,
        status: str,
        mr: int | None = None,
        is_read: bool | None = None,
        segment_count: int = 1,
        pdu_raw: str | list[str] | None = None,
        sms_timestamp: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        read_flag = 1 if (is_read if is_read is not None else direction == "out") else 0
        if isinstance(pdu_raw, list):
            pdu_serialized = json.dumps(pdu_raw)
        else:
            pdu_serialized = pdu_raw

        with self._db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO sms_messages (
                    modem_imei, sim_iccid, direction, peer_number, raw_number, content,
                    encoding, status, mr, is_read, segment_count, pdu_raw, sms_timestamp, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    modem_imei,
                    sim_iccid,
                    direction,
                    peer_number,
                    raw_number,
                    content,
                    encoding,
                    status,
                    mr,
                    read_flag,
                    segment_count,
                    pdu_serialized,
                    sms_timestamp or now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM sms_messages WHERE id = ?", (cur.lastrowid,)).fetchone()
        return self._format_sms_row(row)

    def add_concat_part_and_maybe_reassemble(
        self,
        *,
        modem_imei: str,
        sim_iccid: str,
        peer_number: str,
        raw_number: str,
        ref_id: int,
        total_parts: int,
        seq_num: int,
        encoding: str,
        part_text: str,
        pdu_raw: str,
        sms_timestamp: str | None,
    ) -> dict[str, Any] | None:
        """Persist one UDH segment; atomically merge into sms_messages once all parts arrive."""
        now = utc_now_iso()
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO sms_concat_parts (
                    modem_imei, sim_iccid, peer_number, raw_number, ref_id,
                    total_parts, seq_num, encoding, part_text, pdu_raw, sms_timestamp, received_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    modem_imei,
                    sim_iccid,
                    peer_number,
                    raw_number,
                    ref_id,
                    total_parts,
                    seq_num,
                    encoding,
                    part_text,
                    pdu_raw,
                    sms_timestamp or now,
                    now,
                ),
            )

            rows = conn.execute(
                """
                SELECT * FROM sms_concat_parts
                WHERE modem_imei = ? AND sim_iccid = ? AND peer_number = ?
                  AND ref_id = ? AND total_parts = ?
                ORDER BY seq_num ASC
                """,
                (modem_imei, sim_iccid, peer_number, ref_id, total_parts),
            ).fetchall()

            if len(rows) < total_parts:
                return None

            full_text = "".join(r["part_text"] for r in rows)
            pdus = [r["pdu_raw"] for r in rows]
            first_ts = rows[0]["sms_timestamp"] or now

            cur = conn.execute(
                """
                INSERT INTO sms_messages (
                    modem_imei, sim_iccid, direction, peer_number, raw_number, content,
                    encoding, status, mr, is_read, segment_count, pdu_raw, sms_timestamp, created_at
                ) VALUES (?, ?, 'in', ?, ?, ?, ?, 'received', NULL, 0, ?, ?, ?, ?)
                """,
                (
                    modem_imei,
                    sim_iccid,
                    peer_number,
                    raw_number,
                    full_text,
                    encoding,
                    total_parts,
                    json.dumps(pdus),
                    first_ts,
                    now,
                ),
            )
            conn.execute(
                """
                DELETE FROM sms_concat_parts
                WHERE modem_imei = ? AND sim_iccid = ? AND peer_number = ?
                  AND ref_id = ? AND total_parts = ?
                """,
                (modem_imei, sim_iccid, peer_number, ref_id, total_parts),
            )
            msg_row = conn.execute("SELECT * FROM sms_messages WHERE id = ?", (cur.lastrowid,)).fetchone()
        return self._format_sms_row(msg_row)

    def flush_stale_concat_parts(self, modem_imei: str, max_age_sec: int = 60) -> list[dict[str, Any]]:
        """Commit incomplete UDH segments that have waited longer than max_age_sec so nothing is lost."""
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=max_age_sec)).isoformat()
        committed: list[dict[str, Any]] = []
        now = utc_now_iso()

        with self._db.transaction() as conn:
            groups = conn.execute(
                """
                SELECT modem_imei, sim_iccid, peer_number, ref_id, total_parts
                FROM sms_concat_parts
                WHERE modem_imei = ?
                GROUP BY modem_imei, sim_iccid, peer_number, ref_id, total_parts
                HAVING MAX(received_at) <= ?
                """,
                (modem_imei, cutoff),
            ).fetchall()

            for g in groups:
                parts = conn.execute(
                    """
                    SELECT * FROM sms_concat_parts
                    WHERE modem_imei = ? AND sim_iccid = ? AND peer_number = ?
                      AND ref_id = ? AND total_parts = ?
                    ORDER BY seq_num ASC
                    """,
                    (g["modem_imei"], g["sim_iccid"], g["peer_number"], g["ref_id"], g["total_parts"]),
                ).fetchall()
                if not parts:
                    continue
                by_seq = {int(p["seq_num"]): p["part_text"] for p in parts}
                assembled_chunks = [
                    by_seq.get(seq, f"[第{seq}/{g['total_parts']}段缺失]")
                    for seq in range(1, int(g["total_parts"]) + 1)
                ]
                full_text = "".join(assembled_chunks)
                pdus = [p["pdu_raw"] for p in parts]
                first = parts[0]
                cur = conn.execute(
                    """
                    INSERT INTO sms_messages (
                        modem_imei, sim_iccid, direction, peer_number, raw_number, content,
                        encoding, status, mr, is_read, segment_count, pdu_raw, sms_timestamp, created_at
                    ) VALUES (?, ?, 'in', ?, ?, ?, ?, 'received', NULL, 0, ?, ?, ?, ?)
                    """,
                    (
                        first["modem_imei"],
                        first["sim_iccid"],
                        first["peer_number"],
                        first["raw_number"],
                        full_text,
                        first["encoding"],
                        int(g["total_parts"]),
                        json.dumps(pdus),
                        first["sms_timestamp"] or now,
                        now,
                    ),
                )
                conn.execute(
                    """
                    DELETE FROM sms_concat_parts
                    WHERE modem_imei = ? AND sim_iccid = ? AND peer_number = ?
                      AND ref_id = ? AND total_parts = ?
                    """,
                    (g["modem_imei"], g["sim_iccid"], g["peer_number"], g["ref_id"], g["total_parts"]),
                )
                row = conn.execute("SELECT * FROM sms_messages WHERE id = ?", (cur.lastrowid,)).fetchone()
                committed.append(self._format_sms_row(row))
        return committed

    def list_conversations(
        self,
        modem_imei: str,
        *,
        sim_iccid: str | None = None,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        where = ["modem_imei = ?"]
        params: list[Any] = [modem_imei]
        if sim_iccid:
            where.append("sim_iccid = ?")
            params.append(sim_iccid)
        if query:
            where.append("(peer_number LIKE ? OR raw_number LIKE ? OR content LIKE ?)")
            like = f"%{query}%"
            params.extend([like, like, like])

        where_sql = " AND ".join(where)
        sql = f"""
            WITH filtered AS (
                SELECT * FROM sms_messages WHERE {where_sql}
            ),
            ranked AS (
                SELECT
                    *,
                    ROW_NUMBER() OVER (PARTITION BY peer_number ORDER BY id DESC) AS rn,
                    COUNT(*) OVER (PARTITION BY peer_number) AS message_count,
                    SUM(CASE WHEN direction = 'in' AND is_read = 0 THEN 1 ELSE 0 END)
                        OVER (PARTITION BY peer_number) AS unread_count
                FROM filtered
            )
            SELECT
                peer_number,
                raw_number,
                sim_iccid,
                id AS last_message_id,
                direction AS last_direction,
                content AS last_content,
                sms_timestamp AS last_sms_timestamp,
                created_at AS last_created_at,
                message_count,
                unread_count
            FROM ranked
            WHERE rn = 1
            ORDER BY last_message_id DESC
        """
        with self._db.transaction() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_row_to_dict(r) for r in rows]

    def list_distinct_iccids(self, modem_imei: str) -> list[str]:
        with self._db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT sim_iccid FROM sms_messages
                WHERE modem_imei = ? AND sim_iccid != ''
                ORDER BY sim_iccid ASC
                """,
                (modem_imei,),
            ).fetchall()
        return [r["sim_iccid"] for r in rows]

    def get_conversation_messages(
        self,
        modem_imei: str,
        peer_number: str,
        *,
        sim_iccid: str | None = None,
        limit: int = 100,
        before_id: int | None = None,
        mark_read: bool = True,
    ) -> list[dict[str, Any]]:
        where = ["modem_imei = ?", "peer_number = ?"]
        params: list[Any] = [modem_imei, peer_number]
        if sim_iccid:
            where.append("sim_iccid = ?")
            params.append(sim_iccid)
        if before_id is not None:
            where.append("id < ?")
            params.append(before_id)

        with self._db.transaction() as conn:
            if mark_read:
                conn.execute(
                    """
                    UPDATE sms_messages SET is_read = 1
                    WHERE modem_imei = ? AND peer_number = ? AND is_read = 0
                    """,
                    (modem_imei, peer_number),
                )
            rows = conn.execute(
                f"""
                SELECT * FROM sms_messages
                WHERE {' AND '.join(where)}
                ORDER BY id DESC
                LIMIT ?
                """,
                [*params, limit],
            ).fetchall()
        # Return chronologically ascending for chat UI
        return [self._format_sms_row(r) for r in reversed(rows)]

    def delete_message(self, modem_imei: str, message_id: int) -> bool:
        with self._db.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM sms_messages WHERE modem_imei = ? AND id = ?",
                (modem_imei, message_id),
            )
        return cur.rowcount > 0

    def delete_conversation(self, modem_imei: str, peer_number: str) -> int:
        with self._db.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM sms_messages WHERE modem_imei = ? AND peer_number = ?",
                (modem_imei, peer_number),
            )
        return cur.rowcount

    @staticmethod
    def _format_sms_row(row: sqlite3.Row) -> dict[str, Any]:
        d = _row_to_dict(row)
        d["is_read"] = bool(d.get("is_read"))
        return d


class NotificationRepository:
    """CRUD repository for notification forwarding channels."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def list_all(self) -> list[dict[str, Any]]:
        with self._db.transaction() as conn:
            rows = conn.execute("SELECT * FROM notifications ORDER BY id ASC").fetchall()
        return [self._format(r) for r in rows]

    def list_enabled(self) -> list[dict[str, Any]]:
        with self._db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM notifications WHERE enabled = 1 ORDER BY id ASC"
            ).fetchall()
        return [self._format(r) for r in rows]

    def get(self, notification_id: int) -> dict[str, Any] | None:
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM notifications WHERE id = ?", (notification_id,)
            ).fetchone()
        return self._format(row) if row else None

    def create(
        self,
        *,
        name: str,
        channel_type: str,
        enabled: bool = True,
        modem_imei: str | None = None,
        events: list[str] | None = None,
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        events_json = json.dumps(events or ["sms_received", "call_ringing", "modem_offline"])
        config_json = json.dumps(config or {}, ensure_ascii=False)
        with self._db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO notifications (
                    name, channel_type, enabled, modem_imei, events_json, config_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (name, channel_type, int(enabled), modem_imei or None, events_json, config_json, now, now),
            )
            row = conn.execute("SELECT * FROM notifications WHERE id = ?", (cur.lastrowid,)).fetchone()
        return self._format(row)

    def update(
        self,
        notification_id: int,
        *,
        name: str | None = None,
        channel_type: str | None = None,
        enabled: bool | None = None,
        modem_imei: str | None = None,
        modem_imei_set: bool = False,
        events: list[str] | None = None,
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        existing = self.get(notification_id)
        if existing is None:
            return None
        now = utc_now_iso()
        next_name = name if name is not None else existing["name"]
        next_type = channel_type if channel_type is not None else existing["channel_type"]
        next_enabled = int(enabled) if enabled is not None else int(existing["enabled"])
        next_imei = (modem_imei or None) if modem_imei_set else existing["modem_imei"]
        next_events = json.dumps(events if events is not None else existing["events"])
        next_config = json.dumps(config if config is not None else existing["config"], ensure_ascii=False)

        with self._db.transaction() as conn:
            conn.execute(
                """
                UPDATE notifications
                SET name = ?, channel_type = ?, enabled = ?, modem_imei = ?,
                    events_json = ?, config_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (next_name, next_type, next_enabled, next_imei, next_events, next_config, now, notification_id),
            )
            row = conn.execute("SELECT * FROM notifications WHERE id = ?", (notification_id,)).fetchone()
        return self._format(row) if row else None

    def delete(self, notification_id: int) -> bool:
        with self._db.transaction() as conn:
            cur = conn.execute("DELETE FROM notifications WHERE id = ?", (notification_id,))
        return cur.rowcount > 0

    @staticmethod
    def _format(row: sqlite3.Row) -> dict[str, Any]:
        d = _row_to_dict(row)
        d["enabled"] = bool(d.get("enabled"))
        d["events"] = json.loads(d.pop("events_json", "[]"))
        d["config"] = json.loads(d.pop("config_json", "{}"))
        return d


class CallRepository:
    """Repository for VoLTE voice call history."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def create_call(
        self,
        *,
        modem_imei: str,
        sim_iccid: str,
        direction: str,
        peer_number: str,
        status: str,
        started_at: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        start = started_at or now
        with self._db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO calls (
                    modem_imei, sim_iccid, direction, peer_number, status,
                    started_at, answered_at, ended_at, duration_sec, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, 0, ?)
                """,
                (modem_imei, sim_iccid, direction, peer_number, status, start, now),
            )
            row = conn.execute("SELECT * FROM calls WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _row_to_dict(row)

    def update_call(
        self,
        call_id: int,
        *,
        peer_number: str | None = None,
        status: str | None = None,
        answered_at: str | None = None,
        ended_at: str | None = None,
        duration_sec: int | None = None,
    ) -> dict[str, Any] | None:
        updates: list[str] = []
        params: list[Any] = []
        if peer_number is not None:
            updates.append("peer_number = ?")
            params.append(peer_number)
        if status is not None:
            updates.append("status = ?")
            params.append(status)
        if answered_at is not None:
            updates.append("answered_at = ?")
            params.append(answered_at)
        if ended_at is not None:
            updates.append("ended_at = ?")
            params.append(ended_at)
        if duration_sec is not None:
            updates.append("duration_sec = ?")
            params.append(max(0, int(duration_sec)))
        if not updates:
            return None

        params.append(call_id)
        with self._db.transaction() as conn:
            conn.execute(f"UPDATE calls SET {', '.join(updates)} WHERE id = ?", params)
            row = conn.execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone()
        return _row_to_dict(row) if row else None

    def list_calls(self, modem_imei: str, limit: int = 50) -> list[dict[str, Any]]:
        with self._db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM calls WHERE modem_imei = ?
                ORDER BY id DESC LIMIT ?
                """,
                (modem_imei, limit),
            ).fetchall()
        return [_row_to_dict(r) for r in rows]

    def delete_call(self, modem_imei: str, call_id: int) -> bool:
        with self._db.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM calls WHERE modem_imei = ? AND id = ?",
                (modem_imei, call_id),
            )
        return cur.rowcount > 0


class SettingsRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, key: str, default: str | None = None) -> str | None:
        with self._db.transaction() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set(self, key: str, value: str) -> None:
        now = utc_now_iso()
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (key, value, now),
            )


class FeishuLinkRepository:
    """Maps Feishu message_id <-> (chat_id, modem_imei, peer_number) for quote-reply & short-window threading."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def save_link(
        self,
        *,
        feishu_msg_id: str,
        modem_imei: str,
        peer_number: str,
        chat_id: str = "",
        sms_id: int | None = None,
    ) -> None:
        if not feishu_msg_id:
            return
        now = utc_now_iso()
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO feishu_message_links (
                    feishu_msg_id, chat_id, modem_imei, peer_number, sms_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (feishu_msg_id, chat_id, modem_imei, peer_number, sms_id, now),
            )
            # Keep table bounded to recent 2000 message links
            conn.execute(
                """
                DELETE FROM feishu_message_links
                WHERE feishu_msg_id NOT IN (
                    SELECT feishu_msg_id FROM feishu_message_links
                    ORDER BY created_at DESC LIMIT 2000
                )
                """
            )

    def get_link(self, feishu_msg_id: str) -> dict[str, Any] | None:
        if not feishu_msg_id:
            return None
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM feishu_message_links WHERE feishu_msg_id = ?",
                (feishu_msg_id,),
            ).fetchone()
        return _row_to_dict(row) if row else None

    def get_recent_anchor(
        self,
        *,
        chat_id: str,
        modem_imei: str,
        peer_number: str,
        within_sec: int = 1800,
    ) -> str | None:
        """Return the latest feishu_msg_id for this peer within `within_sec` seconds, or None."""
        if not peer_number:
            return None
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=within_sec)).isoformat()
        with self._db.transaction() as conn:
            row = conn.execute(
                """
                SELECT feishu_msg_id FROM feishu_message_links
                WHERE modem_imei = ? AND peer_number = ?
                  AND (chat_id = ? OR chat_id = '')
                  AND created_at >= ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (modem_imei, peer_number, chat_id, cutoff),
            ).fetchone()
        return str(row["feishu_msg_id"]) if row else None


def format_sim_label(alias: str | None, phone_number: str | None) -> str:
    """Format a concise display label for a SIM card from its optional alias and phone number."""
    a = (alias or "").strip()
    p = (phone_number or "").strip()
    if a and p:
        return f"{a} · {p}"
    return a or p


class SimProfileRepository:
    """Stores user-configured or AT+CNUM-detected phone numbers and aliases keyed strictly by ICCID."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, iccid: str | None) -> dict[str, Any] | None:
        clean = (iccid or "").strip()
        if not clean:
            return None
        with self._db.transaction() as conn:
            row = conn.execute("SELECT * FROM sim_profiles WHERE iccid = ?", (clean,)).fetchone()
        return self._format(row) if row else None

    def list_all(self) -> list[dict[str, Any]]:
        with self._db.transaction() as conn:
            rows = conn.execute("SELECT * FROM sim_profiles ORDER BY updated_at DESC").fetchall()
        return [self._format(r) for r in rows]

    def get_map(self) -> dict[str, dict[str, Any]]:
        return {item["iccid"]: item for item in self.list_all()}

    def upsert(
        self,
        iccid: str,
        *,
        phone_number: str = "",
        alias: str = "",
        source: str = "manual",
    ) -> dict[str, Any]:
        clean = iccid.strip()
        if not clean:
            raise ValueError("ICCID must not be empty")
        now = utc_now_iso()
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO sim_profiles (iccid, phone_number, alias, source, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(iccid) DO UPDATE SET
                    phone_number=excluded.phone_number,
                    alias=excluded.alias,
                    source=excluded.source,
                    updated_at=excluded.updated_at
                """,
                (clean, phone_number.strip(), alias.strip(), source, now),
            )
            row = conn.execute("SELECT * FROM sim_profiles WHERE iccid = ?", (clean,)).fetchone()
        return self._format(row)

    def save_cnum_if_missing(self, iccid: str, phone_number: str) -> dict[str, Any] | None:
        """Persist an AT+CNUM number only if the user hasn't already configured this ICCID."""
        clean_iccid = iccid.strip()
        clean_num = phone_number.strip()
        if not clean_iccid or not clean_num:
            return None
        existing = self.get(clean_iccid)
        if existing is not None and (existing["phone_number"] or existing["source"] == "manual"):
            return existing
        return self.upsert(
            clean_iccid,
            phone_number=clean_num,
            alias=existing["alias"] if existing else "",
            source="cnum",
        )

    @staticmethod
    def _format(row: sqlite3.Row) -> dict[str, Any]:
        d = _row_to_dict(row)
        d["display_label"] = format_sim_label(d.get("alias"), d.get("phone_number"))
        return d
