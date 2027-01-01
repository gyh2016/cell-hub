"""SQLite connection manager and CellHub schema DDL."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA_DDL = """
-- 1. Modems table (primary key: IMEI)
CREATE TABLE IF NOT EXISTS modems (
    imei             TEXT PRIMARY KEY,
    usb_path         TEXT,
    status           TEXT NOT NULL DEFAULT 'offline',
    manufacturer     TEXT,
    model            TEXT,
    firmware         TEXT,
    imsi             TEXT,
    sim_iccid        TEXT,
    sim_status       TEXT,
    operator_name    TEXT,
    network_type     TEXT,
    reg_status       TEXT,
    ims_registered   INTEGER NOT NULL DEFAULT 0,
    csq              INTEGER,
    rsrp             INTEGER,
    rsrq             INTEGER,
    rssi             INTEGER,
    sinr             INTEGER,
    band             TEXT,
    temp_c           REAL,
    airplane_mode    INTEGER NOT NULL DEFAULT 0,
    status_json      TEXT,
    last_seen_at     TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

-- 2. Reassembled SMS records (partitioned by modem_imei + sim_iccid)
CREATE TABLE IF NOT EXISTS sms_messages (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    modem_imei       TEXT NOT NULL,
    sim_iccid        TEXT NOT NULL DEFAULT '',
    direction        TEXT NOT NULL CHECK (direction IN ('in', 'out')),
    peer_number      TEXT NOT NULL,
    raw_number       TEXT NOT NULL,
    content          TEXT NOT NULL,
    encoding         TEXT NOT NULL DEFAULT 'ucs2',
    status           TEXT NOT NULL DEFAULT 'received',
    mr               INTEGER,
    is_read          INTEGER NOT NULL DEFAULT 0,
    segment_count    INTEGER NOT NULL DEFAULT 1,
    pdu_raw          TEXT,
    sms_timestamp    TEXT,
    created_at       TEXT NOT NULL,
    FOREIGN KEY (modem_imei) REFERENCES modems(imei) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sms_conv
    ON sms_messages (modem_imei, peer_number, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_sms_iccid
    ON sms_messages (modem_imei, sim_iccid, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_sms_unread
    ON sms_messages (modem_imei, is_read) WHERE is_read = 0;

-- 3. Concatenated SMS (UDH) partial segment staging table
CREATE TABLE IF NOT EXISTS sms_concat_parts (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    modem_imei       TEXT NOT NULL,
    sim_iccid        TEXT NOT NULL DEFAULT '',
    peer_number      TEXT NOT NULL,
    raw_number       TEXT NOT NULL,
    ref_id           INTEGER NOT NULL,
    total_parts      INTEGER NOT NULL,
    seq_num          INTEGER NOT NULL,
    encoding         TEXT NOT NULL,
    part_text        TEXT NOT NULL,
    pdu_raw          TEXT NOT NULL,
    sms_timestamp    TEXT,
    received_at      TEXT NOT NULL,
    UNIQUE (modem_imei, sim_iccid, peer_number, ref_id, total_parts, seq_num)
);

-- 4. [Phase 2 Reserved] Notification forwarding targets (WeCom / Feishu / Webhook)
CREATE TABLE IF NOT EXISTS notifications (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    name             TEXT NOT NULL,
    channel_type     TEXT NOT NULL,
    enabled          INTEGER NOT NULL DEFAULT 0,
    modem_imei       TEXT,
    events_json      TEXT NOT NULL DEFAULT '["sms_received","modem_offline"]',
    config_json      TEXT NOT NULL DEFAULT '{}',
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

-- 5. [Phase 2 Reserved] Voice call history
CREATE TABLE IF NOT EXISTS calls (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    modem_imei       TEXT NOT NULL,
    sim_iccid        TEXT NOT NULL DEFAULT '',
    direction        TEXT NOT NULL CHECK (direction IN ('in', 'out')),
    peer_number      TEXT NOT NULL,
    status           TEXT NOT NULL,
    started_at       TEXT NOT NULL,
    answered_at      TEXT,
    ended_at         TEXT,
    duration_sec     INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL,
    FOREIGN KEY (modem_imei) REFERENCES modems(imei) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_calls_modem_time
    ON calls (modem_imei, started_at DESC);

-- 6. Runtime application settings
CREATE TABLE IF NOT EXISTS app_settings (
    key              TEXT PRIMARY KEY,
    value            TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

-- 7. Feishu message_id <-> SMS peer mapping for native quote-reply & 30-min reply chains
CREATE TABLE IF NOT EXISTS feishu_message_links (
    feishu_msg_id    TEXT PRIMARY KEY,
    chat_id          TEXT NOT NULL DEFAULT '',
    modem_imei       TEXT NOT NULL,
    peer_number      TEXT NOT NULL,
    sms_id           INTEGER,
    created_at       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_feishu_links_created
    ON feishu_message_links (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_feishu_links_anchor
    ON feishu_message_links (chat_id, modem_imei, peer_number, created_at DESC);

-- 8. SIM / eSIM profile metadata bound strictly to globally unique ICCID
CREATE TABLE IF NOT EXISTS sim_profiles (
    iccid            TEXT PRIMARY KEY,
    phone_number     TEXT NOT NULL DEFAULT '',
    alias            TEXT NOT NULL DEFAULT '',
    source           TEXT NOT NULL DEFAULT 'manual',
    updated_at       TEXT NOT NULL
);
"""


class Database:
    """Thread-safe SQLite database wrapper with WAL mode and schema auto-init."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    def init(self) -> "Database":
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        # Idempotent migration for existing DBs created before `chat_id` was added to feishu_message_links
        existing_tables = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "feishu_message_links" in existing_tables:
            cols = {
                r[1] for r in conn.execute("PRAGMA table_info(feishu_message_links)").fetchall()
            }
            if "chat_id" not in cols:
                conn.execute("ALTER TABLE feishu_message_links ADD COLUMN chat_id TEXT NOT NULL DEFAULT ''")
        conn.executescript(SCHEMA_DDL)
        conn.commit()
        self._conn = conn
        return self

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        if self._conn is None:
            raise RuntimeError("Database has not been initialized")
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
