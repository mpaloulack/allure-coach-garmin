"""Per-key bearer-token cache, in RAM (/tmp is a tmpfs), never shared between users.

garmin-personal-api caches the exchanged bearer token in one file under $HOME. That file
is shared by every user and the container's home is read-only, so each key gets its own.
"""
from __future__ import annotations

import contextvars
import hashlib
import os
from pathlib import Path

from garmin_personal_api import PersonalApiAuthenticator

CACHE_DIR = Path(os.environ.get("TOKEN_CACHE_DIR", "/tmp/gtok"))
current_key: contextvars.ContextVar[str] = contextvars.ContextVar("garmin_key")


def cache_path(api_key: str) -> Path:
    return CACHE_DIR / (hashlib.sha256(api_key.encode()).hexdigest()[:24] + ".json")


def authenticator(api_key: str) -> PersonalApiAuthenticator:
    CACHE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    return PersonalApiAuthenticator(bearer_token_cache_file=cache_path(api_key))


def for_current_key() -> PersonalApiAuthenticator:
    return authenticator(current_key.get())


def forget(api_key: str | None) -> None:
    if api_key:
        cache_path(api_key).unlink(missing_ok=True)
