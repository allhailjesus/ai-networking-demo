# AI Networking Infrastructure

A persistent, cloud-based networking system that helps the owner build real
relationships with high-ticket sales professionals, setters, closers, tech
sales people (SDR/BDR/AE), sales managers, recruiters and high-ticket offer
owners.

Plain software runs the machine (scheduling, storage, limits, approvals,
sending). **Codex** is the operational intelligence (research, qualification,
message drafting, reply understanding, knowledge capture, opportunity
spotting). See [AGENTS.md](AGENTS.md) for its full operating instructions.

No paid subscriptions or APIs are required. The default intelligence provider
uses the owner's existing ChatGPT/Codex sign-in through the Codex CLI on a
server the owner controls. Every feature works offline with a built-in
simulator (`mock`) for testing.

## What it does

- Discovers prospects (simulated; live discovery is limited by official APIs)
  and researches public profile data.
- Qualifies each person 0–100 against the owner's goals and filters noise.
- Writes short, personalised opening messages from real profile facts. Never
  invents the owner's background.
- Reads incoming replies, keeps conversation context, drafts answers, saves
  lessons to a knowledge base, and escalates opportunities (hiring, referrals,
  mentorship, calls, interviews).
- Requires owner approval before any message is sent. Blocks opted-out
  contacts, respects daily limits, operating hours, token budgets and an
  emergency stop.
- Runs on a schedule, recovers interrupted tasks after a crash, retries with
  backoff, prevents duplicates, and backs up the database daily.
- Gives the owner a mobile dashboard: Overview, Prospects, Conversations,
  Opportunities, Knowledge Base, Settings.

## Quick start (local or on a server)

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m app.manage create-admin --username owner --password '<long password>'
.venv/bin/python -m app.manage seed-demo        # optional simulated data (mock mode)
.venv/bin/uvicorn app.web.main:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000`, sign in, and review Settings. The scheduler
starts with the server (tick every 20 s, health log every 5 min, daily backup
at 03:30 UTC). Environment variables are listed in [.env.example](.env.example).

## Operate it with Codex

Codex can call the 13 scoped tools on the server:

```bash
.venv/bin/python -m app.codex.cli list
.venv/bin/python -m app.codex.cli status
.venv/bin/python -m app.codex.cli search_creators '{"platform":"instagram","query":"high ticket closer","limit":5}'
.venv/bin/python -m app.codex.cli get_contact '{"contact_id": 1}'
```

Or over HTTP with the bearer token from Settings (or `data/api_token.txt`):

```bash
curl -H "Authorization: Bearer $NETWORK_API_TOKEN" http://127.0.0.1:8000/api/codex/tools
curl -X POST -H "Authorization: Bearer $NETWORK_API_TOKEN" -H "Content-Type: application/json" \
     -d '{"contact_id": 1}' http://127.0.0.1:8000/api/codex/tool/qualify_prospect
```

Tools: `search_creators`, `research_profile`, `qualify_prospect`,
`get_contact`, `get_conversation`, `draft_outreach`, `queue_message`,
`send_authorized_reply`, `schedule_followup`, `update_contact`,
`save_industry_insight`, `identify_opportunity`, `notify_owner` (plus
`receive_inbound`, `analyze_and_respond`, `process_followup` for inbound events).
The dashboard and Codex use the same rules: Codex can draft and queue;
only an owner-approved message can be sent.

## Repository layout

```
app/
  config.py, db.py, security.py, store.py   settings, schema, crypto, data helpers
  manage.py                                 admin CLI (create-admin, seed-demo, run-once, backup)
  codex/                                    client (providers + budgets), tools, prompts, CLI
  platforms/                                base, instagram, tiktok, mock (+ catalog), browser helper
  services/                                 engine (task handlers) and scheduler
  web/                                      FastAPI app, templates, CSS
tests/                                      59 pytest tests, simulated data only
deploy/                                     install.sh, systemd unit, Dockerfile, backup.sh
docs/                                       FEASIBILITY, ARCHITECTURE, DEPLOYMENT, PROJECT_STATUS
AGENTS.md                                   Codex operating instructions
```

## Intelligence providers

| Provider | Cost | When used |
| --- | --- | --- |
| `codex_cli` | Existing ChatGPT/Codex plan | Chosen provider, or `auto` when the Codex CLI is installed and signed in on the server |
| `openai_api` | Paid per token (needs `OPENAI_API_KEY`) | Only if the owner sets the key |
| `mock` | Free | Simulator for tests and demos; chooses `auto` when nothing else is available |

`auto` order: `codex_cli → openai_api → mock`. An explicitly chosen provider
that is unavailable makes the call fail with a recorded error; it is never
swapped silently. Default model: `gpt-6.1-terra` (configurable in Settings).
Daily/monthly token budgets block calls before they run.

## Platform reality check (important)

Official APIs do **not** allow cold DMs or keyword creator search on personal
accounts:

- **Instagram:** profile research by exact username (Business Discovery,
  Business/Creator accounts only); replies inside user-initiated conversations
  (Messaging API). No keyword search, no cold outreach.
- **TikTok:** no creator search or public profile API for personal accounts.
  Business Messaging (Verified Business / Advanced Access) can reply to
  inbound DMs after approval.
- Automated browser access and messaging violate both platforms' terms. The
  browser helper is off by default, never signs in, never sends, and stops at
  login walls or CAPTCHAs.

So in practice: use the system to find and qualify people (seeds/manual adds
in live mode, simulation in mock mode), get personalised drafts approved on the
phone, send them yourself in the app where the API does not allow it, and use
official in-window replies where it does. Details and sources:
[docs/FEASIBILITY.md](docs/FEASIBILITY.md).

## Testing

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

Tests cover discovery, qualification, outreach generation, incoming replies,
conversation continuity, scheduling, retries, crash recovery, duplicate
prevention, operating hours, budgets, emergency stop, secret handling,
persistence, backups, the pipeline, and every dashboard page/API route. No
real messages are sent in development.

## Deployment

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for the phone-only guide:
Oracle Cloud Always Free VM (primary), GCP e2-micro (fallback), install script,
systemd, HTTPS tunnel, Codex device login, and going live. Current status and
blockers: [docs/PROJECT_STATUS.md](docs/PROJECT_STATUS.md).

No card? [docs/GITHUB_ACTIONS.md](docs/GITHUB_ACTIONS.md) describes a free
github-only simulator demo (GitHub Actions timer + read-only Pages dashboard).
It runs the real machine with the simulator, not the live Codex subscription.
