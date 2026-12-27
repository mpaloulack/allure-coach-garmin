"""The hosted server relies on internals of garmin-personal-mcp: check them on each upgrade."""
import asyncio
from types import SimpleNamespace

import pytest
from garmin_personal_mcp import garmin_client
from garmin_personal_mcp import server as garmin_server

from app import server, tokens
from app.config import Config
from app.store import KeyStore


@pytest.fixture
def built(tmp_path, monkeypatch):
    monkeypatch.setattr(garmin_client, "call", garmin_client.call)
    monkeypatch.setattr(garmin_client, "PersonalApiAuthenticator", garmin_client.PersonalApiAuthenticator)
    monkeypatch.setattr(server, "OIDCProxy", lambda **kw: None)
    monkeypatch.setattr(tokens, "CACHE_DIR", tmp_path / "gtok")
    cfg = Config(base_url="https://example.org", oidc_config_url="https://idp.example.org",
                 client_id="id", client_secret="unused", master=b"k" * 32,
                 data_dir=str(tmp_path), blocked_tools=frozenset({"garmin_download_activity"}))
    return server.build(cfg), KeyStore(str(tmp_path / "keys.db"), cfg.master)


def test_tools(built):
    names = {t.name for t in asyncio.run(built[0].list_tools())}
    upstream = {t.name for t in garmin_server.mcp._tool_manager.list_tools()}
    assert names == upstream - {"garmin_download_activity"}
    assert {"garmin_get_activity_laps", "garmin_analyze_activity", "garmin_get_vo2_max"} <= names


def test_concurrent_users_never_share_a_key_or_token(built, monkeypatch):
    mcp, store = built
    store.set("a@example.org", "key-a"); store.set("b@example.org", "key-b")
    import contextvars
    user = contextvars.ContextVar("user")
    monkeypatch.setattr(server, "get_access_token", lambda: SimpleNamespace(claims={"email": user.get()}))
    seen = []

    def obtain(self, key, *, force_refresh=False):
        seen.append((key, self.bearer_token_cache_file))
        return SimpleNamespace(access_token="token-for-" + key)

    monkeypatch.setattr(tokens.PersonalApiAuthenticator, "obtain_token", obtain)
    monkeypatch.setattr(garmin_client, "run", lambda op, token: {"token": token})

    async def one(name):
        user.set(f"{name}@example.org")
        r = await mcp.call_tool("garmin_get_vo2_max", {})
        assert f"token-for-key-{name}" in str(r)

    async def main():
        await asyncio.gather(*(one(n) for n in "ab" * 20))

    asyncio.run(main())
    assert len(seen) == 40
    assert set(seen) == {(k, tokens.cache_path(k)) for k in ("key-a", "key-b")}


def test_user_without_key_gets_the_link(built, monkeypatch):
    monkeypatch.setattr(server, "get_access_token", lambda: SimpleNamespace(claims={"email": "c@example.org"}))
    with pytest.raises(Exception, match="https://example.org/my/key"):
        asyncio.run(built[0].call_tool("garmin_get_vo2_max", {}))
