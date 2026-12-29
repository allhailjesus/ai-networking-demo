"""GitHub Actions simulator path: one demo tick and the static snapshot."""

import json

from app.manage import demo_tick, main as manage_main
from app.snapshot import build_snapshot
from app.store import find_contact, list_messages, pending_approvals


def test_demo_tick_runs_pipeline_and_simulates_owner_activity(db, tools):
    res = demo_tick(db, tools, inject=True, reply="I started as a waiter and got my first setter role. Happy to chat!")
    assert res["contacts"] >= 8
    assert isinstance(res["approved_message"], int)  # the oldest pending draft was approved and sent
    assert res["replied"] and res["replied"]["created"] is True
    sent = db.query("SELECT * FROM messages WHERE direction='out' AND status='sent'")
    assert len(sent) >= 1
    inbound = db.query("SELECT * FROM messages WHERE direction='in'")
    assert len(inbound) == 1
    assert "waiter" in inbound[0]["body"]
    # The reply created a new draft that waits for approval (never auto-sent).
    assert len(pending_approvals(db)) >= 1
    # State survives for the next tick: a second tick approves the next oldest draft.
    res2 = demo_tick(db, tools, inject=False)
    assert isinstance(res2["approved_message"], int) and res2["approved_message"] != res["approved_message"]
    assert db.query("SELECT COUNT(*) AS n FROM messages WHERE direction='out' AND status='sent'")[0]["n"] == 2


def test_demo_tick_respects_emergency_stop(db, tools):
    from app.store import set_setting

    set_setting(db, "emergency_stop", True)
    res = demo_tick(db, tools, inject=False)
    assert res["stopped"] is True
    assert db.query("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0


def test_snapshot_pages_are_standalone_and_read_only(db, tools, tmp_path):
    demo_tick(db, tools, inject=True, reply="We are hiring on my team next month, want to chat?")
    written = build_snapshot(db, tmp_path / "site", generated_at="2026-12-29T04:00:00+00:00")
    assert set(written) == {"index.html", "prospects.html", "conversations.html", "opportunities.html",
                            "knowledge.html", ".nojekyll"}
    index = (tmp_path / "site" / "index.html").read_text(encoding="utf-8")
    assert "Simulator snapshot" in index and "All people, profiles, messages and scores are fake" in index
    assert "<style>" in index and "<link rel=\"stylesheet\"" not in index  # CSS is inlined for Pages
    assert "marcus.closes" in (tmp_path / "site" / "prospects.html").read_text(encoding="utf-8")
    conversations = (tmp_path / "site" / "conversations.html").read_text(encoding="utf-8")
    assert "waiting for owner approval" in conversations
    # Read-only: no forms, no action buttons, no API calls in the snapshot.
    for name in ("index.html", "prospects.html", "conversations.html", "opportunities.html", "knowledge.html"):
        text = (tmp_path / "site" / name).read_text(encoding="utf-8")
        assert "<form" not in text and "<script" not in text
    # Simulated inbound content was classified and recorded on the pages.
    contact = db.query_one("SELECT * FROM contacts WHERE profile_json LIKE '%last_analysis%'")
    assert contact is not None


def test_snapshot_shows_live_banner_without_simulator(db, tmp_path, monkeypatch):
    monkeypatch.setattr("app.snapshot.CodexClient.status", lambda self: {
        "resolved_provider": "codex_cli", "simulated": False, "model": "gpt-6.1-terra"})
    written = build_snapshot(db, tmp_path / "site")
    index = (tmp_path / "site" / "index.html").read_text(encoding="utf-8")
    assert "Read-only snapshot of the live system" in index
    assert "Simulator snapshot" not in index
    assert "index.html" in written


def test_manage_cli_snapshot_and_demo_tick(db, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("app.manage.get_db", lambda: db)
    assert manage_main(["demo-tick", "--no-inject"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["contacts"] >= 8
    assert manage_main(["snapshot", "--out", str(tmp_path / "site")]) == 0
    assert (tmp_path / "site" / "index.html").exists()
    assert manage_main(["tick"]) == 0
