# mail-radar

Local, read-only Gmail radar and inbox maintainer built in pure Python (zero third-party runtime dependencies, no paid LLM API keys).

## What it catches

1. **Action Needed Soon** — DMV registration renewals, expiring licenses/passports/domains/cards, bills due, and required account actions. Repeated reminders are deduplicated into a single tracked item (`open` / `snoozed` / `done`).
2. **Price Hikes & Upcoming Renewals** — Dual detection:
   - **Forward-looking notices:** spots *"new rate"*, *"price increase"*, *"renewal notice"*, and policy changes (e.g., pet health insurance renewals) before you get billed.
   - **Historical charge comparison:** logs recurring receipts into SQLite and flags silent price increases when a recurring vendor bills more than prior periods.
3. **Spam & Unsubscribe Candidates** — Ranks high-volume unread senders and splits them safely:
   - **Safe Unsubscribe:** SPF/DKIM-verified senders with `List-Unsubscribe` (highlighting RFC 8058 one-click headers).
   - **Block / Mark Spam:** unauthenticated or spam-labeled senders — explicitly warns **not** to click unsubscribe links.
   - **Filter / Archive:** verified recurring mail without unsubscribe headers.

## Architecture & Privacy

- **Read-only Gmail scope (`gmail.readonly`):** Phase 1 never modifies, deletes, or clicks links in your inbox.
- **Local storage (`~/.mail-radar`, mode `0700`):** OAuth token (`0600`), SQLite DB, and HTML reports stay on your Mac and are gitignored.
- **No paid API key:** Uses your existing subscription CLI (`claude -p` by default, with `agy` and `codex` as swappable backends).
  - Runs `claude -p --model haiku --tools "" --no-session-persistence --output-format json --json-schema ...` inside an empty temp directory so untrusted email text can never trigger tools or pollute session logs.
  - Deterministic pre-filter skips obvious promos/chatter before any LLM call.
  - PII redaction strips SSNs, card numbers, OTP codes, URL tokens, and full account numbers (keeping last 4 digits) before sending snippets.
- **Backfill:** Defaults to **4 months** of general mail plus a targeted **14-month receipt/renewal** query so annual renewals (like insurance) have last year's price baseline.

## Try the Synthetic Demo First (No Gmail Setup Required)

```bash
cd /Users/ahiseley/workspace/mail-radar
python3 -m mail_radar demo --open
```

To test the demo with your Claude CLI backend instead of the offline heuristic extractor:

```bash
python3 -m mail_radar demo --backend claude --open
```

## Real Gmail Setup (One-Time, ~3 Minutes)

1. Go to [Google Cloud Console](https://console.cloud.google.com/) and create a personal project (e.g., `mail-radar-local`).
2. Enable the **Gmail API** (*APIs & Services -> Library -> Gmail API*).
3. Configure **OAuth consent screen** (*External*, add your own Gmail address under **Test users**, add scope `https://www.googleapis.com/auth/gmail.readonly`).
4. Create credentials (*Credentials -> Create Credentials -> OAuth client ID -> Desktop app*) and download the JSON file.
5. Authorize read-only access:

```bash
python3 -m mail_radar auth --client-secret ~/Downloads/client_secret_*.json
```

6. Run your first backfill + analysis + report (dry-run Telegram preview first):

```bash
python3 -m mail_radar run --open
python3 -m mail_radar digest          # preview Telegram message
python3 -m mail_radar digest --send   # send to Telegram (uses ~/.agentkit/config or env vars)
```

## Weekly Schedule (macOS `launchd`)

Inspect or install the weekly Sunday 09:00 job:

```bash
python3 -m mail_radar schedule show
python3 -m mail_radar schedule install
# Customize day/hour:
python3 -m mail_radar schedule install --weekday 0 --hour 9
# Remove:
python3 -m mail_radar schedule uninstall
```

## Managing Items & Allowlist

```bash
python3 -m mail_radar status
python3 -m mail_radar items list
python3 -m mail_radar items done 1
python3 -m mail_radar items snooze 2 --days 7
python3 -m mail_radar alerts list
python3 -m mail_radar alerts ack 1
python3 -m mail_radar allowlist add important-newsletter.com --reason "Want to keep"
```

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
