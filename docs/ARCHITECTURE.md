# Architecture and key decisions

## Shape

```
 Android phone ──HTTPS──▶ FastAPI dashboard (owner login, approvals, settings)
                              │
                              ├── SQLite (WAL)  data/network.db  + daily backups
                              │
                              ├── Scheduler (APScheduler) ── tick every 20 s
                              │      └── Engine: claim task → handler → done/retry
                              │             tasks: discover, research, qualify,
                              │             draft, process_inbound, followup, send,
                              │             backup
                              ├── Codex tools (13 tools) ◀── Codex CLI on server
                              │      (python -m app.codex.cli ...) or /api/codex/*
                              ├── Intelligence client: codex_cli | openai_api | mock
                              └── Platform adapters: Instagram, TikTok (official APIs
                                     or mock), gated browser helper
```

## Decisions

**SQLite over a hosted database.** One owner, low write volume, zero cost,
one file to back up. WAL mode plus a single guarded connection. Backups use
SQLite's online backup API, so copies are consistent while the app runs.

**Own durable queue instead of APScheduler's job store.** APScheduler only
wakes the engine (`tick`, `health`, `backup`). Every piece of work is a row in
`tasks` with status, priority, attempts, `run_after`, and a unique
`dedupe_key`. At startup, tasks left `running` by a crash go back to `pending`.
Retries use exponential backoff and stop at `max_attempts`. This makes crash
recovery simple and testable.

**Approval gate in the database, not in prompts.** Any outbound message must
have `approval_status = 'approved'` before `send_authorized_reply` will call a
platform. Codex can only create drafts. Sending is refused while
`emergency_stop` is on, when the contact declined, or above the daily outreach
limit. Auto-send exists but requires the owner to switch off
`require_owner_approval` first.

**Deterministic code first, AI only where needed.** Search, storage, dedupe,
scheduling, limits, sending and knowledge bookkeeping are plain Python. The
intelligence layer is called for exactly five tasks: research summary,
qualification, outreach draft, follow-up draft, reply analysis. No AI session
stays open between calls.

**Provider and model are explicit.** Provider `codex_cli` uses the owner's
ChatGPT sign-in (no API cost). `openai_api` is paid and off unless the owner
sets a key. `mock` is a deterministic simulator. `auto` order:
`codex_cli → openai_api → mock`. An unavailable chosen provider fails with an
error; it never silently switches. Every call writes provider, model, token
estimate and success flag to `usage_records`; daily and monthly token budgets
block calls before they happen. Cost estimates use an optional price table.

**Token budgets instead of unknown prices.** Prices for `gpt-6.1-terra` were
not verified, so budgets are counted in tokens (reliable) and cost is computed
only if the owner enters a price table in Settings.

**Platform access matches official capability.** Each adapter reports a
capability map shown on the Overview page. Unsupported actions raise
`ActionNotSupported` and are logged, not hidden. Live credentials entered in
Settings are encrypted (Fernet, key derived from the server secret) and never
returned to the browser or written to logs.

**Operating hours.** Discovery, outreach drafts, follow-ups and sending are
deferred to the next window. Inbound reply analysis always runs, so the owner
sees replies in the morning without delay.

**Mobile dashboard is server-rendered Jinja with one small CSS file.** No
build step, no JavaScript framework. Works on slow connections and old
browsers.

## Data model

- `contacts` — profile data, background, qualification score/summary,
  relationship status, outreach status, last interaction, pending actions,
  next follow-up, follow-up count.
- `conversations` — one per contact: running summary, manual takeover flag,
  needs-human flag, external conversation id, last message time.
- `messages` — direction, body, status, approval status, dedupe key, generator,
  reply link, timestamps.
- `tasks` — durable queue (see above).
- `opportunities` — kind (employment, referral, introduction, mentorship,
  call, other), status, details.
- `insights` — knowledge base with categories `entry_story`, `career_advice`,
  `recommended_skill`, `hiring_info`, `career_path`, `industry_insight`.
- `usage_records` — every intelligence call.
- `logs` — execution, health and audit entries (`source = audit:<actor>`).
- `notifications` — owner alerts.
- `platform_accounts` — encrypted credentials and connection state.
- `users` — dashboard login (scrypt hashes).
- `settings` — JSON key/value for everything on the Settings page.

## Status vocabulary

Relationships: `discovered → researched → qualified | not_qualified →
contacted → connected → mentor`, plus `declined`, `dormant`.
Outreach: `none → pending_approval → queued → contacted → replied`, plus
`declined`.
Messages: `draft → queued → sent | failed | rejected | cancelled`.
Approval: `not_required | pending | approved | rejected`.
Tasks: `pending → running → done | failed | cancelled`.

## Threat model notes

- Dashboard: signed HTTP-only cookie (14 days), SameSite=Lax, login rate
  limited only by logging. Put HTTPS in front (tunnel or reverse proxy) and set
  `NETWORK_COOKIE_SECURE=1`.
- Codex API: bearer token compared in constant time. Read `data/api_token.txt`
  on the server or the Settings page. Rotate with `NETWORK_API_TOKEN`.
- Secrets: `.env`, `data/`, `*.db` are git-ignored. The runner logs never
  include credentials.
- Live webhook signature verification is **not** implemented; `/api/inbound`
  returns 501 in live mode until you add platform signature checks. In mock
  mode it accepts events for testing.
