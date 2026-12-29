"""Task queue: dedupe, retries, crash recovery, operating hours, emergency stop, scheduler tick."""

from datetime import datetime, timezone

import pytest

from app.codex.tools import CodexTools, ToolError
from app.services import engine
from app.services.scheduler import NetworkScheduler
from app.store import (
    claim_next_task, enqueue_task, finish_task, get_setting, list_messages, list_tasks, recover_stale_tasks,
    set_message_status, set_setting,
)
from tests.conftest import discover_and_process, run_pipeline


def test_duplicate_tasks_are_prevented(db):
    id1, created1 = enqueue_task(db, "discover_prospects", {}, dedupe_key="same-key")
    id2, created2 = enqueue_task(db, "discover_prospects", {}, dedupe_key="same-key")
    assert created1 is True and created2 is False
    assert id1 == id2
    assert len(list_tasks(db)) == 1


def test_priority_order(db):
    low, _ = enqueue_task(db, "research_profile", {"contact_id": 1}, priority=1, dedupe_key="low")
    high, _ = enqueue_task(db, "research_profile", {"contact_id": 2}, priority=9, dedupe_key="high")
    claimed = claim_next_task(db)
    assert claimed["id"] == high
    finish_task(db, high)
    claimed2 = claim_next_task(db)
    assert claimed2["id"] == low


def test_unknown_task_type_fails_without_retry(db):
    task_id, _ = enqueue_task(db, "unknown_kind_of_task", {})
    claimed = claim_next_task(db)
    outcome = engine.run_task(claimed, CodexTools(db))
    assert outcome["ok"] is False
    row = db.query_one("SELECT * FROM tasks WHERE id=?", (task_id,))
    assert row["status"] == "failed"


def test_handler_exception_retries_with_backoff(db):
    set_setting(db, "retry_backoff_seconds", 30)
    set_setting(db, "max_task_attempts", 2)

    def boom(tools, payload, database):
        raise RuntimeError("temporary failure")

    engine.HANDLERS["test_boom"] = boom
    try:
        task_id, _ = enqueue_task(db, "test_boom", {})
        tools = CodexTools(db)
        res = engine.run_due_tasks(db, tools, limit=5, ignore_operating_hours=True)
        assert res["failed"] == 1
        row = db.query_one("SELECT * FROM tasks WHERE id=?", (task_id,))
        assert row["status"] == "pending" and row["attempts"] == 1
        assert row["run_after"] > row["created_at"]
        assert "temporary failure" in row["last_error"]
        # Not due yet -> nothing processed.
        res2 = engine.run_due_tasks(db, tools, limit=5, ignore_operating_hours=True)
        assert res2["processed"] == 0
        # Run after the backoff: second failure hits max_attempts -> failed.
        later = datetime(2100, 1, 1, tzinfo=timezone.utc)
        res3 = engine.run_due_tasks(db, tools, limit=5, now=later, ignore_operating_hours=True)
        assert res3["processed"] == 1
        row = db.query_one("SELECT * FROM tasks WHERE id=?", (task_id,))
        assert row["status"] == "failed" and row["attempts"] == 2
    finally:
        engine.HANDLERS.pop("test_boom", None)


def test_crash_recovery_returns_running_tasks_to_queue(db):
    task_id, _ = enqueue_task(db, "discover_prospects", {})
    claimed = claim_next_task(db)
    assert claimed["status"] == "running"
    recovered = recover_stale_tasks(db)
    assert recovered == 1
    row = db.query_one("SELECT * FROM tasks WHERE id=?", (task_id,))
    assert row["status"] == "pending"
    # attempts were already counted, so retry limits still apply after a crash.
    assert row["attempts"] == 1


def test_operating_hours_defer_gated_tasks_only(db, tools):
    set_setting(db, "operating_hours_enabled", True)
    set_setting(db, "timezone", "UTC")
    set_setting(db, "operating_start", "08:00")
    set_setting(db, "operating_end", "21:00")
    set_setting(db, "operating_days", [0, 1, 2, 3, 4, 5, 6])
    closed = datetime(2026, 12, 30, 3, 0, tzinfo=timezone.utc)  # Wednesday 03:00 UTC (closed)
    gated, _ = enqueue_task(db, "discover_prospects", {}, dedupe_key="gated-1")
    inbound_task, _ = enqueue_task(db, "process_inbound", {"message_id": 999}, dedupe_key="inbound-x", priority=8)
    res = engine.run_due_tasks(db, tools, limit=5, now=closed)
    assert res["deferred"] == 1
    row = db.query_one("SELECT * FROM tasks WHERE id=?", (gated,))
    assert row["status"] == "pending"
    assert row["run_after"].startswith("2026-12-30T08:00:00")
    # Non-gated tasks still run (and fail cleanly because the message does not exist).
    row_in = db.query_one("SELECT * FROM tasks WHERE id=?", (inbound_task,))
    assert row_in["status"] == "failed"
    # Inside operating hours the gated task runs.
    open_time = datetime(2026, 12, 30, 9, 0, tzinfo=timezone.utc)
    res2 = engine.run_due_tasks(db, tools, limit=10, now=open_time)
    assert res2["deferred"] == 0 and res2["processed"] >= 1
    assert db.query_one("SELECT status FROM tasks WHERE id=?", (gated,))["status"] == "done"


def test_emergency_stop_blocks_everything(db, tools):
    discover_and_process(db, tools)
    contact = db.query_one("SELECT * FROM contacts WHERE username='marcus.closes'")
    draft = [m for m in list_messages(db, contact["id"]) if m["direction"] == "out"][0]
    set_message_status(db, draft["id"], approval_status="approved", status="queued")
    set_setting(db, "emergency_stop", True)
    out = run_pipeline(db, tools)
    assert out["stopped"] is True and out["processed"] == 0
    with pytest.raises(ToolError) as err:
        tools.send_authorized_reply(draft["id"])
    assert err.value.code == "emergency_stop"
    codex_res = tools.codex.run_json("followup", {"contact": {}})
    assert codex_res.ok is False and codex_res.error == "emergency_stop"
    assert tools.platforms.adapter("instagram").sent == []


def test_scheduler_tick_enqueues_discovery_and_processes(db, tools):
    set_setting(db, "operating_hours_enabled", False)  # test must not depend on the wall clock
    sched = NetworkScheduler(db, tick_seconds=1)
    result = sched.tick()
    assert result.get("stopped") is False
    assert any(t["task_type"] == "discover_prospects" and t["status"] == "done" for t in list_tasks(db))
    # Discovered contacts were researched/qualified in the same tick.
    assert db.query_one("SELECT COUNT(*) AS n FROM contacts")["n"] >= 3
    assert db.query_one("SELECT COUNT(*) AS n FROM contacts WHERE relationship_status='qualified'")["n"] >= 2
    # The next tick does not enqueue a duplicate discovery.
    count_before = db.query_one("SELECT COUNT(*) AS n FROM tasks WHERE task_type='discover_prospects'")["n"]
    sched.tick()
    count_after = db.query_one("SELECT COUNT(*) AS n FROM tasks WHERE task_type='discover_prospects'")["n"]
    assert count_after == count_before
    assert get_setting(db, "emergency_stop") is False
