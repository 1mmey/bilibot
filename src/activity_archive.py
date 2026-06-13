from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any


logger = logging.getLogger(__name__)


class ActivityArchive:
    """SQLite archive for detected target-user activities."""

    def __init__(self, db_path: str | Path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

        with closing(self._connect()) as conn:
            self._init_schema(conn)

        logger.info("活动数据库就绪: %s | 历史事件=%s", self.path, self.count())

    def has_event(self, event_id: str) -> bool:
        if not event_id:
            return False
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT 1 FROM events WHERE event_id = ? LIMIT 1", (event_id,)).fetchone()
        return row is not None

    def count(self) -> int:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT COUNT(*) AS total FROM events").fetchone()
        return int(row["total"] if row else 0)

    def append(self, event: dict[str, Any]) -> bool:
        payload = dict(event)
        with closing(self._connect()) as conn:
            with conn:
                inserted = self._insert_event(conn, payload)

        if inserted:
            logger.info(
                "活动留档已写入 SQLite: event_id=%s type=%s db=%s",
                payload.get("event_id"),
                payload.get("event_type"),
                self.path,
            )
        else:
            logger.debug("活动已存在于 SQLite，跳过写入: event_id=%s", payload.get("event_id"))
        return inserted

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @staticmethod
    def _init_schema(conn: sqlite3.Connection) -> None:
        with conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS events (
                    event_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    target_uid INTEGER,
                    target_name TEXT,
                    topic_id INTEGER,
                    dynamic_id TEXT,
                    dynamic_url TEXT,
                    activity_time TEXT,
                    activity_time_source TEXT,
                    detected_at TEXT,
                    content TEXT,
                    screenshot_path TEXT,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (datetime('now'))
                );

                CREATE INDEX IF NOT EXISTS idx_events_detected_at ON events(detected_at);
                CREATE INDEX IF NOT EXISTS idx_events_activity_time ON events(activity_time);
                CREATE INDEX IF NOT EXISTS idx_events_target_uid ON events(target_uid);
                CREATE INDEX IF NOT EXISTS idx_events_dynamic_id ON events(dynamic_id);
                CREATE INDEX IF NOT EXISTS idx_events_event_type ON events(event_type);
                """
            )

    @staticmethod
    def _insert_event(conn: sqlite3.Connection, event: dict[str, Any]) -> bool:
        event_id = str(event.get("event_id") or "")
        event_type = str(event.get("event_type") or "")
        if not event_id:
            raise ValueError("活动事件缺少 event_id")
        if not event_type:
            event_type = "unknown"

        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO events (
                event_id,
                event_type,
                target_uid,
                target_name,
                topic_id,
                dynamic_id,
                dynamic_url,
                activity_time,
                activity_time_source,
                detected_at,
                content,
                screenshot_path,
                payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                event_type,
                _as_int(event.get("target_uid")),
                _as_text(event.get("target_name")),
                _as_int(event.get("topic_id")),
                _as_text(event.get("dynamic_id")),
                _as_text(event.get("dynamic_url")),
                _as_text(event.get("activity_time")),
                _as_text(event.get("activity_time_source")),
                _as_text(event.get("detected_at")),
                _as_text(event.get("content")),
                _as_text(event.get("screenshot_path")),
                json.dumps(event, ensure_ascii=False, sort_keys=True),
            ),
        )
        return cursor.rowcount == 1


def _as_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value)
