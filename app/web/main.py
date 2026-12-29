"""FastAPI application: mobile dashboard, owner controls and the Codex tool API."""

from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import config
from app.codex.client import CodexClient
from app.codex.tools import TOOL_NAMES, CodexTools, ToolError, call_tool
from app.db import Database, get_db
from app.platforms import PlatformManager
from app.security import (
    SESSION_COOKIE, SESSION_TTL_SECONDS, constant_time_equals, decrypt_value, encrypt_value,
    make_session_token, read_session_token,
)
from app.services import engine
from app.services.scheduler import NetworkScheduler, start_scheduler, stop_scheduler
from app.store import (
    INSIGHT_CATEGORIES, OPPORTUNITY_KINDS, OPPORTUNITY_STATUSES, add_insight, audit, cancel_tasks,
    create_admin, enqueue_task, ensure_admin_from_env, find_contact, get_contact, get_conversation, get_message,
    get_setting, get_settings, iso, list_contacts, list_insights, list_logs, list_messages, list_opportunities,
    list_platform_accounts, list_tasks, log, messages_sent_since, notify, pending_approvals,
    save_platform_account, set_message_status, set_opportunity_status, set_setting, update_conversation,
    upsert_contact, usage_summary, utcnow, verify_user,
)

WEB_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))

PUBLIC_PATHS = {"/login", "/healthz", "/favicon.ico"}


def _friendly_time(value: Any) -> str:
    if not value:
        return "-"
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc).strftime("%d %b %H:%M UTC")
    except ValueError:
        return str(value)


templates.env.filters["ftime"] = _friendly_time


def _truthy(value: Any) -> bool:
    return str(value).lower() in ("1", "true", "on", "yes")


def _lines(value: str | None) -> list[str]:
    return [line.strip() for line in (value or "").splitlines() if line.strip()]


def _tools(db: Database) -> CodexTools:
    return CodexTools(db)


def _back(path: str, msg: str | None = None, err: str | None = None) -> RedirectResponse:
    sep = "&" if "?" in path else "?"
    if msg:
        path = f"{path}{sep}msg={quote(msg)}"
        sep = "&"
    if err:
        path = f"{path}{sep}err={quote(err)}"
    return RedirectResponse(path, status_code=303)


def create_app(db: Database | None = None, start_scheduler_on_boot: bool = True) -> FastAPI:
    db = db or get_db()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        ensure_admin_from_env(db)
        if start_scheduler_on_boot and not config.scheduler_disabled():
            application.state.scheduler = start_scheduler(db)
        log(db, "app_started", "application started")
        try:
            yield
        finally:
            if application.state.scheduler is not None:
                stop_scheduler()
            log(db, "app_stopped", "application stopped")

    application = FastAPI(title="AI Networking Infrastructure", docs_url=None, redoc_url=None,
                          openapi_url=None, lifespan=lifespan)
    application.state.db = db
    application.state.scheduler = None
    application.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")

    # ------------------------------------------------------------- auth guard
    @application.middleware("http")
    async def auth_guard(request: Request, call_next):
        path = request.url.path
        if path in PUBLIC_PATHS or path.startswith("/static/"):
            return await call_next(request)
        if path.startswith("/api/"):
            header = request.headers.get("authorization", "")
            token = header[7:].strip() if header.lower().startswith("bearer ") else ""
            if not constant_time_equals(token, config.get_api_token()):
                return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
            request.state.user = "codex-api"
            return await call_next(request)
        user = read_session_token(config.get_secret_key(), request.cookies.get(SESSION_COOKIE))
        if not user:
            if request.method == "GET":
                return RedirectResponse("/login", status_code=303)
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        request.state.user = user
        return await call_next(request)

    def render(request: Request, name: str, **ctx) -> HTMLResponse:
        settings = get_settings(db)
        base = {
            "request": request,
            "user": getattr(request.state, "user", ""),
            "path": request.url.path,
            "emergency": bool(settings.get("emergency_stop")),
            "unread": db.query_one("SELECT COUNT(*) AS n FROM notifications WHERE read=0")["n"],
            "msg": request.query_params.get("msg"),
            "err": request.query_params.get("err"),
            "settings": settings,
            "fmt_time": _friendly_time,
        }
        base.update(ctx)
        return templates.TemplateResponse(request, name, base)

    # ------------------------------------------------------------- public
    @application.get("/healthz")
    def healthz():
        return {"status": "ok", "time": iso()}

    @application.get("/login", response_class=HTMLResponse)
    def login_page(request: Request):
        return templates.TemplateResponse(request, "login.html", {
            "request": request, "err": request.query_params.get("err"), "has_users": db.query_one("SELECT id FROM users LIMIT 1") is not None,
        })

    @application.post("/login")
    def login_submit(request: Request, username: str = Form(...), password: str = Form(...)):
        if verify_user(db, username.strip(), password):
            token = make_session_token(config.get_secret_key(), username.strip())
            resp = RedirectResponse("/", status_code=303)
            resp.set_cookie(SESSION_COOKIE, token, max_age=SESSION_TTL_SECONDS, httponly=True,
                            samesite="lax", secure=os.environ.get("NETWORK_COOKIE_SECURE", "0") == "1")
            audit(db, "owner", "login", username=username.strip())
            return resp
        log(db, "login_failed", "bad credentials", level="warning", source="audit:owner")
        return RedirectResponse("/login?err=" + quote("Wrong username or password."), status_code=303)

    @application.post("/logout")
    def logout():
        resp = RedirectResponse("/login", status_code=303)
        resp.delete_cookie(SESSION_COOKIE)
        return resp

    # ------------------------------------------------------------- overview
    @application.get("/", response_class=HTMLResponse)
    def overview(request: Request):
        settings = get_settings(db)
        codex = CodexClient(db).status()
        scheduler = application.state.scheduler
        counts = {
            "contacts": db.query_one("SELECT COUNT(*) AS n FROM contacts")["n"],
            "qualified": db.query_one("SELECT COUNT(*) AS n FROM contacts WHERE relationship_status IN ('qualified','contacted','connected','mentor')")["n"],
            "connected": db.query_one("SELECT COUNT(*) AS n FROM contacts WHERE relationship_status IN ('connected','mentor')")["n"],
            "approvals": len(pending_approvals(db)),
            "opportunities": db.query_one("SELECT COUNT(*) AS n FROM opportunities WHERE status != 'closed'")["n"],
            "tasks_pending": db.query_one("SELECT COUNT(*) AS n FROM tasks WHERE status='pending'")["n"],
            "tasks_running": db.query_one("SELECT COUNT(*) AS n FROM tasks WHERE status='running'")["n"],
            "tasks_failed": db.query_one("SELECT COUNT(*) AS n FROM tasks WHERE status='failed'")["n"],
        }
        return render(
            request, "overview.html",
            counts=counts, codex=codex, scheduler=scheduler,
            platforms=PlatformManager(db).status(),
            tasks=list_tasks(db, limit=12), logs=list_logs(db, limit=12),
            notifications=db.query("SELECT * FROM notifications ORDER BY id DESC LIMIT 8"),
            approvals=pending_approvals(db, limit=5),
            opportunities=list_opportunities(db, limit=5),
            openai_key_set=bool(os.environ.get("OPENAI_API_KEY")),
        )

    @application.post("/notifications/read")
    def notifications_read():
        db.execute("UPDATE notifications SET read=1")
        return _back("/", "Notifications marked as read.")

    # ------------------------------------------------------------- prospects
    @application.get("/prospects", response_class=HTMLResponse)
    def prospects(request: Request, status: str | None = None, platform: str | None = None):
        contacts = list_contacts(db, platform=platform or None, relationship_status=status or None, limit=300)
        return render(request, "prospects.html", contacts=contacts, status=status or "", platform=platform or "",
                      platforms=PlatformManager(db).status(), mode=get_setting(db, "platform_mode"))

    @application.post("/prospects/add")
    def prospects_add(platform: str = Form(...), username: str = Form(...), role: str = Form(""),
                      bio: str = Form("")):
        username = username.strip().lstrip("@")
        if not username or platform not in ("instagram", "tiktok"):
            return _back("/prospects", err="Give a platform and a username.")
        contact = upsert_contact(db, platform, username, role=role.strip() or None, bio=bio.strip() or None)
        enqueue_task(db, "research_profile", {"contact_id": contact["id"]}, priority=7,
                     dedupe_key=f"research:{contact['id']}:manual:{iso()}")
        audit(db, "owner", "add_prospect", f"{platform}:@{username}", contact_id=contact["id"])
        return _back("/prospects", f"Added @{username}. Research queued.")

    @application.post("/prospects/{contact_id}/research")
    def prospects_research(contact_id: int):
        contact = get_contact(db, contact_id)
        if not contact:
            return _back("/prospects", err="Contact not found.")
        enqueue_task(db, "research_profile", {"contact_id": contact_id}, priority=8,
                     dedupe_key=f"research:{contact_id}:{iso()}")
        return _back("/prospects", "Research queued.")

    @application.post("/prospects/{contact_id}/qualify")
    def prospects_qualify(contact_id: int):
        enqueue_task(db, "qualify_prospect", {"contact_id": contact_id}, priority=8,
                     dedupe_key=f"qualify:{contact_id}:{iso()}")
        return _back("/prospects", "Qualification queued.")

    @application.post("/prospects/{contact_id}/draft")
    def prospects_draft(contact_id: int):
        enqueue_task(db, "draft_outreach", {"contact_id": contact_id}, priority=8,
                     dedupe_key=f"outreach:{contact_id}:{iso()}")
        return _back("/prospects", "Outreach draft queued. Open Conversations to review it.")

    # ------------------------------------------------------------- conversations
    @application.get("/conversations", response_class=HTMLResponse)
    def conversations(request: Request):
        rows = db.query(
            "SELECT c.*, v.summary AS conv_summary, v.needs_human, v.manual_takeover, v.last_message_at, "
            "(SELECT COUNT(*) FROM messages m WHERE m.contact_id=c.id) AS msg_count, "
            "(SELECT COUNT(*) FROM messages m WHERE m.contact_id=c.id AND m.approval_status='pending' "
            " AND m.direction='out' AND m.status IN ('draft','queued')) AS pending_count "
            "FROM contacts c JOIN conversations v ON v.contact_id=c.id "
            "WHERE msg_count > 0 OR pending_count > 0 OR c.outreach_status != 'none' "
            "ORDER BY COALESCE(v.last_message_at, c.updated_at) DESC LIMIT 200"
        )
        return render(request, "conversations.html", rows=rows, approvals=pending_approvals(db, limit=50))

    def _conversation_ctx(contact_id: int) -> dict | None:
        contact = get_contact(db, contact_id)
        if not contact:
            return None
        conv = get_conversation(db, contact_id)
        messages = list_messages(db, contact_id)
        analysis = (contact.get("profile_json") or {}).get("last_analysis")
        return {
            "contact": contact, "conv": conv, "messages": messages, "analysis": analysis,
            "opportunities": [o for o in list_opportunities(db, limit=500) if o["contact_id"] == contact_id],
            "mode": get_setting(db, "platform_mode"),
            "require_approval": bool(get_setting(db, "require_owner_approval", True)),
        }

    @application.get("/conversations/{contact_id}", response_class=HTMLResponse)
    def conversation_detail(request: Request, contact_id: int):
        ctx = _conversation_ctx(contact_id)
        if ctx is None:
            return _back("/conversations", err="Contact not found.")
        return render(request, "conversation.html", **ctx)

    @application.post("/conversations/{contact_id}/takeover")
    def conversation_takeover(contact_id: int, on: str = Form("1")):
        update_conversation(db, contact_id, manual_takeover=1 if on == "1" else 0)
        audit(db, "owner", "manual_takeover", f"on={on}", contact_id=contact_id)
        return _back(f"/conversations/{contact_id}", "Manual takeover updated.")

    @application.post("/conversations/{contact_id}/process")
    def conversation_process(contact_id: int):
        last_in = db.query_one(
            "SELECT id FROM messages WHERE contact_id=? AND direction='in' ORDER BY id DESC LIMIT 1", (contact_id,))
        if not last_in:
            return _back(f"/conversations/{contact_id}", err="No incoming message to process.")
        enqueue_task(db, "process_inbound", {"message_id": last_in["id"], "contact_id": contact_id}, priority=8,
                     dedupe_key=f"inbound:{last_in['id']}:manual:{iso()}")
        return _back(f"/conversations/{contact_id}", "Analysis queued.")

    @application.post("/conversations/{contact_id}/reply")
    def conversation_reply(contact_id: int, body: str = Form(...)):
        body = body.strip()
        if not body:
            return _back(f"/conversations/{contact_id}", err="Write a message first.")
        tools = _tools(db)
        try:
            res = tools.queue_message(contact_id, body, approve=False)
            msg_id = res["message"]["id"]
            set_message_status(db, msg_id, approval_status="approved", status="queued")
            tools.send_authorized_reply(msg_id)
        except ToolError as exc:
            return _back(f"/conversations/{contact_id}", err=f"{exc.code}: {exc.message}")
        audit(db, "owner", "manual_reply", f"message={msg_id}", contact_id=contact_id)
        return _back(f"/conversations/{contact_id}", "Message sent.")

    @application.post("/conversations/{contact_id}/simulate-inbound")
    def conversation_simulate_inbound(contact_id: int, body: str = Form(...)):
        if get_setting(db, "platform_mode") != "mock":
            return _back(f"/conversations/{contact_id}", err="Simulation is only allowed in mock mode.")
        if get_setting(db, "emergency_stop"):
            return _back(f"/conversations/{contact_id}", "Simulation stopped by the emergency stop.")
        body = body.strip()
        if not body:
            return _back(f"/conversations/{contact_id}", err="Write the simulated reply first.")
        tools = _tools(db)
        res = tools.receive_inbound(body, contact_id=contact_id)
        engine.run_due_tasks(db, tools, limit=5, ignore_operating_hours=True)
        update_conversation(db, contact_id, manual_takeover=0)
        if not res["created"]:
            return _back(f"/conversations/{contact_id}", err="Duplicate message ignored.")
        return _back(f"/conversations/{contact_id}", "Simulated reply received. Analysis and draft are ready.")

    @application.post("/messages/{message_id}/approve")
    def message_approve(message_id: int):
        msg = get_message(db, message_id)
        if not msg or msg["direction"] != "out":
            return _back("/conversations", err="Message not found.")
        if msg["status"] not in ("draft", "queued"):
            return _back(f"/conversations/{msg['contact_id']}", err="This message is no longer pending.")
        set_message_status(db, message_id, approval_status="approved", status="queued")
        audit(db, "owner", "approve_message", f"message={message_id}", contact_id=msg["contact_id"])
        return _back(f"/conversations/{msg['contact_id']}", "Approved and queued.")

    @application.post("/messages/{message_id}/reject")
    def message_reject(message_id: int):
        msg = get_message(db, message_id)
        if not msg:
            return _back("/conversations", err="Message not found.")
        set_message_status(db, message_id, approval_status="rejected", status="rejected")
        audit(db, "owner", "reject_message", f"message={message_id}", contact_id=msg["contact_id"])
        return _back(f"/conversations/{msg['contact_id']}", "Draft rejected.")

    @application.post("/messages/{message_id}/edit")
    def message_edit(message_id: int, body: str = Form(...)):
        msg = get_message(db, message_id)
        if not msg or msg["status"] not in ("draft", "queued"):
            return _back("/conversations", err="Only pending drafts can be edited.")
        set_message_status(db, message_id, body=body.strip()[:2000])
        audit(db, "owner", "edit_message", f"message={message_id}", contact_id=msg["contact_id"])
        return _back(f"/conversations/{msg['contact_id']}", "Draft updated.")

    @application.post("/messages/{message_id}/send")
    def message_send(message_id: int):
        msg = get_message(db, message_id)
        if not msg:
            return _back("/conversations", err="Message not found.")
        tools = _tools(db)
        try:
            if msg["approval_status"] != "approved":
                set_message_status(db, message_id, approval_status="approved", status="queued")
            tools.send_authorized_reply(message_id)
        except ToolError as exc:
            return _back(f"/conversations/{msg['contact_id']}", err=f"{exc.code}: {exc.message}")
        audit(db, "owner", "send_message", f"message={message_id}", contact_id=msg["contact_id"])
        return _back(f"/conversations/{msg['contact_id']}", "Message sent.")

    # ------------------------------------------------------------- opportunities
    @application.get("/opportunities", response_class=HTMLResponse)
    def opportunities(request: Request, kind: str | None = None):
        rows = list_opportunities(db, kind=kind or None)
        return render(request, "opportunities.html", rows=rows, kind=kind or "", kinds=sorted(OPPORTUNITY_KINDS),
                      statuses=sorted(OPPORTUNITY_STATUSES))

    @application.post("/opportunities/{opportunity_id}/status")
    def opportunity_status(opportunity_id: int, status: str = Form(...)):
        if status in OPPORTUNITY_STATUSES:
            set_opportunity_status(db, opportunity_id, status)
            audit(db, "owner", "opportunity_status", f"opportunity={opportunity_id} -> {status}")
            return _back("/opportunities", "Status updated.")
        return _back("/opportunities", err="Unknown status.")

    # ------------------------------------------------------------- knowledge
    @application.get("/knowledge", response_class=HTMLResponse)
    def knowledge(request: Request):
        rows = list_insights(db, limit=500)
        grouped: dict[str, list[dict]] = {}
        for row in rows:
            grouped.setdefault(row["category"], []).append(row)
        return render(request, "knowledge.html", grouped=grouped, categories=sorted(INSIGHT_CATEGORIES), total=len(rows))

    @application.post("/knowledge/add")
    def knowledge_add(category: str = Form(...), title: str = Form(...), content: str = Form(...),
                      source: str = Form("owner")):
        if category not in INSIGHT_CATEGORIES or not title.strip() or not content.strip():
            return _back("/knowledge", err="Pick a category and fill in title and content.")
        add_insight(db, category, title.strip(), content.strip(), source=source.strip() or "owner")
        audit(db, "owner", "add_insight", f"{category}: {title[:80]}")
        return _back("/knowledge", "Saved to the knowledge base.")

    # ------------------------------------------------------------- settings
    @application.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request):
        tools = _tools(db)
        accounts = list_platform_accounts(db)
        return render(
            request, "settings.html",
            codex=tools.codex.status(), platform_rows=PlatformManager(db).status(), accounts=accounts,
            api_token=config.get_api_token(), public_url=config.public_url(),
            data_dir=str(config.DATA_DIR), db_path=str(config.DB_PATH),
        )

    @application.post("/settings")
    async def settings_save(request: Request):
        form = await request.form()
        s = get_settings(db)

        def num(key: str, default: int, lo: int, hi: int) -> int:
            try:
                return max(lo, min(hi, int(float(str(form.get(key, default))))))
            except (TypeError, ValueError):
                return default

        updates: dict[str, Any] = {
            "codex_enabled": _truthy(form.get("codex_enabled")),
            "codex_provider": str(form.get("codex_provider", "auto")),
            "codex_model": str(form.get("codex_model", "gpt-6.1-terra")).strip() or "gpt-6.1-terra",
            "codex_max_output_tokens": num("codex_max_output_tokens", 1200, 128, 8000),
            "daily_token_budget": num("daily_token_budget", 150000, 0, 100_000_000),
            "monthly_token_budget": num("monthly_token_budget", 3000000, 0, 1_000_000_000),
            "timezone": str(form.get("timezone", "UTC")).strip() or "UTC",
            "operating_hours_enabled": _truthy(form.get("operating_hours_enabled")),
            "operating_start": str(form.get("operating_start", "08:00")),
            "operating_end": str(form.get("operating_end", "21:00")),
            "operating_days": [int(d) for d in form.getlist("operating_days") if str(d).isdigit()],
            "discovery_enabled": _truthy(form.get("discovery_enabled")),
            "discovery_interval_minutes": num("discovery_interval_minutes", 360, 30, 10080),
            "discovery_seed_queries": _lines(str(form.get("discovery_seed_queries", ""))),
            "discovery_seed_usernames": _lines(str(form.get("discovery_seed_usernames", ""))),
            "discovery_limit_per_run": num("discovery_limit_per_run", 10, 1, 50),
            "qualify_threshold": num("qualify_threshold", 60, 0, 100),
            "outreach_daily_limit": num("outreach_daily_limit", 15, 0, 100),
            "require_owner_approval": _truthy(form.get("require_owner_approval")),
            "auto_send": _truthy(form.get("auto_send")),
            "auto_reply": _truthy(form.get("auto_reply")),
            "disclose_automation": _truthy(form.get("disclose_automation")),
            "owner_name": str(form.get("owner_name", "")).strip()[:120],
            "owner_background": str(form.get("owner_background", "")).strip()[:600],
            "followup_days": num("followup_days", 4, 1, 60),
            "max_followups": num("max_followups", 3, 0, 10),
            "platform_mode": str(form.get("platform_mode", "mock")) if str(form.get("platform_mode", "mock")) in ("mock", "live") else "mock",
            "active_platforms": [p for p in form.getlist("active_platforms") if p in ("instagram", "tiktok")],
            "browser_enabled": _truthy(form.get("browser_enabled")),
        }
        if updates["codex_provider"] not in ("auto", "codex_cli", "openai_api", "mock"):
            updates["codex_provider"] = "auto"
        if updates["auto_send"] and updates["require_owner_approval"]:
            # auto_send only takes effect with owner approval disabled. Keep it explicit.
            updates["auto_send"] = _truthy(form.get("auto_send"))
        for key, value in updates.items():
            if s.get(key) != value:
                set_setting(db, key, value)
        # Optional model price table for cost estimates (USD per million tokens).
        prices_raw = str(form.get("model_prices_json", "")).strip()
        if prices_raw:
            try:
                prices = json.loads(prices_raw)
                if isinstance(prices, dict):
                    set_setting(db, "model_prices_per_million", prices)
            except json.JSONDecodeError:
                return _back("/settings", "Settings saved, but the price table was not valid JSON.")
        elif s.get("model_prices_per_million"):
            set_setting(db, "model_prices_per_million", {})

        # Platform credentials are encrypted at rest and never shown again.
        key = config.get_secret_key()
        accounts = list_platform_accounts(db)
        for platform in ("instagram", "tiktok"):
            token = str(form.get(f"{platform}_access_token", "")).strip()
            account_id = str(form.get(f"{platform}_account_id", "")).strip()
            if token or account_id:
                existing = next((a for a in accounts if a["platform"] == platform), None)
                row = db.query_one(
                    "SELECT credentials_enc FROM platform_accounts WHERE platform=? ORDER BY updated_at DESC LIMIT 1",
                    (platform,))
                old = {}
                if row and row.get("credentials_enc"):
                    try:
                        old = json.loads(decrypt_value(key, row["credentials_enc"]) or "{}")
                    except ValueError:
                        old = {}
                merged = {"access_token": token or old.get("access_token"), "account_id": account_id or old.get("account_id")}
                enc = encrypt_value(key, json.dumps(merged))
                save_platform_account(db, platform, existing["username"] if existing else f"{platform}_owner",
                                      "professional", "connected" if merged.get("access_token") else "partial", enc)
        audit(db, "owner", "settings_saved", f"changed={sorted(k for k, v in updates.items() if s.get(k) != v)}")
        return _back("/settings", "Settings saved.")

    @application.post("/settings/emergency-stop")
    def emergency_stop(on: str = Form("1")):
        enable = on == "1"
        set_setting(db, "emergency_stop", enable)
        if enable:
            cancelled = cancel_tasks(db)
            notify(db, "Emergency stop active",
                   f"All automatic work is paused. {cancelled} pending task(s) cancelled. No messages can be sent.",
                   level="warning")
        else:
            notify(db, "Emergency stop cleared", "Automatic work can resume on the next tick.")
        audit(db, "owner", "emergency_stop", f"on={on}")
        return _back("/settings", "Emergency stop is now ON." if enable else "Emergency stop cleared.")

    @application.post("/settings/run-now")
    def run_now(request: Request):
        tools = _tools(db)
        if get_setting(db, "emergency_stop"):
            return _back("/settings", err="Emergency stop is active.")
        if get_setting(db, "discovery_enabled", True):
            enqueue_task(db, "discover_prospects", {}, priority=9, dedupe_key=f"discover:manual:{iso()}")
        res = engine.run_due_tasks(db, tools, limit=80, ignore_operating_hours=True)
        return _back("/settings", f"Ran tasks now: {res.get('processed', 0)} processed, {res.get('failed', 0)} failed.")

    # ------------------------------------------------------------- Codex API
    @application.get("/api/status")
    def api_status():
        return {
            "ok": True, "time": iso(), "codex": CodexClient(db).status(),
            "scheduler": application.state.scheduler.status() if application.state.scheduler else {"running": False},
            "platforms": PlatformManager(db).status(),
            "counts": {
                "contacts": db.query_one("SELECT COUNT(*) AS n FROM contacts")["n"],
                "pending_approvals": len(pending_approvals(db)),
                "tasks_pending": db.query_one("SELECT COUNT(*) AS n FROM tasks WHERE status='pending'")["n"],
            },
        }

    @application.get("/api/codex/tools")
    def api_tools():
        return {"ok": True, "tools": TOOL_NAMES}

    @application.post("/api/codex/tool/{name}")
    async def api_tool(name: str, request: Request):
        try:
            args = await request.json()
        except Exception:
            args = {}
        if not isinstance(args, dict):
            return JSONResponse({"ok": False, "error": "bad_arguments", "message": "Body must be a JSON object."},
                                status_code=400)
        result = call_tool(_tools(db), name, args)
        return JSONResponse(result, status_code=200 if result.get("ok") else 400)

    @application.post("/api/inbound")
    async def api_inbound(request: Request):
        """Webhook entry point for official platform adapters (and simulations in mock mode)."""
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"ok": False, "error": "bad_json"}, status_code=400)
        if get_setting(db, "emergency_stop"):
            return JSONResponse({"ok": False, "error": "emergency_stop"}, status_code=503)
        mode = get_setting(db, "platform_mode")
        if mode != "mock" and not body.get("verified_webhook"):
            return JSONResponse({"ok": False, "error": "webhook_signature_not_implemented",
                                 "message": "Verify the platform webhook signature before enabling live inbound."}, status_code=501)
        result = call_tool(_tools(db), "receive_inbound", {
            "platform": body.get("platform"), "username": body.get("username"), "body": body.get("body", ""),
            "external_id": body.get("external_id"),
        })
        if result.get("ok"):
            engine.run_due_tasks(db, _tools(db), limit=5, ignore_operating_hours=True)
        return JSONResponse(result, status_code=200 if result.get("ok") else 400)

    return application


app = None


def _default_app() -> FastAPI:
    return create_app(get_db())


# uvicorn entry point: `uvicorn app.web.main:app`
try:
    if os.environ.get("NETWORK_EAGER_APP", "1") == "1":
        app = _default_app()
except Exception:  # pragma: no cover - allows importing helpers without a database
    app = None
