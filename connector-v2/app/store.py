"""Encrypted per-user storage for Garmin personal API keys (SQLite + AES-256-GCM).

The key is encrypted with a master key that never touches the database disk.
The user's email is bound to the ciphertext as associated data, so a row copied
under another email cannot be decrypted.
"""
from __future__ import annotations

import base64
import os
import sqlite3
import threading
import time
from contextlib import closing

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION = b"\x01"


class StoreError(RuntimeError):
    pass


def normalize(email: str) -> str:
    return email.strip().lower()


def load_master_key(value: str) -> bytes:
    """Master key: 32 random bytes, base64 encoded (openssl rand -base64 32)."""
    try:
        key = base64.b64decode(value.strip(), validate=True)
    except Exception as exc:  # noqa: BLE001
        raise StoreError("MASTER_KEY is not valid base64") from exc
    if len(key) != 32:
        raise StoreError("MASTER_KEY must decode to exactly 32 bytes")
    return key


class KeyStore:
    def __init__(self, path: str, master_key: bytes) -> None:
        self._aes = AESGCM(master_key)
        self._path = path
        self._lock = threading.Lock()
        with self._conn() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS garmin_keys ("
                " email TEXT PRIMARY KEY,"
                " blob BLOB NOT NULL,"
                " created_at INTEGER NOT NULL,"
                " last_used_at INTEGER)"
            )
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def _conn(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._path, timeout=10)
        db.execute("PRAGMA secure_delete = ON")
        db.execute("PRAGMA journal_mode = WAL")
        return db

    def _seal(self, email: str, api_key: str) -> bytes:
        nonce = os.urandom(12)
        ct = self._aes.encrypt(nonce, api_key.encode(), email.encode())
        return VERSION + nonce + ct

    def _open(self, email: str, blob: bytes) -> str:
        if blob[:1] != VERSION:
            raise StoreError("unknown blob version")
        try:
            return self._aes.decrypt(blob[1:13], blob[13:], email.encode()).decode()
        except InvalidTag as exc:
            raise StoreError("cannot decrypt (wrong master key or tampered row)") from exc

    def set(self, email: str, api_key: str) -> None:
        email = normalize(email)
        blob = self._seal(email, api_key)
        with self._lock, closing(self._conn()) as db, db:
            db.execute(
                "INSERT INTO garmin_keys(email, blob, created_at) VALUES(?,?,?) "
                "ON CONFLICT(email) DO UPDATE SET blob=excluded.blob, "
                "created_at=excluded.created_at, last_used_at=NULL",
                (email, blob, int(time.time())),
            )

    def get(self, email: str) -> str | None:
        email = normalize(email)
        with closing(self._conn()) as db:
            row = db.execute(
                "SELECT blob FROM garmin_keys WHERE email=?", (email,)
            ).fetchone()
            if row is None:
                return None
            key = self._open(email, row[0])
            with db:
                db.execute(
                    "UPDATE garmin_keys SET last_used_at=? WHERE email=?",
                    (int(time.time()), email),
                )
            return key

    def has(self, email: str) -> bool:
        with closing(self._conn()) as db:
            return db.execute(
                "SELECT 1 FROM garmin_keys WHERE email=?", (normalize(email),)
            ).fetchone() is not None

    def delete(self, email: str) -> bool:
        with self._lock, closing(self._conn()) as db:
            with db:
                n = db.execute(
                    "DELETE FROM garmin_keys WHERE email=?", (normalize(email),)
                ).rowcount
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            db.execute("VACUUM")
            return n > 0
