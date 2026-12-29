"""Security primitives, encrypted credentials, persistence and backups."""

import sqlite3
import time

from app import config
from app.db import Database
from app.platforms import PlatformManager
from app.security import (
    constant_time_equals, decrypt_value, encrypt_value, hash_password, make_session_token,
    read_session_token, verify_password,
)
from app.store import add_message, find_contact, get_setting, list_logs, set_setting, upsert_contact
from tests.conftest import discover_and_process

SECRET = "master-secret-for-tests"


def test_password_hashing_and_verification():
    stored = hash_password("correct-horse-battery")
    assert stored.startswith("scrypt$") and "correct-horse-battery" not in stored
    assert verify_password("correct-horse-battery", stored)
    assert not verify_password("wrong", stored)
    assert not verify_password("x", "garbage")


def test_encryption_round_trip_and_tamper():
    token = encrypt_value(SECRET, "ig-access-token-123")
    assert "ig-access-token-123" not in token
    assert decrypt_value(SECRET, token) == "ig-access-token-123"
    assert decrypt_value("other-secret", token) is None
    assert decrypt_value(SECRET, token[:-2] + "xx") is None


def test_session_tokens_are_signed_and_expire():
    token = make_session_token(SECRET, "owner")
    assert read_session_token(SECRET, token) == "owner"
    assert read_session_token(SECRET, token + "x") is None
    assert read_session_token("wrong-secret", token) is None
    assert read_session_token(SECRET, None) is None
    expired = make_session_token(SECRET, "owner", ttl=-5)
    assert read_session_token(SECRET, expired) is None


def test_constant_time_compare():
    assert constant_time_equals("abc", "abc")
    assert not constant_time_equals("abc", "abd")
    assert not constant_time_equals("", "")
    assert not constant_time_equals(None, "abc")


def test_platform_credentials_encrypted_at_rest_and_never_logged(client, admin, db, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "SECRET_FILE", tmp_path / "secret.key")
    login = client.post("/login", data=admin, follow_redirects=False)
    assert login.status_code == 303
    secret_token = "EAAB-super-secret-instagram-token-987"
    resp = client.post("/settings", data={
        "codex_provider": "mock", "platform_mode": "live",
        "instagram_access_token": secret_token, "instagram_account_id": "17890000000000001",
    }, follow_redirects=False)
    assert resp.status_code == 303
    row = db.query_one("SELECT * FROM platform_accounts WHERE platform='instagram'")
    assert row and row["status"] == "connected"
    assert secret_token not in (row["credentials_enc"] or "")
    assert row["credentials_enc"] and row["credentials_enc"] != secret_token
    # Adapter receives the decrypted credential for live calls.
    adapter = PlatformManager(db).adapter("instagram")
    assert adapter._token == secret_token and adapter._account_id == "17890000000000001"
    # The settings page never prints the stored credential back.
    page = client.get("/settings").text
    assert secret_token not in page
    # No log entry contains the credential.
    dump = str(list_logs(db, limit=500))
    assert secret_token not in dump


def test_database_persists_across_reopen_and_backup(tmp_path):
    path = tmp_path / "persist.db"
    db1 = Database(path)
    set_setting(db1, "codex_model", "gpt-6.1-terra")
    contact = upsert_contact(db1, "instagram", "marcus.closes", display_name="Marcus", role="Closer")
    add_message(db1, contact["id"], "out", "Hello there?", status="draft", approval_status="pending")
    db1.close()

    db2 = Database(path)
    assert get_setting(db2, "codex_model") == "gpt-6.1-terra"
    again = find_contact(db2, "instagram", "marcus.closes")
    assert again["display_name"] == "Marcus"
    assert db2.query_one("SELECT COUNT(*) AS n FROM messages")["n"] == 1
    backup_path = db2.backup(tmp_path / "backups", keep=2)
    db2.close()

    copy = sqlite3.connect(backup_path)
    try:
        assert copy.execute("SELECT display_name FROM contacts WHERE username='marcus.closes'").fetchone()[0] == "Marcus"
    finally:
        copy.close()
    # Pruning keeps only the newest N backups.
    db3 = Database(path)
    for _ in range(3):
        time.sleep(0.01)
        db3.backup(tmp_path / "backups", keep=2)
    assert len(list((tmp_path / "backups").glob("network-*.db"))) <= 2
    db3.close()


def test_backup_task_runs_through_engine(db, tools, tmp_path, monkeypatch):
    from app.services import engine
    from app.store import enqueue_task

    monkeypatch.setattr(config, "BACKUP_DIR", tmp_path / "backups")
    enqueue_task(db, "backup_db", {}, dedupe_key="backup-test")
    res = engine.run_due_tasks(db, tools, limit=3, ignore_operating_hours=True)
    assert res["succeeded"] == 1
    assert list((tmp_path / "backups").glob("network-*.db"))


def test_audit_trail_records_owner_and_codex_actions(db, tools):
    discover_and_process(db, tools)
    audit_rows = db.query("SELECT * FROM logs WHERE source LIKE 'audit:%'")
    assert any(r["source"] == "audit:codex" and r["event"] == "research_profile" for r in audit_rows)
    assert any(r["source"] == "audit:codex" and r["event"] == "qualify_prospect" for r in audit_rows)
    assert any(r["event"] == "contact_created" for r in list_logs(db, limit=200))
