"""Inbound replies, conversation continuity, opt-out, knowledge and opportunities."""

import pytest

from app.codex.tools import ToolError
from app.store import (
    find_contact, get_conversation, list_insights, list_messages, list_opportunities, list_tasks,
    pending_approvals, update_contact, update_conversation,
)
from tests.conftest import approve_and_send, discover_and_process, pending_for, run_pipeline


def _contact_with_outreach(db, tools, username="marcus.closes"):
    discover_and_process(db, tools)
    contact = find_contact(db, "instagram", username)
    drafts = [m for m in list_messages(db, contact["id"]) if m["direction"] == "out"]
    assert drafts, "expected an outreach draft for a qualified contact"
    approve_and_send(db, tools, drafts[0]["id"])
    return find_contact(db, "instagram", username)


def test_inbound_reply_creates_analysis_draft_insight_and_keeps_context(db, tools):
    contact = _contact_with_outreach(db, tools)
    client = tools.platforms.adapter("instagram")
    res = tools.receive_inbound(
        "I started as a call center agent, then got my first closing role at an agency. Happy to chat!",
        contact_id=contact["id"], external_id="ig-msg-1",
    )
    assert res["created"] and res["queued"]
    run_pipeline(db, tools)

    msgs = list_messages(db, contact["id"])
    assert [m["direction"] for m in msgs] == ["out", "in", "out"]
    reply_draft = msgs[-1]
    assert reply_draft["status"] == "draft"
    assert reply_draft["approval_status"] == "pending"
    assert reply_draft["in_reply_to"] == res["message"]["id"]
    assert len(pending_for(db, contact["id"])) == 1
    assert len(client.sent) == 1  # the reply draft was NOT sent automatically

    stored = find_contact(db, "instagram", "marcus.closes")
    assert stored["relationship_status"] == "connected"
    assert stored["outreach_status"] == "replied"
    analysis = stored["profile_json"]["last_analysis"]
    assert analysis["intent"] in ("sharing_experience", "call_request")
    assert analysis["provider"] == "mock"

    conv = get_conversation(db, contact["id"])
    assert "Latest:" in conv["summary"]

    insights = list_insights(db, "entry_story")
    assert insights and "call center" in insights[0]["content"]
    opps = list_opportunities(db)
    assert any(o["kind"] == "call" for o in opps)

    # Second reply: the new analysis includes the earlier summary (continuity).
    res2 = tools.receive_inbound("What about you, are you looking for a role? I'm hiring on my team next month.",
                                 contact_id=contact["id"], external_id="ig-msg-2")
    assert res2["created"]
    run_pipeline(db, tools)
    conv = get_conversation(db, contact["id"])
    assert "Earlier:" in conv["summary"]
    assert conv["needs_human"] == 1
    kinds = {o["kind"] for o in list_opportunities(db)}
    assert {"call", "employment", "referral"} & kinds
    assert len(list_messages(db, contact["id"])) == 5
    assert len(pending_for(db, contact["id"])) == 2


def test_duplicate_inbound_is_ignored(db, tools):
    contact = _contact_with_outreach(db, tools)
    first = tools.receive_inbound("Sounds good", contact_id=contact["id"], external_id="dup-1")
    second = tools.receive_inbound("Sounds good", contact_id=contact["id"], external_id="dup-1")
    assert first["created"] is True
    assert second["created"] is False
    assert len([m for m in list_messages(db, contact["id"]) if m["direction"] == "in"]) == 1


def test_opt_out_cancels_drafts_and_blocks_future_messages(db, tools):
    contact = _contact_with_outreach(db, tools)
    tools.receive_inbound("Maybe later", contact_id=contact["id"], external_id="maybe-1")
    run_pipeline(db, tools)
    assert pending_for(db, contact["id"])  # a reply draft is waiting
    tools.receive_inbound("Not interested. Please do not message me again.", contact_id=contact["id"],
                          external_id="stop-1")
    run_pipeline(db, tools)
    stored = find_contact(db, "instagram", "marcus.closes")
    assert stored["relationship_status"] == "declined"
    assert stored["outreach_status"] == "declined"
    out_msgs = [m for m in list_messages(db, contact["id"]) if m["direction"] == "out"]
    assert all(m["status"] in ("sent", "cancelled") for m in out_msgs)
    assert pending_for(db, contact["id"]) == []
    with pytest.raises(ToolError) as err:
        tools.queue_message(contact["id"], "Just checking in!")
    assert err.value.code == "contact_declined"
    assert len(tools.platforms.adapter("instagram").sent) == 1


def test_manual_takeover_pauses_automation(db, tools):
    contact = _contact_with_outreach(db, tools)
    update_conversation(db, contact["id"], manual_takeover=1)
    res = tools.receive_inbound("Hello there", contact_id=contact["id"], external_id="manual-1")
    assert res["created"] is True
    assert res["queued"] is False
    run_pipeline(db, tools)
    msgs = list_messages(db, contact["id"])
    assert len(msgs) == 2  # only the inbound message was added; no AI draft
    assert not any(t["task_type"] == "process_inbound" and t["status"] == "pending" for t in list_tasks(db))
    assert not any(m["approval_status"] == "pending" for m in msgs)


def test_manual_reply_via_queue_is_deduplicated(db, tools):
    contact = _contact_with_outreach(db, tools)
    tools.receive_inbound("Can you share more?", contact_id=contact["id"], external_id="q-1")
    run_pipeline(db, tools)
    first = tools.queue_message(contact["id"], "Sure, happy to share what I learn.")
    second = tools.queue_message(contact["id"], "Sure, happy to share what I learn.")
    assert first["created"] is True
    assert second["created"] is False
    assert first["message"]["approval_status"] == "pending"
    assert len(pending_for(db, contact["id"])) == 2  # reply draft + manual queue


def test_followup_scheduling_and_generation(db, tools):
    contact = _contact_with_outreach(db, tools)
    res = tools.schedule_followup(contact["id"], days=2)
    assert res["next_followup_at"]
    task = [t for t in list_tasks(db, "pending") if t["task_type"] == "followup_due"]
    assert task and task[0]["run_after"] == res["next_followup_at"]
    run_pipeline(db, tools)  # task is not due yet -> nothing happens
    assert find_contact(db, "instagram", "marcus.closes")["followup_count"] == 0
    # Once due, the follow-up draft is generated and waits for approval.
    from datetime import datetime, timezone

    from app.services import engine

    later = datetime(2100, 1, 1, tzinfo=timezone.utc)
    engine.run_due_tasks(db, tools, limit=5, now=later, ignore_operating_hours=True)
    stored = find_contact(db, "instagram", "marcus.closes")
    assert stored["followup_count"] == 1
    assert stored["next_followup_at"] is None
    assert pending_for(db, contact["id"]), "a follow-up draft should wait for owner approval"
    sent_before = len(tools.platforms.adapter("instagram").sent)
    run_pipeline(db, tools)
    assert len(tools.platforms.adapter("instagram").sent) == sent_before


def test_followup_skipped_when_contact_replied(db, tools):
    contact = _contact_with_outreach(db, tools)
    tools.receive_inbound("Thanks for the note!", contact_id=contact["id"], external_id="replied-1")
    run_pipeline(db, tools)
    out = tools.process_followup(contact["id"])  # outreach_status is now 'replied'
    assert out == {"skipped": "replied"}


def test_followup_skipped_after_max_followups(db, tools):
    contact = _contact_with_outreach(db, tools)
    update_contact(db, contact["id"], followup_count=3)
    assert tools.process_followup(contact["id"]) == {"skipped": "max_followups"}


def test_knowledge_and_opportunity_tools(db, tools):
    contact = _contact_with_outreach(db, tools)
    saved = tools.save_industry_insight("career_advice", "First role through agencies",
                                        "Many closers start at agencies before going independent.",
                                        contact_id=contact["id"], source="test")
    again = tools.save_industry_insight("career_advice", "First role through agencies",
                                        "Many closers start at agencies before going independent.",
                                        contact_id=contact["id"], source="test")
    assert saved["created"] is True and again["created"] is False
    opp = tools.identify_opportunity(contact["id"], "mentorship", "Offered to mentor", "Said yes on chat")
    assert opp["created"] is True
    assert opp["opportunity"]["status"] == "escalated"
    assert get_conversation(db, contact["id"])["needs_human"] == 1
    note = tools.notify_owner("Test alert", "Body")
    assert note["notification"]["id"]
    upd = tools.update_contact(contact["id"], notes="Met on Instagram", relationship_status="mentor")
    assert upd["contact"]["relationship_status"] == "mentor"
    with pytest.raises(ToolError):
        tools.update_contact(contact["id"], relationship_status="bogus")
    with pytest.raises(ToolError):
        tools.save_industry_insight("not_a_category", "x", "y")
    with pytest.raises(ToolError):
        tools.identify_opportunity(contact["id"], "not_a_kind", "x")
