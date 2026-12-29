"""Owner administration CLI.

  python -m app.manage create-admin --username owner --password '...'
  python -m app.manage seed-demo          # simulated data in mock mode only
  python -m app.manage run-once [--force] # run due tasks now
  python -m app.manage tick               # one scheduler tick (cron / Actions)
  python -m app.manage demo-tick          # simulator demo tick for GitHub Actions
  python -m app.manage snapshot --out site
  python -m app.manage backup
  python -m app.manage show-api-token
"""

from __future__ import annotations

import argparse
import json
import random

from app import config
from app.codex.client import CodexClient
from app.codex.tools import CodexTools, ToolError
from app.db import get_db
from app.services import engine
from app.store import (
    create_admin, get_setting, iso, list_contacts, pending_approvals, set_message_status, set_setting,
)

SAMPLE_REPLIES = [
    "I started as a waiter, then got my first appointment setter role through a friend. Happy to share what I learned.",
    "My first sales job was as an SDR at a small SaaS company. The skill that helped most was listening on discovery calls.",
    "We are hiring on my team next month. If you want, we can hop on a quick call and I can tell you what we look for.",
    "I got into high-ticket closing after two years in retail. Cold calling every day is what made the difference for me.",
    "Not interested right now, but thanks for reaching out.",
]


def seed_demo(db, tools: CodexTools, limit: int = 6) -> dict:
    """Create a small simulated dataset. Refuses to run against live platforms."""
    if get_setting(db, "platform_mode") != "mock":
        raise SystemExit("seed-demo only runs in mock mode.")
    set_setting(db, "codex_provider", "mock")
    created = 0
    for platform, query in [("instagram", "high ticket closer"), ("instagram", "appointment setter"),
                            ("tiktok", "high ticket closer")]:
        res = tools.search_creators(platform, query, limit=limit)
        created += res["created"]
    engine.run_due_tasks(db, tools, limit=80, ignore_operating_hours=True)
    return {"new_contacts": created, "contacts": len(list_contacts(db, limit=500))}


def demo_tick(db, tools: CodexTools, inject: bool = True, reply: str | None = None) -> dict:
    """One complete simulator tick for GitHub Actions (or a local cron).

    - Seeds simulated contacts on the first run.
    - Acts as the owner for ONE oldest pending draft (approve + send on the mock platform).
    - Runs due engine tasks, then maybe injects one simulated reply and processes it.
    Never touches real platforms or a paid provider.
    """
    set_setting(db, "codex_provider", "mock")
    set_setting(db, "platform_mode", "mock")
    if get_setting(db, "emergency_stop"):
        return {"stopped": True, "reason": "emergency_stop"}
    if db.query_one("SELECT COUNT(*) AS n FROM contacts")["n"] == 0:
        seed_demo(db, tools)

    approved_id = None
    pending = pending_approvals(db)
    if pending:
        oldest = pending[-1]
        set_message_status(db, oldest["id"], approval_status="approved", status="queued")
        try:
            tools.send_authorized_reply(oldest["id"])
            approved_id = oldest["id"]
        except ToolError as exc:
            db.execute("UPDATE messages SET approval_status='pending', status='draft' WHERE id=?", (oldest["id"],))
            db.execute("DELETE FROM tasks WHERE task_type='send_message' AND status='pending'")
            approved_id = f"refused:{exc.code}"

    engine.schedule_recurring_tasks(db)
    engine.expire_stale_followups(db)
    first = engine.run_due_tasks(db, tools, limit=60, ignore_operating_hours=True)

    replied = None
    if inject:
        candidates = db.query(
            "SELECT c.id, c.username FROM contacts c WHERE c.outreach_status IN ('contacted','replied') "
            "AND c.relationship_status != 'declined' AND NOT EXISTS (SELECT 1 FROM messages m "
            "WHERE m.contact_id=c.id AND m.direction='out' AND m.approval_status='pending') "
            "ORDER BY c.id"
        )
        # An explicit reply is always injected (tests, demos). Otherwise inject now and then.
        if candidates and (reply is not None or random.random() < 0.75):
            chosen = random.choice(candidates)
            text = reply if reply is not None else random.choice(SAMPLE_REPLIES)
            res = tools.receive_inbound(
                text, contact_id=chosen["id"],
                external_id=f"sim-{iso()}-{chosen['id']}-{random.randint(0, 1_000_000)}",
            )
            engine.run_due_tasks(db, tools, limit=20, ignore_operating_hours=True)
            replied = {"username": chosen["username"], "text": text, "created": res["created"]}
    return {"approved_message": approved_id, "processed": first.get("processed", 0), "replied": replied,
            "contacts": db.query_one("SELECT COUNT(*) AS n FROM contacts")["n"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.manage")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("create-admin")
    p.add_argument("--username", required=True)
    p.add_argument("--password", required=True)
    sub.add_parser("seed-demo")
    p = sub.add_parser("run-once")
    p.add_argument("--force", action="store_true", help="ignore operating hours")
    sub.add_parser("tick")
    p = sub.add_parser("demo-tick")
    p.add_argument("--no-inject", action="store_true", help="do not simulate an incoming reply")
    p = sub.add_parser("snapshot")
    p.add_argument("--out", default="site")
    sub.add_parser("backup")
    sub.add_parser("show-api-token")
    sub.add_parser("status")
    ns = parser.parse_args(argv)

    db = get_db()
    if ns.command == "create-admin":
        if len(ns.password) < 8:
            raise SystemExit("Password must be at least 8 characters.")
        create_admin(db, ns.username.strip(), ns.password)
        print(f"Admin user '{ns.username.strip()}' saved.")
        return 0
    if ns.command == "seed-demo":
        print(json.dumps(seed_demo(db, CodexTools(db)), indent=2))
        return 0
    if ns.command == "run-once":
        res = engine.run_due_tasks(db, CodexTools(db), limit=50, ignore_operating_hours=ns.force)
        print(json.dumps(res, indent=2))
        return 0 if not res.get("stopped") else 1
    if ns.command == "tick":
        tools = CodexTools(db)
        created = engine.schedule_recurring_tasks(db)
        engine.expire_stale_followups(db)
        res = engine.run_due_tasks(db, tools, limit=60)
        res["scheduled"] = created
        print(json.dumps(res, indent=2))
        return 0 if not res.get("stopped") else 1
    if ns.command == "demo-tick":
        res = demo_tick(db, CodexTools(db), inject=not ns.no_inject)
        print(json.dumps(res, indent=2))
        return 0 if not res.get("stopped") else 1
    if ns.command == "snapshot":
        from app.snapshot import build_snapshot

        written = build_snapshot(db, ns.out)
        print(json.dumps({"out": ns.out, "pages": sorted(written)}, indent=2))
        return 0
    if ns.command == "backup":
        print(db.backup(config.BACKUP_DIR))
        return 0
    if ns.command == "show-api-token":
        print(config.get_api_token())
        return 0
    if ns.command == "status":
        print(json.dumps(CodexClient(db).status(), indent=2))
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
