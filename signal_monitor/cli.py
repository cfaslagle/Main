"""
Signal Desktop Lawful Monitoring Tool — CLI Interface

Usage:
  python -m signal_monitor snapshot [--signal-dir DIR] [--key KEY] [--output DIR]
  python -m signal_monitor monitor  [--signal-dir DIR] [--key KEY] [--interval SECS]
  python -m signal_monitor export   [--signal-dir DIR] [--key KEY] [--output DIR]
  python -m signal_monitor info     [--signal-dir DIR] [--key KEY]

Commands:
  snapshot  One-time capture of all messages, conversations, and identities
  monitor   Real-time monitoring with anti-deletion capture
  export    Export all data for offline analysis on a separate PC
  info      Display database statistics and table summary
"""

import sys
import json
import signal
import logging
import argparse
from pathlib import Path
from datetime import datetime, timezone

from .config import resolve_signal_paths
from .key_extractor import extract_key_from_args
from .db_reader import SignalDatabase
from .identity_tracker import IdentityTracker
from .message_collector import MessageArchive, RealtimeCollector
from .exporter import Exporter

logger = logging.getLogger("signal_monitor")


def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="signal_monitor",
        description="Signal Desktop Lawful Monitoring Tool",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Verbose logging"
    )

    sub = parser.add_subparsers(dest="command", help="Command to run")

    # Common arguments
    def add_common(p):
        p.add_argument(
            "--signal-dir",
            type=str,
            help="Path to Signal Desktop user data directory "
            "(default: auto-detect for OS)",
        )
        p.add_argument(
            "--key",
            type=str,
            help="SQLCipher hex key (64 chars). If not provided, "
            "extracted from Signal config.",
        )
        p.add_argument(
            "--db-path",
            type=str,
            help="Direct path to db.sqlite (overrides --signal-dir)",
        )

    # snapshot
    p_snap = sub.add_parser("snapshot", help="One-time capture of all data")
    add_common(p_snap)
    p_snap.add_argument(
        "--output", "-o", type=str, default="signal_export",
        help="Output directory for export (default: signal_export)",
    )

    # monitor
    p_mon = sub.add_parser("monitor", help="Real-time monitoring")
    add_common(p_mon)
    p_mon.add_argument(
        "--interval", type=float, default=2.0,
        help="Poll interval in seconds (default: 2.0)",
    )
    p_mon.add_argument(
        "--archive-path", type=str, default="signal_archive.sqlite",
        help="Path to archive database (default: signal_archive.sqlite)",
    )

    # export
    p_exp = sub.add_parser("export", help="Export for offline analysis")
    add_common(p_exp)
    p_exp.add_argument(
        "--output", "-o", type=str, default="signal_export",
        help="Output directory (default: signal_export)",
    )
    p_exp.add_argument(
        "--archive-path", type=str,
        help="Include archive data from this path",
    )

    # info
    p_info = sub.add_parser("info", help="Display database statistics")
    add_common(p_info)

    return parser


def get_db_and_key(args) -> tuple[Path, str]:
    """Resolve database path and encryption key from CLI args."""
    if args.db_path:
        db_path = Path(args.db_path)
    else:
        paths = resolve_signal_paths(args.signal_dir)
        db_path = paths.database_path

    if args.key:
        hex_key = args.key
    else:
        if args.db_path:
            # If custom db path, key must be provided
            raise SystemExit(
                "Error: --key is required when using --db-path. "
                "Provide the 64-char hex key."
            )
        paths = resolve_signal_paths(args.signal_dir)
        hex_key = extract_key_from_args(config_path=paths.config_path)

    return db_path, hex_key


def cmd_info(args) -> None:
    """Display database statistics."""
    db_path, hex_key = get_db_and_key(args)
    print(f"Database: {db_path}")
    print(f"Key: {hex_key[:8]}...{hex_key[-8:]}")
    print()

    with SignalDatabase(db_path, hex_key) as db:
        tables = db.get_table_list()
        print(f"Tables ({len(tables)}):")
        for t in tables:
            try:
                count = db.execute(f"SELECT count(*) as cnt FROM [{t}]")
                print(f"  {t}: {count[0]['cnt']} rows")
            except Exception:
                print(f"  {t}: (error reading)")

        print()
        print(f"Conversations: {db.get_conversation_count()}")
        print(f"Messages: {db.get_message_count()}")

        convs = db.get_all_conversations()
        tracker = IdentityTracker()
        tracker.process_conversations(convs)
        summary = tracker.get_summary()
        print(f"Unique identities: {summary['total_identities']}")
        print(f"  With phone number: {summary['identities_with_phone']}")
        print(f"  With username: {summary['identities_with_username']}")

        print("\nConversations (most recent first):")
        for conv in convs[:20]:
            parsed = conv.get("_parsed", {})
            name = (
                conv.get("name")
                or conv.get("profileFullName")
                or conv.get("profileName")
                or conv.get("e164")
                or "Unknown"
            )
            conv_type = conv.get("type", "?")
            uuid = conv.get("serviceId", "")[:12]
            msg_count = len(
                db.get_messages_for_conversation(conv.get("id"), limit=1)
            )
            print(f"  [{conv_type:7s}] {name:30s} UUID:{uuid}... ")


def cmd_snapshot(args) -> None:
    """One-time capture and export."""
    db_path, hex_key = get_db_and_key(args)
    output_dir = Path(args.output)

    print(f"Signal Monitor — Snapshot")
    print(f"Database: {db_path}")
    print()

    with SignalDatabase(db_path, hex_key) as db:
        print(f"Messages: {db.get_message_count()}")
        print(f"Conversations: {db.get_conversation_count()}")

        # Build identity map
        print("\nBuilding identity map...")
        convs = db.get_all_conversations()
        tracker = IdentityTracker()
        tracker.process_conversations(convs)
        summary = tracker.get_summary()
        print(f"  {summary['total_identities']} identities tracked")
        print(f"  {summary['total_identity_changes']} identity changes detected")

        # Archive all messages
        print("\nArchiving messages...")
        archive_path = output_dir / "snapshot_archive.sqlite"
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        archive = MessageArchive(archive_path)

        all_messages = db.get_all_messages()
        new_count = 0
        for msg in all_messages:
            if msg.get("json"):
                try:
                    msg["_parsed"] = json.loads(msg["json"])
                except json.JSONDecodeError:
                    msg["_parsed"] = {}
            if archive.archive_message(msg):
                new_count += 1

        print(f"  {new_count} messages archived")
        print(f"  Archive stats: {archive.get_stats()}")

        # Export
        print("\nExporting...")
        exporter = Exporter(db, tracker, archive, output_dir)
        export_dir = exporter.export_all()
        print(f"\nExport complete: {export_dir}")
        print("Files:")
        for f in sorted(export_dir.iterdir()):
            size = f.stat().st_size
            print(f"  {f.name} ({size:,} bytes)")

        archive.close()


def cmd_monitor(args) -> None:
    """Real-time monitoring mode."""
    db_path, hex_key = get_db_and_key(args)
    archive_path = Path(args.archive_path)

    print(f"Signal Monitor — Real-time Mode")
    print(f"Database: {db_path}")
    print(f"Archive: {archive_path}")
    print(f"Poll interval: {args.interval}s")
    print(f"Press Ctrl+C to stop\n")

    archive = MessageArchive(archive_path)

    def on_new_message(msg):
        parsed = msg.get("_parsed", {})
        body = msg.get("body") or ""
        body_preview = body[:80] + "..." if len(body) > 80 else body
        source = msg.get("sourceServiceId") or msg.get("source") or "unknown"
        print(f"  [NEW] {source[:20]}: {body_preview}")

    def on_deletion(msg_id):
        print(f"  [DELETED] Message {msg_id} removed from Signal DB — preserved in archive")

    with SignalDatabase(db_path, hex_key) as db:
        # Initial capture
        print("Running initial capture...")
        collector = RealtimeCollector(
            db, archive,
            poll_interval=args.interval,
            on_new_message=on_new_message,
            on_deletion=on_deletion,
        )
        stats = collector.collect_once()
        print(f"Initial: {stats['new_messages']} messages captured")
        print(f"Archive: {archive.get_stats()}")
        print(f"\nMonitoring... (Ctrl+C to stop)\n")

        # Start real-time monitoring
        collector.start()

        stop_event = signal.signal(signal.SIGINT, lambda *_: None)
        try:
            while True:
                signal.pause()
                break
        except (KeyboardInterrupt, AttributeError):
            # AttributeError on Windows where signal.pause doesn't exist
            try:
                import time
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass

        collector.stop()
        print(f"\nFinal archive stats: {archive.get_stats()}")
        archive.close()


def cmd_export(args) -> None:
    """Export for offline analysis."""
    db_path, hex_key = get_db_and_key(args)
    output_dir = Path(args.output)

    print(f"Signal Monitor — Export")
    print(f"Database: {db_path}")
    print()

    archive = None
    if args.archive_path:
        archive_path = Path(args.archive_path)
        if archive_path.exists():
            archive = MessageArchive(archive_path)
            print(f"Including archive: {archive_path}")
            print(f"Archive stats: {archive.get_stats()}")

    with SignalDatabase(db_path, hex_key) as db:
        convs = db.get_all_conversations()
        tracker = IdentityTracker()
        tracker.process_conversations(convs)

        exporter = Exporter(db, tracker, archive, output_dir)
        export_dir = exporter.export_all()

        print(f"\nExport complete: {export_dir}")
        print("Files:")
        for f in sorted(export_dir.iterdir()):
            size = f.stat().st_size
            print(f"  {f.name} ({size:,} bytes)")
        print(f"\nOpen report.html in a browser for the visual analysis interface.")
        print(f"Use signal_data.sqlite with any SQLite tool for custom queries.")

    if archive:
        archive.close()


def main():
    parser = build_parser()
    args = parser.parse_args()
    setup_logging(args.verbose)

    if not args.command:
        parser.print_help()
        sys.exit(1)

    commands = {
        "info": cmd_info,
        "snapshot": cmd_snapshot,
        "monitor": cmd_monitor,
        "export": cmd_export,
    }

    try:
        commands[args.command](args)
    except KeyboardInterrupt:
        print("\nInterrupted.")
    except Exception as e:
        logger.error(f"Error: {e}")
        if args.verbose:
            raise
        sys.exit(1)


if __name__ == "__main__":
    main()
