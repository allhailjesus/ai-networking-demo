"""Mobile dashboard and HTTP API (TestClient). No real accounts or network calls."""

from app.store import (
    find_contact, get_message, get_setting, list_insights, list_messages, list_opportunities, list_tasks,
    pending_approvals, set_message_status, set_setting,
)
from tests.conftest import approve_and_send, discover_and_process, pending_for, run_pipeline

AUTH = {"Authorization": "Bearer test-api-token"}


def test_healthz_is_public(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200 and resp.json()["status"] == "ok"


def test_dashboard_requires_login(client):
    resp = client.get("/", follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/login"
    assert client.get("/login").status_code == 200
    assert client.get("/api/status").status_code == 401
    assert client.get("/api/codex/tools", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_wrong_password_is_rejected(client):
    resp = client.post("/login", data={"username": "owner", "password": "wrong"}, follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"].startswith("/login?err=")
    assert client.get("/", follow_redirects=False).status_code == 303


def test_all_pages_render_after_login(logged_in, db, tools):
    discover_and_process(db, tools)
    contact = find_contact(db, "instagram", "marcus.closes")
    tools.receive_inbound("I got my first setter role from a friend. Happy to share more.", contact_id=contact["id"],
                          external_id="page-1")
    run_pipeline(db, tools)
    for path, needle in [("/", "Overview"), ("/prospects", "Prospects"), ("/conversations", "Conversations"),
                         (f"/conversations/{contact['id']}", "Messages"), ("/opportunities", "Opportunities"),
                         ("/knowledge", "Knowledge Base"), ("/settings", "Settings")]:
        resp = logged_in.get(path)
        assert resp.status_code == 200, path
        assert needle in resp.text, path
        assert '<meta name="viewport"' in resp.text
    assert "marcus.closes" in logged_in.get("/prospects").text


def test_prospect_add_manual_and_pipeline_from_dashboard(logged_in, db):
    set_setting(db, "discovery_enabled", False)
    resp = logged_in.post("/prospects/add", data={
        "platform": "tiktok", "username": "@New.Closer", "role": "Appointment Setter",
        "bio": "Appointment setter for high ticket coaches. I started as a waitress and got my first setter role in 2024.",
    }, follow_redirects=False)
    assert resp.status_code == 303
    contact = find_contact(db, "tiktok", "new.closer")
    assert contact is not None and contact["role"] == "Appointment Setter"
    run_resp = logged_in.post("/settings/run-now", data={}, follow_redirects=False)
    assert run_resp.status_code == 303 and "err=" not in run_resp.headers["location"]
    task_types = {t["task_type"] for t in list_tasks(db)}
    assert {"research_profile", "qualify_prospect", "draft_outreach"} <= task_types
    updated = find_contact(db, "tiktok", "new.closer")
    assert updated["outreach_status"] == "pending_approval"
    assert pending_for(db, updated["id"])


def test_owner_approves_and_sends_through_dashboard(logged_in, db, tools):
    discover_and_process(db, tools)
    contact = find_contact(db, "instagram", "marcus.closes")
    draft = [m for m in list_messages(db, contact["id"]) if m["direction"] == "out"][0]
    # "Approve and send" is one owner action: it approves, then sends.
    resp = logged_in.post(f"/messages/{draft['id']}/send", follow_redirects=False)
    assert resp.status_code == 303 and "err=" not in resp.headers["location"]
    msg = get_message(db, draft["id"])
    assert msg["status"] == "sent" and msg["approval_status"] == "approved"
    assert find_contact(db, "instagram", "marcus.closes")["outreach_status"] == "contacted"
    # A second click does not send twice.
    again = logged_in.post(f"/messages/{draft['id']}/send", follow_redirects=False)
    assert "err=" in again.headers["location"]


def test_approve_then_send_separately(logged_in, db, tools):
    discover_and_process(db, tools)
    contact = find_contact(db, "instagram", "setter.sofia")
    draft = [m for m in list_messages(db, contact["id"]) if m["direction"] == "out"][0]
    logged_in.post(f"/messages/{draft['id']}/approve")
    msg = get_message(db, draft["id"])
    assert msg["approval_status"] == "approved" and msg["status"] == "queued"
    assert pending_for(db, contact["id"]) == []  # approved drafts leave the approval queue
    logged_in.post(f"/messages/{draft['id']}/send", follow_redirects=False)
    assert get_message(db, draft["id"])["status"] == "sent"


def test_edit_and_reject_draft(logged_in, db, tools):
    discover_and_process(db, tools)
    contact = find_contact(db, "instagram", "marcus.closes")
    draft = [m for m in list_messages(db, contact["id"]) if m["direction"] == "out"][0]
    logged_in.post(f"/messages/{draft['id']}/edit", data={"body": "Edited opening message?"})
    assert get_message(db, draft["id"])["body"] == "Edited opening message?"
    logged_in.post(f"/messages/{draft['id']}/reject")
    assert get_message(db, draft["id"])["status"] == "rejected"
    assert pending_for(db, contact["id"]) == []


def test_simulated_inbound_through_dashboard(logged_in, db, tools):
    discover_and_process(db, tools)
    contact = find_contact(db, "instagram", "marcus.closes")
    draft = list_messages(db, contact["id"])[0]
    approve_and_send(db, tools, draft["id"])
    resp = logged_in.post(f"/conversations/{contact['id']}/simulate-inbound",
                          data={"body": "I started as a waiter, then got my first setter role. We are hiring soon, want to chat?"})
    assert resp.status_code == 200 and "err=" not in str(resp.url)
    assert len(pending_for(db, contact["id"])) == 1
    assert list_insights(db)
    assert [o for o in list_opportunities(db) if o["contact_id"] == contact["id"]]
    analysis = find_contact(db, "instagram", "marcus.closes")["profile_json"]["last_analysis"]
    assert analysis["intent"] in ("hiring", "call_request", "sharing_experience")
    page = logged_in.get(f"/conversations/{contact['id']}").text
    assert "pending" in page and "Messages" in page
    # No automatic reply was sent: only the approved outreach went out.
    assert len(tools.platforms.adapter("instagram").sent) == 1


def test_owner_manual_reply(logged_in, db, tools):
    discover_and_process(db, tools)
    contact = find_contact(db, "instagram", "marcus.closes")
    resp = logged_in.post(f"/conversations/{contact['id']}/reply", data={"body": "Thanks for sharing your path!"},
                          follow_redirects=False)
    assert resp.status_code == 303 and "err=" not in resp.headers["location"]
    outgoing = [m for m in list_messages(db, contact["id"]) if m["body"] == "Thanks for sharing your path!"]
    assert outgoing and outgoing[0]["status"] == "sent"


def test_takeover_toggle(logged_in, db, tools):
    discover_and_process(db, tools)
    contact = find_contact(db, "instagram", "marcus.closes")
    logged_in.post(f"/conversations/{contact['id']}/takeover", data={"on": "1"})
    conv = db.query_one("SELECT * FROM conversations WHERE contact_id=?", (contact["id"],))
    assert conv["manual_takeover"] == 1
    logged_in.post(f"/conversations/{contact['id']}/takeover", data={"on": "0"})
    assert db.query_one("SELECT manual_takeover FROM conversations WHERE contact_id=?", (contact["id"],))["manual_takeover"] == 0


def test_opportunity_status_update(logged_in, db, tools):
    discover_and_process(db, tools)
    contact = find_contact(db, "instagram", "marcus.closes")
    opp = tools.identify_opportunity(contact["id"], "referral", "Knows a hiring manager", "Details")
    logged_in.post(f"/opportunities/{opp['opportunity']['id']}/status", data={"status": "in_progress"})
    row = db.query_one("SELECT status FROM opportunities WHERE id=?", (opp["opportunity"]["id"],))
    assert row["status"] == "in_progress"
    assert "Knows a hiring manager" in logged_in.get("/opportunities").text


def test_knowledge_add_via_dashboard(logged_in, db):
    logged_in.post("/knowledge/add", data={"category": "recommended_skill", "title": "Discovery call structure",
                                           "content": "Ask about the current process before pitching.", "source": "owner"})
    insights = list_insights(db, "recommended_skill")
    assert insights and insights[0]["title"] == "Discovery call structure"
    assert "Discovery call structure" in logged_in.get("/knowledge").text


def test_settings_save_and_emergency_stop(logged_in, db):
    form = {
        "codex_enabled": "on", "codex_provider": "mock", "codex_model": "gpt-6.1-terra",
        "codex_max_output_tokens": "900", "daily_token_budget": "12345", "monthly_token_budget": "99999",
        "timezone": "Africa/Lagos", "operating_hours_enabled": "on", "operating_start": "09:00",
        "operating_end": "20:00", "operating_days": ["0", "1", "2", "3", "4"],
        "discovery_enabled": "on", "discovery_interval_minutes": "120", "discovery_limit_per_run": "7",
        "discovery_seed_queries": "high ticket closer\nappointment setter", "discovery_seed_usernames": "instagram:marcus.closes",
        "qualify_threshold": "70", "outreach_daily_limit": "9", "require_owner_approval": "on",
        "disclose_automation": "on", "owner_name": "Sam", "owner_background": "Learning high-ticket sales",
        "followup_days": "5", "max_followups": "2", "platform_mode": "mock",
        "active_platforms": ["instagram", "tiktok"],
    }
    resp = logged_in.post("/settings", data=form, follow_redirects=False)
    assert resp.status_code == 303 and "err=" not in resp.headers["location"]
    assert get_setting(db, "codex_model") == "gpt-6.1-terra"
    assert get_setting(db, "daily_token_budget") == 12345
    assert get_setting(db, "timezone") == "Africa/Lagos"
    assert get_setting(db, "operating_days") == [0, 1, 2, 3, 4]
    assert get_setting(db, "discovery_seed_queries") == ["high ticket closer", "appointment setter"]
    assert get_setting(db, "discovery_seed_usernames") == ["instagram:marcus.closes"]
    assert get_setting(db, "qualify_threshold") == 70
    assert get_setting(db, "auto_send") is False and get_setting(db, "auto_reply") is False
    assert get_setting(db, "require_owner_approval") is True
    assert get_setting(db, "owner_name") == "Sam"

    # Emergency stop cancels queued work and shows a banner on every page.
    from app.store import enqueue_task

    enqueue_task(db, "discover_prospects", {}, dedupe_key="estop-1")
    logged_in.post("/settings/emergency-stop", data={"on": "1"})
    assert get_setting(db, "emergency_stop") is True
    assert db.query_one("SELECT COUNT(*) AS n FROM tasks WHERE status='pending'")["n"] == 0
    home = logged_in.get("/").text
    assert "EMERGENCY STOP IS ON" in home
    logged_in.post("/settings/run-now", data={}, follow_redirects=False)
    assert db.query_one("SELECT COUNT(*) AS n FROM tasks WHERE status='pending'")["n"] == 0
    logged_in.post("/settings/emergency-stop", data={"on": "0"})
    assert get_setting(db, "emergency_stop") is False
    assert "EMERGENCY STOP IS ON" not in logged_in.get("/").text


def test_settings_validation_clamps_values(logged_in, db):
    logged_in.post("/settings", data={"codex_provider": "bogus", "codex_model": "  ", "daily_token_budget": "-5",
                                      "platform_mode": "evil", "outreach_daily_limit": "999999",
                                      "operating_days": []})
    assert get_setting(db, "codex_provider") == "auto"
    assert get_setting(db, "codex_model") == "gpt-6.1-terra"
    assert get_setting(db, "daily_token_budget") == 0
    assert get_setting(db, "platform_mode") == "mock"
    assert get_setting(db, "outreach_daily_limit") == 100


def test_codex_api_tools(client, db, tools):
    assert client.get("/api/codex/tools", headers=AUTH).json()["tools"][:3] == [
        "search_creators", "research_profile", "qualify_prospect"]
    resp = client.post("/api/codex/tool/search_creators", headers=AUTH,
                       json={"platform": "instagram", "query": "high ticket closer", "limit": 3})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True and body["result"]["created"] == 3
    username = body["result"]["contacts"][0]["username"]
    contact = find_contact(db, "instagram", username)
    assert client.post("/api/codex/tool/not_a_tool", headers=AUTH, json={}).status_code == 400
    missing = client.post("/api/codex/tool/get_contact", headers=AUTH, json={"contact_id": 99999})
    assert missing.status_code == 400 and missing.json()["error"] == "contact_not_found"
    bad = client.post("/api/codex/tool/get_contact", headers=AUTH, json={"bad": "args"})
    assert bad.status_code == 400 and bad.json()["error"] == "bad_arguments"
    ok = client.post("/api/codex/tool/get_contact", headers=AUTH, json={"contact_id": contact["id"]})
    assert ok.status_code == 200 and ok.json()["result"]["contact"]["username"] == username
    status = client.get("/api/status", headers=AUTH).json()
    assert status["codex"]["model"] == "gpt-6.1-terra"
    # Tools called over HTTP wait for owner approval before anything is sent.
    queued = client.post("/api/codex/tool/queue_message", headers=AUTH,
                         json={"contact_id": contact["id"], "body": "Hello from Codex"})
    assert queued.status_code == 200
    msg_id = queued.json()["result"]["message"]["id"]
    assert queued.json()["result"]["auto_queued"] is False
    denied = client.post("/api/codex/tool/send_authorized_reply", headers=AUTH, json={"message_id": msg_id})
    assert denied.status_code == 400 and denied.json()["error"] == "not_approved"


def test_api_inbound_mock_and_live_guard(client, tools):
    res = tools.search_creators("instagram", "high ticket closer", limit=4)
    username = res["contacts"][0]["username"]
    run_pipeline(db=tools.db, tools=tools)
    resp = client.post("/api/inbound", headers=AUTH, json={
        "platform": "instagram", "username": username, "body": "I started in retail then became a closer.",
        "external_id": "hook-1"})
    assert resp.status_code == 200 and resp.json()["ok"] is True
    set_setting(tools.db, "platform_mode", "live")
    blocked = client.post("/api/inbound", headers=AUTH, json={
        "platform": "instagram", "username": username, "body": "hi", "external_id": "hook-2"})
    assert blocked.status_code == 501
    unauth = client.post("/api/inbound", json={})
    assert unauth.status_code == 401
