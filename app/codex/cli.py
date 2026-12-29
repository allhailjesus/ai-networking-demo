"""Command line interface Codex uses to operate the system.

Examples:
  python -m app.codex.cli list
  python -m app.codex.cli status
  python -m app.codex.cli search_creators '{"platform":"instagram","query":"high ticket","limit":5}'
  echo '{"contact_id": 1}' | python -m app.codex.cli qualify_prospect -
Exit code 0 when ok=true, 1 otherwise. Output is always one JSON object.
"""

from __future__ import annotations

import argparse
import json
import sys

from app.codex.tools import TOOL_NAMES, CodexTools, call_tool
from app.db import get_db


def _emit(payload: dict) -> None:
    print(json.dumps(payload, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.codex.cli", description="Operate the networking system.")
    parser.add_argument("command", help="A tool name, or one of: list, status")
    parser.add_argument("args", nargs="?", help="JSON object with tool arguments, or '-' to read stdin")
    ns = parser.parse_args(argv)

    db = get_db()
    if ns.command == "list":
        _emit({"ok": True, "tools": TOOL_NAMES})
        return 0
    if ns.command == "status":
        from app.codex.client import CodexClient

        _emit({"ok": True, "codex": CodexClient(db).status()})
        return 0

    if ns.args is None:
        args: dict = {}
    elif ns.args == "-":
        raw = sys.stdin.read().strip()
        try:
            args = json.loads(raw) if raw else {}
        except json.JSONDecodeError as exc:
            _emit({"ok": False, "error": "bad_arguments", "message": str(exc)})
            return 1
    else:
        try:
            args = json.loads(ns.args)
        except json.JSONDecodeError as exc:
            _emit({"ok": False, "error": "bad_arguments", "message": str(exc)})
            return 1
    if not isinstance(args, dict):
        _emit({"ok": False, "error": "bad_arguments", "message": "Arguments must be a JSON object."})
        return 1

    result = call_tool(CodexTools(db), ns.command, args)
    _emit(result)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
