"""Codex layer: budgets, provider selection, model recording, no silent substitution."""

import pytest

from app.codex.client import CodexClient, estimate_tokens, extract_json
from app.codex.tools import ToolError
from app.store import get_setting, set_setting, usage_summary
from tests.conftest import discover_and_process


def test_default_model_is_gpt_6_1_terra(db):
    from app.codex.tools import CodexTools

    status = CodexTools(db).codex.status()
    assert get_setting(db, "codex_model") == "gpt-6.1-terra"
    assert status["model"] == "gpt-6.1-terra"


def test_mock_provider_is_recorded_explicitly(db):
    client = CodexClient(db)
    res = client.run_json("qualify_prospect", {"contact": {"bio": "high ticket closer"}, "research": {}})
    assert res.ok and res.provider == "mock" and res.model == "gpt-6.1-terra"
    rows = db.query("SELECT * FROM usage_records")
    assert len(rows) == 1
    assert rows[0]["provider"] == "mock" and rows[0]["purpose"] == "qualify_prospect"
    assert rows[0]["input_tokens"] > 0 and rows[0]["output_tokens"] > 0


def test_daily_token_budget_blocks_calls(db, tools):
    set_setting(db, "daily_token_budget", 50)
    first = tools.codex.run_json("followup", {"contact": {"display_name": "Ana"}})
    assert first.ok is True
    second = tools.codex.run_json("followup", {"contact": {"display_name": "Ana"}})
    assert second.ok is False and second.error == "daily_token_budget_exceeded"
    summary = usage_summary(db)
    assert summary["today"]["errors"] == 1
    # Tools surface the budget error instead of working around it.
    discover_and_process(db, tools)  # discovery itself is deterministic and still allowed
    # Force a fresh draft attempt through the Codex layer with the budget exhausted.
    contact = db.query_one("SELECT * FROM contacts WHERE username='marcus.closes'")
    res = tools.codex.run_json("draft_outreach", {"contact": contact})
    assert res.ok is False and res.error == "daily_token_budget_exceeded"


def test_monthly_token_budget_blocks_calls(db):
    set_setting(db, "monthly_token_budget", 0)
    res = CodexClient(db).run_json("followup", {"contact": {}})
    assert res.ok is False and res.error == "monthly_token_budget_exceeded"


def test_budget_exhaustion_fails_draft_task_without_retry(db, tools):
    discover_and_process(db, tools)
    contact = db.query_one("SELECT * FROM contacts WHERE username='setter.sofia'")
    db.execute("DELETE FROM messages WHERE contact_id=?", (contact["id"],))
    db.execute("DELETE FROM tasks")
    from app.store import enqueue_task, update_contact

    update_contact(db, contact["id"], outreach_status="none")
    set_setting(db, "daily_token_budget", 0)
    task_id, _ = enqueue_task(db, "draft_outreach", {"contact_id": contact["id"]})
    from app.services import engine

    engine.run_due_tasks(db, tools, limit=5, ignore_operating_hours=True)
    row = db.query_one("SELECT * FROM tasks WHERE id=?", (task_id,))
    assert row["status"] == "failed"
    assert "daily_token_budget_exceeded" in row["last_error"]


def test_unavailable_provider_fails_instead_of_switching(db):
    set_setting(db, "codex_provider", "codex_cli")
    set_setting(db, "codex_model", "gpt-6.1-terra")
    client = CodexClient(db, codex_bin="definitely-not-an-installed-codex-binary")
    res = client.run_json("qualify_prospect", {"contact": {}})
    assert res.ok is False
    assert res.provider == "codex_cli"
    assert res.model == "gpt-6.1-terra"
    assert res.error and res.error.startswith("codex_cli_error")
    row = db.query_one("SELECT * FROM usage_records ORDER BY id DESC LIMIT 1")
    assert row["provider"] == "codex_cli" and row["ok"] == 0


def test_auto_provider_resolution(db, monkeypatch):
    client = CodexClient(db)
    monkeypatch.setattr(client, "_cli_available", lambda: False)
    monkeypatch.setattr(client, "_api_available", lambda: False)
    assert client.resolve_provider("auto") == "mock"
    monkeypatch.setattr(client, "_api_available", lambda: True)
    assert client.resolve_provider("auto") == "openai_api"
    monkeypatch.setattr(client, "_cli_available", lambda: True)
    monkeypatch.setattr(client, "_cli_authenticated", lambda: True)
    assert client.resolve_provider("auto") == "codex_cli"
    # An explicit choice is never overridden.
    assert client.resolve_provider("mock") == "mock"


def test_budget_ignores_zero_cost_when_prices_absent(db):
    client = CodexClient(db)
    client.run_json("followup", {"contact": {"display_name": "A"}})
    summary = usage_summary(db)
    assert summary["month_cost_usd"] == 0.0


def test_extract_json_tolerates_fences_and_prose():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('Here you go: {"score": 80, "note": "x {y}"} done') == {"score": 80, "note": "x {y}"}
    assert extract_json("no json here") is None
    assert estimate_tokens("abcd" * 10) == 10
