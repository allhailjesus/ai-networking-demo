"""Background execution engine: durable task handlers and operating-hours gate."""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app import config
from app.codex.tools import CodexClient, CodexTools, ToolError
from app.db import Database
from app.platforms.base import PlatformError
from app.store import (
    claim_next_task, fail_task, finish_task, get_setting, get_settings, iso, log, utcnow,
)

# Task types that should only run inside the owner's operating hours.
GATED_TASKS = {"discover_prospects", "draft_outreach", "followup_due", "send_message"}


def _tz(name: str):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def within_operating_hours(settings: dict, now: datetime | None = None) -> bool:
    if not settings.get("operating_hours_enabled", True):
        return True
    local = (now or utcnow()).astimezone(_tz(settings.get("timezone") or "UTC"))
    if local.weekday() not in [int(d) for d in settings.get("operating_days", [0, 1, 2, 3, 4, 5, 6])]:
        return False
    try:
        start = time.fromisoformat(settings.get("operating_start") or "08:00")
        end = time.fromisoformat(settings.get("operating_end") or "21:00")
    except ValueError:
        return True
    now_t = local.time().replace(tzinfo=None)
    if start <= end:
        return start <= now_t < end
    return now_t >= start or now_t < end  # window crosses midnight


def next_operating_start(settings: dict, now: datetime | None = None) -> datetime:
    """Next UTC datetime at which the operating window opens."""
    now = now or utcnow()
    tz = _tz(settings.get("timezone") or "UTC")
    local = now.astimezone(tz)
    try:
        start = time.fromisoformat(settings.get("operating_start") or "08:00")
    except ValueError:
        start = time(8, 0)
    days = [int(d) for d in settings.get("operating_days", [0, 1, 2, 3, 4, 5, 6])] or list(range(7))
    for offset in range(0, 8):
        day = (local + timedelta(days=offset)).date()
        candidate = datetime.combine(day, start, tzinfo=tz)
        if candidate.weekday() in days and candidate > local:
            return candidate.astimezone(timezone.utc)
    return (now + timedelta(hours=1)).astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Task handlers
# ---------------------------------------------------------------------------


def _task_discover(tools: CodexTools, payload: dict, db: Database) -> dict:
    settings = get_settings(db)
    limit = int(settings.get("discovery_limit_per_run") or 10)
    platforms = [p for p in (settings.get("active_platforms") or []) if p in ("instagram", "tiktok")]
    seeds = [str(s) for s in (settings.get("discovery_seed_usernames") or []) if str(s).strip()]
    queries = [str(q) for q in (settings.get("discovery_seed_queries") or []) if str(q).strip()]
    summary: dict[str, Any] = {"platforms": {}, "new_contacts": 0}
    for platform in platforms:
        queries_for = []
        platform_seeds = [s for s in seeds if s.startswith(f"{platform}:")]
        for s in platform_seeds:
            queries_for.append("@" + s.split(":", 1)[1])
        queries_for.extend(queries)
        found, created = 0, 0
        for q in queries_for[:6]:
            try:
                res = tools.search_creators(platform, q, limit=limit)
            except ToolError as exc:
                summary["platforms"][platform] = {"status": "unsupported", "reason": exc.message}
                break
            except PlatformError as exc:
                summary["platforms"][platform] = {"status": "error", "reason": str(exc)[:200]}
                break
            found += len(res["contacts"])
            created += res["created"]
            if created >= limit:
                break
        else:
            summary["platforms"][platform] = {"status": "ok", "found": found, "created": created}
        summary["new_contacts"] += created
    from app.store import set_setting

    set_setting(db, "last_discovery_at", iso())
    log(db, "discovery_completed", f"{summary['new_contacts']} new contact(s)", **summary)
    return summary


def _task_research(tools: CodexTools, payload: dict, db: Database) -> dict:
    return tools.research_profile(contact_id=int(payload["contact_id"]))


def _task_qualify(tools: CodexTools, payload: dict, db: Database) -> dict:
    res = tools.qualify_prospect(int(payload["contact_id"]))
    return {"score": res["score"], "qualified": res["qualified"]}


def _task_draft(tools: CodexTools, payload: dict, db: Database) -> dict:
    res = tools.draft_outreach(int(payload["contact_id"]))
    return {"message_id": res["message"]["id"], "auto_queued": res["auto_queued"]}


def _task_process_inbound(tools: CodexTools, payload: dict, db: Database) -> dict:
    res = tools.analyze_and_respond(int(payload["message_id"]))
    return {"intent": res["analysis"]["intent"], "draft_id": res["draft"]["id"] if res["draft"] else None}


def _task_followup(tools: CodexTools, payload: dict, db: Database) -> dict:
    return tools.process_followup(int(payload["contact_id"]))


def _task_send(tools: CodexTools, payload: dict, db: Database) -> dict:
    res = tools.send_authorized_reply(int(payload["message_id"]))
    return {"message_id": res["message"]["id"], "external_id": res["external_id"]}


def _task_backup(tools: CodexTools, payload: dict, db: Database) -> dict:
    path = db.backup(config.BACKUP_DIR, keep=7)
    log(db, "backup_completed", path)
    return {"path": path}


HANDLERS = {
    "discover_prospects": _task_discover,
    "research_profile": _task_research,
    "qualify_prospect": _task_qualify,
    "draft_outreach": _task_draft,
    "process_inbound": _task_process_inbound,
    "followup_due": _task_followup,
    "send_message": _task_send,
    "backup_db": _task_backup,
}


def run_task(task: dict, tools: CodexTools) -> dict:
    """Execute one claimed task and record the outcome. Never raises."""
    db = tools.db
    handler = HANDLERS.get(task["task_type"])
    if handler is None:
        db.execute("UPDATE tasks SET status='failed', last_error=?, updated_at=? WHERE id=?",
                   (f"unknown_task_type:{task['task_type']}", iso(), task["id"]))
        return {"ok": False, "error": "unknown_task_type"}
    try:
        result = handler(tools, task.get("payload") or {}, db)
        finish_task(db, task["id"], result)
        return {"ok": True, "result": result}
    except ToolError as exc:
        # Business-rule refusals (not approved, declined, budget, missing records) are not retried.
        non_retryable = {"not_approved", "contact_declined", "daily_outreach_limit", "emergency_stop",
                         "outreach_exists", "budget_exceeded", "daily_token_budget_exceeded",
                         "monthly_token_budget_exceeded", "codex_disabled", "codex_failed",
                         "contact_not_found", "message_not_found", "not_outbound", "not_sendable",
                         "empty_draft", "empty_message", "empty_insight", "bad_status", "bad_kind",
                         "bad_category", "bad_time", "no_valid_fields"}
        msg = f"{exc.code}: {exc.message}"
        if exc.code in non_retryable:
            db.execute("UPDATE tasks SET status='failed', last_error=?, updated_at=? WHERE id=?",
                       (msg[:1000], iso(), task["id"]))
            log(db, "task_failed", msg, level="warning", task_id=task["id"], task_type=task["task_type"])
        else:
            outcome = fail_task(db, task["id"], msg)
            log(db, "task_error", f"{msg} -> {outcome}", level="warning", task_id=task["id"], task_type=task["task_type"])
        return {"ok": False, "error": msg}
    except Exception as exc:  # unexpected: retry with backoff, then fail
        outcome = fail_task(db, task["id"], f"{exc.__class__.__name__}: {exc}")
        log(db, "task_error", f"{exc.__class__.__name__}: {exc} -> {outcome}", level="error",
            task_id=task["id"], task_type=task["task_type"])
        return {"ok": False, "error": str(exc)}


def run_due_tasks(db: Database, tools: CodexTools | None = None, limit: int = 20,
                  now: datetime | None = None, ignore_operating_hours: bool = False) -> dict:
    """Claim and run due tasks. Called by the scheduler tick and by tests."""
    tools = tools or CodexTools(db)
    explicit_now = now is not None
    now = now or utcnow()
    settings = get_settings(db)
    if settings.get("emergency_stop"):
        return {"stopped": True, "reason": "emergency_stop", "processed": 0}
    in_hours = ignore_operating_hours or within_operating_hours(settings, now)
    processed, succeeded, failed, deferred = 0, 0, 0, 0

    # Defer gated tasks when outside operating hours.
    if not in_hours:
        target = iso(next_operating_start(settings, now))
        due_gated = db.query(
            "SELECT id, task_type FROM tasks WHERE status='pending' AND run_after<=? AND task_type IN (%s)"
            % ",".join("?" for _ in GATED_TASKS),
            (iso(now), *sorted(GATED_TASKS)),
        )
        for row in due_gated:
            db.execute("UPDATE tasks SET run_after=?, updated_at=? WHERE id=? AND status='pending'",
                       (target, iso(now), row["id"]))
            deferred += 1
        if deferred:
            log(db, "tasks_deferred", f"{deferred} task(s) deferred to next operating window ({target})")

    for _ in range(max(0, limit)):
        # Use a fresh clock per claim so work created by this very tick is picked
        # up immediately even when the loop crosses a one-second boundary.
        claim_time = iso(now) if explicit_now else iso(utcnow())
        task = claim_next_task(db, claim_time)
        if task is None:
            break
        if not in_hours and task["task_type"] in GATED_TASKS:
            # Rare race: task claimed just after deferral; push it back.
            db.execute("UPDATE tasks SET status='pending', attempts=MAX(attempts-1,0), run_after=?, updated_at=? WHERE id=?",
                       (iso(next_operating_start(settings, now)), iso(now), task["id"]))
            deferred += 1
            continue
        processed += 1
        outcome = run_task(task, tools)
        if outcome["ok"]:
            succeeded += 1
        else:
            failed += 1
    return {"stopped": False, "processed": processed, "succeeded": succeeded, "failed": failed,
            "deferred": deferred, "in_operating_hours": in_hours}


def schedule_recurring_tasks(db: Database, now: datetime | None = None) -> list[int]:
    """Enqueue discovery when its interval has elapsed. Deterministic and deduplicated."""
    from app.store import enqueue_task, parse_iso

    now = now or utcnow()
    settings = get_settings(db)
    created: list[int] = []
    if not settings.get("discovery_enabled", True):
        return created
    interval = max(5, int(settings.get("discovery_interval_minutes") or 360))
    last = parse_iso(settings.get("last_discovery_at"))
    bucket = int(now.timestamp() // (interval * 60))
    if last is None or (now - last).total_seconds() >= interval * 60:
        pending = db.query_one("SELECT id FROM tasks WHERE task_type='discover_prospects' AND status IN ('pending','running')")
        if pending is None:
            task_id, was_created = enqueue_task(
                db, "discover_prospects", {}, priority=2, dedupe_key=f"discover:{bucket}", run_after=iso(now),
            )
            if was_created and task_id:
                created.append(task_id)
    return created


def expire_stale_followups(db: Database, now: datetime | None = None) -> int:
    """Make sure contacts with next_followup_at in the past have a follow-up task."""
    from app.store import enqueue_task

    now = now or utcnow()
    rows = db.query(
        "SELECT id, next_followup_at FROM contacts WHERE next_followup_at IS NOT NULL AND next_followup_at<=? "
        "AND outreach_status IN ('contacted','pending_approval')",
        (iso(now),),
    )
    count = 0
    for row in rows:
        _, created = enqueue_task(db, "followup_due", {"contact_id": row["id"]}, priority=3,
                                  run_after=iso(now), dedupe_key=f"followup:{row['id']}:{row['next_followup_at']}")
        count += 1 if created else 0
    return count
