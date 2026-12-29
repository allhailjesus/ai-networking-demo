"""Domain helpers: settings, contacts, messages, tasks, knowledge, usage, logs."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from app.db import Database

# ---------------------------------------------------------------------------
# Time helpers (all timestamps are stored as UTC ISO-8601 strings)
# ---------------------------------------------------------------------------


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None) -> str:
    dt = dt or utcnow()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def add_seconds(value: str | datetime | None, seconds: int) -> str:
    base = value if isinstance(value, datetime) else (parse_iso(value) or utcnow())
    return iso(base + timedelta(seconds=seconds))


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

SETTING_DEFAULTS: dict[str, Any] = {
    # Codex / operational intelligence
    "codex_enabled": True,
    "codex_provider": "auto",          # auto | codex_cli | openai_api | mock
    "codex_model": "gpt-6.1-terra",
    "codex_max_output_tokens": 1200,
    "daily_token_budget": 150_000,
    "monthly_token_budget": 3_000_000,
    "model_prices_per_million": {},    # optional {"model": {"input": x, "output": y}} in USD
    # Operating window
    "timezone": "UTC",
    "operating_hours_enabled": True,
    "operating_start": "08:00",
    "operating_end": "21:00",
    "operating_days": [0, 1, 2, 3, 4, 5, 6],  # Monday=0
    # Discovery and outreach cadence
    "discovery_enabled": True,
    "discovery_interval_minutes": 360,
    "discovery_seed_usernames": [],
    "discovery_seed_queries": ["high ticket sales closer", "appointment setter", "SDR BDR sales"],
    "discovery_limit_per_run": 10,
    "qualify_threshold": 60,
    "outreach_daily_limit": 15,
    "outreach_per_run": 3,
    # Approval and safety
    "require_owner_approval": True,
    "auto_send": False,
    "auto_reply": False,
    "emergency_stop": False,
    "disclose_automation": True,
    "owner_name": "",
    "owner_background": "",            # facts Codex may use. Never invented.
    "max_task_attempts": 3,
    "retry_backoff_seconds": 60,
    # Follow-ups
    "followup_days": 4,
    "max_followups": 3,
    # Platforms
    "platform_mode": "mock",           # mock | live
    "browser_enabled": False,
    "active_platforms": ["instagram", "tiktok"],
    "last_discovery_at": None,
}

SECRET_SETTING_KEYS = {"instagram_access_token", "tiktok_access_token"}


def get_settings(db: Database) -> dict[str, Any]:
    merged = dict(SETTING_DEFAULTS)
    for row in db.query("SELECT key, value FROM settings"):
        try:
            merged[row["key"]] = json.loads(row["value"])
        except json.JSONDecodeError:
            merged[row["key"]] = row["value"]
    return merged


def get_setting(db: Database, key: str, default: Any = None) -> Any:
    row = db.query_one("SELECT value FROM settings WHERE key=?", (key,))
    if row is None:
        return SETTING_DEFAULTS.get(key, default)
    try:
        return json.loads(row["value"])
    except json.JSONDecodeError:
        return row["value"]


def set_setting(db: Database, key: str, value: Any) -> None:
    db.execute(
        "INSERT INTO settings(key, value, updated_at) VALUES(?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, json.dumps(value), iso()),
    )


# ---------------------------------------------------------------------------
# Logs and notifications
# ---------------------------------------------------------------------------


def log(
    db: Database,
    event: str,
    message: str = "",
    level: str = "info",
    source: str = "system",
    contact_id: int | None = None,
    task_id: int | None = None,
    **data: Any,
) -> None:
    """Write an execution log entry. Callers must never pass secrets in data."""
    db.execute(
        "INSERT INTO logs(level, source, event, message, data_json, contact_id, task_id, created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (level, source, event, message[:2000], json.dumps(data, default=str)[:8000], contact_id, task_id, iso()),
    )


def audit(db: Database, actor: str, action: str, detail: str = "", **data: Any) -> None:
    log(db, action, detail, level="info", source=f"audit:{actor}", **data)


def notify(db: Database, title: str, body: str = "", level: str = "info") -> dict:
    cur = db.execute(
        "INSERT INTO notifications(title, body, level, read, created_at) VALUES(?,?,?,0,?)",
        (title[:200], body[:4000], level, iso()),
    )
    log(db, "owner_notified", title, level=level, source="notify")
    return {"id": cur.lastrowid, "title": title, "body": body, "level": level}


# ---------------------------------------------------------------------------
# Contacts and conversations
# ---------------------------------------------------------------------------

CONTACT_FIELDS = {
    "display_name",
    "profile_url",
    "follower_count",
    "bio",
    "profile_json",
    "professional_background",
    "role",
    "company",
    "qualification_score",
    "qualification_summary",
    "relationship_status",
    "outreach_status",
    "last_interaction_at",
    "pending_actions",
    "next_followup_at",
    "followup_count",
    "notes",
}


def upsert_contact(db: Database, platform: str, username: str, **fields: Any) -> dict:
    username = username.strip().lstrip("@").lower()
    now = iso()
    existing = db.query_one("SELECT * FROM contacts WHERE platform=? AND username=?", (platform, username))
    clean = {k: v for k, v in fields.items() if k in CONTACT_FIELDS and v is not None}
    if "profile_json" in clean:
        clean["profile_json"] = json.dumps(clean["profile_json"], default=str)
    if "pending_actions" in clean:
        clean["pending_actions"] = json.dumps(clean["pending_actions"], default=str)
    if existing is None:
        clean.setdefault("relationship_status", "discovered")
        clean.setdefault("outreach_status", "none")
        cols = ["platform", "username", "created_at", "updated_at", *clean.keys()]
        vals = [platform, username, now, now, *clean.values()]
        placeholders = ",".join("?" for _ in cols)
        cur = db.execute(f"INSERT INTO contacts({','.join(cols)}) VALUES({placeholders})", vals)
        contact_id = cur.lastrowid
        db.execute(
            "INSERT OR IGNORE INTO conversations(contact_id, created_at, updated_at) VALUES(?,?,?)",
            (contact_id, now, now),
        )
        log(db, "contact_created", f"{platform}:@{username}", contact_id=contact_id)
    else:
        contact_id = existing["id"]
        if clean:
            clean["updated_at"] = now
            assignments = ",".join(f"{k}=?" for k in clean)
            db.execute(f"UPDATE contacts SET {assignments} WHERE id=?", [*clean.values(), contact_id])
        db.execute(
            "INSERT OR IGNORE INTO conversations(contact_id, created_at, updated_at) VALUES(?,?,?)",
            (contact_id, now, now),
        )
    return get_contact(db, contact_id)  # type: ignore[return-value]


def _decode_contact(row: dict | None) -> dict | None:
    if not row:
        return None
    for key in ("profile_json", "pending_actions"):
        try:
            row[key] = json.loads(row.get(key) or "null") or ({} if key == "profile_json" else [])
        except (TypeError, json.JSONDecodeError):
            row[key] = {} if key == "profile_json" else []
    return row


def get_contact(db: Database, contact_id: int) -> dict | None:
    return _decode_contact(db.query_one("SELECT * FROM contacts WHERE id=?", (contact_id,)))


def find_contact(db: Database, platform: str, username: str) -> dict | None:
    row = db.query_one(
        "SELECT * FROM contacts WHERE platform=? AND username=?",
        (platform, username.strip().lstrip("@").lower()),
    )
    return _decode_contact(row)


def list_contacts(
    db: Database,
    platform: str | None = None,
    relationship_status: str | None = None,
    outreach_status: str | None = None,
    min_score: int | None = None,
    limit: int = 200,
) -> list[dict]:
    clauses, params = [], []
    if platform:
        clauses.append("platform=?")
        params.append(platform)
    if relationship_status:
        clauses.append("relationship_status=?")
        params.append(relationship_status)
    if outreach_status:
        clauses.append("outreach_status=?")
        params.append(outreach_status)
    if min_score is not None:
        clauses.append("qualification_score>=?")
        params.append(min_score)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = db.query(
        f"SELECT * FROM contacts{where} ORDER BY COALESCE(qualification_score,-1) DESC, updated_at DESC LIMIT ?",
        (*params, limit),
    )
    return [_decode_contact(r) for r in rows]  # type: ignore[misc]


def update_contact(db: Database, contact_id: int, **fields: Any) -> dict | None:
    clean = {k: v for k, v in fields.items() if k in CONTACT_FIELDS}
    if not clean:
        return get_contact(db, contact_id)
    if "profile_json" in clean and not isinstance(clean["profile_json"], str):
        clean["profile_json"] = json.dumps(clean["profile_json"], default=str)
    if "pending_actions" in clean and not isinstance(clean["pending_actions"], str):
        clean["pending_actions"] = json.dumps(clean["pending_actions"], default=str)
    clean["updated_at"] = iso()
    assignments = ",".join(f"{k}=?" for k in clean)
    db.execute(f"UPDATE contacts SET {assignments} WHERE id=?", [*clean.values(), contact_id])
    return get_contact(db, contact_id)


def add_pending_action(db: Database, contact_id: int, action: str) -> None:
    contact = get_contact(db, contact_id)
    if not contact:
        return
    actions = list(contact.get("pending_actions") or [])
    if action not in actions:
        actions.append(action)
        update_contact(db, contact_id, pending_actions=actions)


def clear_pending_action(db: Database, contact_id: int, action: str) -> None:
    contact = get_contact(db, contact_id)
    if not contact:
        return
    actions = [a for a in (contact.get("pending_actions") or []) if a != action]
    update_contact(db, contact_id, pending_actions=actions)


def get_conversation(db: Database, contact_id: int) -> dict:
    row = db.query_one("SELECT * FROM conversations WHERE contact_id=?", (contact_id,))
    if row is None:
        now = iso()
        db.execute(
            "INSERT OR IGNORE INTO conversations(contact_id, created_at, updated_at) VALUES(?,?,?)",
            (contact_id, now, now),
        )
        row = db.query_one("SELECT * FROM conversations WHERE contact_id=?", (contact_id,))
    return row  # type: ignore[return-value]


def update_conversation(db: Database, contact_id: int, **fields: Any) -> None:
    allowed = {"summary", "manual_takeover", "needs_human", "last_message_at",
               "external_conversation_id", "participant_id"}
    clean = {k: v for k, v in fields.items() if k in allowed}
    if not clean:
        return
    get_conversation(db, contact_id)
    clean["updated_at"] = iso()
    assignments = ",".join(f"{k}=?" for k in clean)
    db.execute(f"UPDATE conversations SET {assignments} WHERE contact_id=?", [*clean.values(), contact_id])


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------


def add_message(
    db: Database,
    contact_id: int,
    direction: str,
    body: str,
    status: str,
    approval_status: str = "not_required",
    dedupe_key: str | None = None,
    generated_by: str | None = None,
    in_reply_to: int | None = None,
    external_id: str | None = None,
    channel: str = "dm",
    created_at: str | None = None,
) -> tuple[dict | None, bool]:
    """Insert a message. Returns (message, created). Duplicate dedupe_key => (existing, False)."""
    now = created_at or iso()
    try:
        cur = db.execute(
            "INSERT INTO messages(contact_id, direction, body, status, approval_status, channel, external_id, "
            "dedupe_key, generated_by, in_reply_to, created_at, sent_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                contact_id, direction, body, status, approval_status, channel, external_id, dedupe_key,
                generated_by, in_reply_to, now, now if status == "sent" else None,
            ),
        )
        msg_id = cur.lastrowid
    except Exception as exc:  # sqlite3.IntegrityError on dedupe_key
        if dedupe_key:
            existing = db.query_one("SELECT * FROM messages WHERE dedupe_key=?", (dedupe_key,))
            return existing, False
        raise exc
    return get_message(db, msg_id), True


def get_message(db: Database, message_id: int) -> dict | None:
    return db.query_one("SELECT * FROM messages WHERE id=?", (message_id,))


def list_messages(db: Database, contact_id: int, limit: int = 200) -> list[dict]:
    rows = db.query(
        "SELECT * FROM messages WHERE contact_id=? ORDER BY created_at ASC, id ASC LIMIT ?",
        (contact_id, limit),
    )
    return rows


def pending_approvals(db: Database, limit: int = 100) -> list[dict]:
    return db.query(
        "SELECT m.*, c.username, c.platform, c.display_name FROM messages m "
        "JOIN contacts c ON c.id=m.contact_id "
        "WHERE m.direction='out' AND m.approval_status='pending' AND m.status IN ('draft','queued') "
        "ORDER BY m.created_at DESC LIMIT ?",
        (limit,),
    )


def set_message_status(
    db: Database,
    message_id: int,
    status: str | None = None,
    approval_status: str | None = None,
    body: str | None = None,
    external_id: str | None = None,
) -> dict | None:
    fields: dict[str, Any] = {}
    if status is not None:
        fields["status"] = status
        if status == "sent":
            fields["sent_at"] = iso()
    if approval_status is not None:
        fields["approval_status"] = approval_status
    if body is not None:
        fields["body"] = body
    if external_id is not None:
        fields["external_id"] = external_id
    if fields:
        assignments = ",".join(f"{k}=?" for k in fields)
        db.execute(f"UPDATE messages SET {assignments} WHERE id=?", [*fields.values(), message_id])
    return get_message(db, message_id)


def messages_sent_since(db: Database, since_iso: str) -> int:
    row = db.query_one(
        "SELECT COUNT(*) AS n FROM messages WHERE direction='out' AND status='sent' AND sent_at>=?",
        (since_iso,),
    )
    return int(row["n"]) if row else 0


# ---------------------------------------------------------------------------
# Tasks (durable queue)
# ---------------------------------------------------------------------------


def enqueue_task(
    db: Database,
    task_type: str,
    payload: dict | None = None,
    priority: int = 5,
    dedupe_key: str | None = None,
    run_after: str | None = None,
    max_attempts: int | None = None,
) -> tuple[int | None, bool]:
    """Add a task. Returns (task_id, created). Duplicate dedupe_key returns existing id."""
    now = iso()
    run_after = run_after or now
    max_attempts = max_attempts or int(get_setting(db, "max_task_attempts") or 3)
    try:
        cur = db.execute(
            "INSERT INTO tasks(task_type, payload_json, priority, status, attempts, max_attempts, run_after, "
            "dedupe_key, created_at, updated_at) VALUES(?,?,?,?,0,?,?,?,?,?)",
            (task_type, json.dumps(payload or {}, default=str), priority, "pending", max_attempts, run_after,
             dedupe_key, now, now),
        )
        return cur.lastrowid, True
    except Exception:
        if dedupe_key:
            row = db.query_one("SELECT id FROM tasks WHERE dedupe_key=?", (dedupe_key,))
            if row:
                return row["id"], False
        raise


def claim_next_task(db: Database, now: str | None = None) -> dict | None:
    now = now or iso()
    with db.tx() as conn:
        row = conn.execute(
            "SELECT * FROM tasks WHERE status='pending' AND run_after<=? "
            "ORDER BY priority DESC, id ASC LIMIT 1",
            (now,),
        ).fetchone()
        if row is None:
            return None
        task = dict(row)
        conn.execute(
            "UPDATE tasks SET status='running', attempts=attempts+1, updated_at=? WHERE id=? AND status='pending'",
            (now, task["id"]),
        )
        task["attempts"] += 1
        task["status"] = "running"
        try:
            task["payload"] = json.loads(task.pop("payload_json") or "{}")
        except json.JSONDecodeError:
            task["payload"] = {}
        return task


def finish_task(db: Database, task_id: int, result: dict | None = None) -> None:
    db.execute(
        "UPDATE tasks SET status='done', result_json=?, last_error=NULL, updated_at=? WHERE id=?",
        (json.dumps(result or {}, default=str), iso(), task_id),
    )


def fail_task(db: Database, task_id: int, error: str) -> str:
    row = db.query_one("SELECT * FROM tasks WHERE id=?", (task_id,))
    if not row:
        return "missing"
    if row["attempts"] >= row["max_attempts"]:
        db.execute(
            "UPDATE tasks SET status='failed', last_error=?, updated_at=? WHERE id=?",
            (error[:1000], iso(), task_id),
        )
        return "failed"
    backoff = int(get_setting(db, "retry_backoff_seconds") or 60)
    delay = backoff * (2 ** max(0, row["attempts"] - 1))
    db.execute(
        "UPDATE tasks SET status='pending', last_error=?, run_after=?, updated_at=? WHERE id=?",
        (error[:1000], add_seconds(None, delay), iso(), task_id),
    )
    return "retry"


def recover_stale_tasks(db: Database) -> int:
    """At startup, return interrupted tasks to the queue so they run again."""
    cur = db.execute(
        "UPDATE tasks SET status='pending', run_after=?, updated_at=? WHERE status='running'",
        (iso(), iso()),
    )
    count = cur.rowcount or 0
    if count:
        log(db, "tasks_recovered", f"{count} interrupted task(s) returned to the queue", count=count)
    return count


def list_tasks(db: Database, status: str | None = None, limit: int = 100) -> list[dict]:
    if status:
        rows = db.query("SELECT * FROM tasks WHERE status=? ORDER BY id DESC LIMIT ?", (status, limit))
    else:
        rows = db.query("SELECT * FROM tasks ORDER BY id DESC LIMIT ?", (limit,))
    for r in rows:
        try:
            r["payload"] = json.loads(r.pop("payload_json") or "{}")
        except json.JSONDecodeError:
            r["payload"] = {}
    return rows


def cancel_tasks(db: Database, task_type: str | None = None) -> int:
    if task_type:
        cur = db.execute(
            "UPDATE tasks SET status='cancelled', updated_at=? WHERE status IN ('pending','running') AND task_type=?",
            (iso(), task_type),
        )
    else:
        cur = db.execute(
            "UPDATE tasks SET status='cancelled', updated_at=? WHERE status IN ('pending','running')", (iso(),)
        )
    return cur.rowcount or 0


# ---------------------------------------------------------------------------
# Opportunities and knowledge base
# ---------------------------------------------------------------------------

OPPORTUNITY_KINDS = {"employment", "referral", "introduction", "mentorship", "call", "other"}
OPPORTUNITY_STATUSES = {"identified", "escalated", "in_progress", "closed"}


def add_opportunity(
    db: Database, kind: str, title: str, details: str = "", contact_id: int | None = None,
    status: str = "identified",
) -> dict:
    now = iso()
    cur = db.execute(
        "INSERT INTO opportunities(contact_id, kind, title, details, status, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (contact_id, kind, title[:200], details[:4000], status, now, now),
    )
    return db.query_one("SELECT * FROM opportunities WHERE id=?", (cur.lastrowid,))  # type: ignore[return-value]


def list_opportunities(db: Database, kind: str | None = None, limit: int = 200) -> list[dict]:
    if kind:
        return db.query(
            "SELECT o.*, c.username, c.platform, c.display_name FROM opportunities o "
            "LEFT JOIN contacts c ON c.id=o.contact_id WHERE o.kind=? ORDER BY o.id DESC LIMIT ?",
            (kind, limit),
        )
    return db.query(
        "SELECT o.*, c.username, c.platform, c.display_name FROM opportunities o "
        "LEFT JOIN contacts c ON c.id=o.contact_id ORDER BY o.id DESC LIMIT ?",
        (limit,),
    )


def set_opportunity_status(db: Database, opportunity_id: int, status: str) -> dict | None:
    db.execute("UPDATE opportunities SET status=?, updated_at=? WHERE id=?", (status, iso(), opportunity_id))
    return db.query_one("SELECT * FROM opportunities WHERE id=?", (opportunity_id,))


INSIGHT_CATEGORIES = {
    "career_advice", "industry_insight", "recommended_skill", "hiring_info", "career_path", "entry_story",
}


def add_insight(
    db: Database, category: str, title: str, content: str, contact_id: int | None = None,
    source: str | None = None, dedupe_key: str | None = None,
) -> tuple[dict, bool]:
    if category not in INSIGHT_CATEGORIES:
        category = "industry_insight"
    try:
        cur = db.execute(
            "INSERT INTO insights(contact_id, category, title, content, source, dedupe_key, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (contact_id, category, title[:200], content[:6000], source, dedupe_key, iso()),
        )
        return db.query_one("SELECT * FROM insights WHERE id=?", (cur.lastrowid,)), True  # type: ignore[return-value]
    except Exception:
        if dedupe_key:
            row = db.query_one("SELECT * FROM insights WHERE dedupe_key=?", (dedupe_key,))
            if row:
                return row, False
        raise


def list_insights(db: Database, category: str | None = None, limit: int = 300) -> list[dict]:
    if category:
        return db.query(
            "SELECT i.*, c.username FROM insights i LEFT JOIN contacts c ON c.id=i.contact_id "
            "WHERE i.category=? ORDER BY i.id DESC LIMIT ?",
            (category, limit),
        )
    return db.query(
        "SELECT i.*, c.username FROM insights i LEFT JOIN contacts c ON c.id=i.contact_id "
        "ORDER BY i.id DESC LIMIT ?",
        (limit,),
    )


# ---------------------------------------------------------------------------
# Usage, logs, users, platform accounts
# ---------------------------------------------------------------------------


def record_usage(
    db: Database, provider: str, model: str, purpose: str, input_tokens: int, output_tokens: int,
    ok: bool = True, error: str | None = None, contact_id: int | None = None,
) -> None:
    db.execute(
        "INSERT INTO usage_records(provider, model, purpose, input_tokens, output_tokens, ok, error, "
        "contact_id, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (provider, model, purpose, input_tokens, output_tokens, 1 if ok else 0, error, contact_id, iso()),
    )


def usage_summary(db: Database, now: datetime | None = None) -> dict:
    now = now or utcnow()
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = day_start.replace(day=1)

    def _sum(since: datetime) -> dict:
        row = db.query_one(
            "SELECT COALESCE(SUM(input_tokens+output_tokens),0) AS tokens, COUNT(*) AS calls, "
            "COALESCE(SUM(CASE WHEN ok=0 THEN 1 ELSE 0 END),0) AS errors "
            "FROM usage_records WHERE created_at>=?",
            (iso(since),),
        )
        return {"tokens": int(row["tokens"]), "calls": int(row["calls"]), "errors": int(row["errors"])}

    settings = get_settings(db)
    prices = settings.get("model_prices_per_million") or {}
    rows = db.query(
        "SELECT model, purpose, input_tokens, output_tokens FROM usage_records WHERE created_at>=?",
        (iso(month_start),),
    )
    month_cost = 0.0
    for r in rows:
        price = prices.get(r["model"]) if isinstance(prices, dict) else None
        if price:
            month_cost += (r["input_tokens"] * float(price.get("input", 0)) +
                           r["output_tokens"] * float(price.get("output", 0))) / 1_000_000
    return {
        "today": _sum(day_start),
        "month": _sum(month_start),
        "month_cost_usd": round(month_cost, 4),
        "daily_token_budget": int(settings["daily_token_budget"]),
        "monthly_token_budget": int(settings["monthly_token_budget"]),
        "by_model": db.query(
            "SELECT model, provider, COUNT(*) AS calls, SUM(input_tokens+output_tokens) AS tokens "
            "FROM usage_records WHERE created_at>=? GROUP BY model, provider ORDER BY tokens DESC",
            (iso(month_start),),
        ),
    }


def list_logs(db: Database, level: str | None = None, source_prefix: str | None = None, limit: int = 80) -> list[dict]:
    clauses, params = [], []
    if level:
        clauses.append("level=?")
        params.append(level)
    if source_prefix:
        clauses.append("source LIKE ?")
        params.append(source_prefix + "%")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return db.query(f"SELECT * FROM logs{where} ORDER BY id DESC LIMIT ?", (*params, limit))


def create_admin(db: Database, username: str, password: str) -> None:
    from app.security import hash_password

    db.execute(
        "INSERT INTO users(username, password_hash, created_at) VALUES(?,?,?) "
        "ON CONFLICT(username) DO UPDATE SET password_hash=excluded.password_hash",
        (username, hash_password(password), iso()),
    )


def ensure_admin_from_env(db: Database) -> None:
    import os

    username = os.environ.get("NETWORK_ADMIN_USERNAME")
    password = os.environ.get("NETWORK_ADMIN_PASSWORD")
    if username and password and db.query_one("SELECT id FROM users LIMIT 1") is None:
        create_admin(db, username, password)


def verify_user(db: Database, username: str, password: str) -> bool:
    from app.security import verify_password

    row = db.query_one("SELECT password_hash FROM users WHERE username=?", (username,))
    return bool(row and verify_password(password, row["password_hash"]))


def save_platform_account(
    db: Database, platform: str, username: str, account_type: str, status: str,
    credentials_enc: str | None = None, meta: dict | None = None,
) -> None:
    db.execute(
        "INSERT INTO platform_accounts(platform, username, account_type, status, credentials_enc, meta_json, "
        "updated_at) VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(platform, username) DO UPDATE SET account_type=excluded.account_type, "
        "status=excluded.status, credentials_enc=COALESCE(excluded.credentials_enc, platform_accounts.credentials_enc), "
        "meta_json=excluded.meta_json, updated_at=excluded.updated_at",
        (platform, username, account_type, status, credentials_enc, json.dumps(meta or {}), iso()),
    )


def list_platform_accounts(db: Database) -> list[dict]:
    """Return account metadata without encrypted credentials."""
    return db.query(
        "SELECT id, platform, username, account_type, status, updated_at FROM platform_accounts ORDER BY platform"
    )
