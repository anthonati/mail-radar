# Security & Privacy Model

`mail-radar` processes personal email metadata and text, so it is designed to run **locally** with strict least-privilege defaults.

## Core Safeguards

1. **Read-only Gmail scope (`gmail.readonly`)**
   - Uses OAuth2 Installed App PKCE (`S256`) on an ephemeral `127.0.0.1` callback port.
   - Never deletes, modifies, sends mail, or automatically clicks links inside emails.
2. **Owner-only local storage**
   - `~/.mail-radar` is created with `0700` permissions; `token.json`, `client_secret.json`, and `config.json` are written atomically with `0600` permissions.
   - All runtime data files, tokens, and SQLite databases live outside the repository and are listed in `.gitignore`.
3. **Pre-filter & PII redaction before LLM extraction**
   - Obvious promotional blasts and personal chatter are skipped deterministically before any LLM call.
   - Candidate snippets are scrubbed for SSNs, card numbers, OTP/verification codes, JWTs, URL auth tokens, and full account/policy numbers (retaining only the last 4 digits) before leaving local SQLite.
   - For 100% offline processing where no email snippets leave your machine, use `--backend ollama` (or `--backend heuristic`).
4. **Prompt-injection isolation**
   - Untrusted email bodies are wrapped in `<email>` tags with explicit system instructions to ignore any directives inside them.
   - When using CLI extractors (`claude`, `agy`, `codex`), `mail-radar` disables tools (`--tools ""` / read-only sandbox), disables session persistence, enforces a strict JSON schema, and executes inside a fresh empty temporary working directory.
5. **Safe unsubscribe vs. spam separation**
   - Only SPF/DKIM/DMARC-verified senders with a valid `http(s)` `List-Unsubscribe` header are marked as safe unsubscribe candidates.
   - Unauthenticated or spam-labeled senders are flagged **Block / Mark Spam** with their unsubscribe links suppressed so users do not confirm active addresses to spammers.
   - Every rendered link passes strict `http://` / `https://` scheme validation to block `javascript:` or `data:` URI injection from malicious headers.
6. **Hardened localhost web UI (`mail-radar serve`)**
   - Refuses to bind to non-loopback addresses (`127.0.0.1` only).
   - Validates `Host` headers to prevent DNS rebinding.
   - Enforces a per-session random `X-CSRF-Token` header (`hmac.compare_digest`) on all `POST` endpoints.
   - Serves strict security headers (`Content-Security-Policy` without `unsafe-inline`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`).
   - All untrusted strings are rendered via DOM `textContent`, never `innerHTML`.

## Reporting Issues

If you discover a security bug, please open a private security advisory on GitHub rather than posting exploit details publicly.
