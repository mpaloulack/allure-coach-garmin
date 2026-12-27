"""Hosted Garmin MCP server: OIDC sign-in, per-user encrypted keys, streamable HTTP on /mcp."""
from __future__ import annotations

import base64
import logging
import os

from cryptography.fernet import Fernet
from fastmcp import FastMCP
from fastmcp.server.auth.oidc_proxy import OIDCProxy
from fastmcp.server.dependencies import get_access_token
from garmin_personal_mcp import garmin_client
from garmin_personal_mcp import server as garmin_server
from key_value.aio.stores.filetree import FileTreeStore
from key_value.aio.wrappers.encryption import FernetEncryptionWrapper
from starlette.requests import Request
from starlette.responses import JSONResponse

from .config import Config, derive
from . import tokens
from .store import KeyStore
from .web import Web

log = logging.getLogger("garmin-coach")


def verify_key(api_key: str) -> str | None:
    """Exchange the key for a bearer token: cheap proof that Garmin accepts it.

    Returns None when accepted, otherwise a short reason (never the key itself).
    """
    try:
        with tokens.authenticator(api_key) as a:
            a.obtain_token(api_key, force_refresh=True)
        return None
    except Exception as exc:  # noqa: BLE001
        status = getattr(exc, "status_code", None)
        log.warning("key verification failed: %s status=%s len=%d",
                    type(exc).__name__, status, len(api_key))
        if status in (400, 401, 403):
            return f"Garmin rejected this key (HTTP {status}). Check it was copied in full, or create a new one."
        if status == 429:
            return "Garmin is rate limiting requests. Wait a minute and try again."
        return f"Could not verify the key with Garmin ({type(exc).__name__}). Try again later."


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
        # offline_access makes the identity provider issue a refresh token, so the short-lived
        # upstream access token (5 min by default in authentik) is renewed instead of expiring.
        extra_authorize_params={"scope": "openid email profile offline_access"},
        require_authorization_consent="remember",
    )
    mcp = FastMCP("garmin", auth=auth, instructions=garmin_server.INSTRUCTIONS)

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
        tokens.current_key.set(key)
        return original(op, api_key=key)

    garmin_client.call = call_for_user
    garmin_client.PersonalApiAuthenticator = tokens.for_current_key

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
