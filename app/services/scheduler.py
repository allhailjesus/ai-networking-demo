"""Persistent scheduler: APScheduler triggers plus a durable SQLite task queue.

APScheduler only wakes the engine on a fixed cadence. Every unit of work is a
row in `tasks`, so a restart or crash never loses scheduled work.
"""

from __future__ import annotations

import logging
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler

from app import config
from app.db import Database, get_db
from app.services import engine
from app.store import enqueue_task, get_setting, iso, log, recover_stale_tasks

logger = logging.getLogger("networking.scheduler")


class NetworkScheduler:
    def __init__(self, db: Database | None = None, tick_seconds: int = 20):
        self.db = db or get_db()
        self.tick_seconds = tick_seconds
        self.scheduler = BackgroundScheduler(timezone="UTC")
        self._last_health_failures: int | None = None

    # --- jobs ---------------------------------------------------------------
    def tick(self) -> dict:
        db = self.db
        try:
            if get_setting(db, "emergency_stop"):
                return {"stopped": True}
            engine.schedule_recurring_tasks(db)
            engine.expire_stale_followups(db)
            return engine.run_due_tasks(db)
        except Exception as exc:  # keep the scheduler alive no matter what
            log(db, "tick_error", f"{exc.__class__.__name__}: {exc}", level="error")
            logger.exception("tick failed")
            return {"error": str(exc)}

    def daily_backup(self) -> None:
        try:
            enqueue_task(self.db, "backup_db", {}, priority=1, dedupe_key=f"backup:{iso()[:10]}")
        except Exception:
            logger.exception("backup enqueue failed")

    def health_check(self) -> None:
        db = self.db
        try:
            counts = {r["status"]: r["n"] for r in db.query("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status")}
            failed = int(counts.get("failed", 0))
            data: dict[str, Any] = {
                "tasks": counts,
                "emergency_stop": bool(get_setting(db, "emergency_stop")),
                "platform_mode": get_setting(db, "platform_mode"),
            }
            log(db, "health_check", "scheduler alive", **data)
            if self._last_health_failures is not None and failed > self._last_health_failures:
                log(db, "health_warning", f"{failed - self._last_health_failures} task(s) failed since last check",
                    level="warning")
            self._last_health_failures = failed
        except Exception:
            logger.exception("health check failed")

    # --- lifecycle ----------------------------------------------------------
    def start(self) -> None:
        recovered = recover_stale_tasks(self.db)
        log(self.db, "scheduler_started", f"recovered={recovered}", recovered=recovered)
        self.scheduler.add_job(self.tick, "interval", seconds=self.tick_seconds, id="tick",
                               max_instances=1, coalesce=True, replace_existing=True)
        self.scheduler.add_job(self.health_check, "interval", minutes=5, id="health",
                               max_instances=1, coalesce=True, replace_existing=True)
        self.scheduler.add_job(self.daily_backup, "cron", hour=3, minute=30, id="backup",
                               max_instances=1, coalesce=True, replace_existing=True)
        self.scheduler.start()

    def shutdown(self) -> None:
        try:
            if self.scheduler.running:
                self.scheduler.shutdown(wait=False)
        except Exception:
            logger.exception("scheduler shutdown failed")

    def status(self) -> dict:
        return {
            "running": bool(self.scheduler.running),
            "tick_seconds": self.tick_seconds,
            "jobs": [j.id for j in self.scheduler.get_jobs()] if self.scheduler.running else [],
        }


_scheduler: NetworkScheduler | None = None


def get_scheduler(db: Database | None = None) -> NetworkScheduler:
    global _scheduler
    if _scheduler is None:
        _scheduler = NetworkScheduler(db)
    return _scheduler


def start_scheduler(db: Database | None = None) -> NetworkScheduler:
    if config.scheduler_disabled():
        return get_scheduler(db)
    sched = get_scheduler(db)
    if not sched.scheduler.running:
        if db is not None:
            sched.db = db
        sched.start()
    return sched


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown()
        _scheduler = None
