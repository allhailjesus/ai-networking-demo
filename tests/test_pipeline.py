"""Discovery -> research -> qualification -> outreach -> approval -> send."""

import pytest

from app.codex.tools import ToolError
from app.store import (
    find_contact, get_message, list_messages, messages_sent_since, pending_approvals, set_setting,
)
from tests.conftest import approve_and_send, discover_and_process, run_pipeline


def test_discovery_creates_contacts_once(db, tools):
    res1 = tools.search_creators("instagram", "high ticket closer", limit=5)
    assert res1["created"] == 5
    res2 = tools.search_creators("instagram", "high ticket closer", limit=5)
    assert res2["created"] == 0
    assert res2["existing"] == 5
    usernames = {c["username"] for c in res1["contacts"]}
    assert {"marcus.closes", "setter.sofia", "closer.nia"} <= usernames


def test_full_pipeline_prepares_outreach_without_sending(db, tools):
    discover_and_process(db, tools)
    contact = find_contact(db, "instagram", "marcus.closes")
    assert contact["relationship_status"] == "qualified"
    assert contact["qualification_score"] >= 60
    assert contact["role"]  # filled from profile
    assert contact["professional_background"]
    assert contact["outreach_status"] == "pending_approval"
    msgs = list_messages(db, contact["id"])
    assert len(msgs) == 1
    draft = msgs[0]
    assert draft["direction"] == "out"
    assert draft["status"] == "draft"
    assert draft["approval_status"] == "pending"
    assert "marcus" in draft["body"].lower()
    assert "?" in draft["body"]
    # Nothing was sent to the platform during preparation.
    assert tools.platforms.adapter("instagram").sent == []
    # Unrelated accounts are filtered out by qualification.
    gym = find_contact(db, "instagram", "lifestyle.fitness")
    if gym is not None:
        assert gym["qualification_score"] < 60


def test_unapproved_message_cannot_be_sent(db, tools):
    discover_and_process(db, tools)
    contact = find_contact(db, "instagram", "marcus.closes")
    draft = list_messages(db, contact["id"])[0]
    with pytest.raises(ToolError) as err:
        tools.send_authorized_reply(draft["id"])
    assert err.value.code == "not_approved"
    assert tools.platforms.adapter("instagram").sent == []


def test_approved_message_is_sent_once(db, tools):
    discover_and_process(db, tools)
    contact = find_contact(db, "instagram", "marcus.closes")
    draft = list_messages(db, contact["id"])[0]
    result = approve_and_send(db, tools, draft["id"])
    assert result["external_id"].startswith("mock-")
    msg = get_message(db, draft["id"])
    assert msg["status"] == "sent"
    assert msg["approval_status"] == "approved"
    assert len(tools.platforms.adapter("instagram").sent) == 1
    updated = find_contact(db, "instagram", "marcus.closes")
    assert updated["outreach_status"] == "contacted"
    assert updated["last_interaction_at"]
    # A second send attempt is refused (no duplicate messages).
    with pytest.raises(ToolError) as err:
        tools.send_authorized_reply(draft["id"])
    assert err.value.code == "not_sendable"
    assert len(tools.platforms.adapter("instagram").sent) == 1


def test_draft_outreach_is_not_duplicated(db, tools):
    discover_and_process(db, tools)
    contact = find_contact(db, "instagram", "marcus.closes")
    with pytest.raises(ToolError) as err:
        tools.draft_outreach(contact["id"])
    assert err.value.code == "outreach_exists"


def test_auto_send_requires_approval_switched_off(db, tools):
    set_setting(db, "auto_send", True)
    set_setting(db, "require_owner_approval", True)  # approval still required
    discover_and_process(db, tools)
    contact = find_contact(db, "instagram", "marcus.closes")
    assert contact["outreach_status"] == "pending_approval"
    assert tools.platforms.adapter("instagram").sent == []
    # With approval explicitly disabled, a new draft is queued and sent by the engine.
    set_setting(db, "require_owner_approval", False)
    set_setting(db, "auto_send", True)
    from app.store import enqueue_task, upsert_contact

    new = upsert_contact(
        db, "tiktok", "auto.target", display_name="Auto Target", role="Closer",
        bio="High ticket closer and appointment setter. I started as an SDR and got my first closing role at an agency.",
    )
    enqueue_task(db, "research_profile", {"contact_id": new["id"]}, dedupe_key=f"research:{new['id']}:auto", priority=9)
    run_pipeline(db, tools)
    sent = tools.platforms.adapter("tiktok").sent
    assert [s["to"] for s in sent] == ["auto.target"]
    assert find_contact(db, "tiktok", "auto.target")["outreach_status"] == "contacted"
    # The Instagram cohort still waits for approval (nothing else was sent).
    assert tools.platforms.adapter("instagram").sent == []


def test_daily_outreach_limit_is_enforced(db, tools):
    set_setting(db, "outreach_daily_limit", 1)
    discover_and_process(db, tools)
    contact = find_contact(db, "instagram", "marcus.closes")
    draft = list_messages(db, contact["id"])[0]
    approve_and_send(db, tools, draft["id"])
    other = find_contact(db, "instagram", "setter.sofia")
    other_draft = list_messages(db, other["id"])[0]
    from app.store import set_message_status

    set_message_status(db, other_draft["id"], approval_status="approved", status="queued")
    with pytest.raises(ToolError) as err:
        tools.send_authorized_reply(other_draft["id"])
    assert err.value.code == "daily_outreach_limit"
    assert len(tools.platforms.adapter("instagram").sent) == 1


def test_platform_without_discovery_api_reports_unsupported(db, tools):
    set_setting(db, "platform_mode", "live")
    with pytest.raises(ToolError) as err:
        tools.search_creators("tiktok", "high ticket closer")
    assert err.value.code == "platform_unsupported"
    assert "no creator search" in err.value.message.lower()
    with pytest.raises(ToolError) as err2:
        tools.search_creators("instagram", "high ticket closer")
    assert err2.value.code == "platform_unsupported"
