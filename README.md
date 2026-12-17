# mail-radar

Local-first, read-only Gmail radar and inbox maintainer written in **pure Python 3.11+ standard library** (zero third-party runtime dependencies).

Tracks the three things that quietly cost you money or time in your inbox:
1. **Action Needed Soon** — DMV registration renewals, expiring passports/licenses/domains, bills due, and required account actions (deduplicated across repeat reminder emails).
2. **Price Hikes & Upcoming Renewals** — catches both **forward-looking rate-increase notices** (e.g., pet health insurance renewal hikes) and **silent price increases** detected by comparing recurring receipts in local SQLite over time.
3. **Spam & Unsubscribe Candidates** — ranks noisy unread senders and separates SPF/DKIM-verified bulk mail (**Safe Unsubscribe**, noting RFC 8058 1-click support) from unverified/spam senders (**Block / Mark Spam — do NOT click unsubscribe**).

## Try the Interactive Demo (No Gmail Setup)

You can run the full pipeline and interactive web UI on synthetic data locally:

```bash
git clone https://github.com/anthonati/mail-radar.git
cd mail-radar

python3 -m mail_radar demo
python3 -m mail_radar --data-dir ~/.mail-radar/demo serve --open
```

The static portfolio demo in [`demo-site/`](demo-site/) uses the exact same UI and is ready to deploy on Vercel with strict security headers (`demo-site/vercel.json`).

## Architecture & Security

See [SECURITY.md](SECURITY.md) for the full threat model. Key highlights:
- **Read-only Gmail OAuth2 PKCE (`gmail.readonly`)** — never modifies or deletes mail.
- **Local SQLite & `0600` credentials** in `~/.mail-radar` (`0700`), completely outside the repo.
- **Zero-cost pre-filter** skips obvious promos and personal threads before any LLM call (while keeping renewal/billing mail even when `List-Unsubscribe` is present).
- **PII redaction** scrubs SSNs, card numbers, OTP codes, JWTs, URL tokens, and full account numbers before sending candidate snippets.
- **Prompt-injection isolation** — CLI extractors run with tools disabled (`--tools ""`), no session persistence, strict JSON schema, and an empty temp working directory.
- **Hardened local web UI (`mail-radar serve`)** — binds strictly to `127.0.0.1`, validates `Host` headers, enforces per-session `X-CSRF-Token` on all writes, and serves a zero-`unsafe-inline` Content-Security-Policy.

## Supported LLM Backends (Bring Your Own)

Pick whatever you already have via `python3 -m mail_radar init`:

| Backend | Type | Notes |
| --- | --- | --- |
| `claude` *(default)* | Subscription CLI | Runs `claude -p --model haiku --tools "" --no-session-persistence` |
| `ollama` | **100% Local / Offline** | Calls local `http://127.0.0.1:11434/api/chat` (e.g. `qwen2.5:7b`) |
| `gemini-api` | BYO API key | Uses `GEMINI_API_KEY` via `x-goog-api-key` header |
| `openai-api` | BYO API key | Uses `OPENAI_API_KEY` + optional `OPENAI_BASE_URL` (OpenAI, OpenRouter, LM Studio) |
| `agy` / `codex` | Subscription CLIs | Sandboxed / read-only ephemeral structured JSON mode |
| `heuristic` | Offline zero-LLM | Deterministic regex extractor for demos and tests |

## Connect Your Gmail (One-Time Setup)

1. In [Google Cloud Console](https://console.cloud.google.com/), create a personal project and enable the **Gmail API**.
2. Configure **OAuth consent screen** (*External*, add your own Gmail under **Test users**, add scope `https://www.googleapis.com/auth/gmail.readonly`).
3. Create **OAuth client ID -> Desktop app** and download `client_secret_*.json`.
4. Run setup, authorize, and run your first sync (defaults to **4 months** general mail + **14 months** targeted receipts/renewals):

```bash
python3 -m mail_radar init
python3 -m mail_radar auth --client-secret ~/Downloads/client_secret_*.json
python3 -m mail_radar run
python3 -m mail_radar serve --open
```

## Optional Weekly Schedule & Telegram Digest

Preview or send a compact weekly Telegram digest (set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in your environment or `~/.mail-radar/config.json`):

```bash
python3 -m mail_radar digest          # dry-run preview
python3 -m mail_radar digest --send   # send via Telegram
```

Install the weekly macOS `launchd` schedule (defaults to Sundays at 9:00 AM):

```bash
python3 -m mail_radar schedule show
python3 -m mail_radar schedule install
python3 -m mail_radar schedule uninstall
```

## Deploying the Static Demo to Vercel

Deploy the [`demo-site/`](demo-site/) directory as a static Vercel project (no build step needed, or rebuild fresh synthetic data anytime with `python3 -m mail_radar build-demo --out demo-site`).

## Development & Tests

```bash
# Python backend & security tests
python3 -m unittest discover -s tests -v

# Strict TypeScript UI (typecheck + ESLint strictTypeChecked + Vite build -> mail_radar/web/)
cd web
pnpm install
pnpm build
```
