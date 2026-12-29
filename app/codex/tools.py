"""Narrowly scoped tools through which Codex operates the system.

Every tool is deterministic software + (only where reasoning is needed) one call
to the configured intelligence provider. Tools never send a message unless the
owner has approved it (or auto_send is explicitly enabled in Settings).
"""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from typing import Any

from app.codex.client import CodexClient
from app.db import Database
from app.platforms import PlatformManager
from app.platforms.base import PlatformError
from app.store import (
    INSIGHT_CATEGORIES, OPPORTUNITY_KINDS, add_insight, add_message, add_opportunity, add_pending_action,
    audit, clear_pending_action, enqueue_task, find_contact, get_contact, get_conversation, get_message,
    get_setting, get_settings, iso, list_contacts, list_messages, list_opportunities, log, messages_sent_since,
    notify, parse_iso, set_message_status, set_opportunity_status, update_contact, update_conversation,
    upsert_contact, utcnow,
)


class ToolError(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code
        self.message = message or code


def _digest(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:24]


class CodexTools:
    def __init__(self, db: Database, platforms: PlatformManager | None = None, codex: CodexClient | None = None):
        self.db = db
        self.platforms = platforms or PlatformManager(db)
        self.codex = codex or CodexClient(db)

    # ------------------------------------------------------------------ helpers
    def _contact(self, contact_id: int | None = None, platform: str | None = None,
                 username: str | None = None) -> dict:
        contact = get_contact(self.db, int(contact_id)) if contact_id else None
        if contact is None and platform and username:
            contact = find_contact(self.db, platform, username)
        if contact is None:
            raise ToolError("contact_not_found", "No contact matches the given id or platform+username.")
        return contact

    def _owner_context(self) -> dict:
        s = get_settings(self.db)
        return {
            "owner_name": s.get("owner_name") or "",
            "owner_background": s.get("owner_background") or "",
            "disclose_automation": bool(s.get("disclose_automation", True)),
        }

    @staticmethod
    def _contact_brief(c: dict) -> dict:
        return {k: c.get(k) for k in (
            "id", "platform", "username", "display_name", "role", "company", "bio", "follower_count",
            "professional_background", "qualification_score", "qualification_summary",
            "relationship_status", "outreach_status", "next_followup_at", "last_interaction_at",
        )}

    # ------------------------------------------------------------ discovery
    def search_creators(self, platform: str, query: str, limit: int = 10) -> dict:
        adapter = self.platforms.adapter(platform)
        try:
            results = adapter.search_creators(query, limit=int(limit))
        except PlatformError as exc:
            raise ToolError("platform_unsupported", str(exc))
        created, existing, contacts = 0, 0, []
        for row in results:
            before = find_contact(self.db, platform, row["username"])
            fields = {k: v for k, v in row.items() if k not in ("platform", "username")}
            contact = upsert_contact(self.db, platform, row["username"], **fields)
            if before is None:
                created += 1
                add_pending_action(self.db, contact["id"], "research")
                enqueue_task(self.db, "research_profile", {"contact_id": contact["id"]}, priority=6,
                             dedupe_key=f"research:{contact['id']}")
            else:
                existing += 1
            contacts.append(self._contact_brief(contact))
        log(self.db, "creators_searched", f"{platform}: '{query}' -> {len(results)} results, {created} new",
            platform=platform, query=query, created=created, existing=existing,
            mode=self.platforms.mode())
        return {"platform": platform, "query": query, "mode": self.platforms.mode(),
                "created": created, "existing": existing, "contacts": contacts}

    # ------------------------------------------------------------- research
    def research_profile(self, contact_id: int | None = None, platform: str | None = None,
                         username: str | None = None) -> dict:
        contact = self._contact(contact_id, platform, username)
        adapter = self.platforms.adapter(contact["platform"])
        profile = contact.get("profile_json") or {}
        # Refresh public data when the adapter supports it and we have not fetched yet.
        if not profile.get("fetched") and not profile.get("simulated"):
            try:
                fresh = adapter.get_profile(contact["username"])
                profile.update(fresh.get("profile_json") or {})
                profile["fetched"] = True
                contact = upsert_contact(
                    self.db, contact["platform"], contact["username"],
                    display_name=fresh.get("display_name"), profile_url=fresh.get("profile_url"),
                    follower_count=fresh.get("follower_count"), bio=fresh.get("bio"), profile_json=profile,
                ) or contact
            except (PlatformError, KeyError) as exc:
                log(self.db, "profile_fetch_skipped", str(exc), level="warning", contact_id=contact["id"])
        ctx = {"contact": self._contact_brief(contact) | {"bio": contact.get("bio")},
               "profile_json": contact.get("profile_json") or {}}
        result = self.codex.run_json("research_profile", ctx, contact_id=contact["id"])
        if not result.ok:
            raise ToolError(result.error or "codex_failed", "Research step could not complete.")
        data = result.data
        background = data.get("summary") or ""
        if data.get("entry_path_hint") and data["entry_path_hint"] != "unknown":
            background += f" Entry path hint: {data['entry_path_hint']}"
        profile = contact.get("profile_json") or {}
        profile["research"] = data
        updated = update_contact(
            self.db, contact["id"],
            professional_background=background[:2000],
            role=data.get("role") if data.get("role") not in (None, "", "unknown") else contact.get("role"),
            company=data.get("company") if data.get("company") not in (None, "", "unknown") else contact.get("company"),
            profile_json=profile,
            relationship_status="researched" if contact["relationship_status"] == "discovered" else contact["relationship_status"],
        )
        clear_pending_action(self.db, contact["id"], "research")
        enqueue_task(self.db, "qualify_prospect", {"contact_id": contact["id"]}, priority=5,
                     dedupe_key=f"qualify:{contact['id']}")
        audit(self.db, "codex", "research_profile", f"{contact['platform']}:@{contact['username']}",
              contact_id=contact["id"], provider=result.provider, model=result.model)
        return {"contact": self._contact_brief(updated or contact), "research": data,
                "provider": result.provider, "model": result.model}

    # ---------------------------------------------------------- qualification
    def qualify_prospect(self, contact_id: int) -> dict:
        contact = self._contact(contact_id)
        research = (contact.get("profile_json") or {}).get("research") or {}
        ctx = {"contact": self._contact_brief(contact) | {"bio": contact.get("bio")},
               "research": research, "owner": self._owner_context()}
        result = self.codex.run_json("qualify_prospect", ctx, contact_id=contact["id"])
        if not result.ok:
            raise ToolError(result.error or "codex_failed", "Qualification step could not complete.")
        data = result.data
        try:
            score = max(0, min(100, int(data.get("score", 0))))
        except (TypeError, ValueError):
            score = 0
        threshold = int(get_setting(self.db, "qualify_threshold", 60))
        summary = (f"{score}/100 - {data.get('target_group', 'other')}. " +
                   "; ".join(str(r) for r in (data.get("reasons") or [])))[:1000]
        profile = contact.get("profile_json") or {}
        profile["qualification"] = data
        if score >= threshold:
            status = "qualified"
        elif profile.get("research"):
            status = "not_qualified"
        else:
            status = contact["relationship_status"]
        updated = update_contact(self.db, contact["id"], qualification_score=score,
                                 qualification_summary=summary, profile_json=profile, relationship_status=status)
        audit(self.db, "codex", "qualify_prospect", f"score={score} status={status}",
              contact_id=contact["id"], provider=result.provider, model=result.model)
        if score >= threshold and contact.get("outreach_status") in ("none", None):
            add_pending_action(self.db, contact["id"], "draft_outreach")
            enqueue_task(self.db, "draft_outreach", {"contact_id": contact["id"]}, priority=5,
                         dedupe_key=f"outreach:{contact['id']}")
        return {"contact": self._contact_brief(updated or contact), "score": score,
                "qualified": score >= threshold, "qualification": data,
                "provider": result.provider, "model": result.model}

    # ------------------------------------------------------------- read tools
    def get_contact(self, contact_id: int | None = None, platform: str | None = None,
                    username: str | None = None) -> dict:
        contact = self._contact(contact_id, platform, username)
        conv = get_conversation(self.db, contact["id"])
        return {
            "contact": contact,
            "conversation": conv,
            "recent_messages": list_messages(self.db, contact["id"])[-10:],
            "opportunities": [o for o in list_opportunities(self.db, limit=500) if o["contact_id"] == contact["id"]],
        }

    def get_conversation(self, contact_id: int) -> dict:
        contact = self._contact(contact_id)
        conv = get_conversation(self.db, contact_id)
        return {"contact": self._contact_brief(contact), "conversation": conv,
                "messages": list_messages(self.db, contact_id)}

    # ------------------------------------------------------------- outreach
    def draft_outreach(self, contact_id: int, angle: str | None = None) -> dict:
        contact = self._contact(contact_id)
        settings = get_settings(self.db)
        existing = [m for m in list_messages(self.db, contact_id) if m["direction"] == "out"]
        if existing:
            raise ToolError("outreach_exists", "An outreach message already exists for this contact.")
        today_start = iso(utcnow().replace(hour=0, minute=0, second=0, microsecond=0))
        if messages_sent_since(self.db, today_start) >= int(settings.get("outreach_daily_limit", 15)):
            raise ToolError("daily_outreach_limit", "Daily outreach limit reached. Try again tomorrow.")
        profile = contact.get("profile_json") or {}
        ctx = {
            "contact": self._contact_brief(contact) | {"bio": contact.get("bio")},
            "research": profile.get("research") or {},
            "qualification": profile.get("qualification") or {},
            "owner": self._owner_context(),
            "angle": angle or "",
            "disclose_automation": bool(settings.get("disclose_automation", True)),
        }
        result = self.codex.run_json("draft_outreach", ctx, contact_id=contact_id)
        if not result.ok:
            raise ToolError(result.error or "codex_failed", "Draft step could not complete.")
        body = str(result.data.get("message") or "").strip()
        if not body:
            raise ToolError("empty_draft", "The model returned an empty message.")
        body = body[:1000]
        dedupe = _digest("outreach", contact_id, len(existing))
        msg, created = add_message(
            self.db, contact_id, "out", body, status="draft", approval_status="pending",
            dedupe_key=dedupe, generated_by=f"{result.provider}:{result.model}",
        )
        if not created:
            raise ToolError("outreach_exists", "Duplicate draft prevented.")
        auto = bool(settings.get("auto_send")) and not bool(settings.get("require_owner_approval", True))
        update_contact(self.db, contact_id, outreach_status="pending_approval", last_outreach_dedupe=dedupe)
        add_pending_action(self.db, contact_id, "approve_outreach")
        if auto:
            set_message_status(self.db, msg["id"], approval_status="approved", status="queued")
            enqueue_task(self.db, "send_message", {"message_id": msg["id"]}, priority=7,
                         dedupe_key=f"send:{msg['id']}")
            update_contact(self.db, contact_id, outreach_status="queued")
        else:
            notify(self.db, "Outreach draft needs approval",
                   f"{contact['platform']}:@{contact['username']} - open Conversations to review.", level="action")
        audit(self.db, "codex", "draft_outreach", f"message={msg['id']} status={'queued' if auto else 'pending_approval'}",
              contact_id=contact_id, provider=result.provider, model=result.model)
        return {"message": set_message_status(self.db, msg["id"]) or msg, "rationale": result.data.get("rationale"),
                "provider": result.provider, "model": result.model, "auto_queued": auto}

    def queue_message(self, contact_id: int, body: str, in_reply_to: int | None = None,
                      approve: bool = False) -> dict:
        contact = self._contact(contact_id)
        body = (body or "").strip()
        if not body:
            raise ToolError("empty_message", "Message body is required.")
        settings = get_settings(self.db)
        if contact["outreach_status"] == "declined":
            raise ToolError("contact_declined", "This contact declined contact. Do not message again.")
        dedupe = _digest("queued", contact_id, body, in_reply_to or 0)
        msg, created = add_message(self.db, contact_id, "out", body[:2000], status="queued",
                                   approval_status="pending", dedupe_key=dedupe,
                                   generated_by=str(approve), in_reply_to=in_reply_to)
        if not created:
            return {"message": msg, "created": False}
        auto = bool(settings.get("auto_send")) and not bool(settings.get("require_owner_approval", True))
        if approve and not settings.get("require_owner_approval", True):
            auto = True
        if auto:
            set_message_status(self.db, msg["id"], approval_status="approved")
            enqueue_task(self.db, "send_message", {"message_id": msg["id"]}, priority=7,
                         dedupe_key=f"send:{msg['id']}")
        else:
            add_pending_action(self.db, contact_id, "approve_message")
            notify(self.db, "Reply needs approval", f"{contact['platform']}:@{contact['username']} - message queued.",
                   level="action")
        audit(self.db, "codex", "queue_message", f"message={msg['id']}", contact_id=contact_id)
        return {"message": set_message_status(self.db, msg["id"]) or msg, "created": True, "auto_queued": auto}

    def send_authorized_reply(self, message_id: int) -> dict:
        settings = get_settings(self.db)
        if settings.get("emergency_stop"):
            raise ToolError("emergency_stop", "Emergency stop is active. No messages can be sent.")
        msg = get_message(self.db, int(message_id))
        if msg is None:
            raise ToolError("message_not_found", "No message with that id.")
        if msg["direction"] != "out":
            raise ToolError("not_outbound", "Only outbound messages can be sent.")
        if msg["approval_status"] != "approved":
            raise ToolError("not_approved", "The owner has not approved this message yet.")
        if msg["status"] not in ("queued", "draft"):
            raise ToolError("not_sendable", f"Message status is '{msg['status']}'.")
        contact = self._contact(msg["contact_id"])
        if contact["outreach_status"] == "declined":
            set_message_status(self.db, msg["id"], status="rejected", approval_status="rejected")
            raise ToolError("contact_declined", "This contact opted out. Message rejected.")
        started = iso(utcnow().replace(hour=0, minute=0, second=0, microsecond=0))
        if messages_sent_since(self.db, started) >= int(settings.get("outreach_daily_limit", 15)):
            raise ToolError("daily_outreach_limit", "Daily outreach limit reached.")
        adapter = self.platforms.adapter(contact["platform"])
        conv = get_conversation(self.db, contact["id"])
        recipient = {"username": contact["username"], "conversation_id": conv.get("external_conversation_id"),
                     "participant_id": conv.get("participant_id")}
        last_in = self.db.query_one(
            "SELECT external_id FROM messages WHERE contact_id=? AND direction='in' AND external_id IS NOT NULL "
            "ORDER BY id DESC LIMIT 1", (contact["id"],))
        try:
            result = adapter.send_message(recipient, msg["body"], last_in["external_id"] if last_in else None)
        except PlatformError as exc:
            set_message_status(self.db, msg["id"], status="failed")
            log(self.db, "send_failed", str(exc), level="error", contact_id=contact["id"], message_id=msg["id"])
            raise ToolError("send_failed", str(exc))
        set_message_status(self.db, msg["id"], status="sent", external_id=result.get("external_id"))
        clear_pending_action(self.db, contact["id"], "approve_message")
        clear_pending_action(self.db, contact["id"], "approve_outreach")
        fields: dict[str, Any] = {"last_interaction_at": iso()}
        if contact["outreach_status"] in ("none", "pending_approval", "queued"):
            fields["outreach_status"] = "contacted"
        update_contact(self.db, contact["id"], **fields)
        log(self.db, "message_sent", f"message {msg['id']} to {contact['platform']}:@{contact['username']}",
            contact_id=contact["id"], mode=self.platforms.mode())
        return {"message": get_message(self.db, msg["id"]), "external_id": result.get("external_id"),
                "mode": self.platforms.mode()}

    # ------------------------------------------------------------- follow-ups
    def schedule_followup(self, contact_id: int, when: str | None = None, days: int | None = None,
                          note: str | None = None) -> dict:
        contact = self._contact(contact_id)
        if when:
            dt = parse_iso(when)
            if dt is None:
                raise ToolError("bad_time", "Use ISO-8601 time, for example 2026-12-30T15:00:00Z.")
        else:
            days = int(days if days is not None else get_setting(self.db, "followup_days", 4))
            dt = utcnow() + timedelta(days=max(1, days))
        when_iso = iso(dt)
        update_contact(self.db, contact_id, next_followup_at=when_iso)
        add_pending_action(self.db, contact_id, "follow_up")
        if note:
            update_contact(self.db, contact_id, notes=((contact.get("notes") or "") + f"\n[{iso()}] {note}").strip())
        task_id, created = enqueue_task(
            self.db, "followup_due", {"contact_id": contact_id}, priority=3, run_after=when_iso,
            dedupe_key=f"followup:{contact_id}:{when_iso}",
        )
        audit(self.db, "codex", "schedule_followup", f"at {when_iso}", contact_id=contact_id)
        return {"contact_id": contact_id, "next_followup_at": when_iso, "task_id": task_id, "created": created}

    # ------------------------------------------------------------- CRM updates
    def update_contact(self, contact_id: int, **fields: Any) -> dict:
        contact = self._contact(contact_id)
        allowed = {"display_name", "role", "company", "professional_background", "notes",
                   "relationship_status", "next_followup_at", "qualification_score"}
        statuses = {"discovered", "researched", "qualified", "not_qualified", "contacted", "connected",
                    "mentor", "declined", "dormant"}
        clean = {}
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "relationship_status" and value not in statuses:
                raise ToolError("bad_status", f"relationship_status must be one of {sorted(statuses)}")
            clean[key] = value
        if not clean:
            raise ToolError("no_valid_fields", f"Allowed fields: {sorted(allowed)}")
        updated = update_contact(self.db, contact["id"], **clean)
        audit(self.db, "codex", "update_contact", f"fields={sorted(clean)}", contact_id=contact_id)
        return {"contact": updated}

    # ------------------------------------------------------------- knowledge
    def save_industry_insight(self, category: str, title: str, content: str,
                              contact_id: int | None = None, source: str | None = None) -> dict:
        if category not in INSIGHT_CATEGORIES:
            raise ToolError("bad_category", f"category must be one of {sorted(INSIGHT_CATEGORIES)}")
        title, content = (title or "").strip(), (content or "").strip()
        if not title or not content:
            raise ToolError("empty_insight", "title and content are required.")
        dedupe = _digest("insight", category, title.lower(), content.lower()[:200])
        row, created = add_insight(self.db, category, title, content, contact_id=contact_id, source=source,
                                   dedupe_key=dedupe)
        audit(self.db, "codex", "save_industry_insight", f"{category}: {title[:80]}", contact_id=contact_id)
        return {"insight": row, "created": created}

    # ------------------------------------------------------------- opportunities
    def identify_opportunity(self, contact_id: int | None, kind: str, title: str, details: str = "",
                             escalate: bool = True) -> dict:
        if kind not in OPPORTUNITY_KINDS:
            raise ToolError("bad_kind", f"kind must be one of {sorted(OPPORTUNITY_KINDS)}")
        contact = self._contact(contact_id) if contact_id else None
        existing = self.db.query_one(
            "SELECT id FROM opportunities WHERE contact_id IS ? AND kind=? AND title=?",
            (contact["id"] if contact else None, kind, title[:200]),
        )
        if existing:
            row = self.db.query_one("SELECT * FROM opportunities WHERE id=?", (existing["id"],))
            return {"opportunity": row, "created": False}
        row = add_opportunity(self.db, kind, title, details, contact["id"] if contact else None,
                              status="escalated" if escalate else "identified")
        if contact:
            add_pending_action(self.db, contact["id"], f"opportunity:{kind}")
        if escalate:
            who = f"{contact['platform']}:@{contact['username']}" if contact else "system"
            notify(self.db, f"Opportunity: {title}", f"{kind} - {who}\n{details}"[:3900], level="opportunity")
            if contact:
                update_conversation(self.db, contact["id"], needs_human=1)
        audit(self.db, "codex", "identify_opportunity", f"{kind}: {title[:80]}", contact_id=contact["id"] if contact else None)
        return {"opportunity": row, "created": True}

    def notify_owner(self, title: str, body: str = "", level: str = "info") -> dict:
        if level not in ("info", "action", "warning", "opportunity", "error"):
            level = "info"
        return {"notification": notify(self.db, title[:200], body[:4000], level)}

    # ------------------------------------------------------------- inbound flow
    def receive_inbound(self, body: str, contact_id: int | None = None, platform: str | None = None,
                        username: str | None = None, external_id: str | None = None) -> dict:
        contact = self._contact(contact_id, platform, username)
        inbound_dedupe = f"in:{external_id}" if external_id else None
        msg, created = add_message(
            self.db, contact["id"], "in", body, status="received", dedupe_key=inbound_dedupe,
            external_id=external_id, channel="dm",
        )
        if not created:
            return {"message": msg, "created": False, "queued": False}
        now = iso()
        update_conversation(self.db, contact["id"], last_message_at=now)
        fields: dict[str, Any] = {"last_interaction_at": now, "outreach_status": "replied"}
        if contact["relationship_status"] in ("discovered", "researched", "qualified", "contacted"):
            fields["relationship_status"] = "connected"
        update_contact(self.db, contact["id"], **fields)
        conv = get_conversation(self.db, contact["id"])
        queued = False
        if conv.get("manual_takeover"):
            notify(self.db, "New reply (manual takeover active)",
                   f"{contact['platform']}:@{contact['username']}: {body[:300]}", level="action")
        else:
            enqueue_task(self.db, "process_inbound", {"message_id": msg["id"], "contact_id": contact["id"]},
                         priority=8, dedupe_key=f"inbound:{msg['id']}")
            queued = True
        log(self.db, "inbound_received", f"{contact['platform']}:@{contact['username']}", contact_id=contact["id"],
            message_id=msg["id"], queued=queued)
        return {"message": msg, "created": True, "queued": queued}

    def analyze_and_respond(self, inbound_message_id: int) -> dict:
        inbound = get_message(self.db, int(inbound_message_id))
        if inbound is None or inbound["direction"] != "in":
            raise ToolError("message_not_found", "Inbound message not found.")
        contact = self._contact(inbound["contact_id"])
        settings = get_settings(self.db)
        conv = get_conversation(self.db, contact["id"])
        profile = contact.get("profile_json") or {}
        history = [{"direction": m["direction"], "body": m["body"][:500], "at": m["created_at"]}
                   for m in list_messages(self.db, contact["id"])][-12:]
        ctx = {
            "contact": self._contact_brief(contact),
            "incoming_message": {"body": inbound["body"], "at": inbound["created_at"]},
            "conversation_summary": conv.get("summary") or "",
            "recent_history": history,
            "owner": self._owner_context(),
            "disclose_automation": bool(settings.get("disclose_automation", True)),
        }
        result = self.codex.run_json("analyze_reply", ctx, contact_id=contact["id"])
        if not result.ok:
            raise ToolError(result.error or "codex_failed", "Reply analysis could not complete.")
        data = result.data
        analysis = {
            "intent": str(data.get("intent") or "other"),
            "sentiment": str(data.get("sentiment") or "neutral"),
            "should_reply": bool(data.get("should_reply", True)),
            "opt_out": bool(data.get("opt_out", False)),
            "summary": str(data.get("summary") or ""),
            "suggested_reply": str(data.get("suggested_reply") or ""),
            "escalate": bool(data.get("escalate", False)),
            "escalation_reason": str(data.get("escalation_reason") or ""),
            "provider": result.provider, "model": result.model,
        }
        profile["last_analysis"] = analysis
        update_conversation(self.db, contact["id"], summary=str(data.get("conversation_summary") or conv.get("summary") or "")[:2000])
        update_contact(self.db, contact["id"], profile_json=profile)

        # Knowledge base
        for item in data.get("insights") or []:
            if not isinstance(item, dict):
                continue
            title, content = str(item.get("title") or "").strip(), str(item.get("content") or "").strip()
            if title and content:
                add_insight(self.db, str(item.get("category") or "industry_insight"), title, content,
                            contact_id=contact["id"], source=f"{contact['platform']}:@{contact['username']}",
                            dedupe_key=_digest("insight", contact["id"], inbound["id"], title.lower(), content.lower()[:120]))

        # Opportunities (escalate to owner)
        created_opps = []
        for item in data.get("opportunities") or []:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "other")
            title = str(item.get("title") or "").strip()
            if kind in OPPORTUNITY_KINDS and title:
                res = self.identify_opportunity(contact["id"], kind, title,
                                                str(item.get("details") or inbound["body"])[:1500], escalate=True)
                if res["created"]:
                    created_opps.append(res["opportunity"])

        if analysis["escalate"] or analysis["opt_out"]:
            update_conversation(self.db, contact["id"], needs_human=1)
        if analysis["escalate"] and not created_opps:
            notify(self.db, "Conversation needs you",
                   f"{contact['platform']}:@{contact['username']}: {analysis['escalation_reason'] or analysis['summary']}",
                   level="action")

        # Draft reply (never sent without approval unless auto_reply is on and allowed)
        draft = None
        if analysis["opt_out"]:
            update_contact(self.db, contact["id"], relationship_status="declined", outreach_status="declined")
            clear_pending_action(self.db, contact["id"], "draft_outreach")
            clear_pending_action(self.db, contact["id"], "approve_outreach")
            self.db.execute(
                "UPDATE messages SET status='cancelled', approval_status='rejected' "
                "WHERE contact_id=? AND direction='out' AND status IN ('draft','queued')", (contact["id"],))
            notify(self.db, "Contact opted out",
                   f"{contact['platform']}:@{contact['username']} asked not to be contacted. All drafts cancelled.",
                   level="warning")
        elif analysis["should_reply"] and analysis["suggested_reply"].strip():
            body = analysis["suggested_reply"].strip()[:1000]
            dedupe = _digest("reply", contact["id"], inbound["id"])
            draft, created = add_message(
                self.db, contact["id"], "out", body, status="draft", approval_status="pending",
                dedupe_key=dedupe, generated_by=f"{result.provider}:{result.model}", in_reply_to=inbound["id"],
            )
            if created:
                add_pending_action(self.db, contact["id"], "approve_message")
                auto = bool(settings.get("auto_reply")) and not bool(settings.get("require_owner_approval", True))
                adapter = self.platforms.adapter(contact["platform"])
                if auto and adapter.capabilities().automated_replies:
                    set_message_status(self.db, draft["id"], approval_status="approved", status="queued")
                    enqueue_task(self.db, "send_message", {"message_id": draft["id"]}, priority=7,
                                 dedupe_key=f"send:{draft['id']}")
                else:
                    notify(self.db, "Reply draft needs approval",
                           f"{contact['platform']}:@{contact['username']}: {analysis['summary'][:200]}", level="action")
        audit(self.db, "codex", "process_inbound", f"intent={analysis['intent']} reply={'yes' if draft else 'no'}",
              contact_id=contact["id"], provider=result.provider, model=result.model)
        return {"analysis": analysis, "draft": get_message(self.db, draft["id"]) if draft else None,
                "opportunities_created": len(created_opps)}

    def process_followup(self, contact_id: int) -> dict:
        contact = self._contact(contact_id)
        settings = get_settings(self.db)
        if contact["outreach_status"] == "declined":
            raise ToolError("contact_declined", "Contact declined contact.")
        if contact["followup_count"] >= int(settings.get("max_followups", 3)):
            audit(self.db, "system", "followup_skipped", "max follow-ups reached", contact_id=contact_id)
            return {"skipped": "max_followups"}
        last = contact.get("last_interaction_at")
        if last and contact["outreach_status"] not in ("contacted", "pending_approval"):
            # They replied; no automatic follow-up.
            update_contact(self.db, contact_id, next_followup_at=None)
            clear_pending_action(self.db, contact_id, "follow_up")
            return {"skipped": "replied"}
        conv = get_conversation(self.db, contact_id)
        ctx = {"contact": self._contact_brief(contact), "followup_count": contact["followup_count"],
               "conversation_summary": conv.get("summary") or "", "owner": self._owner_context()}
        result = self.codex.run_json("followup", ctx, contact_id=contact_id)
        if not result.ok:
            raise ToolError(result.error or "codex_failed", "Follow-up drafting failed.")
        body = str(result.data.get("message") or "").strip()[:500]
        if not body:
            raise ToolError("empty_draft", "Empty follow-up.")
        dedupe = _digest("followup", contact_id, contact["followup_count"])
        msg, created = add_message(self.db, contact_id, "out", body, status="draft", approval_status="pending",
                                   dedupe_key=dedupe, generated_by=f"{result.provider}:{result.model}")
        if created:
            update_contact(self.db, contact_id, next_followup_at=None,
                           followup_count=int(contact["followup_count"]) + 1)
            clear_pending_action(self.db, contact_id, "follow_up")
            add_pending_action(self.db, contact_id, "approve_message")
            notify(self.db, "Follow-up needs approval",
                   f"{contact['platform']}:@{contact['username']} - follow-up draft ready.", level="action")
        return {"message": get_message(self.db, msg["id"]) if msg else None, "created": created}


# Tool registry used by the CLI and the HTTP API.
TOOL_NAMES = [
    "search_creators", "research_profile", "qualify_prospect", "get_contact", "get_conversation",
    "draft_outreach", "queue_message", "send_authorized_reply", "schedule_followup", "update_contact",
    "save_industry_insight", "identify_opportunity", "notify_owner",
    # Supporting entry points for inbound events
    "receive_inbound", "analyze_and_respond", "process_followup",
]


def call_tool(tools: CodexTools, name: str, args: dict | None = None) -> dict:
    """Dispatch a tool by name. Always returns a JSON-serializable dict."""
    args = args or {}
    if name not in TOOL_NAMES:
        return {"ok": False, "error": "unknown_tool", "message": f"Tool '{name}' does not exist."}
    try:
        result = getattr(tools, name)(**args)
        return {"ok": True, "result": result}
    except ToolError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}
    except TypeError as exc:
        return {"ok": False, "error": "bad_arguments", "message": str(exc)[:300]}
    except PlatformError as exc:
        return {"ok": False, "error": "platform_error", "message": str(exc)[:300]}
