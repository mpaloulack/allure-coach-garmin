import base64, os, sqlite3, pytest
from app.store import KeyStore, StoreError, load_master_key

MK = base64.b64encode(os.urandom(32)).decode()

def make(tmp_path, mk=MK):
    return KeyStore(str(tmp_path / "k.db"), load_master_key(mk))

def test_roundtrip_and_case_insensitive(tmp_path):
    s = make(tmp_path); s.set("A@x.org", "secret-key-123")
    assert s.get("a@X.org") == "secret-key-123"

def test_not_plaintext_on_disk(tmp_path):
    s = make(tmp_path); s.set("a@x.org", "VERYSECRETKEYVALUE")
    for f in tmp_path.iterdir():
        assert b"VERYSECRETKEYVALUE" not in f.read_bytes()

def test_delete_removes_bytes(tmp_path):
    s = make(tmp_path); s.set("a@x.org", "VERYSECRETKEYVALUE")
    assert s.delete("a@x.org") and s.get("a@x.org") is None
    for f in tmp_path.iterdir():
        assert b"VERYSECRETKEYVALUE" not in f.read_bytes()

def test_row_bound_to_email(tmp_path):
    s = make(tmp_path); s.set("a@x.org", "k1")
    db = sqlite3.connect(tmp_path / "k.db")
    db.execute("UPDATE garmin_keys SET email='b@x.org'"); db.commit()
    with pytest.raises(StoreError): s.get("b@x.org")

def test_wrong_master_key(tmp_path):
    make(tmp_path).set("a@x.org", "k1")
    other = base64.b64encode(os.urandom(32)).decode()
    with pytest.raises(StoreError): make(tmp_path, other).get("a@x.org")

def test_bad_master_key():
    with pytest.raises(StoreError): load_master_key("abc")

def test_survives_reopen(tmp_path):
    make(tmp_path).set("a@x.org", "k1")
    assert make(tmp_path).get("a@x.org") == "k1"

def test_token_cache_is_per_key_and_forgettable(tmp_path, monkeypatch):
    import app.tokens as t
    monkeypatch.setattr(t, "CACHE_DIR", tmp_path / "c")
    a, b = t.authenticator("key-a" * 8), t.authenticator("key-b" * 8)
    assert a.bearer_token_cache_file != b.bearer_token_cache_file
    a.bearer_token_cache_file.write_text("x"); t.forget("key-a" * 8)
    assert not a.bearer_token_cache_file.exists()
