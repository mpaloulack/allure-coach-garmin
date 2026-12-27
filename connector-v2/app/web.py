"""Browser pages: sign in through the OIDC provider, then paste / delete your Garmin key."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import json
import re
import secrets
import time
from urllib.parse import urlencode

import httpx2 as httpx
from cryptography.fernet import Fernet, InvalidToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from . import tokens
from .config import Config, derive
from .store import KeyStore

KEY_RE = re.compile(r"^[A-Za-z0-9+/._=-]{32,512}$")
SESSION_TTL = 900
GARMIN_KEY_PAGE = "https://connect.garmin.com/app/settings/personalApiToken"

CSS = ("body{font:16px system-ui,sans-serif;max-width:34rem;margin:2rem auto;padding:0 1rem;"
       "line-height:1.5;color:#222}input[type=password],input[type=text]{width:100%;padding:.6rem;"
       "box-sizing:border-box;margin:.4rem 0}button{padding:.6rem 1rem;margin:.3rem .3rem .3rem 0}"
       ".ok{color:#0a6b2d}.err{color:#b00020}code{background:#eee;padding:0 .25rem}")


def page(body: str, status: int = 200) -> HTMLResponse:
    r = HTMLResponse(f"<!doctype html><meta charset=utf-8><meta name=viewport "
                     f"content='width=device-width,initial-scale=1'><title>Garmin key</title>"
                     f"<style>{CSS}</style>{body}", status_code=status)
    r.headers["Cache-Control"] = "no-store"
    r.headers["Referrer-Policy"] = "no-referrer"
    r.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'"
    r.headers["X-Frame-Options"] = "DENY"
    return r


class Web:
    def __init__(self, cfg: Config, store: KeyStore, verify_key) -> None:
        self.cfg, self.store, self.verify_key = cfg, store, verify_key
        self.fernet = Fernet(base64.urlsafe_b64encode(derive(cfg.master, "web-session")))
        self._meta: dict | None = None

    async def meta(self) -> dict:
        if self._meta is None:
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.get(self.cfg.oidc_config_url)
                r.raise_for_status()
                self._meta = r.json()
        return self._meta

    def _seal(self, data: dict) -> str:
        return self.fernet.encrypt(json.dumps(data).encode()).decode()

    def _unseal(self, token: str | None, ttl: int) -> dict | None:
        if not token:
            return None
        try:
            return json.loads(self.fernet.decrypt(token.encode(), ttl=ttl))
        except (InvalidToken, ValueError):
            return None

    def _cookie(self, resp: Response, name: str, data: dict | None, ttl: int) -> Response:
        resp.set_cookie(name, self._seal(data) if data else "", max_age=ttl if data else 0,
                        httponly=True, secure=True, samesite="lax", path="/my")
        return resp

    def session(self, request: Request) -> dict | None:
        return self._unseal(request.cookies.get("sess"), SESSION_TTL)

    @property
    def redirect_uri(self) -> str:
        return f"{self.cfg.base_url}/my/callback"

    # ---- handlers -------------------------------------------------------
    async def login(self, request: Request) -> Response:
        meta = await self.meta()
        state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        url = meta["authorization_endpoint"] + "?" + urlencode({
            "response_type": "code", "client_id": self.cfg.client_id, "redirect_uri": self.redirect_uri,
            "scope": "openid email profile", "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256"})
        return self._cookie(RedirectResponse(url, 303), "oidc", {"s": state, "v": verifier}, 600)

    async def callback(self, request: Request) -> Response:
        pend = self._unseal(request.cookies.get("oidc"), 600)
        q = request.query_params
        if not pend or not secrets.compare_digest(pend["s"], q.get("state", "")) or "code" not in q:
            return page("<h1>Sign-in failed</h1><p class=err>Please start again from "
                        "<a href='/my/key'>/my/key</a>.</p>", 400)
        meta = await self.meta()
        async with httpx.AsyncClient(timeout=10) as c:
            t = await c.post(meta["token_endpoint"], data={
                "grant_type": "authorization_code", "code": q["code"], "redirect_uri": self.redirect_uri,
                "client_id": self.cfg.client_id, "client_secret": self.cfg.client_secret,
                "code_verifier": pend["v"]})
            if t.status_code != 200:
                return page("<h1>Sign-in failed</h1><p class=err>The identity provider refused the request.</p>", 400)
            u = await c.get(meta["userinfo_endpoint"],
                            headers={"Authorization": "Bearer " + t.json()["access_token"]})
        email = (u.json().get("email") or "").strip().lower() if u.status_code == 200 else ""
        if not email:
            return page("<h1>Sign-in failed</h1><p class=err>No email returned.</p>", 400)
        resp = RedirectResponse("/my/key", 303)
        self._cookie(resp, "oidc", None, 0)
        return self._cookie(resp, "sess", {"e": email, "c": secrets.token_urlsafe(16), "t": int(time.time())}, SESSION_TTL)

    def _form(self, sess: dict, msg: str = "", cls: str = "ok") -> HTMLResponse:
        e, csrf = html.escape(sess["e"]), html.escape(sess["c"])
        has = self.store.has(sess["e"])
        status = "<b class=ok>A key is stored for you.</b>" if has else "<b>No key stored yet.</b>"
        delete = (f"<form method=post action=/my/delete><input type=hidden name=csrf value='{csrf}'>"
                  f"<button>Delete my key</button></form>") if has else ""
        note = f"<p class={cls}>{html.escape(msg)}</p>" if msg else ""
        return page(f"<h1>Your Garmin key</h1><p>Signed in as <code>{e}</code>.</p>{note}<p>{status}</p>"
                    f"<form method=post action=/my/key autocomplete=off><input type=hidden name=csrf value='{csrf}'>"
                    f"<label>Garmin personal API key<input type=password name=key autocomplete=off required></label>"
                    f"<button>Save</button></form>{delete}"
                    f"<p>Create a key at <a href='{GARMIN_KEY_PAGE}' rel=noreferrer>Garmin Connect</a> "
                    f"(shown once). The key is encrypted at rest and only used to read your data. "
                    f"Deleting it here stops access immediately; also revoke it on Garmin's site.</p>"
                    f"<form method=post action=/my/logout><input type=hidden name=csrf value='{csrf}'>"
                    f"<button>Sign out</button></form>")

    async def key_get(self, request: Request) -> Response:
        sess = self.session(request)
        return self._form(sess) if sess else RedirectResponse("/my/login", 303)

    async def _post_guard(self, request: Request):
        sess = self.session(request)
        if not sess:
            return None, None, RedirectResponse("/my/login", 303)
        form = await request.form()
        if not secrets.compare_digest(str(form.get("csrf", "")), sess["c"]):
            return None, None, page("<h1>Forbidden</h1>", 403)
        return sess, form, None

    async def key_post(self, request: Request) -> Response:
        sess, form, err = await self._post_guard(request)
        if err:
            return err
        key = str(form.get("key", "")).strip()
        if not KEY_RE.match(key):
            return self._form(sess, "That does not look like a Garmin personal API key.", "err")
        problem = await asyncio.to_thread(self.verify_key, key)
        if problem:
            return self._form(sess, problem, "err")
        tokens.forget(self.store.get(sess["e"]))
        self.store.set(sess["e"], key)
        return self._form(sess, "Key saved. You can use the connector now.")

    async def delete_post(self, request: Request) -> Response:
        sess, _, err = await self._post_guard(request)
        if err:
            return err
        tokens.forget(self.store.get(sess["e"]))
        self.store.delete(sess["e"])
        return self._form(sess, "Key deleted.")

    async def logout_post(self, request: Request) -> Response:
        _, _, err = await self._post_guard(request)
        if err:
            return err
        return self._cookie(page("<h1>Signed out</h1>"), "sess", None, 0)
