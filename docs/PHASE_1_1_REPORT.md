# Phase 1.1: Deployment Security Hardening

Date: 2026-12-27. Branch: `bugfix/security-remediation` (local, not pushed, not deployed).

## Owner action needed now

**The live service is still exposed. Nothing in this branch protects it until it is deployed.**

Checked read-only on 2026-12-27: `https://dbpilot-ai.onrender.com/api/v1/ai/health`
still reports all five providers as `UP`.

Do one of these today:

1. Render dashboard, the backend service, Settings, **Suspend Web Service**. This stops all traffic.
2. Or Environment: delete `DEEP_SHEEK_NVIDIA_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY`,
   `QWEN3_NVIDIA_API_KEY` and `OPENROUTER_API_KEY`, save and redeploy. Then confirm the
   health URL reports `NOT_CONFIGURED` for all five.

Removing the variables does not invalidate the keys. Revoke and reissue them in
each provider's console.

## What changed

| Area | Change |
|---|---|
| Public exposure | `/api/v1/ai/health` returns only `UP`/`DOWN`; `/providers` needs the admin token; `/health/ready` reports `ai: up/down`; errors no longer list provider names |
| Client identity | With `CLIENT_IP_HEADER` set, only a valid single address in that header is used; otherwise a shared `unverified` bucket with a warning. IPv6 is grouped by /64 |
| Budgets | `QUOTA_STORE=database` keeps the global request and upstream-call budgets in PostgreSQL; fails closed. Default in production; `render.yaml` also sets it |
| `/chat?q=` | A link only fills in the box. Home page submissions pass the text in memory, not in the URL |
| Slow providers | Total timeout per attempt, per-token stream timeout, 60 s request deadline, 2 calls per provider then fail over, cancellation on disconnect |
| Dependencies | `black` 26.10.1, `pytest` 9.0.3, `pytest-asyncio` 1.3.0; packaging tools removed from the image |
| Parser | `postgast==0.5.0` behind `SqlParser`; see [sql-parser.md](sql-parser.md) |

## Deployment proxy trust assessment

| Question | Finding | Basis |
|---|---|---|
| Path to the service | Cloudflare edge, then Render, then uvicorn | Live response headers `Server: cloudflare`, `rndr-id`, `x-render-origin-server` |
| Can a client spoof `CF-Connecting-IP`? | Not through the public URL: a forged value got `403 error code: 1000` at the edge | Live probe |
| Can `X-Forwarded-For` be spoofed? | A forged value is accepted (200). The app does not read it | Live probe; community reports say Render appends to it |
| Can the origin be reached directly? | No public route around the edge was found. Its absence is not proven | DNS resolves only to Render's edge |
| Is the trusted chain enforced by the app? | No. The app trusts the header because of where it runs | `rate_limit.py` |
| Header absent | Shared `unverified` bucket, warning logged | Tests |
| Can everyone share one identity? | Yes, if `CLIENT_IP_HEADER` is unset in the dashboard (the peer is then Render's proxy). Startup logs `client_ip_header_not_set` | Code; not observed on a deployment |

Render does not document these headers, so the edge behavior is an observation
and could change.

**Recommendation:** keep `CLIENT_IP_HEADER=CF-Connecting-IP`; do not use
`X-Forwarded-For` or `True-Client-IP`. After deploying, send 11 quick requests
from one network and confirm the 11th is refused while another network still
works, and confirm the logs contain no `client_ip_header_unusable`. The global
budget, not the address, is the real spending limit.

## Durable abuse protection

| Option | Cost | Verdict |
|---|---|---|
| Neon PostgreSQL (already planned, driver already installed) | Free tier | Chosen: one table, one atomic statement |
| Hosted Redis free tier | Free tier | Another account, secret and dependency |
| SQLite or file on the Render free disk | None | Rejected: the disk does not survive restarts |

Persisted: global daily requests and upstream calls, in `ai_usage_daily`, with a
`tenant_id` column. Still in memory: per-address, per-session, per-minute and
concurrency limits.

## Test results

| Check | Result |
|---|---|
| Backend with real PostgreSQL 16, Python 3.12 | 302 passed, 98% coverage |
| Backend in clean Python 3.11 with fresh dependencies | 301 passed, 1 skipped (PostgreSQL test) |
| `ruff`, `black --check`, `mypy app` | Clean |
| Frontend `test`, `type-check`, `lint`, `format:check`, `build` | 21 passed, clean, built |
| Production container with PostgreSQL | Healthy; providers, stats and docs 404; budget of 2 stayed spent after restart; database down gave 503; no credentials in logs |

Disconnect cleanup is tested against a real uvicorn server with a fake provider.

Not done: browser end-to-end test, deployed smoke test, calls to real providers.

## Dependency audit

| Scope | Before | After |
|---|---|---|
| Backend runtime (`requirements.txt`) | 0 | 0 |
| Backend runtime, installed in image | `pip`, `setuptools`, `wheel` present | 0 known |
| Backend development (`requirements-dev.txt`) | 3 reports: `pytest`, `black` | 0 |
| Frontend | 0 | 0 |

The local virtualenv can still report `pip`, `urllib3`, `filelock` and `msgpack`;
these come from audit tooling and an old `pip`, not from the image. Recreate it
to clear them. Transitive Python dependencies are not pinned, and operating
system packages in the base image were not scanned.

## Remaining risks

1. The live service is exposed until the owner acts.
2. Four busy addresses can use up the whole day's demo budget (200 requests, 50 per address).
3. Per-address and per-session counters reset on restart.
4. A database outage or a wrong `DATABASE_URL` turns AI off (by design).
5. A client that reads a stream very slowly can hold a slot past the deadline.
6. `/health/ready` is public, unlimited and opens a database connection.
7. Chat responses still name the provider that answered.
8. The container runs as root.
9. CI has no PostgreSQL service, so the durable budget test is skipped there.
10. `postgast` has one maintainer and low adoption.
11. NVIDIA free eligibility is not verified.
12. A half-open circuit breaker does not track which call owns the trial, so a late
    finishing older call can still close or reopen it.

## Independent review

One independent review of the diff. Fixed: half-open trial expiring during a
slow call, a disconnected stream possibly held until garbage collection,
production falling back to in-memory budgets when `QUOTA_STORE` is unset, a
scoped IPv6 header value, and the parser returning multi-statement trees.
Rejected: a claim that `onrender.com` bypasses Cloudflare, which the live probe
above contradicts.

## Owner actions

1. Suspend the service or remove the keys (above).
2. Revoke and reissue all five provider keys.
3. Approve pushing and merging this branch.
4. Before deploying, set `DATABASE_URL` in Render to the Neon connection string.
5. Set `QUOTA_STORE=database`, `CLIENT_IP_HEADER=CF-Connecting-IP`,
   `ALLOWED_ORIGINS=https://db-pilot-ai.vercel.app`, a `:free` `OPENROUTER_MODEL`,
   and optionally `ADMIN_TOKEN` for provider detail. Dashboard values may not
   follow `render.yaml` automatically.
6. Deploy backend and frontend together, then run the checks above.
7. Run `select version();` on Neon and report it before Phase 2.
