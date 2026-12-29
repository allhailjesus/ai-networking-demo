# Phase status

Last updated: 2026-12-29.

## Completed and verified in this workspace

| Phase | Result | Evidence |
| --- | --- | --- |
| 1. Feasibility research | Done. Findings and sources in `docs/FEASIBILITY.md`. | Web research (Codex auth, OpenAI model catalog, Meta, TikTok, free hosts). |
| 2. Architecture and repository | Done. `app/`, `tests/`, `deploy/`, `docs/`, `AGENTS.md`. | Package imports, tests run. |
| 3. Backend, database, scheduler | Done. SQLite schema, durable task queue, retries, crash recovery, operating hours, daily backups, health checks. | `tests/test_tasks.py`, `tests/test_security_persistence.py`. |
| 4. Platform integration modules | Done for mock and official-API shapes. Instagram Business Discovery + Messaging; TikTok Business Messaging; capability flags; gated browser helper. | `tests/test_pipeline.py::test_platform_without_discovery_api_reports_unsupported`; code review. |
| 5. Codex integration layer | Done. 13 tools, CLI (`python -m app.codex.cli`), HTTP API, provider selection, token budgets, per-call usage records. | `tests/test_codex_budget.py`, `tests/test_dashboard.py::test_codex_api_tools`. |
| 6. Mobile dashboard | Done. Overview, Prospects, Conversations, Opportunities, Knowledge Base, Settings; login; approve/edit/reject/send; manual takeover; emergency stop. | `tests/test_dashboard.py`; live server returned 200 for every page. |
| 7. Security and testing | Done. 59 tests pass (three consecutive runs). Encrypted credentials, scrypt passwords, signed cookies, audit log, token-guarded API. | `pytest -q` → 59 passed. |
| 8. Cloud deployment preparation | Done. `deploy/install.sh`, systemd unit, Dockerfile, Oracle/GCP guide. | Files present; not run against a real cloud VM. |
| 9. Supervised live validation | **Not started.** Needs the owner's VM and accounts. | Simulated data only so far. |
| 10. Operational handover | Done for instructions. `AGENTS.md` is complete. | — |

## Verified by running the app

- `python -m app.manage seed-demo` created 10 simulated contacts.
- The server started with the scheduler running jobs `tick`, `health`,
  `backup`; 28 tasks completed; 1 discovery task deferred outside operating
  hours; every dashboard page answered 200 after login.
- `/api/status` with the bearer token shows provider, model, budgets and
  scheduler state; without it, 401.

## Remaining blockers (need the owner)

1. **A server you control.** Free VM signup needs a card for identity and a
   phone-verifiable login. I cannot create that account.
2. **Codex sign-in on the server.** One-time `codex login --device-auth`
   opened on the phone. Until then the provider resolves to the simulator.
   Confirmation that `gpt-6.1-terra` is allowed on your plan is also unverified.
3. **Codex CLI install** (Node.js) on the VM.
4. **HTTPS tunnel** (Cloudflare Tunnel or Tailscale) and `NETWORK_COOKIE_SECURE=1`.
5. **Real Instagram professional account + Meta app token** for live
   Instagram. Keyword discovery is not available from Meta; seeds only.
6. **TikTok Business Messaging access** for live TikTok. Discovery and profile
   lookup stay manual on TikTok.
7. **Webhook signature verification** for live inbound events (currently 501).

## Decisions made without asking (changeable in Settings)

- SQLite + custom durable queue instead of an external database/broker.
- Server-rendered dashboard with no JS build step.
- Token-based budgets because model prices were not verified.
- Default provider `auto`, default model `gpt-6.1-terra`, approval required,
  auto-send off, platform mode `mock`, browser helper off, daily outreach limit
  15, qualify threshold 60.
- Primary free host: Oracle Cloud Always Free (Ampere A1). Fallback: GCP
  e2-micro. Both require a card for signup; no charge inside Always Free.

## What was NOT verified

- No live call to Instagram, TikTok or OpenAI was made. No real message was
  sent anywhere.
- The Codex CLI path is unit-tested for failure when the binary is missing; the
  successful CLI call path was not exercised because Codex is not installed
  here.
- `deploy/install.sh` was not run on a fresh Ubuntu VM.
- The dashboard was checked over HTTP and by tests, not viewed on a phone.
