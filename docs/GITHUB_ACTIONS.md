# No-card option: simulator on GitHub Actions

This runs the system on GitHub's free schedule, with **no server and no card**.
It is a demonstration of the machine (scheduler, task queue, approval gate,
qualification, drafting, reply analysis, knowledge base) using the built-in
simulator only.

**It cannot run the live Codex subscription.** GitHub runners are fresh, shared
machines; saving your ChatGPT/Codex sign-in there breaks the Codex terms. For
live Codex and real platforms, use a small always-on VM (see
[DEPLOYMENT.md](DEPLOYMENT.md)).

## How it works

Workflow: [`.github/workflows/simulator.yml`](../.github/workflows/simulator.yml)

1. Every 30 minutes (and on a manual "Run workflow" click), GitHub starts a job.
2. The job checks out the repository, which includes the saved state database
   `state/network.db` from the previous run.
3. `python -m app.manage demo-tick` runs:
   - first run only: seed simulated contacts, research, qualify, draft;
   - approve and "send" **one** oldest draft on the simulated platform (the demo
     stands in for the owner here);
   - run due engine tasks;
   - maybe inject one simulated reply and analyse it (draft reply, lesson,
     opportunity).
4. `python -m app.manage snapshot --out site` renders read-only mobile pages
   (Overview, Prospects, Conversations, Opportunities, Knowledge Base).
5. The job commits the new `state/network.db` back to the repository
   (`chore: simulator state [skip ci]`) and deploys `site/` to GitHub Pages.

Look at it on your phone: `https://<your-github-username>.github.io/<repo>/`.

## Costs and limits (GitHub Free, checked December 2026)

- Public repository: Actions minutes are free. Pages is free for public repos
  (Pages on a private repo needs a paid plan).
- Shortest schedule interval is 5 minutes; this workflow uses 30 minutes. Runs
  can start late and some can be dropped under load.
- Scheduled workflows on public repositories stop after 60 days without
  repository activity. This workflow commits the state each run, so it stays
  active.
- A public repository makes the state database public. That is fine here because
  every contact, message and score is fake, there are no credentials, and
  nothing real is sent. **Never put real conversations in a public repo.**

## What is simulated (and what is real)

| Part | In this demo |
| --- | --- |
| Scheduler, queue, retries, dedupe, approval gate, budgets | Real code, same as production |
| Codex reasoning | Simulator (`mock`): deterministic keyword rules |
| Instagram / TikTok | Simulated people and messages (`mock`) |
| Owner approvals | A demo bot approves the oldest draft each tick |
| Dashboard | Read-only snapshot pages on GitHub Pages |

## Optional: run the live dashboard locally against the saved state

If you have any machine with Python (or a free GitHub Codespace), you can open
the full interactive dashboard on the same database:

```bash
git clone https://github.com/<you>/<repo>.git
cd <repo>
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
mkdir -p data && cp state/network.db data/network.db
NETWORK_DATA_DIR=./data NETWORK_CODEX_PROVIDER=mock NETWORK_PLATFORM_MODE=mock \
  .venv/bin/uvicorn app.web.main:app --host 0.0.0.0 --port 8000
python -m app.manage create-admin --username owner --password '<long password>'
```

Approve, edit, simulate replies, change settings. If you want the changes to
continue on GitHub, commit `data/network.db` to `state/network.db`.

## Going from this demo to live Codex

The application code is the same. What changes is where it runs and which
provider it uses:

1. Move it to an always-on machine you control (free VM).
2. Install the Codex CLI there and sign in with the device link.
3. Set provider `codex_cli` (or `auto`) and the model `gpt-6.1-terra` in
   Settings.
4. Keep platform mode `mock` until real Instagram/TikTok access is ready.
5. Keep the state database private and encrypted-at-rest.

See [DEPLOYMENT.md](DEPLOYMENT.md) for those steps.
