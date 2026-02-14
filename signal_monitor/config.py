"""
Configuration and path resolution for Signal Desktop data directories.
"""

import os
import sys
import json
import logging
from pathlib import Path
from dataclasses import dataclass

logger = logging.getLogger(__name__)


@dataclass
class SignalPaths:
    """Resolved paths to Signal Desktop data files."""
    user_data_dir: Path
    database_path: Path
    config_path: Path
    attachments_dir: Path
    stickers_dir: Path

    def validate(self) -> list[str]:
        errors = []
        if not self.database_path.exists():
            errors.append(f"Database not found: {self.database_path}")
        if not self.config_path.exists():
            errors.append(f"Config not found: {self.config_path}")
        return errors


def get_default_signal_dir() -> Path:
    """Get the default Signal Desktop user data directory for the current OS."""
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA", "")
        return Path(appdata) / "Signal"
    elif sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Signal"
    else:  # Linux
        return Path.home() / ".config" / "Signal"


def resolve_signal_paths(signal_dir: Path | str | None = None) -> SignalPaths:
    """Resolve all Signal Desktop data paths from a base directory."""
    if signal_dir is None:
        signal_dir = get_default_signal_dir()
    else:
        signal_dir = Path(signal_dir)

    return SignalPaths(
        user_data_dir=signal_dir,
        database_path=signal_dir / "sql" / "db.sqlite",
        config_path=signal_dir / "config" / "localStorage.json",
        attachments_dir=signal_dir / "attachments.noindex",
        stickers_dir=signal_dir / "stickers.noindex",
    )


def read_config(config_path: Path) -> dict:
    """Read Signal Desktop localStorage config file."""
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)
