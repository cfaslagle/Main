"""
Extract the SQLCipher database encryption key from Signal Desktop config.

Signal Desktop stores the key in config/localStorage.json:
  - Modern: "encryptedKey" (encrypted via Electron safeStorage / OS credential store)
  - Legacy: "key" (plaintext 64-char hex string)

On Windows, safeStorage uses DPAPI. On macOS, Keychain. On Linux, gnome-keyring.
"""

import sys
import json
import logging
import ctypes
import ctypes.util
from pathlib import Path

logger = logging.getLogger(__name__)


class KeyExtractionError(Exception):
    pass


def extract_key(config_path: Path) -> str:
    """
    Extract the SQLCipher hex key from Signal Desktop config.

    Returns: 64-character hex string (256-bit key)
    """
    with open(config_path, "r", encoding="utf-8") as f:
        config = json.load(f)

    # Try legacy plaintext key first (simpler, still common)
    plaintext_key = config.get("key")
    if plaintext_key and len(plaintext_key) == 64:
        logger.info("Found plaintext database key in config")
        _validate_hex_key(plaintext_key)
        return plaintext_key

    # Try encrypted key
    encrypted_key_hex = config.get("encryptedKey")
    if encrypted_key_hex:
        logger.info("Found encrypted database key, attempting OS decryption")
        return _decrypt_key(encrypted_key_hex)

    raise KeyExtractionError(
        "No database key found in config. "
        "Expected 'key' or 'encryptedKey' in localStorage.json"
    )


def _validate_hex_key(key: str) -> None:
    """Validate that a key is a proper 64-char hex string."""
    if len(key) != 64:
        raise KeyExtractionError(f"Key length {len(key)}, expected 64")
    try:
        bytes.fromhex(key)
    except ValueError:
        raise KeyExtractionError("Key is not valid hexadecimal")


def _decrypt_key(encrypted_key_hex: str) -> str:
    """
    Decrypt the encrypted key using the OS credential store.

    On Windows: Uses DPAPI (CryptUnprotectData)
    On macOS: Uses Security framework
    On Linux: Attempts gnome-keyring / kwallet via libsecret
    """
    encrypted_bytes = bytes.fromhex(encrypted_key_hex)

    if sys.platform == "win32":
        return _decrypt_dpapi(encrypted_bytes)
    elif sys.platform == "darwin":
        return _decrypt_macos_keychain(encrypted_bytes)
    else:
        return _decrypt_linux(encrypted_bytes)


def _decrypt_dpapi(encrypted_bytes: bytes) -> str:
    """Decrypt using Windows DPAPI (Data Protection API)."""
    try:
        # Electron safeStorage on Windows prepends a version tag
        # Format: "v10" + DPAPI_BLOB or "v11" + DPAPI_BLOB
        # Strip Electron's version prefix if present
        data = encrypted_bytes
        if data[:3] in (b"v10", b"v11"):
            data = data[3:]

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [
                ("cbData", ctypes.c_ulong),
                ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
            ]

        input_blob = DATA_BLOB()
        input_blob.cbData = len(data)
        input_blob.pbData = (ctypes.c_ubyte * len(data))(*data)

        output_blob = DATA_BLOB()

        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32

        if not crypt32.CryptUnprotectData(
            ctypes.byref(input_blob),
            None,  # description
            None,  # optional entropy
            None,  # reserved
            None,  # prompt struct
            0,     # flags
            ctypes.byref(output_blob),
        ):
            raise KeyExtractionError("DPAPI CryptUnprotectData failed")

        decrypted = bytes(
            (ctypes.c_ubyte * output_blob.cbData).from_address(
                ctypes.addressof(output_blob.pbData.contents)
            )
        )
        kernel32.LocalFree(output_blob.pbData)

        key = decrypted.decode("utf-8")
        _validate_hex_key(key)
        return key

    except KeyExtractionError:
        raise
    except Exception as e:
        raise KeyExtractionError(f"DPAPI decryption failed: {e}")


def _decrypt_macos_keychain(encrypted_bytes: bytes) -> str:
    """Decrypt using macOS Keychain / Security framework."""
    # Electron safeStorage on macOS uses the Keychain
    # The encrypted data has a "v10" prefix followed by AES-128-CBC encrypted data
    # The key is stored in Keychain under "Signal Safe Storage"
    raise KeyExtractionError(
        "macOS Keychain decryption requires running on the same macOS machine "
        "where Signal Desktop is installed. Use Electron's safeStorage API or "
        "extract the key using: security find-generic-password -s 'Signal Safe Storage' -w"
    )


def _decrypt_linux(encrypted_bytes: bytes) -> str:
    """Decrypt using Linux secret service (gnome-keyring / kwallet)."""
    # Electron safeStorage on Linux uses libsecret
    # The encrypted data has a version prefix followed by the encrypted key
    raise KeyExtractionError(
        "Linux secret service decryption requires running on the same machine "
        "where Signal Desktop is installed with an active keyring session. "
        "Try extracting the key manually using: "
        "secret-tool lookup application signal-desktop"
    )


def extract_key_from_args(config_path: Path = None, key: str = None) -> str:
    """
    Get the database key from either direct input or config extraction.

    Args:
        config_path: Path to Signal Desktop localStorage.json
        key: Direct hex key (bypasses config extraction)
    """
    if key:
        _validate_hex_key(key)
        return key
    if config_path:
        return extract_key(config_path)
    raise KeyExtractionError("No config path or key provided")
