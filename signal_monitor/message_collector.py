"""
Real-time message collector with anti-deletion capture.

Monitors the Signal Desktop database for new messages and captures them
before they can be deleted (disappearing messages, remote delete).

Strategy:
  - Poll the database at configurable intervals
  - Maintain a local archive of ALL messages ever seen
  - Detect deletions by comparing current DB state to archive
  - Capture disappearing message content before expiration timer fires
  - Record deletion events with timestamps
"""

import json
import time
import sqlite3
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)


class MessageArchive:
    """
    Persistent archive of all captured messages.
    Uses a separate SQLite database (plaintext) as the archive store.
    """

    def __init__(self, archive_path: Path):
        self.archive_path = archive_path
        self.conn = sqlite3.connect(str(archive_path))
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS archived_messages (
                id TEXT PRIMARY KEY,
                conversation_id TEXT,
                body TEXT,
                json_data TEXT,
                source TEXT,
                source_service_id TEXT,
                source_device INTEGER,
                sent_at INTEGER,
                received_at INTEGER,
                server_timestamp INTEGER,
                type TEXT,
                has_attachments INTEGER DEFAULT 0,
                expire_timer INTEGER,
                expiration_start INTEGER,
                is_view_once INTEGER DEFAULT 0,
                first_captured_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                was_deleted INTEGER DEFAULT 0,
                deleted_detected_at TEXT,
                deletion_type TEXT
            );

            CREATE TABLE IF NOT EXISTS archived_attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id TEXT NOT NULL,
                attachment_json TEXT,
                content_type TEXT,
                file_name TEXT,
                size INTEGER,
                local_path TEXT,
                captured_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS collection_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                event_type TEXT NOT NULL,
                details TEXT
            );

            CREATE TABLE IF NOT EXISTS archived_reactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id TEXT,
                conversation_id TEXT,
                emoji TEXT,
                from_id TEXT,
                target_timestamp INTEGER,
                captured_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_archived_conv
                ON archived_messages(conversation_id);
            CREATE INDEX IF NOT EXISTS idx_archived_sent
                ON archived_messages(sent_at);
            CREATE INDEX IF NOT EXISTS idx_archived_deleted
                ON archived_messages(was_deleted);
            CREATE INDEX IF NOT EXISTS idx_archived_source_uuid
                ON archived_messages(source_service_id);
        """)
        self.conn.commit()

    def archive_message(self, msg: dict) -> bool:
        """
        Archive a message. Returns True if this is a new message.
        """
        now = datetime.now(timezone.utc).isoformat()
        msg_id = msg.get("id", "")

        existing = self.conn.execute(
            "SELECT id FROM archived_messages WHERE id = ?", (msg_id,)
        ).fetchone()

        parsed = msg.get("_parsed", {})

        if existing:
            # Update last_seen timestamp and refresh body if it changed
            self.conn.execute(
                "UPDATE archived_messages SET last_seen_at = ?, "
                "body = COALESCE(?, body), "
                "json_data = COALESCE(?, json_data) "
                "WHERE id = ?",
                (now, msg.get("body"), msg.get("json"), msg_id),
            )
            self.conn.commit()
            return False
        else:
            self.conn.execute(
                "INSERT INTO archived_messages ("
                "id, conversation_id, body, json_data, source, "
                "source_service_id, source_device, sent_at, received_at, "
                "server_timestamp, type, has_attachments, expire_timer, "
                "expiration_start, is_view_once, first_captured_at, last_seen_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    msg_id,
                    msg.get("conversationId"),
                    msg.get("body"),
                    msg.get("json"),
                    msg.get("source"),
                    msg.get("sourceServiceId") or parsed.get("sourceServiceId"),
                    msg.get("sourceDevice"),
                    msg.get("sent_at"),
                    msg.get("received_at"),
                    msg.get("serverTimestamp"),
                    msg.get("type"),
                    msg.get("hasAttachments", 0),
                    msg.get("expireTimer"),
                    msg.get("expirationStartTimestamp"),
                    msg.get("isViewOnce", 0),
                    now,
                    now,
                ),
            )
            self.conn.commit()

            # Archive attachments from parsed JSON
            attachments = parsed.get("attachments", [])
            for att in attachments:
                self.conn.execute(
                    "INSERT INTO archived_attachments ("
                    "message_id, attachment_json, content_type, "
                    "file_name, size, local_path, captured_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        msg_id,
                        json.dumps(att),
                        att.get("contentType"),
                        att.get("fileName"),
                        att.get("size"),
                        att.get("path"),
                        now,
                    ),
                )
            self.conn.commit()
            return True

    def mark_deleted(self, msg_id: str, deletion_type: str = "disappeared") -> None:
        """Mark a message as deleted in the archive."""
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "UPDATE archived_messages SET was_deleted = 1, "
            "deleted_detected_at = ?, deletion_type = ? WHERE id = ?",
            (now, deletion_type, msg_id),
        )
        self.conn.commit()

    def get_archived_message_ids(self) -> set[str]:
        """Get all message IDs currently in the archive."""
        rows = self.conn.execute(
            "SELECT id FROM archived_messages WHERE was_deleted = 0"
        ).fetchall()
        return {row[0] for row in rows}

    def log_event(self, event_type: str, details: str = "") -> None:
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "INSERT INTO collection_log (timestamp, event_type, details) "
            "VALUES (?, ?, ?)",
            (now, event_type, details),
        )
        self.conn.commit()

    def archive_reactions(self, reactions: list[dict]) -> None:
        """Archive emoji reactions."""
        now = datetime.now(timezone.utc).isoformat()
        for r in reactions:
            self.conn.execute(
                "INSERT OR REPLACE INTO archived_reactions ("
                "message_id, conversation_id, emoji, from_id, "
                "target_timestamp, captured_at"
                ") VALUES (?, ?, ?, ?, ?, ?)",
                (
                    r.get("messageId"),
                    r.get("conversationId"),
                    r.get("emoji"),
                    r.get("fromId"),
                    r.get("targetTimestamp"),
                    now,
                ),
            )
        self.conn.commit()

    def get_stats(self) -> dict:
        total = self.conn.execute(
            "SELECT count(*) FROM archived_messages"
        ).fetchone()[0]
        deleted = self.conn.execute(
            "SELECT count(*) FROM archived_messages WHERE was_deleted = 1"
        ).fetchone()[0]
        attachments = self.conn.execute(
            "SELECT count(*) FROM archived_attachments"
        ).fetchone()[0]
        return {
            "total_archived": total,
            "deleted_captured": deleted,
            "attachments_archived": attachments,
        }

    def close(self):
        self.conn.close()


class RealtimeCollector:
    """
    Polls the Signal Desktop database and archives messages in real-time.
    Detects deletions by tracking which message IDs disappear between polls.
    """

    def __init__(
        self,
        signal_db,  # SignalDatabase instance
        archive: MessageArchive,
        poll_interval: float = 2.0,
        on_new_message: Callable | None = None,
        on_deletion: Callable | None = None,
    ):
        self.signal_db = signal_db
        self.archive = archive
        self.poll_interval = poll_interval
        self.on_new_message = on_new_message
        self.on_deletion = on_deletion
        self._stop_event = threading.Event()
        self._thread = None
        self._known_message_ids: set[str] = set()

    def start(self) -> None:
        """Start the real-time collection thread."""
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._thread.start()
        self.archive.log_event("collector_started", f"interval={self.poll_interval}s")
        logger.info(f"Real-time collector started (poll every {self.poll_interval}s)")

    def stop(self) -> None:
        """Stop the real-time collection thread."""
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=10)
        self.archive.log_event("collector_stopped")
        logger.info("Real-time collector stopped")

    def collect_once(self) -> dict:
        """
        Run a single collection pass. Returns stats about what was found.
        """
        stats = {"new_messages": 0, "deletions_detected": 0, "errors": 0}

        try:
            # Get current messages from Signal DB
            current_messages = self.signal_db.get_all_messages()
            current_ids = set()

            for msg in current_messages:
                msg_id = msg.get("id")
                if not msg_id:
                    continue
                current_ids.add(msg_id)

                # Parse JSON for full message data
                if msg.get("json"):
                    try:
                        msg["_parsed"] = json.loads(msg["json"])
                    except json.JSONDecodeError:
                        msg["_parsed"] = {}

                is_new = self.archive.archive_message(msg)
                if is_new:
                    stats["new_messages"] += 1
                    if self.on_new_message:
                        self.on_new_message(msg)

            # Detect deletions
            if self._known_message_ids:
                deleted_ids = self._known_message_ids - current_ids
                for deleted_id in deleted_ids:
                    self.archive.mark_deleted(deleted_id, "deleted_from_db")
                    stats["deletions_detected"] += 1
                    if self.on_deletion:
                        self.on_deletion(deleted_id)
                    logger.warning(f"Message deleted detected: {deleted_id}")

            self._known_message_ids = current_ids

            # Also archive reactions
            try:
                reactions = self.signal_db.get_reactions()
                self.archive.archive_reactions(reactions)
            except Exception as e:
                logger.debug(f"Reaction archival failed: {e}")

        except Exception as e:
            stats["errors"] += 1
            logger.error(f"Collection error: {e}")

        return stats

    def _poll_loop(self) -> None:
        """Main polling loop."""
        while not self._stop_event.is_set():
            try:
                stats = self.collect_once()
                if stats["new_messages"] > 0 or stats["deletions_detected"] > 0:
                    logger.info(
                        f"Poll: {stats['new_messages']} new, "
                        f"{stats['deletions_detected']} deletions"
                    )
            except Exception as e:
                logger.error(f"Poll loop error: {e}")

            self._stop_event.wait(self.poll_interval)
