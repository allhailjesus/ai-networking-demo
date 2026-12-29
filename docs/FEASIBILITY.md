# Phase 1 — Feasibility research

Research date: 29 December 2026. Findings come from vendor documentation and
terms pages. Re-verify before connecting live accounts; platforms change rules.

## 1. Codex as operational intelligence

| Question | Finding |
| --- | --- |
| Can the ChatGPT/Codex subscription run Codex programmatically on a cloud server? | Yes for the Codex CLI/SDK with a ChatGPT sign-in cached in `~/.codex/auth.json`. For headless servers the CLI offers `codex login --device-auth`, which needs a one-time browser approval from any device (the phone works). |
| Terms limits | The Sign in with ChatGPT Terms allow a remote runtime only when the owner controls it, for the owner's own use, with consent for background activity. Token storage must be local to that runtime, not a shared or managed environment. So the server must be an owner-controlled VM, never a shared runner. Never commit `auth.json`. |
| Lifetimes | The CLI refreshes its cached login (roughly when the last refresh is about 8 days old). Revoked or expired logins stop working and need a new device login. `CODEX_ACCESS_TOKEN` exists for Business/Enterprise workspaces with expiry (1–90 days). |
| Paid alternative | `OPENAI_API_KEY` (Responses API) is billed per token and is **not** covered by the ChatGPT plan. It is supported in code but off unless the owner sets the key. |
| Is "GPT-6.1 Terra" real? | Yes per the OpenAI model catalog as of December 2026. Full API model identifier: `gpt-6.1-terra` (short name "Terra"). Other current identifiers: `gpt-6.3-astra`, `gpt-6.2-sol`, `gpt-6-luna`. |
| Is Terra covered by the subscription? | Not verified. Subscription access depends on plan and on the model picker/CLI. If `codex exec --model gpt-6.1-terra` is refused on the owner's plan, the call fails loudly (no silent fallback); the owner then picks an available model in Settings. |

**Decision:** provider `codex_cli` (existing subscription) is the default when
available, with `gpt-6.1-terra` as the configured model. `auto` falls back to
`openai_api` only if the owner set an API key, otherwise to the built-in
simulator. Every call records provider and model in `usage_records`.

Sources: developers.openai.com/codex/auth, /codex/auth/ci-cd-auth,
/codex/enterprise/access-tokens, openai.com/policies/sign-in-with-chatgpt-terms,
developers.openai.com/api/docs/models/all.

## 2. Instagram

- **Official APIs:** Instagram Platform (Unified Login, Instagram Login, or
  Facebook Login). Requires an Instagram Business or Creator account and a Meta
  app.
- **Profile research:** Business Discovery reads public data of other
  Business/Creator accounts. Lookup is by exact username. There is **no keyword
  creator search** and age-gated accounts return nothing.
- **Inbox and history:** Messaging API gives the connected account's own
  conversations and messages via webhooks/Conversations API. People must
  message first; profile data needs user consent.
- **Sending:** replies only inside the customer-service window (24 hours, or
  7 days with the human-agent tag; private replies to comments are rate
  limited). **Cold DMs through the API are not allowed.** Text under 1,000
  characters. Rate limits: Conversations 2 calls/s per account.
- **Browser automation:** Instagram Terms forbid automated access or collection
  without permission, even when logged in. Meta: the APIs are the only allowed
  programmatic route. Accounts get restricted for this.
- **Decision:** live adapter implements Business Discovery and in-window
  replies. Discovery seeds are exact `@usernames`. Browser automation never
  sends messages and is off by default.

Sources: developers.facebook.com/docs/instagram-api/overview, .../instagram-graph-api/business-discovery,
.../instagram-api-with-instagram-login/messaging-api, .../messenger-platform/policy/policy-overview,
help.instagram.com/581066165581870.

## 3. TikTok

- **Creator discovery / profile research:** Display API only returns the
  authorizing user's own profile. Research API is for approved academics.
  TikTok One (API for Business) searches its creator marketplace only.
  **No public profile/search API for a personal account.**
- **Messaging:** Business Messaging API (API for Business) receives inbound
  DMs by webhook, lists conversations, reads recent messages and replies.
  Only Advanced Access or Verified Business Accounts are eligible. Not available
  for accounts registered in the EEA, Switzerland or the UK. The person must
  start the conversation; unsolicited initiation is prohibited. Messaging
  limits apply (for example up to 10 messages in the first 48 hours for
  non-mutual followers). Review takes about 10 working days.
- **Browser automation:** TikTok Terms forbid automated access, scraping and
  bot operations outside written approval.
- **Decision:** live adapter implements the inbound-reply path behind
  capability flags. Discovery and profile lookup report "not supported". Real
  use needs a TikTok Business account; until then, prospects are added by hand
  from what the owner sees in the app.

Sources: developers.tiktok.com/doc/display-api-overview, /products/research-api,
business-api.tiktok.com/portal/docs/access-to-business-messaging-api/v1.3,
.../messaging-limits-for-business-messaging-api/v1.3, tiktok.com/legal/terms-of-service.

## 4. Free cloud hosting (always-on, phone not needed)

| Option | Specs | Persistent disk | Sleep / limits | Card |
| --- | --- | --- | --- | --- |
| **Oracle Cloud Always Free (Ampere A1)** | 2 OCPU, 12 GB RAM | Yes, 200 GB | Never sleeps; idle instances may be reclaimed after 7 days of very low use (a running app avoids this) | Needed |
| Google Cloud e2-micro | 2 shared vCPU, 1 GB RAM | Yes, 30 GB | Always on; egress capped (1 GB/month on default tier) | Needed |
| Fly.io | 256 MB–1 GB | Yes (small volumes) | Without a card machines stop after 5 minutes; with card $5/month allowance | Needed for always-on |
| Render free | 512 MB | No disk on free | Sleeps after 15 minutes; no free background workers/cron | No |
| Railway free | 0.5 GB | 0.5 GB volume | Sleeps after 5–10 min idle; $5 monthly credit is easily exceeded | No |
| Hugging Face Spaces | 2 vCPU, 16 GB | No (ephemeral) | Sleeps after 48 h idle; new Docker Spaces need paid plan | Paid |
| Koyeb free | 512 MB | No volumes on free | Scales to zero | Card; new signups need Pro |
| GitHub Codespaces | 2 cores, 8 GB | Yes | Stops after 30 min idle; hard 12 h limit | No |
| PythonAnywhere free | 1 worker | 512 MB | 100 CPU-s/day, no background tasks | No |

Playwright Chromium needs roughly 700 MB–1 GB RAM and shared memory. Our
allowed functions do not need a browser, so the stack runs in about 150–250 MB.
**Decision:** Oracle Cloud Always Free A1 is the primary target; GCP e2-micro
is the fallback. Both need a card for identity checks but cost nothing within
the Always Free limits. No free option without a card can run 24/7 reliably.
Codex Cloud and Freebuff are development tools, not permanent hosts.

For phone access without opening ports, a free tunnel (for example Cloudflare
Tunnel or Tailscale) gives an HTTPS address. Verify current limits when you
sign up.

## 5. What this means for the build

1. The AI writes outreach drafts for the owner to paste/send where official
   APIs do not allow cold messages. Automated sending is limited to official
   in-window replies on connected professional/business accounts.
2. No bypass of CAPTCHAs, logins or messaging limits exists anywhere in the
   code.
3. The system is small enough for a 1 GB free VM.
