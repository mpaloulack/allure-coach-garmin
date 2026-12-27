from __future__ import annotations

import os
from dataclasses import dataclass

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .store import load_master_key


def derive(master: bytes, purpose: str) -> bytes:
    """Domain-separated sub-keys, so one MASTER_KEY never signs and encrypts the same way."""
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                info=f"garmin-coach/{purpose}".encode()).derive(master)


def _need(name: str) -> str:
    v = os.environ.get(name, "").strip()
    if not v:
        raise SystemExit(f"missing environment variable {name}")
    return v


@dataclass(frozen=True)
class Config:
    base_url: str
    oidc_config_url: str
    client_id: str
    client_secret: str
    master: bytes
    data_dir: str
    blocked_tools: frozenset[str]

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            base_url=_need("BASE_URL").rstrip("/"),
            oidc_config_url=_need("OIDC_DISCOVERY_URL"),
            client_id=_need("OIDC_CLIENT_ID"),
            client_secret=_need("OIDC_CLIENT_SECRET"),
            master=load_master_key(_need("MASTER_KEY")),
            data_dir=os.environ.get("DATA_DIR", "/data"),
            blocked_tools=frozenset({"garmin_download_activity"}),
        )
