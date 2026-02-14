"""
SQLCipher database reader for Signal Desktop.

Opens the encrypted Signal Desktop database and provides
query methods for messages, conversations, groups, and metadata.
"""

import json
import sqlite3
import logging
import subprocess
import shutil
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class DatabaseError(Exception):
    pass


class SignalDatabase:
    """
    Reader for Signal Desktop's SQLCipher-encrypted database.

    Supports two backends:
      1. sqlcipher CLI (shells out to sqlcipher binary)
      2. pysqlcipher3 (Python C extension)

    For the export workflow, we decrypt the database to a plaintext
    SQLite copy that can be read on any machine.
    """

    def __init__(self, db_path: Path, hex_key: str):
        self.db_path = Path(db_path)
        self.hex_key = hex_key
        self._conn = None
        self._is_plaintext_copy = False
        self._plaintext_path = None

    def open(self) -> None:
        """Open the database connection."""
        # Try pysqlcipher3 first
        try:
            self._open_pysqlcipher()
            return
        except ImportError:
            logger.debug("pysqlcipher3 not available, trying sqlcipher CLI")
        except Exception as e:
            logger.debug(f"pysqlcipher3 failed: {e}")

        # Fall back to decrypting via sqlcipher CLI to a plaintext copy
        try:
            self._open_via_cli_decrypt()
            return
        except FileNotFoundError:
            logger.debug("sqlcipher CLI not found")
        except Exception as e:
            logger.debug(f"sqlcipher CLI failed: {e}")

        # Last resort: try opening directly (maybe it's already plaintext)
        try:
            self._open_plaintext()
            return
        except Exception as e:
            raise DatabaseError(
                f"Cannot open Signal database. Tried:\n"
                f"  1. pysqlcipher3 (not installed)\n"
                f"  2. sqlcipher CLI (not found)\n"
                f"  3. Direct SQLite (failed: {e})\n\n"
                f"Install sqlcipher: apt install sqlcipher (Linux) / "
                f"brew install sqlcipher (macOS) / "
                f"choco install sqlcipher (Windows)"
            )

    def _open_pysqlcipher(self) -> None:
        """Open using pysqlcipher3 Python bindings."""
        from pysqlcipher3 import dbapi2 as sqlcipher
        conn = sqlcipher.connect(str(self.db_path))
        conn.execute(f"PRAGMA key = \"x'{self.hex_key}'\"")
        conn.execute("PRAGMA journal_mode = WAL")
        # Verify we can read
        conn.execute("SELECT count(*) FROM conversations").fetchone()
        self._conn = conn
        logger.info("Opened database with pysqlcipher3")

    def _open_via_cli_decrypt(self) -> None:
        """Decrypt to a plaintext SQLite file using sqlcipher CLI."""
        sqlcipher_bin = shutil.which("sqlcipher")
        if not sqlcipher_bin:
            raise FileNotFoundError("sqlcipher not in PATH")

        self._plaintext_path = self.db_path.parent / "db_plaintext.sqlite"

        # Use sqlcipher to decrypt to plaintext
        commands = f"""
PRAGMA key = "x'{self.hex_key}'";
ATTACH DATABASE '{self._plaintext_path}' AS plaintext KEY '';
SELECT sqlcipher_export('plaintext');
DETACH DATABASE plaintext;
"""
        result = subprocess.run(
            [sqlcipher_bin, str(self.db_path)],
            input=commands,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode != 0:
            raise DatabaseError(f"sqlcipher CLI failed: {result.stderr}")

        self._conn = sqlite3.connect(str(self._plaintext_path))
        self._conn.row_factory = sqlite3.Row
        self._is_plaintext_copy = True
        # Verify
        self._conn.execute("SELECT count(*) FROM conversations").fetchone()
        logger.info("Opened database via sqlcipher CLI decryption")

    def _open_plaintext(self) -> None:
        """Try opening as a regular SQLite database."""
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("SELECT count(*) FROM conversations").fetchone()
        self._conn = conn
        logger.info("Opened database as plaintext SQLite")

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *args):
        self.close()

    # ── Query Methods ──────────────────────────────────────────────

    def execute(self, sql: str, params: tuple = ()) -> list[dict]:
        """Execute a query and return results as list of dicts."""
        cursor = self._conn.execute(sql, params)
        columns = [desc[0] for desc in cursor.description] if cursor.description else []
        rows = cursor.fetchall()
        return [dict(zip(columns, row)) for row in rows]

    def get_all_conversations(self) -> list[dict]:
        """Get all conversations with parsed JSON data."""
        rows = self.execute(
            "SELECT id, json, e164, serviceId, groupId, active_at, type, "
            "members, name, profileName, profileFamilyName, profileFullName "
            "FROM conversations ORDER BY active_at DESC"
        )
        for row in rows:
            if row.get("json"):
                try:
                    row["_parsed"] = json.loads(row["json"])
                except json.JSONDecodeError:
                    row["_parsed"] = {}
        return rows

    def get_conversation_by_id(self, conv_id: str) -> dict | None:
        """Get a single conversation by ID."""
        rows = self.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        )
        if rows:
            row = rows[0]
            if row.get("json"):
                try:
                    row["_parsed"] = json.loads(row["json"])
                except json.JSONDecodeError:
                    row["_parsed"] = {}
            return row
        return None

    def get_messages_for_conversation(
        self, conv_id: str, limit: int = 10000, offset: int = 0
    ) -> list[dict]:
        """Get all messages for a conversation, ordered by time."""
        rows = self.execute(
            "SELECT id, json, body, conversationId, type, source, "
            "sourceServiceId, sourceDevice, sent_at, received_at, "
            "serverTimestamp, hasAttachments, readStatus, seenStatus, "
            "isErased, isViewOnce, expireTimer, expirationStartTimestamp "
            "FROM messages "
            "WHERE conversationId = ? "
            "ORDER BY received_at ASC "
            "LIMIT ? OFFSET ?",
            (conv_id, limit, offset),
        )
        for row in rows:
            if row.get("json"):
                try:
                    row["_parsed"] = json.loads(row["json"])
                except json.JSONDecodeError:
                    row["_parsed"] = {}
        return rows

    def get_all_messages(self, limit: int = 100000) -> list[dict]:
        """Get all messages across all conversations."""
        return self.execute(
            "SELECT id, json, body, conversationId, type, source, "
            "sourceServiceId, sourceDevice, sent_at, received_at, "
            "serverTimestamp, hasAttachments, readStatus, "
            "isErased, isViewOnce, expireTimer "
            "FROM messages ORDER BY received_at ASC LIMIT ?",
            (limit,),
        )

    def search_messages(self, query: str, limit: int = 500) -> list[dict]:
        """Full-text search across all message bodies."""
        return self.execute(
            "SELECT m.id, m.body, m.conversationId, m.sent_at, m.received_at, "
            "m.source, m.sourceServiceId, m.type "
            "FROM messages m "
            "INNER JOIN messages_fts fts ON m.rowid = fts.rowid "
            "WHERE messages_fts MATCH ? "
            "ORDER BY m.received_at DESC LIMIT ?",
            (query, limit),
        )

    def get_message_count(self) -> int:
        rows = self.execute("SELECT count(*) as cnt FROM messages")
        return rows[0]["cnt"]

    def get_conversation_count(self) -> int:
        rows = self.execute("SELECT count(*) as cnt FROM conversations")
        return rows[0]["cnt"]

    def get_attachments(self, message_id: str = None) -> list[dict]:
        """Get attachment metadata, optionally filtered by message."""
        if message_id:
            return self.execute(
                "SELECT * FROM message_attachments WHERE messageId = ?",
                (message_id,),
            )
        return self.execute(
            "SELECT * FROM message_attachments ORDER BY receivedAt DESC"
        )

    def get_reactions(self, message_id: str = None) -> list[dict]:
        if message_id:
            return self.execute(
                "SELECT * FROM reactions WHERE messageId = ?", (message_id,)
            )
        return self.execute("SELECT * FROM reactions")

    def get_call_history(self) -> list[dict]:
        return self.execute(
            "SELECT * FROM callsHistory ORDER BY startedAt DESC"
        )

    def get_edited_messages(self) -> list[dict]:
        return self.execute("SELECT * FROM edited_messages")

    def get_identity_keys(self) -> list[dict]:
        return self.execute("SELECT * FROM identityKeys")

    def get_items(self, key: str = None) -> list[dict]:
        """Get key-value items from the items table."""
        if key:
            return self.execute("SELECT * FROM items WHERE id = ?", (key,))
        return self.execute("SELECT * FROM items")

    def get_unprocessed(self) -> list[dict]:
        """Get unprocessed (pending decryption) envelopes."""
        return self.execute("SELECT * FROM unprocessed ORDER BY timestamp ASC")

    def get_table_list(self) -> list[str]:
        """List all tables in the database."""
        rows = self.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        )
        return [r["name"] for r in rows]
