"""Hosted Garmin MCP server: OIDC sign-in, per-user encrypted keys, streamable HTTP on /mcp."""
from __future__ import annotations

import base64
import logging
import os

from cryptography.fernet import Fernet
from fastmcp import FastMCP
from fastmcp.server.auth.oidc_proxy import OIDCProxy
from fastmcp.server.dependencies import get_access_token
from garmin_personal_api import PersonalApiAuthenticator
from garmin_personal_mcp import garmin_client
from garmin_personal_mcp import server as garmin_server
from key_value.aio.stores.filetree import FileTreeStore
from key_value.aio.wrappers.encryption import FernetEncryptionWrapper
from starlette.requests import Request
from starlette.responses import JSONResponse

from .config import Config, derive
from .store import KeyStore
from .web import Web

log = logging.getLogger("garmin-coach")


def verify_key(api_key: str) -> bool:
    """Exchange the key for a bearer token: cheap proof that Garmin accepts it."""
    try:
        with PersonalApiAuthenticator() as a:
            a.obtain_token(api_key, force_refresh=True)
        return True
    except Exception:  # noqa: BLE001 - any failure means "not usable"
        return False


def build(cfg: Config) -> FastMCP:
    os.makedirs(cfg.data_dir, mode=0o700, exist_ok=True)
    store = KeyStore(os.path.join(cfg.data_dir, "keys.db"), cfg.master)

    oauth_store = FernetEncryptionWrapper(
        key_value=FileTreeStore(data_directory=os.path.join(cfg.data_dir, "oauth")),
        fernet=Fernet(base64.urlsafe_b64encode(derive(cfg.master, "oauth-storage"))),
    )
    auth = OIDCProxy(
        config_url=cfg.oidc_config_url,
        client_id=cfg.client_id,
        client_secret=cfg.client_secret,
        base_url=cfg.base_url,
        jwt_signing_key=base64.urlsafe_b64encode(derive(cfg.master, "jwt")).decode(),
        client_storage=oauth_store,
        allowed_client_redirect_uris=["https://claude.ai/*", "https://claude.com/*"],
        required_scopes=["openid", "email"],
        require_authorization_consent="remember",
    )
    mcp = FastMCP("garmin", auth=auth)

    # --- per-request key: replace the single-user lookup of garmin-personal-mcp ---
    original = garmin_client.call

    def call_for_user(op, *, api_key=None):
        tok = get_access_token()
        email = ((tok.claims or {}).get("email") if tok else None)
        if not email:
            raise garmin_client.ApiKeyError("Not signed in.")
        key = store.get(email)
        if not key:
            raise garmin_client.ApiKeyError(
                f"No Garmin key stored for you. Open {cfg.base_url}/my/key in a browser, "
                "sign in and paste your key.")
        return original(op, api_key=key)

    garmin_client.call = call_for_user

    for t in garmin_server.mcp._tool_manager.list_tools():
        if t.name in cfg.blocked_tools:
            continue
        mcp.tool(t.fn, name=t.name, title=t.title, description=t.description,
                 annotations=t.annotations)

    web = Web(cfg, store, verify_key)
    for path, fn, methods in [
        ("/my/login", web.login, ["GET"]), ("/my/callback", web.callback, ["GET"]),
        ("/my/key", web.key_get, ["GET"]), ("/my/key", web.key_post, ["POST"]),
        ("/my/delete", web.delete_post, ["POST"]), ("/my/logout", web.logout_post, ["POST"]),
    ]:
        mcp.custom_route(path, methods=methods)(fn)

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request):
        return JSONResponse({"status": "ok"})

    return mcp


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    app = build(Config.from_env())
    app.run(transport="http", host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), path="/mcp")


if __name__ == "__main__":
    main()
