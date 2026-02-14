# Signal Desktop v7.89.0 — Forensic Analysis Report

## 1. Installer Structure

```
signal-desktop-win-x64-7.89.0.exe (127MB)
├── NSIS Installer (Nullsoft Installer)
│   ├── $PLUGINSDIR/
│   │   ├── app-64.7z (127MB) ← Main payload
│   │   ├── SpiderBanner.dll, StdUtils.dll, System.dll, WinShell.dll
│   │   └── nsis7z.dll, nsExec.dll
│   └── $R0/
│       └── Uninstall Signal.exe
└── app-64.7z extracts to:
    ├── Signal.exe (202MB) ← Electron main binary
    ├── resources/
    │   ├── app.asar (96MB) ← Application source code
    │   └── app.asar.unpacked/ ← Native modules
    ├── ffmpeg.dll, libEGL.dll, libGLESv2.dll
    ├── icudtl.dat, resources.pak
    ├── v8_context_snapshot.bin, snapshot_blob.bin
    └── locales/
```

## 2. Application Architecture

- **Framework**: Electron (Chromium + Node.js)
- **Entry Point**: `app/main.main.js`
- **Source Code**: TypeScript compiled to JS in `ts/` directory within app.asar
- **License**: AGPL-3.0-only
- **Repository**: https://github.com/signalapp/Signal-Desktop

### Key Dependencies
| Package | Purpose |
|---------|---------|
| `@signalapp/libsignal-client` v0.86.16 | Signal Protocol (encryption/decryption) |
| `@signalapp/sqlcipher` v2.4.4 | Encrypted SQLite database |
| `@signalapp/ringrtc` v2.64.1 | Voice/video calling |
| `protobufjs` v7.3.2 | Protocol Buffer serialization |
| `@electron/asar` v3.4.1 | App archive format |

## 3. Database Architecture

### Location
- **Database file**: `{userDataPath}/sql/db.sqlite`
- **Config file**: `{userDataPath}/config/localStorage.json`

On Windows, `{userDataPath}` = `%APPDATA%/Signal/`

### Encryption
- **Engine**: SQLCipher (AES-256 full-page encryption)
- **Key size**: 256-bit (32 bytes, stored as 64-char hex string)
- **Key generation**: `randomBytes(32).toString("hex")`

### Key Storage & Retrieval

**Modern method** (Electron safeStorage):
```
config/localStorage.json → { "encryptedKey": "<hex-encoded encrypted key>" }
```
Decrypted using `electron.safeStorage.decryptString()` which uses:
- Windows: DPAPI (Data Protection API)
- macOS: Keychain
- Linux: gnome-keyring / kwallet

**Legacy method** (plaintext):
```
config/localStorage.json → { "key": "<64-char hex key>" }
```

**To open the database programmatically:**
```javascript
const db = new BetterSqlite3(databasePath);
db.pragma(`key = "x'${hexKey}'"`);
db.pragma("journal_mode = WAL");
```

## 4. Complete Database Schema

### Core Tables

#### `messages` — All messages
| Column | Type | Description |
|--------|------|-------------|
| rowid | INTEGER PRIMARY KEY | Auto-increment row ID |
| id | STRING UNIQUE | Message UUID |
| json | TEXT | Complete message JSON blob |
| body | TEXT | Message text content (searchable) |
| conversationId | STRING | FK to conversations |
| type | STRING | Message type |
| source | STRING | Sender identifier |
| sourceServiceId | STRING | Sender UUID |
| sourceDevice | INTEGER | Sender device ID |
| sent_at | INTEGER | Send timestamp (ms) |
| received_at | INTEGER | Receive counter |
| received_at_ms | INTEGER | Receive timestamp (ms) |
| serverTimestamp | INTEGER | Server timestamp |
| timestamp | INTEGER | Canonical timestamp |
| serverGuid | STRING | Server-assigned GUID |
| hasAttachments | INTEGER | Boolean flag |
| hasFileAttachments | INTEGER | Boolean flag |
| hasVisualMediaAttachments | INTEGER | Boolean flag |
| readStatus | INTEGER | Read status enum |
| seenStatus | INTEGER | Seen status enum |
| expireTimer | INTEGER | Disappearing message timer (seconds) |
| expirationStartTimestamp | INTEGER | When expiration clock started |
| expiresAt | INTEGER (GENERATED) | Computed: expirationStartTimestamp + (expireTimer * 1000) |
| isErased | INTEGER | Whether message content erased |
| isViewOnce | INTEGER | View-once message flag |
| mentionsMe | INTEGER | Whether current user mentioned |
| storyId | STRING | Associated story |
| schemaVersion | INTEGER | Message schema version |
| unidentifiedDeliveryReceived | INTEGER | Sealed sender flag |

**Full-text search**: `messages_fts` (FTS5 virtual table on `body` column)

#### `conversations` — All chats/groups
| Column | Type | Description |
|--------|------|-------------|
| id | STRING PRIMARY KEY | Conversation UUID |
| json | TEXT | Complete conversation JSON blob |
| e164 | TEXT | Phone number (E.164 format) |
| serviceId | STRING | UUID service identifier |
| groupId | TEXT | Group identifier |
| active_at | INTEGER | Last activity timestamp |
| type | STRING | "private" or "group" |
| members | TEXT | Space-separated member UUIDs |
| name | TEXT | Conversation/group name |
| profileName | TEXT | Contact profile name |
| profileFamilyName | TEXT | Contact family name |
| profileFullName | TEXT | Full display name |
| profileLastFetchedAt | INTEGER | Last profile fetch timestamp |

#### `message_attachments` — Attachment metadata (45 columns)
| Column | Type | Description |
|--------|------|-------------|
| messageId | STRING | FK to messages |
| conversationId | STRING | FK to conversations |
| attachmentType | STRING | "attachment", "preview", "contact", "quote", "sticker", "long-message" |
| path | TEXT | Local file path |
| contentType | TEXT | MIME type |
| size | INTEGER | File size in bytes |
| width | INTEGER | Image/video width |
| height | INTEGER | Image/video height |
| duration | INTEGER | Audio/video duration |
| key | TEXT | CDN encryption key |
| localKey | TEXT | Local encryption key |
| digest | TEXT | Content digest |
| plaintextHash | TEXT | Plaintext content hash |
| fileName | TEXT | Original filename |
| blurHash | TEXT | BlurHash preview |
| downloadPath | TEXT | Download location |

#### `reactions` — Emoji reactions
| Column | Type | Description |
|--------|------|-------------|
| conversationId | STRING | Conversation |
| emoji | STRING | Reaction emoji |
| fromId | STRING | Reactor UUID |
| messageReceivedAt | INTEGER | Target message timestamp |
| targetAuthorUuid | STRING | Target message author |
| targetTimestamp | INTEGER | Target message timestamp |
| messageId | STRING | FK to messages |
| unread | INTEGER | Unread flag |

#### `callsHistory` — Call records
| Column | Type | Description |
|--------|------|-------------|
| callId | STRING PRIMARY KEY | Call identifier |
| conversationId | STRING | FK to conversations |
| type | STRING | Call type |
| status | STRING | Call status |
| startedAt | INTEGER | Start timestamp |
| duration | INTEGER | Duration |
| json | TEXT | Full call metadata |

#### `edited_messages` — Edit history
| Column | Type | Description |
|--------|------|-------------|
| messageId | STRING PRIMARY KEY | FK to messages |
| conversationId | STRING | FK to conversations |
| json | TEXT | Edit history JSON |
| receivedAt | INTEGER | Timestamp |

### Cryptographic Tables

#### `sessions` — Signal Protocol sessions
| Column | Type | Description |
|--------|------|-------------|
| id | TEXT PRIMARY KEY | Session ID |
| conversationId | STRING | FK to conversations |
| serviceId | STRING | Peer UUID |
| json | TEXT | Session state |
| deviceId | INTEGER | Peer device ID |

#### `identityKeys` — Public identity keys
#### `preKeys` — One-time pre-keys
#### `signedPreKeys` — Signed pre-keys
#### `kyberPreKeys` — Post-quantum Kyber keys
#### `senderKeys` — Group sender keys

### Additional Tables
- `unprocessed` — Incoming encrypted envelopes awaiting decryption
- `sticker_packs` / `stickers` — Sticker data
- `storyDistributions` / `storyDistributionMembers` — Story lists
- `badges` — Profile badges
- `jobs` — Background job queue
- `syncTasks` — Device sync tasks
- `chatFolders` — Chat organization
- `pinnedMessages` — Pinned messages
- `callLinks` — Call link invitations
- `sendLogPayloads` / `sendLogRecipients` / `sendLogMessageIds` — Send log

## 5. Message Flow (Linked Device)

### Device Linking (Provisioning)
1. Desktop generates ephemeral keypair
2. QR code displayed containing public key
3. Phone scans QR, performs ECDH key agreement
4. Phone sends `ProvisionMessage` encrypted with derived keys
5. Message contains: ACI/PNI keypairs, profile key, master key, credentials
6. Desktop decrypts using `ProvisioningCipher` (HKDF + AES-256-CBC + HMAC-SHA256)
7. Desktop registers as linked device with Signal servers

**Key file**: `ts/textsecure/ProvisioningCipher.node.js`

### Message Reception Pipeline
```
Signal Server
    ↓ WebSocket
EnvelopeUnsealedEvent (sealed sender unsealed)
    ↓
EnvelopeQueuedEvent (queued for processing)
    ↓
Signal Protocol Decrypt (Double Ratchet)
    ↓
SuccessfulDecryptEvent / DecryptionErrorEvent
    ↓
MessageEvent / SentEvent / ReadSyncEvent / etc.
    ↓
Database INSERT (messages table)
    ↓
Attachment download jobs queued (if applicable)
```

**Key files**:
- `ts/textsecure/messageReceiverEvents.std.js` — Event definitions
- `ts/textsecure/processSyncMessage.node.js` — Sync message handling

### Sync Message Types
| Event | Purpose |
|-------|---------|
| SentEvent | Message sent from another device |
| ReadSyncEvent | Read receipt sync |
| ViewSyncEvent | View notification sync |
| DeliveryEvent | Delivery receipts |
| ContactSyncEvent | Contact sync |
| DeleteForMeSyncEvent | Deletion across devices |
| CallEventSyncEvent | Call events |
| KeysEvent | Backup keys (master key, entropy pool) |

## 6. Encryption Standards

| Component | Algorithm | Key Size |
|-----------|-----------|----------|
| Database | SQLCipher (AES-256) | 256-bit |
| Key Exchange | X3DH (Curve25519) | 256-bit |
| Message Encryption | Double Ratchet (AES-256-CBC + HMAC-SHA256) | 256-bit |
| Attachment V1 | AES-256-CBC + HMAC-SHA256 | 512-bit (32 AES + 32 MAC) |
| Attachment V2 | AES-CBC + Incremental MAC | 512-bit |
| Profile Data | AES-256-GCM | 256-bit |
| Provisioning | ECDH + HKDF + AES-256-CBC | 256-bit |
| Post-Quantum | Kyber (ML-KEM) | Various |
| KDF | HKDF-SHA256 | N/A |

## 7. Key Source Files

| File | Purpose |
|------|---------|
| `app/main.main.js` | Main process, key management |
| `ts/sql/Server.node.js` | Database operations (7,278 lines) |
| `ts/sql/migrations/index.node.js` | Schema migrations |
| `ts/sql/server/messageAttachments.std.js` | Attachment schema |
| `ts/textsecure/ProvisioningCipher.node.js` | Device provisioning |
| `ts/textsecure/messageReceiverEvents.std.js` | Message event system |
| `ts/textsecure/processSyncMessage.node.js` | Sync message processing |
| `ts/Crypto.node.js` | Cryptographic operations |
| `ts/AttachmentCrypto.node.js` | Attachment encryption/decryption |
| `ts/jobs/JobManager.std.js` | Background job queue |

## 8. Lawful Monitoring Approach

For authorized law enforcement monitoring, the recommended approach:

1. **Pair Signal Desktop** to the target phone via the standard linked device flow (requires physical access to scan QR code, or a warrant authorizing the pairing)

2. **Extract the database key** from `{userDataPath}/config/localStorage.json`:
   - Read `encryptedKey` → decrypt via OS credential store (DPAPI on Windows)
   - Or read plaintext `key` (legacy installs)

3. **Open the SQLCipher database** at `{userDataPath}/sql/db.sqlite` using the extracted key

4. **Query and index all data**:
   - Messages: `SELECT * FROM messages ORDER BY received_at`
   - Conversations: `SELECT * FROM conversations`
   - Search: `SELECT * FROM messages_fts WHERE body MATCH ?`
   - Attachments: `SELECT * FROM message_attachments`
   - Calls: `SELECT * FROM callsHistory`
   - Reactions: `SELECT * FROM reactions`

5. **Monitor in real-time** by polling the database or watching for file changes (WAL mode allows concurrent reads)

6. **Decrypt attachments** using keys stored in the `message_attachments` table with the algorithms documented in `ts/AttachmentCrypto.node.js`
