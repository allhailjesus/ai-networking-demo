"""Deterministic simulator for the reasoning layer. Used in tests and demo mode.

It applies simple keyword rules so the whole pipeline can run without any API
or subscription. Its output is always labelled provider="mock".
"""

from __future__ import annotations

import re

from app.codex.prompts import IDENTITY_RULES


def _pick(text: str, options: list[str], default: str = "unknown") -> str:
    low = text.lower()
    for needle, label in zip(options[::2], options[1::2]):
        if needle in low:
            return label
    return default


HIGH_VALUE = [
    "high ticket", "high-ticket", "closer", "closing", "appointment setter", "setter", "sdr", "bdr",
    "account executive", "tech sales", "saas", "sales manager", "recruiter", "hiring", "founder",
    "entrepreneur", "offer owner", "agency owner", "sales coach", "remote sales",
]
LOW_VALUE = ["gym", "fitness", "recipe", "food", "restaurant", "travel", "fashion", "makeup", "meme"]


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def respond(task: str, context: dict) -> dict:
    if task == "research_profile":
        return _research(context)
    if task == "qualify_prospect":
        return _qualify(context)
    if task == "draft_outreach":
        return _draft(context)
    if task == "followup":
        return _followup(context)
    if task == "analyze_reply":
        return _analyze(context)
    return {"error": "unknown_task"}


def _research(ctx: dict) -> dict:
    c = ctx.get("contact", {})
    bio = (c.get("bio") or "").strip()
    role = c.get("role") or _pick(bio, ["closer", "Closer", "setter", "Appointment Setter", "sdr", "SDR",
                                         "bdr", "BDR", "account executive", "Account Executive",
                                         "recruiter", "Recruiter", "founder", "Founder",
                                         "sales manager", "Sales Manager", "entrepreneur", "Entrepreneur"])
    company = c.get("company") or "unknown"
    sents = _sentences(bio)
    years = re.search(r"(\d+)\s*(?:\+)?\s*yrs?", bio.lower())
    seniority = "experienced" if years else ("senior" if "manager" in (role or "").lower() or "enterprise" in bio.lower() else "unknown")
    entry = "unknown"
    for s in sents:
        if re.search(r"\b(started|began|former|ex |previously|from|turned|transition)\b", s.lower()):
            entry = s
            break
    skills = []
    low = bio.lower()
    for kw, label in [("cold call", "cold calling"), ("closing", "closing"), ("outbound", "outbound"),
                      ("interview", "interviewing"), ("objection", "objection handling"),
                      ("recruit", "recruiting"), ("mentor", "mentoring"), ("script", "scripting")]:
        if kw in low:
            skills.append(label)
    missing = []
    if entry == "unknown":
        missing.append("how they entered sales")
    if "unknown" == company:
        missing.append("current company/team")
    missing.append("whether they are open to mentoring or know who is hiring")
    return {
        "summary": " ".join(sents[:2]) if sents else "No public bio text available.",
        "role": role,
        "company": company,
        "seniority": seniority,
        "skills": skills,
        "entry_path_hint": entry,
        "relevance_notes": "Profile mentions sales or recruiting keywords." if any(k in low for k in HIGH_VALUE) else "No clear sales keywords in bio.",
        "facts_missing": missing,
    }


def _qualify(ctx: dict) -> dict:
    c = ctx.get("contact", {})
    research = ctx.get("research") or {}
    hay = " ".join([c.get("bio") or "", c.get("role") or "", c.get("company") or "",
                    research.get("summary") or "", " ".join(research.get("skills") or [])]).lower()
    groups = [
        ("high_ticket_closer", ["high ticket", "high-ticket", "closer", "closing"]),
        ("appointment_setter", ["setter", "appointment"]),
        ("tech_sales", ["sdr", "bdr", "account executive", "tech sales", "saas", "enterprise"]),
        ("sales_manager", ["sales manager", "manager", "train"]),
        ("recruiter", ["recruit", "hiring", "talent"]),
        ("entrepreneur_offer_owner", ["founder", "entrepreneur", "agency owner", "offer owner"]),
    ]
    score, matched, reasons = 15, [], []
    for group, kws in groups:
        hits = [k for k in kws if k in hay]
        if hits:
            matched.append(group)
            score += 22
            reasons.append(f"Matches {group.replace('_', ' ')} ({', '.join(hits[:2])})")
    if any(k in hay for k in LOW_VALUE) and not matched:
        score = max(0, score - 20)
        reasons.append("Lifestyle or unrelated account; not a sales networking target")
    if not reasons:
        reasons.append("No clear sales, recruiting or entrepreneurship signal")
    if research.get("entry_path_hint") and research.get("entry_path_hint") != "unknown":
        score += 5
        reasons.append("Public bio describes how they entered the field")
    score = max(0, min(100, score))
    return {
        "score": score,
        "relevant": score >= 45,
        "reasons": reasons[:5],
        "target_group": matched[0] if matched else "other",
        "outreach_angle": f"Ask how they moved into {matched[0].replace('_', ' ')} and what helped most early on."
        if matched else "Skip unless the owner has a specific reason to connect.",
        "suggested_questions": [
            "How did you get your first role in this space?",
            "What skill mattered most in your first months?",
            "If you started again today, what would you do differently?",
        ],
    }


def _draft(ctx: dict) -> dict:
    c = ctx.get("contact", {})
    q = ctx.get("qualification") or {}
    research = ctx.get("research") or {}
    owner = ctx.get("owner", {})
    name = (c.get("display_name") or c.get("username") or "there").split()[0]
    role = (research.get("role") or q.get("target_group", "sales").replace("_", " ")).lower()
    specific = (research.get("entry_path_hint") if research.get("entry_path_hint") not in (None, "", "unknown") else None)
    first = f"Hi {name}, I came across your profile"
    if specific and len(specific) < 140:
        first += f" and saw that you {specific[0].lower() + specific[1:].rstrip('.')}"
    else:
        first += f" and noticed you work as a {role}"
    owner_name = (owner.get("owner_name") or "").strip()
    owner_bg = (owner.get("owner_background") or "").strip()
    sign = ""
    if owner_name:
        sign = f" I'm {owner_name}" + (f", {owner_bg}" if owner_bg else "") + "."
    body = (
        f"{first.rstrip('.')}.{sign} I'm learning how people build careers in {('high-ticket ' if 'high' in role or 'clos' in role or 'sett' in role else '')}sales, "
        f"and your path stood out. What helped you most when you were starting out?"
    )
    if ctx.get("disclose_automation"):
        body += " (A personal assistant helps me prepare messages.)"
    body = body[:600]
    asked = re.findall(r"[^.?!]*\?", body)
    return {"message": body, "rationale": "References the person's stated role or entry story and asks one open question.", "questions_asked": asked}


def _followup(ctx: dict) -> dict:
    c = ctx.get("contact", {})
    name = (c.get("display_name") or c.get("username") or "there").split()[0]
    count = int(ctx.get("followup_count") or 0)
    if count == 0:
        body = f"Hi {name}, no pressure at all. One thing I keep hearing is that the first sales role is the hardest to get. Was that true for you?"
    else:
        body = f"Hi {name}, last note from me. If you ever have five minutes to share how you got started, I'd really value it. Either way, thanks for the content you share."
    return {"message": body[:300], "rationale": "Short, low-pressure bump with one question."}


def _analyze(ctx: dict) -> dict:
    msg = (ctx.get("incoming_message") or {}).get("body", "")
    low = msg.lower()
    opt_out = any(k in low for k in ["not interested", "stop message", "unsubscribe", "leave me alone", "don't message", "do not message", "no thanks", "no thank you"])
    wants_call = any(k in low for k in ["call", "chat", "zoom", "meet", "phone", "hop on"])
    hiring = (
        any(k in low for k in ["hiring", "job opening", "open role", "open position", "join my team",
                               "interview", "referral", "i can refer", "we're looking for a", "we are looking for a"])
        or "looking for a role" in low
    )
    mentor = any(k in low for k in ["mentor", "mentorship", "coach you", "guide you"])
    if opt_out:
        intent = "refusal"
    elif mentor:
        intent = "mentor_offer"
    elif hiring:
        intent = "hiring"
    elif wants_call:
        intent = "call_request"
    elif "?" in msg:
        intent = "question"
    elif any(k in low for k in ["i started", "i began", "when i", "my first", "i got into", "i got my"]):
        intent = "sharing_experience"
    elif any(k in low for k in ["not now", "later", "busy"]):
        intent = "not_now"
    else:
        intent = "other"

    insights, opportunities = [], []
    for s in _sentences(msg):
        sl = s.lower()
        if any(k in sl for k in ["i started", "i began", "first role", "i got into", "i got my first", "before that", "i was a", "former"]):
            insights.append({"category": "entry_story", "title": "How they entered sales", "content": s})
        elif any(k in sl for k in ["hiring", "we're looking", "we are looking", "opening", "join my team"]):
            insights.append({"category": "hiring_info", "title": "Hiring signal", "content": s})
        elif any(k in sl for k in ["skill", "helped me", "most important", "learn", "advice", "would do"]):
            insights.append({"category": "career_advice", "title": "Career advice", "content": s})
    if hiring:
        opportunities.append({"kind": "employment" if "interview" in low or "job" in low or "role" in low else "referral",
                              "title": "Possible opportunity mentioned in reply", "details": msg[:600]})
    if mentor:
        opportunities.append({"kind": "mentorship", "title": "Mentorship offered or implied", "details": msg[:600]})
    if wants_call and not opt_out:
        opportunities.append({"kind": "call", "title": "Contact wants to talk on a call", "details": msg[:600]})

    escalate = bool(opportunities) or opt_out is False and any(k in low for k in ["interview", "negotiat", "offer"])
    if opt_out:
        suggested, should_reply = "", False
    elif escalate and intent in ("call_request", "hiring", "mentor_offer"):
        suggested = "Thanks for offering to talk. I'd like that. I'll confirm a time that works for both of us shortly."
        should_reply = True
    elif intent == "question":
        suggested = "Thanks for asking. I'm still learning the space, so I don't want to guess. How did it work for you?"
        should_reply = True
    elif intent == "sharing_experience":
        suggested = "That's really helpful, thank you. What would you do differently if you started again today?"
        should_reply = True
    else:
        suggested = "Thanks for getting back to me. How did you get your first role in sales?"
        should_reply = True

    summary_bits = [f"Intent: {intent}."]
    previous = ctx.get("previous_summary") or ctx.get("conversation_summary")
    if previous:
        summary_bits.append("Earlier: " + str(previous)[:300])
    summary_bits.append("Latest: " + msg[:300])
    return {
        "intent": intent,
        "sentiment": "negative" if opt_out else ("positive" if intent in ("interested", "sharing_experience", "mentor_offer", "hiring", "call_request") else "neutral"),
        "summary": (f"They said: {msg[:200]}" if msg else "Empty message"),
        "should_reply": should_reply,
        "opt_out": opt_out,
        "suggested_reply": suggested,
        "insights": insights,
        "opportunities": opportunities,
        "escalate": escalate,
        "escalation_reason": "; ".join(o["title"] for o in opportunities) if opportunities else "",
        "conversation_summary": " ".join(summary_bits)[:800],
    }


__all__ = ["respond", "IDENTITY_RULES"]
