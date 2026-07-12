from __future__ import annotations

import json
import logging
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from time_utils import now_china_time


logger = logging.getLogger(__name__)

REACTION_EVENT_TYPES = {"publish", "like", "repost"}
COMMENT_EVENT_TYPE = "comment"


class ActivityArchive:
    """SQLite archive for target-user activities and QQ notification delivery."""

    def __init__(self, db_path: str | Path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

        with closing(self._connect()) as conn:
            old_events_exist = self._table_exists(conn, "events")
            self._init_schema(conn)
            if old_events_exist:
                self._migrate_legacy_events(conn)

        logger.info(
            "活动数据库就绪: %s | 互动事件=%s | 评论事件=%s | 待通知=%s",
            self.path,
            self.count("reaction"),
            self.count("comment"),
            self.pending_count(),
        )

    def has_event(self, event_id: str) -> bool:
        if not event_id:
            return False
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT 1 FROM reaction_events WHERE event_id = ?
                UNION ALL
                SELECT 1 FROM comment_events WHERE event_id = ?
                LIMIT 1
                """,
                (event_id, event_id),
            ).fetchone()
        return row is not None

    def count(self, event_group: str | None = None) -> int:
        with closing(self._connect()) as conn:
            if event_group == "reaction":
                row = conn.execute("SELECT COUNT(*) AS total FROM reaction_events").fetchone()
                return int(row["total"] if row else 0)
            if event_group == "comment":
                row = conn.execute("SELECT COUNT(*) AS total FROM comment_events").fetchone()
                return int(row["total"] if row else 0)

            reaction_total = conn.execute("SELECT COUNT(*) AS total FROM reaction_events").fetchone()["total"]
            comment_total = conn.execute("SELECT COUNT(*) AS total FROM comment_events").fetchone()["total"]
        return int(reaction_total) + int(comment_total)

    def pending_count(self) -> int:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS total FROM notification_outbox WHERE status IN ('pending', 'failed')"
            ).fetchone()
        return int(row["total"] if row else 0)

    def append_event(self, event: dict[str, Any]) -> bool:
        event_type = str(event.get("event_type") or "")
        if event_type == COMMENT_EVENT_TYPE:
            return self.append_comment_event(event)
        if event_type in REACTION_EVENT_TYPES:
            return self.append_reaction_event(event)
        raise ValueError(f"未知活动类型: {event_type}")

    def append_reaction_event(self, event: dict[str, Any]) -> bool:
        payload = dict(event)
        with closing(self._connect()) as conn:
            with conn:
                inserted = self._insert_reaction_event(conn, payload)

        if inserted:
            logger.info(
                "互动事件已写入 SQLite: event_id=%s type=%s db=%s",
                payload.get("event_id"),
                payload.get("event_type"),
                self.path,
            )
        else:
            logger.debug("互动事件已存在，跳过写入: event_id=%s", payload.get("event_id"))
        return inserted

    def append_comment_event(self, event: dict[str, Any]) -> bool:
        payload = dict(event)
        with closing(self._connect()) as conn:
            with conn:
                inserted = self._insert_comment_event(conn, payload)

        if inserted:
            logger.info(
                "评论事件已写入 SQLite: event_id=%s comment_id=%s db=%s",
                payload.get("event_id"),
                payload.get("comment_id"),
                self.path,
            )
        else:
            logger.debug("评论事件已存在，跳过写入: event_id=%s", payload.get("event_id"))
        return inserted

    def enqueue_notification(self, event_table: str, event_id: str, message: str, image_path: str = "") -> int | None:
        now = now_china_time()
        with closing(self._connect()) as conn:
            with conn:
                cursor = conn.execute(
                    """
                    INSERT OR IGNORE INTO notification_outbox (
                        event_table,
                        event_id,
                        message,
                        image_path,
                        status,
                        attempt_count,
                        next_attempt_at,
                        created_at,
                        updated_at
                    ) VALUES (?, ?, ?, ?, 'pending', 0, ?, ?, ?)
                    """,
                    (event_table, event_id, message, image_path or "", now, now, now),
                )
        if cursor.rowcount == 1:
            logger.info("通知已入队: table=%s event_id=%s image=%s", event_table, event_id, bool(image_path))
            return int(cursor.lastrowid)

        row = self.get_notification(event_table, event_id)
        logger.debug("通知已存在于 outbox，跳过入队: table=%s event_id=%s", event_table, event_id)
        return int(row["outbox_id"]) if row else None

    def get_notification(self, event_table: str, event_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT
                    outbox_id,
                    event_table,
                    event_id,
                    message,
                    image_path,
                    status,
                    attempt_count,
                    last_attempt_at,
                    next_attempt_at,
                    message_id,
                    last_error
                FROM notification_outbox
                WHERE event_table = ? AND event_id = ?
                LIMIT 1
                """,
                (event_table, event_id),
            ).fetchone()
        return dict(row) if row else None

    def update_notification_image_path(self, outbox_id: int, image_path: str) -> None:
        now = now_china_time()
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    UPDATE notification_outbox
                    SET image_path = ?,
                        updated_at = ?
                    WHERE outbox_id = ?
                    """,
                    (_as_text(image_path), now, int(outbox_id)),
                )
        logger.debug("通知图片路径已更新: outbox_id=%s image=%s", outbox_id, bool(image_path))

    def get_pending_notifications(self, limit: int = 10) -> list[dict[str, Any]]:
        now = now_china_time()
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT
                    outbox_id,
                    event_table,
                    event_id,
                    message,
                    image_path,
                    status,
                    attempt_count,
                    last_attempt_at,
                    next_attempt_at,
                    message_id,
                    last_error
                FROM notification_outbox
                WHERE status IN ('pending', 'failed')
                  AND (next_attempt_at = '' OR next_attempt_at <= ?)
                ORDER BY
                    CASE status WHEN 'pending' THEN 0 ELSE 1 END,
                    outbox_id ASC
                LIMIT ?
                """,
                (now, int(limit)),
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_notification_sent(self, outbox_id: int, sent_at: str | None = None, message_id: Any = None) -> None:
        sent_at = sent_at or now_china_time()
        message_id_text = _as_text(message_id)
        with closing(self._connect()) as conn:
            with conn:
                row = conn.execute(
                    "SELECT event_table, event_id FROM notification_outbox WHERE outbox_id = ?",
                    (outbox_id,),
                ).fetchone()
                conn.execute(
                    """
                    UPDATE notification_outbox
                    SET status = 'sent',
                        sent_at = ?,
                        updated_at = ?,
                        message_id = ?,
                        last_error = ''
                    WHERE outbox_id = ?
                    """,
                    (sent_at, sent_at, message_id_text, outbox_id),
                )
                if row:
                    self._update_event_notification(conn, row["event_table"], row["event_id"], "sent", sent_at)
        logger.info("通知发送状态已更新: outbox_id=%s status=sent", outbox_id)

    def mark_notification_failed(self, outbox_id: int, error: str, attempted_at: str | None = None) -> None:
        attempted_at = attempted_at or now_china_time()
        with closing(self._connect()) as conn:
            with conn:
                row = conn.execute(
                    "SELECT event_table, event_id, attempt_count FROM notification_outbox WHERE outbox_id = ?",
                    (outbox_id,),
                ).fetchone()
                if not row:
                    logger.warning("通知失败状态更新跳过，outbox 不存在: outbox_id=%s", outbox_id)
                    return

                attempt_count = int(row["attempt_count"] or 0) + 1
                next_attempt_at = _next_attempt_time(attempted_at, attempt_count)
                conn.execute(
                    """
                    UPDATE notification_outbox
                    SET status = 'failed',
                        attempt_count = ?,
                        last_attempt_at = ?,
                        next_attempt_at = ?,
                        updated_at = ?,
                        last_error = ?
                    WHERE outbox_id = ?
                    """,
                    (attempt_count, attempted_at, next_attempt_at, attempted_at, _clip_error(error), outbox_id),
                )
                self._update_event_notification(
                    conn,
                    row["event_table"],
                    row["event_id"],
                    "failed",
                    "",
                )
        logger.warning(
            "通知发送失败，已保留待补发: outbox_id=%s attempts=%s next=%s error=%s",
            outbox_id,
            attempt_count,
            next_attempt_at,
            _clip_error(error),
        )

    def mark_event_notification_disabled(self, event_table: str, event_id: str) -> None:
        with closing(self._connect()) as conn:
            with conn:
                self._update_event_notification(conn, event_table, event_id, "disabled", "")
        logger.debug("OneBot 未启用，事件仅留档: table=%s event_id=%s", event_table, event_id)

    def update_comment_screenshot_path(self, event_id: str, screenshot_path: str) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    UPDATE comment_events
                    SET screenshot_path = ?
                    WHERE event_id = ?
                    """,
                    (_as_text(screenshot_path), _as_text(event_id)),
                )
        logger.debug("评论截图路径已更新: event_id=%s image=%s", event_id, bool(screenshot_path))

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
                CREATE TABLE IF NOT EXISTS reaction_events (
                    event_id TEXT PRIMARY KEY,
                    reaction_type TEXT NOT NULL,
                    action_text TEXT NOT NULL DEFAULT '',
                    action_desc TEXT NOT NULL DEFAULT '',
                    target_uid INTEGER,
                    target_name TEXT,
                    topic_id INTEGER,
                    dynamic_id TEXT,
                    dynamic_url TEXT,
                    dynamic_type TEXT,
                    dynamic_author_mid TEXT,
                    dynamic_author_name TEXT,
                    dynamic_text TEXT,
                    dynamic_pub_time TEXT,
                    dynamic_pub_ts TEXT,
                    dynamic_stat_json TEXT NOT NULL DEFAULT '{}',
                    discovered_at TEXT NOT NULL,
                    evidence TEXT,
                    notification_status TEXT NOT NULL DEFAULT 'pending',
                    notified_at TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS comment_events (
                    event_id TEXT PRIMARY KEY,
                    comment_id TEXT NOT NULL,
                    target_uid INTEGER,
                    target_name TEXT,
                    topic_id INTEGER,
                    dynamic_id TEXT,
                    dynamic_url TEXT,
                    dynamic_type TEXT,
                    dynamic_author_mid TEXT,
                    dynamic_author_name TEXT,
                    dynamic_text TEXT,
                    dynamic_pub_time TEXT,
                    dynamic_pub_ts TEXT,
                    dynamic_stat_json TEXT NOT NULL DEFAULT '{}',
                    comment_text TEXT NOT NULL,
                    commented_at TEXT NOT NULL,
                    discovered_at TEXT NOT NULL,
                    screenshot_path TEXT NOT NULL DEFAULT '',
                    evidence TEXT,
                    notification_status TEXT NOT NULL DEFAULT 'pending',
                    notified_at TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS notification_outbox (
                    outbox_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_table TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    message TEXT NOT NULL,
                    image_path TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    last_attempt_at TEXT NOT NULL DEFAULT '',
                    next_attempt_at TEXT NOT NULL DEFAULT '',
                    sent_at TEXT NOT NULL DEFAULT '',
                    message_id TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(event_table, event_id)
                );

                CREATE INDEX IF NOT EXISTS idx_reaction_events_discovered_at ON reaction_events(discovered_at);
                CREATE INDEX IF NOT EXISTS idx_reaction_events_target_uid ON reaction_events(target_uid);
                CREATE INDEX IF NOT EXISTS idx_reaction_events_dynamic_id ON reaction_events(dynamic_id);
                CREATE INDEX IF NOT EXISTS idx_reaction_events_reaction_type ON reaction_events(reaction_type);
                CREATE INDEX IF NOT EXISTS idx_reaction_events_notification ON reaction_events(notification_status);

                CREATE INDEX IF NOT EXISTS idx_comment_events_commented_at ON comment_events(commented_at);
                CREATE INDEX IF NOT EXISTS idx_comment_events_discovered_at ON comment_events(discovered_at);
                CREATE INDEX IF NOT EXISTS idx_comment_events_target_uid ON comment_events(target_uid);
                CREATE INDEX IF NOT EXISTS idx_comment_events_dynamic_id ON comment_events(dynamic_id);
                CREATE INDEX IF NOT EXISTS idx_comment_events_comment_id ON comment_events(comment_id);
                CREATE INDEX IF NOT EXISTS idx_comment_events_notification ON comment_events(notification_status);

                CREATE INDEX IF NOT EXISTS idx_outbox_status_next ON notification_outbox(status, next_attempt_at);
                CREATE INDEX IF NOT EXISTS idx_outbox_event ON notification_outbox(event_table, event_id);
                """
            )
            _ensure_column(conn, "reaction_events", "action_text", "TEXT NOT NULL DEFAULT ''")
            _ensure_column(conn, "reaction_events", "action_desc", "TEXT NOT NULL DEFAULT ''")
            _ensure_column(conn, "notification_outbox", "message_id", "TEXT NOT NULL DEFAULT ''")

    def _migrate_legacy_events(self, conn: sqlite3.Connection) -> None:
        already_migrated = self._table_exists(conn, "migration_state") and conn.execute(
            "SELECT 1 FROM migration_state WHERE name = 'legacy_events_v1' LIMIT 1"
        ).fetchone()
        if already_migrated:
            return

        legacy_count = conn.execute("SELECT COUNT(*) AS total FROM events").fetchone()["total"]
        if int(legacy_count) <= 0:
            with conn:
                self._mark_migrated(conn)
            return

        existing_reactions = conn.execute("SELECT COUNT(*) AS total FROM reaction_events").fetchone()["total"]
        existing_comments = conn.execute("SELECT COUNT(*) AS total FROM comment_events").fetchone()["total"]
        if existing_reactions or existing_comments:
            logger.warning("检测到旧 events 表，但新表已有数据，跳过自动迁移: legacy_rows=%s", legacy_count)
            with conn:
                self._mark_migrated(conn)
            return

        self._backup_database()
        migrated_reactions = 0
        migrated_comments = 0
        rows = conn.execute("SELECT * FROM events ORDER BY created_at ASC").fetchall()
        with conn:
            for row in rows:
                event = _legacy_row_to_event(row)
                if event.get("event_type") == COMMENT_EVENT_TYPE:
                    if self._insert_comment_event(conn, event, notification_status="archived"):
                        migrated_comments += 1
                elif event.get("event_type") in REACTION_EVENT_TYPES:
                    if self._insert_reaction_event(conn, event, notification_status="archived"):
                        migrated_reactions += 1
            self._mark_migrated(conn)

        logger.info(
            "旧 events 表迁移完成: reactions=%s comments=%s legacy_rows=%s",
            migrated_reactions,
            migrated_comments,
            legacy_count,
        )

    def _backup_database(self) -> None:
        if not self.path.exists():
            return
        backup_path = self.path.with_name(f"{self.path.stem}.pre_schema_v2{self.path.suffix}")
        if backup_path.exists():
            return
        for suffix in ("", "-wal", "-shm"):
            src = Path(f"{self.path}{suffix}")
            if src.exists():
                dst = Path(f"{backup_path}{suffix}")
                shutil.copy2(src, dst)
        logger.info("旧 SQLite 已备份: %s", backup_path)

    @staticmethod
    def _mark_migrated(conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TABLE IF NOT EXISTS migration_state (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
        conn.execute(
            "INSERT OR REPLACE INTO migration_state (name, applied_at) VALUES ('legacy_events_v1', ?)",
            (now_china_time(),),
        )

    @staticmethod
    def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
            (table_name,),
        ).fetchone()
        return row is not None

    @staticmethod
    def _insert_reaction_event(
        conn: sqlite3.Connection,
        event: dict[str, Any],
        notification_status: str = "pending",
    ) -> bool:
        event_id = _required_text(event, "event_id")
        reaction_type = _as_text(event.get("event_type")) or "unknown"
        discovered_at = _required_text(event, "discovered_at")
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO reaction_events (
                event_id,
                reaction_type,
                action_text,
                action_desc,
                target_uid,
                target_name,
                topic_id,
                dynamic_id,
                dynamic_url,
                dynamic_type,
                dynamic_author_mid,
                dynamic_author_name,
                dynamic_text,
                dynamic_pub_time,
                dynamic_pub_ts,
                dynamic_stat_json,
                discovered_at,
                evidence,
                notification_status,
                notified_at,
                payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?)
            """,
            (
                event_id,
                reaction_type,
                _as_text(event.get("action_text")),
                _as_text(event.get("action_desc")),
                _as_int(event.get("target_uid")),
                _as_text(event.get("target_name")),
                _as_int(event.get("topic_id")),
                _as_text(event.get("dynamic_id")),
                _as_text(event.get("dynamic_url")),
                _as_text(event.get("dynamic_type")),
                _as_text(event.get("dynamic_author_mid")),
                _as_text(event.get("dynamic_author_name")),
                _as_text(event.get("content")),
                _as_text(event.get("dynamic_pub_time")),
                _as_text(event.get("dynamic_pub_ts")),
                json.dumps(event.get("dynamic_stat") or {}, ensure_ascii=False, sort_keys=True),
                discovered_at,
                _as_text(event.get("evidence")),
                notification_status,
                json.dumps(event, ensure_ascii=False, sort_keys=True),
            ),
        )
        return cursor.rowcount == 1

    @staticmethod
    def _insert_comment_event(
        conn: sqlite3.Connection,
        event: dict[str, Any],
        notification_status: str = "pending",
    ) -> bool:
        event_id = _required_text(event, "event_id")
        comment_id = _required_text(event, "comment_id")
        discovered_at = _required_text(event, "discovered_at")
        commented_at = _as_text(event.get("commented_at")) or discovered_at
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO comment_events (
                event_id,
                comment_id,
                target_uid,
                target_name,
                topic_id,
                dynamic_id,
                dynamic_url,
                dynamic_type,
                dynamic_author_mid,
                dynamic_author_name,
                dynamic_text,
                dynamic_pub_time,
                dynamic_pub_ts,
                dynamic_stat_json,
                comment_text,
                commented_at,
                discovered_at,
                screenshot_path,
                evidence,
                notification_status,
                notified_at,
                payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?)
            """,
            (
                event_id,
                comment_id,
                _as_int(event.get("target_uid")),
                _as_text(event.get("target_name")),
                _as_int(event.get("topic_id")),
                _as_text(event.get("dynamic_id")),
                _as_text(event.get("dynamic_url")),
                _as_text(event.get("dynamic_type")),
                _as_text(event.get("dynamic_author_mid")),
                _as_text(event.get("dynamic_author_name")),
                _as_text(event.get("dynamic_text") or event.get("dynamic_content") or ""),
                _as_text(event.get("dynamic_pub_time")),
                _as_text(event.get("dynamic_pub_ts")),
                json.dumps(event.get("dynamic_stat") or {}, ensure_ascii=False, sort_keys=True),
                _as_text(event.get("comment_text") or event.get("content")),
                commented_at,
                discovered_at,
                _as_text(event.get("screenshot_path")),
                _as_text(event.get("evidence")),
                notification_status,
                json.dumps(event, ensure_ascii=False, sort_keys=True),
            ),
        )
        return cursor.rowcount == 1

    @staticmethod
    def _update_event_notification(
        conn: sqlite3.Connection,
        event_table: str,
        event_id: str,
        status: str,
        notified_at: str,
    ) -> None:
        if event_table == "comment_events":
            conn.execute(
                "UPDATE comment_events SET notification_status = ?, notified_at = ? WHERE event_id = ?",
                (status, notified_at, event_id),
            )
            return
        if event_table == "reaction_events":
            conn.execute(
                "UPDATE reaction_events SET notification_status = ?, notified_at = ? WHERE event_id = ?",
                (status, notified_at, event_id),
            )
            return
        logger.warning("未知事件表，无法更新通知状态: table=%s event_id=%s", event_table, event_id)


def event_table_for(event: dict[str, Any]) -> str:
    event_type = str(event.get("event_type") or "")
    if event_type == COMMENT_EVENT_TYPE:
        return "comment_events"
    if event_type in REACTION_EVENT_TYPES:
        return "reaction_events"
    raise ValueError(f"未知活动类型: {event_type}")


def _ensure_column(conn: sqlite3.Connection, table_name: str, column_name: str, definition: str) -> None:
    columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}
    if column_name not in columns:
        conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}")
        logger.info("SQLite 表字段已补齐: table=%s column=%s", table_name, column_name)


def _legacy_row_to_event(row: sqlite3.Row) -> dict[str, Any]:
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except json.JSONDecodeError:
        payload = {}

    event = dict(payload) if isinstance(payload, dict) else {}
    event_type = _as_text(row["event_type"])
    event["event_id"] = _as_text(row["event_id"])
    event["event_type"] = event_type
    event["target_uid"] = row["target_uid"]
    event["target_name"] = _as_text(row["target_name"])
    event["topic_id"] = row["topic_id"]
    event["dynamic_id"] = _as_text(row["dynamic_id"])
    event["dynamic_url"] = _as_text(row["dynamic_url"])
    event["discovered_at"] = _as_text(row["detected_at"]) or _as_text(row["activity_time"]) or now_china_time()
    event["content"] = _as_text(row["content"])
    event["screenshot_path"] = _as_text(row["screenshot_path"])

    if event_type == COMMENT_EVENT_TYPE:
        event["comment_id"] = _extract_comment_id(event)
        event["comment_text"] = _as_text(row["content"])
        event["commented_at"] = _as_text(row["activity_time"]) or event["discovered_at"]
        event["dynamic_text"] = _as_text(event.get("dynamic_text") or "")
    else:
        event["content"] = _as_text(row["content"])

    return event


def _extract_comment_id(event: dict[str, Any]) -> str:
    raw = event.get("raw") if isinstance(event.get("raw"), dict) else {}
    return _as_text(raw.get("rpid")) or _as_text(event.get("comment_id")) or _as_text(event.get("event_id")).rsplit(":", 1)[-1]


def _next_attempt_time(attempted_at: str, attempt_count: int) -> str:
    from datetime import datetime, timedelta

    delays = [60, 180, 300, 600, 1800]
    delay_seconds = delays[min(max(attempt_count - 1, 0), len(delays) - 1)]
    try:
        base = datetime.strptime(attempted_at, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        base = datetime.strptime(now_china_time(), "%Y-%m-%d %H:%M:%S")
    return (base + timedelta(seconds=delay_seconds)).strftime("%Y-%m-%d %H:%M:%S")


def _required_text(event: dict[str, Any], key: str) -> str:
    value = _as_text(event.get(key))
    if not value:
        raise ValueError(f"活动事件缺少 {key}")
    return value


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


def _clip_error(error: str, limit: int = 500) -> str:
    text = _as_text(error).replace("\n", "\\n")
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."
