# Deployment guide (phone only)

Target: an always-on free VM you control. The phone is only for setup, login
and approvals. Nothing here needs a laptop.

## 0. What you need

1. A GitHub account (source control, private repository recommended).
2. A free Oracle Cloud account (primary) or Google Cloud account (fallback).
   Both ask for a card for identity checks; usage inside Always Free costs $0.
   Do not upgrade to a paid plan.
3. A terminal on the server: Oracle and Google both offer a browser-based
   Cloud Shell / serial console that works from a phone browser. A free SSH
   client app on Android (for example Termius) also works.

## 1. Verify the free VM limits first

- Oracle: create an **Always Free** Ampere A1 instance (up to 2 OCPU / 12 GB).
  Choose Ubuntu 22.04 or 24.04. Add your SSH key. Note the public IP.
  The always-free page is authoritative for current limits.
- Google Cloud fallback: one **e2-micro** instance in an Always Free region
  with a 30 GB standard boot disk and Ubuntu. 1 GB RAM is enough because the
  browser helper is off.

Set the instance's boot volume to keep the disk (default). Do not enable any
paid add-on.

## 2. Put the code on the server

From your GitHub repository (push the local repository first, see README):

```bash
git clone https://github.com/<you>/<repo>.git networking
cd networking
```

No GitHub yet? Create a private repository on github.com from the phone
browser, then from the project folder on any machine you use: `git remote add
origin ... && git push -u origin HEAD`. The server can also receive the code by
`scp` from another machine if you have one.

## 3. Install with the script (Ubuntu/Debian)

```bash
sudo bash deploy/install.sh
```

The script:
- installs `python3-venv`, `sqlite3`, `curl`;
- creates a virtual environment and installs `requirements.txt` (no Playwright
  browser by default);
- creates `.env` with a random `NETWORK_SECRET_KEY` (mode 600);
- installs and starts the systemd service `ai-networking` that restarts on
  boot and after crashes;
- prints the next steps.

The script also installs Node.js 22 and the Codex CLI, and records
`CODEX_HOME=/opt/ai-networking/codex_home` in `.env`.

Then create your dashboard login:

```bash
sudo -u anet /opt/ai-networking/.venv/bin/python -m app.manage create-admin --username owner --password '<long password>'
```

Edit `.env` and set `NETWORK_PUBLIC_URL` to the HTTPS address from step 4, then
`sudo systemctl restart ai-networking`.

## 4. Give the phone an HTTPS address

Pick one free tunnel (verify its current free terms when you sign up):

- **Cloudflare Tunnel:** install `cloudflared` on the server, `cloudflared
  tunnel login` (open the printed link in the phone browser), create a tunnel,
  route a hostname to `http://localhost:8000`. No ports are opened on the VM.
- **Tailscale:** install Tailscale on the server and the phone. The phone
  reaches `http://<server-tailscale-ip>:8000` over the private network. Use
  HTTPS certificates from Tailscale for a secure cookie.

Set `NETWORK_COOKIE_SECURE=1` in `.env` once you use HTTPS, and restart.

## 5. Connect your Codex subscription (no API cost)

The install script already installed Node.js 22 and the Codex CLI. Now sign in.
This uses the existing subscription; it does not use an API key.

```bash
sudo bash /opt/ai-networking/deploy/codex-login.sh
```

The script prints a web link and a code. Open the link on the phone, enter the
code, approve. The login is stored in `/opt/ai-networking/codex_home/auth.json`
(owned by the service user, mode 600, git-ignored). `.env` already points the
service at that folder with `CODEX_HOME`.

Check that the model works with your plan:

```bash
sudo bash /opt/ai-networking/deploy/codex-test.sh            # default gpt-6.1-terra
sudo bash /opt/ai-networking/deploy/codex-test.sh gpt-6.3-astra   # or another model
```

The test passes when Codex answers with JSON. Then reload the dashboard
Overview: it should show `Codex provider: codex_cli` and `Codex CLI installed /
signed in: yes / yes`. To force the CLI path, set Provider to `codex_cli` in
Settings.

- If `gpt-6.1-terra` is refused on your plan, open the dashboard → Settings →
  Model and choose a model your plan allows. The system never switches model on
  its own.
- If the login stops working (revoked or expired), repeat the device login.
  The dashboard Overview shows "Codex CLI installed / signed in".
- Keep `OPENAI_API_KEY` unset unless you explicitly approve paid API usage.

Read the Codex terms: the sign-in is for your own use on a runtime you control
(this VM). Do not share it and do not commit `auth.json`.

## 6. First run on the dashboard

1. Open `NETWORK_PUBLIC_URL` on the phone and sign in.
2. Settings → Codex intelligence: provider `auto` or `codex_cli`, model
   `gpt-6.1-terra`, token budgets, timezone and operating hours.
3. Settings → Approval and safety: keep "Require owner approval" on. Fill in
   your real name and one or two true background facts. Drafts never invent
   anything else.
4. Settings → Platforms: stay in `mock` mode while you explore. All pages are
   safe to test; nothing leaves the server.
5. Run `python -m app.manage seed-demo` on the server for sample data, or add
   prospects by username on the Prospects page.
6. Tap "Run queued work now" in Settings, then review drafts in Conversations.

## 7. Going live (only when the owner decides)

- **Instagram:** switch to a Business or Creator account, create a Meta app,
  add the Instagram product, generate a long-lived token with
  `instagram_basic`, `instagram_manage_messages`, `pages_manage_metadata`.
  Enter the token and account id in Settings → Platforms, set mode to `live`.
  Discovery uses exact `@usernames` you add as `instagram:<username>` seeds
  (there is no keyword search API). Sending works only as a reply inside a
  conversation the person started.
- **TikTok:** needs a Verified Business Account / Advanced Access with the
  Business Messaging API approved. Without it, keep TikTok in manual mode
  (add prospects by hand, send messages from the app yourself, then log them
  with "Reply as owner" or paste incoming replies via the Codex tool
  `receive_inbound` in mock mode only — otherwise record notes on the contact).
- **Inbound webhooks:** `/api/inbound` in live mode returns 501 until you
  implement the platform's webhook signature check in `app/web/main.py`. Do not
  expose it unverified. Until then, use "Reply as owner" and the conversation
  view to track live replies.

## 8. Backups and updates

- Daily backup task writes `data/backups/network-YYYYMMDDTHHMMSSZ.db` (kept 7).
  Manual: `python -m app.manage backup`. Copy backups off the VM from time to
  time (for example to a private GitHub repo or cloud drive) using your phone.
- Update: `git pull && .venv/bin/pip install -r requirements.txt && sudo
  systemctl restart ai-networking`.
- Logs: `journalctl -u ai-networking -f`. In-app: Overview → Execution log.

## 9. Cost control and safety

- Emergency stop (Settings) pauses everything immediately and cancels queued
  tasks. Nothing is deleted.
- Keep the daily outreach limit low (default 15) and approval on.
- Set token budgets you are comfortable with. `codex_cli` calls do not bill per
  token but still count against your plan's usage limits.
- The VM is free only inside the provider's Always Free limits. Do not attach
  paid services. Oracle may reclaim instances that stay nearly idle for 7 days;
  a running scheduler plus normal use avoids this.

## 10. Docker (optional)

`deploy/Dockerfile` builds a small image with a `/data` volume. Any
container host that keeps a volume (including a VM running Docker) works:

```bash
docker build -f deploy/Dockerfile -t ai-networking .
docker run -d --name ai-networking --restart unless-stopped \
  -p 127.0.0.1:8000:8000 -v ai-networking-data:/data ai-networking
```
