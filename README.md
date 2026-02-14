# Signal Desktop Lawful Monitoring Tool

Reads a locally-paired Signal Desktop instance's encrypted database, captures all messages (including before deletion), tracks user identities by permanent UUID, and exports organized data for offline analysis.

## How It Works

1. **Signal Desktop is paired** to the target phone via standard QR code linking
2. This tool **reads the local SQLCipher database** where Signal Desktop stores decrypted messages
3. The **encryption key** is extracted from Signal's local config file
4. Messages are **archived in real-time** to a separate database, preserving content even after deletion
5. All user identities are **tracked by UUID** — name/username changes are logged
6. Data is **exported** as a portable SQLite database + HTML report for analysis on any PC

## Requirements

- Python 3.10+
- Signal Desktop installed and paired to the target phone
- One of:
  - `pysqlcipher3` Python package (`pip install pysqlcipher3`)
  - `sqlcipher` CLI tool (`apt install sqlcipher` / `brew install sqlcipher`)
- Must run on the **same machine** where Signal Desktop is installed (for key access)

## Usage

### Quick Snapshot (one-time capture + export)

```bash
python -m signal_monitor snapshot --output ./case_evidence
```

### Real-time Monitoring

```bash
python -m signal_monitor monitor --interval 2
```

Captures all messages as they arrive and detects deletions. Messages are preserved in the archive even after the sender deletes them from Signal.

### Export for Analysis

```bash
python -m signal_monitor export --output ./case_evidence --archive-path signal_archive.sqlite
```

Generates:
- `signal_data.sqlite` — Portable SQLite database with all messages, identities, reactions, calls
- `report.html` — Self-contained HTML report viewable in any browser
- `identities.json` — Complete UUID identity map with change history
- `message_archive.sqlite` — Full message archive including deleted messages
- `metadata.json` — Export metadata and statistics

### Database Info

```bash
python -m signal_monitor info
```

### Custom Signal Directory

```bash
python -m signal_monitor snapshot --signal-dir "C:\Users\Agent\AppData\Roaming\Signal"
```

### Direct Key Input

```bash
python -m signal_monitor snapshot --db-path /path/to/db.sqlite --key <64-char-hex-key>
```

## Key Features

### UUID Identity Tracking
Every Signal user has a permanent UUID (serviceId) that never changes, even if they change their username, profile name, or phone number. This tool maps all identity attributes to UUIDs and logs every change.

### Anti-Deletion Capture
- Polls the database at configurable intervals (default: 2 seconds)
- Archives every message immediately upon detection
- Detects when messages are deleted and marks them in the archive
- Captures disappearing message content before expiration
- Captures view-once message metadata

### Exported Data Schema

The `signal_data.sqlite` export contains these tables:

| Table | Description |
|-------|-------------|
| `messages` | All messages with sender UUID, name, phone, body, timestamps |
| `conversations` | All chats and groups with member lists |
| `identities` | UUID identity map with profile data |
| `identity_changes` | History of username/name/phone changes per UUID |
| `attachments` | File attachment metadata |
| `reactions` | Emoji reactions on messages |
| `call_history` | Voice/video call records |
| `deleted_messages` | Messages captured before deletion |
| `messages_fts` | Full-text search index on message bodies |

### Example Queries on Exported Database

```sql
-- All messages from a specific UUID
SELECT * FROM messages WHERE sender_uuid = 'xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx';

-- Search message content
SELECT * FROM messages WHERE id IN (
  SELECT rowid FROM messages_fts WHERE body MATCH 'keyword'
);

-- Identity changes (username/name changes)
SELECT * FROM identity_changes ORDER BY timestamp;

-- Deleted messages that were captured before deletion
SELECT * FROM deleted_messages;

-- Group membership
SELECT c.name, c.members FROM conversations WHERE type = 'group';

-- Messages with attachments
SELECT m.*, a.content_type, a.file_name, a.size
FROM messages m JOIN attachments a ON m.id = a.message_id;
```

## Architecture

```
signal_monitor/
├── __init__.py          # Package init
├── __main__.py          # python -m entry point
├── cli.py               # CLI interface and commands
├── config.py            # Signal Desktop path resolution
├── key_extractor.py     # Database key extraction (DPAPI/plaintext)
├── db_reader.py         # SQLCipher database reader
├── identity_tracker.py  # UUID-based identity tracking
├── message_collector.py # Real-time capture with anti-deletion
└── exporter.py          # Export to SQLite + HTML report
```

## Signal Desktop Data Locations

| OS | Path |
|----|------|
| Windows | `%APPDATA%\Signal\` |
| macOS | `~/Library/Application Support/Signal/` |
| Linux | `~/.config/Signal/` |

Key files:
- `sql/db.sqlite` — Encrypted message database (SQLCipher)
- `config/localStorage.json` — Contains encryption key
- `attachments.noindex/` — Downloaded media files
