"""
crypto.py

Symmetric encryption for OAuth tokens at rest, using Fernet (AES-128-CBC +
HMAC) from the `cryptography` package. The key comes from the
TOKEN_ENCRYPTION_KEY environment variable, set once by the SupraLotto
application owner (never by end users).

If TOKEN_ENCRYPTION_KEY is missing, a key is generated and written to
storage/oauth/.dev_encryption_key for local development ONLY, with a loud
warning — production deployments must set TOKEN_ENCRYPTION_KEY explicitly
so tokens survive redeploys and aren't tied to one machine's generated file.
"""

from __future__ import annotations

import os
from pathlib import Path

from cryptography.fernet import Fernet

from .settings_store_paths import OAUTH_DIR

_DEV_KEY_FILE = OAUTH_DIR / ".dev_encryption_key"

_fernet: Fernet | None = None


def _load_or_create_key() -> bytes:
    env_key = os.environ.get("TOKEN_ENCRYPTION_KEY")
    if env_key:
        return env_key.encode("utf-8")

    if _DEV_KEY_FILE.exists():
        return _DEV_KEY_FILE.read_bytes()

    key = Fernet.generate_key()
    OAUTH_DIR.mkdir(parents=True, exist_ok=True)
    _DEV_KEY_FILE.write_bytes(key)
    try:
        os.chmod(_DEV_KEY_FILE, 0o600)
    except (OSError, NotImplementedError):
        pass
    print(
        "[WARNING] TOKEN_ENCRYPTION_KEY is not set — generated a local development key at "
        f"{_DEV_KEY_FILE}. Set TOKEN_ENCRYPTION_KEY in your production .env instead, or all "
        "stored Google tokens will become unreadable if this file is lost."
    )
    return key


def _get_fernet() -> Fernet:
    global _fernet
    if _fernet is None:
        _fernet = Fernet(_load_or_create_key())
    return _fernet


def encrypt(plaintext: str | None) -> str | None:
    if plaintext is None:
        return None
    return _get_fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt(ciphertext: str | None) -> str | None:
    if ciphertext is None:
        return None
    return _get_fernet().decrypt(ciphertext.encode("utf-8")).decode("utf-8")
