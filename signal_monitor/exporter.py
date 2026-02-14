"""
Exporter — Generates portable analysis packages for offline review.

Exports:
  1. Portable SQLite database (plaintext, self-contained)
  2. HTML report with indexed conversations, searchable messages, identity map
  3. Attachment manifest with paths and metadata
"""

import json
import sqlite3
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)


class Exporter:
    """Export Signal monitoring data for offline analysis on a separate PC."""

    def __init__(
        self,
        signal_db,
        identity_tracker,
        archive=None,
        output_dir: Path = None,
    ):
        self.signal_db = signal_db
        self.identity_tracker = identity_tracker
        self.archive = archive
        self.output_dir = output_dir or Path("signal_export")

    def export_all(self) -> Path:
        """Run full export pipeline. Returns path to export directory."""
        self.output_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        export_name = f"signal_export_{timestamp}"
        export_dir = self.output_dir / export_name
        export_dir.mkdir(parents=True, exist_ok=True)

        logger.info(f"Exporting to {export_dir}")

        # 1. Export portable database
        db_path = self._export_database(export_dir)

        # 2. Export identity map
        self._export_identities(export_dir)

        # 3. Export HTML report
        self._export_html_report(export_dir)

        # 4. Export archive (if available)
        if self.archive:
            self._export_archive(export_dir)

        # 5. Export metadata
        self._export_metadata(export_dir, timestamp)

        logger.info(f"Export complete: {export_dir}")
        return export_dir

    def _export_database(self, export_dir: Path) -> Path:
        """Export all Signal data to a portable plaintext SQLite database."""
        db_path = export_dir / "signal_data.sqlite"
        conn = sqlite3.connect(str(db_path))

        conn.executescript("""
            CREATE TABLE conversations (
                id TEXT PRIMARY KEY,
                type TEXT,
                name TEXT,
                profile_name TEXT,
                profile_full_name TEXT,
                e164 TEXT,
                service_id TEXT,
                group_id TEXT,
                active_at INTEGER,
                members TEXT,
                json_data TEXT
            );

            CREATE TABLE messages (
                id TEXT PRIMARY KEY,
                conversation_id TEXT,
                body TEXT,
                type TEXT,
                source TEXT,
                source_service_id TEXT,
                source_device INTEGER,
                sender_name TEXT,
                sender_phone TEXT,
                sender_uuid TEXT,
                sender_username TEXT,
                sent_at INTEGER,
                received_at INTEGER,
                server_timestamp INTEGER,
                has_attachments INTEGER DEFAULT 0,
                is_view_once INTEGER DEFAULT 0,
                is_erased INTEGER DEFAULT 0,
                expire_timer INTEGER,
                read_status INTEGER,
                json_data TEXT
            );

            CREATE TABLE attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id TEXT,
                conversation_id TEXT,
                content_type TEXT,
                file_name TEXT,
                size INTEGER,
                width INTEGER,
                height INTEGER,
                duration INTEGER,
                local_path TEXT,
                json_data TEXT
            );

            CREATE TABLE identities (
                service_id TEXT PRIMARY KEY,
                e164 TEXT,
                profile_name TEXT,
                profile_family_name TEXT,
                profile_full_name TEXT,
                username TEXT,
                group_ids TEXT,
                first_seen TEXT,
                last_seen TEXT,
                conversation_id TEXT,
                conversation_type TEXT
            );

            CREATE TABLE identity_changes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                service_id TEXT,
                timestamp TEXT,
                field_changed TEXT,
                old_value TEXT,
                new_value TEXT
            );

            CREATE TABLE reactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id TEXT,
                conversation_id TEXT,
                emoji TEXT,
                from_id TEXT,
                from_name TEXT,
                from_uuid TEXT,
                target_timestamp INTEGER
            );

            CREATE TABLE call_history (
                call_id TEXT PRIMARY KEY,
                conversation_id TEXT,
                type TEXT,
                status TEXT,
                started_at INTEGER,
                duration INTEGER,
                json_data TEXT
            );

            CREATE TABLE deleted_messages (
                id TEXT PRIMARY KEY,
                conversation_id TEXT,
                body TEXT,
                sender_uuid TEXT,
                sender_name TEXT,
                sent_at INTEGER,
                captured_at TEXT,
                deleted_at TEXT,
                deletion_type TEXT,
                json_data TEXT
            );

            CREATE INDEX idx_msg_conv ON messages(conversation_id);
            CREATE INDEX idx_msg_sent ON messages(sent_at);
            CREATE INDEX idx_msg_sender ON messages(sender_uuid);
            CREATE INDEX idx_att_msg ON attachments(message_id);
            CREATE INDEX idx_react_msg ON reactions(message_id);
            CREATE INDEX idx_deleted_conv ON deleted_messages(conversation_id);

            -- Full-text search on message bodies
            CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts
                USING fts5(body, content=messages, content_rowid=rowid);
        """)

        # Export conversations
        conversations = self.signal_db.get_all_conversations()
        for conv in conversations:
            parsed = conv.get("_parsed", {})
            conn.execute(
                "INSERT OR REPLACE INTO conversations VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    conv.get("id"),
                    conv.get("type"),
                    conv.get("name") or parsed.get("name"),
                    conv.get("profileName"),
                    conv.get("profileFullName"),
                    conv.get("e164"),
                    conv.get("serviceId"),
                    conv.get("groupId"),
                    conv.get("active_at"),
                    conv.get("members"),
                    conv.get("json"),
                ),
            )

        # Export messages with identity enrichment
        for conv in conversations:
            conv_id = conv.get("id")
            messages = self.signal_db.get_messages_for_conversation(conv_id)
            messages = self.identity_tracker.enrich_messages(messages)

            for msg in messages:
                identity = msg.get("_sender_identity", {})
                parsed = msg.get("_parsed", {})
                conn.execute(
                    "INSERT OR REPLACE INTO messages VALUES "
                    "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        msg.get("id"),
                        msg.get("conversationId"),
                        msg.get("body"),
                        msg.get("type"),
                        msg.get("source"),
                        msg.get("sourceServiceId"),
                        msg.get("sourceDevice"),
                        identity.get("name"),
                        identity.get("phone"),
                        identity.get("uuid"),
                        identity.get("username"),
                        msg.get("sent_at"),
                        msg.get("received_at"),
                        msg.get("serverTimestamp"),
                        msg.get("hasAttachments", 0),
                        msg.get("isViewOnce", 0),
                        msg.get("isErased", 0),
                        msg.get("expireTimer"),
                        msg.get("readStatus"),
                        msg.get("json"),
                    ),
                )

        # Export identities
        for identity in self.identity_tracker.get_all_identities():
            conn.execute(
                "INSERT OR REPLACE INTO identities VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    identity["service_id"],
                    identity["e164"],
                    identity["profile_name"],
                    identity["profile_family_name"],
                    identity["profile_full_name"],
                    identity["username"],
                    json.dumps(identity["group_ids"]),
                    identity["first_seen"],
                    identity["last_seen"],
                    identity["conversation_id"],
                    identity["conversation_type"],
                ),
            )

        # Export identity changes
        for change in self.identity_tracker.get_change_history():
            conn.execute(
                "INSERT INTO identity_changes (service_id, timestamp, "
                "field_changed, old_value, new_value) VALUES (?,?,?,?,?)",
                (
                    change["service_id"],
                    change["timestamp"],
                    change["field_changed"],
                    change["old_value"],
                    change["new_value"],
                ),
            )

        # Export reactions
        try:
            reactions = self.signal_db.get_reactions()
            for r in reactions:
                from_identity = self.identity_tracker.lookup_by_uuid(
                    r.get("fromId", "")
                )
                conn.execute(
                    "INSERT INTO reactions (message_id, conversation_id, emoji, "
                    "from_id, from_name, from_uuid, target_timestamp) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (
                        r.get("messageId"),
                        r.get("conversationId"),
                        r.get("emoji"),
                        r.get("fromId"),
                        from_identity.profile_full_name if from_identity else None,
                        from_identity.service_id if from_identity else r.get("fromId"),
                        r.get("targetTimestamp"),
                    ),
                )
        except Exception as e:
            logger.warning(f"Reaction export failed: {e}")

        # Export call history
        try:
            calls = self.signal_db.get_call_history()
            for call in calls:
                conn.execute(
                    "INSERT OR REPLACE INTO call_history VALUES (?,?,?,?,?,?,?)",
                    (
                        call.get("callId"),
                        call.get("conversationId"),
                        call.get("type"),
                        call.get("status"),
                        call.get("startedAt"),
                        call.get("duration"),
                        call.get("json"),
                    ),
                )
        except Exception as e:
            logger.warning(f"Call history export failed: {e}")

        # Populate FTS index
        conn.execute(
            "INSERT INTO messages_fts(messages_fts) VALUES('rebuild')"
        )

        conn.commit()
        conn.close()
        logger.info(f"Database exported to {db_path}")
        return db_path

    def _export_identities(self, export_dir: Path) -> None:
        """Export identity map as JSON."""
        identity_data = {
            "summary": self.identity_tracker.get_summary(),
            "identities": self.identity_tracker.get_all_identities(),
            "change_history": self.identity_tracker.get_change_history(),
        }
        path = export_dir / "identities.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(identity_data, f, indent=2, ensure_ascii=False)
        logger.info(f"Identities exported to {path}")

    def _export_archive(self, export_dir: Path) -> None:
        """Copy the message archive database to the export."""
        if self.archive and self.archive.archive_path.exists():
            dest = export_dir / "message_archive.sqlite"
            shutil.copy2(self.archive.archive_path, dest)

            # Also export deleted messages to the main database
            try:
                archive_conn = sqlite3.connect(str(self.archive.archive_path))
                archive_conn.row_factory = sqlite3.Row
                deleted = archive_conn.execute(
                    "SELECT * FROM archived_messages WHERE was_deleted = 1"
                ).fetchall()

                if deleted:
                    main_db = sqlite3.connect(
                        str(export_dir / "signal_data.sqlite")
                    )
                    for row in deleted:
                        main_db.execute(
                            "INSERT OR REPLACE INTO deleted_messages VALUES "
                            "(?,?,?,?,?,?,?,?,?,?)",
                            (
                                row["id"],
                                row["conversation_id"],
                                row["body"],
                                row["source_service_id"],
                                None,  # sender_name resolved later
                                row["sent_at"],
                                row["first_captured_at"],
                                row["deleted_detected_at"],
                                row["deletion_type"],
                                row["json_data"],
                            ),
                        )
                    main_db.commit()
                    main_db.close()
                    logger.info(f"Exported {len(deleted)} deleted messages")

                archive_conn.close()
            except Exception as e:
                logger.warning(f"Archive export failed: {e}")

    def _export_html_report(self, export_dir: Path) -> None:
        """Generate a self-contained HTML report for browser viewing."""
        conversations = self.signal_db.get_all_conversations()
        identities = self.identity_tracker.get_all_identities()
        identity_summary = self.identity_tracker.get_summary()

        # Build conversation data with messages
        conv_data = []
        total_messages = 0
        for conv in conversations:
            parsed = conv.get("_parsed", {})
            conv_name = (
                conv.get("name")
                or conv.get("profileFullName")
                or conv.get("profileName")
                or conv.get("e164")
                or conv.get("id", "Unknown")
            )
            messages = self.signal_db.get_messages_for_conversation(
                conv.get("id"), limit=50000
            )
            messages = self.identity_tracker.enrich_messages(messages)
            total_messages += len(messages)

            conv_data.append({
                "id": conv.get("id"),
                "name": conv_name,
                "type": conv.get("type"),
                "e164": conv.get("e164"),
                "service_id": conv.get("serviceId"),
                "group_id": conv.get("groupId"),
                "message_count": len(messages),
                "messages": messages,
            })

        # Sort by message count descending
        conv_data.sort(key=lambda c: c["message_count"], reverse=True)

        html = self._render_html(conv_data, identities, identity_summary, total_messages)
        path = export_dir / "report.html"
        with open(path, "w", encoding="utf-8") as f:
            f.write(html)
        logger.info(f"HTML report exported to {path}")

    def _render_html(
        self, conv_data: list, identities: list, identity_summary: dict,
        total_messages: int
    ) -> str:
        """Render the full HTML report."""
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

        # Build conversation HTML sections
        conv_sections = []
        conv_nav_items = []
        for i, conv in enumerate(conv_data):
            if conv["message_count"] == 0:
                continue
            conv_id = f"conv-{i}"
            badge = "GROUP" if conv["type"] == "group" else "DM"
            conv_nav_items.append(
                f'<li><a href="#{conv_id}" class="conv-link" data-type="{conv["type"]}">'
                f'<span class="badge badge-{conv["type"]}">{badge}</span> '
                f'{_html_escape(conv["name"])} '
                f'<span class="msg-count">({conv["message_count"]})</span>'
                f'</a></li>'
            )

            msg_rows = []
            for msg in conv["messages"]:
                identity = msg.get("_sender_identity", {})
                parsed = msg.get("_parsed", {})
                sender = (
                    identity.get("name")
                    or identity.get("phone")
                    or identity.get("uuid", "Unknown")
                )
                uuid_display = identity.get("uuid", "")
                body = msg.get("body") or parsed.get("body") or ""
                timestamp_ms = msg.get("sent_at") or msg.get("received_at") or 0
                try:
                    time_str = datetime.fromtimestamp(
                        timestamp_ms / 1000, tz=timezone.utc
                    ).strftime("%Y-%m-%d %H:%M:%S")
                except (ValueError, OSError, OverflowError):
                    time_str = str(timestamp_ms)

                msg_type = msg.get("type", "")
                type_class = "msg-incoming" if msg_type == "incoming" else "msg-outgoing"

                attachments_html = ""
                att_list = parsed.get("attachments", [])
                if att_list:
                    att_items = []
                    for att in att_list:
                        ct = att.get("contentType", "unknown")
                        fn = att.get("fileName", "unnamed")
                        sz = att.get("size", 0)
                        att_items.append(f"[{ct}: {fn} ({sz} bytes)]")
                    attachments_html = (
                        '<div class="attachments">'
                        + " ".join(att_items) + "</div>"
                    )

                view_once = ' <span class="badge badge-warn">VIEW-ONCE</span>' if msg.get("isViewOnce") else ""
                expiring = ""
                if msg.get("expireTimer"):
                    expiring = f' <span class="badge badge-warn">EXPIRES {msg["expireTimer"]}s</span>'

                msg_rows.append(
                    f'<tr class="{type_class}">'
                    f'<td class="ts">{time_str}</td>'
                    f'<td class="sender" title="UUID: {_html_escape(uuid_display)}">'
                    f'{_html_escape(sender)}</td>'
                    f'<td class="uuid-col">{_html_escape(uuid_display[:12])}...</td>'
                    f'<td class="body">{_html_escape(body)}{view_once}{expiring}'
                    f'{attachments_html}</td>'
                    f'</tr>'
                )

            conv_sections.append(
                f'<div class="conversation" id="{conv_id}">'
                f'<h2>{_html_escape(conv["name"])}'
                f' <span class="badge badge-{conv["type"]}">'
                f'{"GROUP" if conv["type"] == "group" else "DM"}</span></h2>'
                f'<div class="conv-meta">'
                f'ServiceID: {_html_escape(conv.get("service_id") or "N/A")} | '
                f'Phone: {_html_escape(conv.get("e164") or "N/A")} | '
                f'Messages: {conv["message_count"]}'
                f'</div>'
                f'<table class="msg-table"><thead><tr>'
                f'<th>Timestamp</th><th>Sender</th><th>UUID</th><th>Message</th>'
                f'</tr></thead><tbody>'
                + "\n".join(msg_rows)
                + "</tbody></table></div>"
            )

        # Build identity table
        identity_rows = []
        for ident in identities:
            identity_rows.append(
                f'<tr>'
                f'<td class="uuid-col">{_html_escape(ident.get("service_id", ""))}</td>'
                f'<td>{_html_escape(ident.get("e164") or "")}</td>'
                f'<td>{_html_escape(ident.get("profile_full_name") or ident.get("profile_name") or "")}</td>'
                f'<td>{_html_escape(ident.get("username") or "")}</td>'
                f'<td>{len(ident.get("group_ids", []))}</td>'
                f'<td>{_html_escape(ident.get("first_seen", ""))}</td>'
                f'</tr>'
            )

        return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Signal Desktop Analysis Report — {timestamp}</title>
<style>
* {{ margin: 0; padding: 0; box-sizing: border-box; }}
body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
       background: #0f1419; color: #e7e9ea; display: flex; min-height: 100vh; }}
.sidebar {{ width: 300px; background: #16202a; border-right: 1px solid #2f3336;
           overflow-y: auto; position: fixed; top: 0; bottom: 0; left: 0; }}
.sidebar h1 {{ font-size: 16px; padding: 16px; border-bottom: 1px solid #2f3336;
              color: #3b82f6; }}
.sidebar input {{ width: calc(100% - 24px); margin: 8px 12px; padding: 8px 12px;
                background: #273340; border: 1px solid #2f3336; border-radius: 6px;
                color: #e7e9ea; font-size: 14px; }}
.sidebar ul {{ list-style: none; }}
.sidebar li {{ border-bottom: 1px solid #2f3336; }}
.sidebar a {{ display: block; padding: 10px 16px; color: #e7e9ea;
             text-decoration: none; font-size: 13px; }}
.sidebar a:hover {{ background: #1d2d3d; }}
.main {{ margin-left: 300px; flex: 1; padding: 24px; }}
.badge {{ display: inline-block; padding: 2px 8px; border-radius: 10px;
         font-size: 11px; font-weight: 600; }}
.badge-group {{ background: #1d4ed8; color: white; }}
.badge-private {{ background: #059669; color: white; }}
.badge-warn {{ background: #d97706; color: white; }}
.msg-count {{ color: #6b7280; font-size: 12px; }}
.summary {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
           gap: 16px; margin-bottom: 24px; }}
.stat-card {{ background: #16202a; border: 1px solid #2f3336; border-radius: 8px;
             padding: 16px; }}
.stat-card .value {{ font-size: 28px; font-weight: 700; color: #3b82f6; }}
.stat-card .label {{ font-size: 12px; color: #6b7280; margin-top: 4px; }}
.conversation {{ margin-bottom: 32px; background: #16202a; border-radius: 8px;
                padding: 20px; border: 1px solid #2f3336; }}
.conversation h2 {{ font-size: 18px; margin-bottom: 8px; }}
.conv-meta {{ font-size: 12px; color: #6b7280; margin-bottom: 16px;
             font-family: monospace; }}
.msg-table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
.msg-table th {{ background: #1a2733; padding: 8px 12px; text-align: left;
                border-bottom: 2px solid #2f3336; font-size: 12px;
                text-transform: uppercase; color: #6b7280; }}
.msg-table td {{ padding: 6px 12px; border-bottom: 1px solid #2f3336;
                vertical-align: top; }}
.msg-incoming {{ }}
.msg-outgoing {{ background: #0d1f2d; }}
.ts {{ white-space: nowrap; color: #6b7280; font-family: monospace; font-size: 12px; }}
.sender {{ font-weight: 600; white-space: nowrap; max-width: 150px;
          overflow: hidden; text-overflow: ellipsis; }}
.uuid-col {{ font-family: monospace; font-size: 11px; color: #6b7280;
            white-space: nowrap; }}
.body {{ word-break: break-word; max-width: 600px; }}
.attachments {{ color: #3b82f6; font-size: 12px; margin-top: 4px; }}
.tab-bar {{ display: flex; gap: 4px; margin-bottom: 24px; }}
.tab {{ padding: 10px 20px; background: #16202a; border: 1px solid #2f3336;
       border-radius: 8px 8px 0 0; cursor: pointer; color: #6b7280; }}
.tab.active {{ background: #1d2d3d; color: #3b82f6; border-bottom-color: transparent; }}
.tab-content {{ display: none; }}
.tab-content.active {{ display: block; }}
#searchBox {{ width: 100%; padding: 12px 16px; margin-bottom: 16px;
             background: #273340; border: 1px solid #2f3336; border-radius: 8px;
             color: #e7e9ea; font-size: 14px; }}
.identity-table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
.identity-table th {{ background: #1a2733; padding: 8px 12px; text-align: left;
                     font-size: 12px; text-transform: uppercase; color: #6b7280;
                     border-bottom: 2px solid #2f3336; }}
.identity-table td {{ padding: 6px 12px; border-bottom: 1px solid #2f3336; }}
</style>
</head>
<body>
<nav class="sidebar">
  <h1>SIGNAL MONITOR</h1>
  <input type="text" id="convSearch" placeholder="Filter conversations..." oninput="filterConvs(this.value)">
  <ul id="convList">
    {"".join(conv_nav_items)}
  </ul>
</nav>
<main class="main">
  <h1 style="margin-bottom:8px">Signal Desktop Analysis Report</h1>
  <p style="color:#6b7280;margin-bottom:24px">Generated: {timestamp}</p>

  <div class="summary">
    <div class="stat-card"><div class="value">{len(conv_data)}</div><div class="label">Conversations</div></div>
    <div class="stat-card"><div class="value">{total_messages}</div><div class="label">Total Messages</div></div>
    <div class="stat-card"><div class="value">{identity_summary.get("total_identities", 0)}</div><div class="label">Unique Identities</div></div>
    <div class="stat-card"><div class="value">{identity_summary.get("total_identity_changes", 0)}</div><div class="label">Identity Changes</div></div>
  </div>

  <div class="tab-bar">
    <div class="tab active" onclick="showTab('conversations')">Conversations</div>
    <div class="tab" onclick="showTab('identities')">Identity Map</div>
    <div class="tab" onclick="showTab('search')">Search</div>
  </div>

  <div id="tab-conversations" class="tab-content active">
    {"".join(conv_sections)}
  </div>

  <div id="tab-identities" class="tab-content">
    <h2 style="margin-bottom:16px">UUID Identity Map</h2>
    <p style="color:#6b7280;margin-bottom:16px">
      Permanent UUID identifiers for all known Signal users.
      UUIDs remain constant even when usernames or phone numbers change.
    </p>
    <table class="identity-table">
      <thead><tr>
        <th>Service ID (UUID)</th><th>Phone</th><th>Name</th>
        <th>Username</th><th>Groups</th><th>First Seen</th>
      </tr></thead>
      <tbody>{"".join(identity_rows)}</tbody>
    </table>
  </div>

  <div id="tab-search" class="tab-content">
    <input type="text" id="searchBox" placeholder="Search messages..."
           oninput="searchMessages(this.value)">
    <div id="searchResults"></div>
  </div>
</main>

<script>
function showTab(name) {{
  document.querySelectorAll('.tab-content').forEach(el => el.classList.remove('active'));
  document.querySelectorAll('.tab').forEach(el => el.classList.remove('active'));
  document.getElementById('tab-' + name).classList.add('active');
  event.target.classList.add('active');
}}

function filterConvs(query) {{
  const q = query.toLowerCase();
  document.querySelectorAll('#convList li').forEach(li => {{
    li.style.display = li.textContent.toLowerCase().includes(q) ? '' : 'none';
  }});
}}

function searchMessages(query) {{
  const results = document.getElementById('searchResults');
  if (query.length < 2) {{ results.innerHTML = ''; return; }}
  const q = query.toLowerCase();
  let found = [];
  document.querySelectorAll('.msg-table tbody tr').forEach(tr => {{
    const body = tr.querySelector('.body');
    if (body && body.textContent.toLowerCase().includes(q)) {{
      const conv = tr.closest('.conversation');
      const convName = conv ? conv.querySelector('h2').textContent : 'Unknown';
      found.push({{
        conv: convName,
        sender: tr.querySelector('.sender').textContent,
        time: tr.querySelector('.ts').textContent,
        body: body.textContent.substring(0, 200),
        convId: conv ? conv.id : ''
      }});
    }}
  }});
  results.innerHTML = found.slice(0, 100).map(r =>
    '<div style="padding:12px;border-bottom:1px solid #2f3336;cursor:pointer" ' +
    'onclick="location.hash=\\'' + r.convId + '\\'">' +
    '<div style="color:#6b7280;font-size:12px">' + r.conv + ' | ' + r.time + '</div>' +
    '<div><b>' + r.sender + ':</b> ' + r.body + '</div></div>'
  ).join('') || '<p style="color:#6b7280;padding:16px">No results found.</p>';
}}
</script>
</body>
</html>"""

    def _export_metadata(self, export_dir: Path, timestamp: str) -> None:
        """Write export metadata."""
        meta = {
            "export_timestamp": timestamp,
            "signal_desktop_version": "7.89.0",
            "tool_version": "1.0.0",
            "conversation_count": self.signal_db.get_conversation_count(),
            "message_count": self.signal_db.get_message_count(),
            "identity_count": len(self.identity_tracker.identities),
        }
        if self.archive:
            meta["archive_stats"] = self.archive.get_stats()

        path = export_dir / "metadata.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2)


def _html_escape(text: str) -> str:
    """Basic HTML escaping."""
    if not text:
        return ""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#x27;")
    )
