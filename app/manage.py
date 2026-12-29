"""Owner administration CLI.

  python -m app.manage create-admin --username owner --password '...'
  python -m app.manage seed-demo          # simulated data in mock mode only
  python -m app.manage run-once [--force] # run due tasks now
  python -m app.manage backup
  python -m app.manage show-api-token
"""

from __future__ import annotations

import argparse
import json

from app import config
from app.codex.client import CodexClient
from app.codex.tools import CodexTools
from app.db import get_db
from app.services import engine
from app.store import (
    create_admin, enqueue_task, get_setting, iso, list_contacts, set_setting, upsert_contact,
)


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.manage")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("create-admin")
    p.add_argument("--username", required=True)
    p.add_argument("--password", required=True)
    sub.add_parser("seed-demo")
    p = sub.add_parser("run-once")
    p.add_argument("--force", action="store_true", help="ignore operating hours")
    sub.add_parser("backup")
    sub.add_parser("show-api-token")
    p = sub.add_parser("status")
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
