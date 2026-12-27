# Phase 1: Security Remediation

Date: 2026-12-27. Branch: `bugfix/security-remediation` (local, not pushed, not deployed).

## Verdict

**PASS WITH LIMITATIONS.** The listed findings are fixed in this branch and covered by tests. **The live deployment is unchanged and still exposed.**

## Live deployment

Checked read-only on 2026-12-27 against `https://dbpilot-ai.onrender.com` (frontend `https://db-pilot-ai.vercel.app`):

- `/api/v1/ai/health` and `/providers` report all five providers configured.
- `/api/v1/ai/stats` is public.
- `POST /api/v1/ai/chat` is reachable without authentication. It was probed with an invalid body only, so no LLM quota was used.

Until this branch is deployed, suspend the Render service or remove its provider keys.

## Findings

| # | Finding | Fix | Evidence |
|---|---|---|---|
| 1 | Unauthenticated AI endpoints | Anonymous by decision, bounded by limits, budgets, size caps and an `AI_ENABLED` switch; stats need a token | `core/quota.py`, `api/ai.py`, `tests/test_security.py` |
| 2 | Client system prompt | Server-owned prompts selected by `mode` | `ai/prompts.py` |
| 3 | Weak quota controls | Per-address minute and day, per-session day, global daily, upstream-call and concurrency limits; 32 KiB body, 8000 characters in, 2048 tokens out | same |
| 4 | Transcript overwrites edits | Only new speech is appended | `voice-input.test.tsx` |
| 5 | Stale transcript after send | Sending aborts recognition and detaches handlers | same |
| 6 | Gemini key in URL | `x-goog-api-key` header | `test_gemini_key_is_sent_in_header_never_in_url` |
| 7 | Exception text to clients | Fixed stream message; validation errors no longer echo input | `test_stream_error_does_not_leak_exception_text` |
| 8 | Half-open concurrency | One trial at a time; released on cancel; expires if unreported | `test_half_open_admits_one_trial` |
| 9 | Wildcard `ALLOWED_HOSTS` | Explicit default, Render host added automatically, `*` refused in production | `test_default_and_production_hosts_are_not_wildcard` |
| 10 | Frontend vulnerabilities | See below | `npm audit` |
| + | Silent microphone failure | Message shown; no leaked microphone stream | `voice-input.test.tsx` |
| + | Paid OpenRouter model | Non-`:free` models are ignored; `render.yaml` corrected | `test_paid_openrouter_model_is_never_used` |
| + | Tests read `backend/.env` | `tests/conftest.py` removes `.env` and environment settings | 158 pass |

Also changed: API docs off in production, CORS credentials off, an empty streamed reply now fails over, the frontend no longer retries a rejected request, and `ALLOWED_ORIGINS` in `render.yaml` now names the live frontend.

## Test results

| Check | Result |
|---|---|
| `pytest --cov=app` in `backend/` | 158 passed, 98% coverage |
| `ruff check .`, `black --check .`, `mypy app` | Clean |
| `npm run test` | 14 passed |
| `npm run type-check`, `lint`, `format:check` | Clean |
| `npm run build` | Succeeded |
| Production container, local Docker | Health 200, unknown host 400, `/docs` 404, stats 404, healthy |

Not done: browser end-to-end test, real-microphone test, deployed smoke test. The container smoke test and build ran on this branch; the small review fixes made to `VoiceButton` and the hooks came after the build and were covered by tests, type check and lint only.

## Dependencies

| Scope | Before | After |
|---|---|---|
| Frontend production | 27 (3 critical, 15 high) | 0 |
| Frontend, all | 38 (4 critical, 16 high) | 0 |
| Backend `requirements.txt` | 0 | 0 |

Changes: `shadcn` removed (a command-line tool that was never imported), `next` and `eslint-config-next` 16.2.10 to 16.5.3, `vitest` and coverage 4.1.9 to 4.1.12, and compatible transitive updates from `npm audit fix`. No `--force`. No new dependencies. The backend virtualenv still has advisories in `pip`, `pytest` and `urllib3`; `pytest` is pinned in `requirements-dev.txt`.

## Independent review

One independent review of the diff. Fixed: trial-slot release by the wrong call, empty streamed replies, guard state growing on rejected requests, microphone left open when recognition fails to start, container health check host, and upstream calls not being budgeted. Open items are listed under unresolved risks.

## SQL parser evaluation

Code: `spikes/parser-eval/`. The validator there is a probe, not the Phase 3 gateway.

| | postgast 0.5.0 | pglast 8.9 |
|---|---|---|
| License | BSD-2-Clause | GPL-3.0-or-later |
| Maintenance | 8 releases since February 2026, one maintainer, 1 star | 16 releases in about 2 years, about 400 stars |
| Grammar | PostgreSQL 18 | PostgreSQL 18 |
| Corpus (accept and reject) | 55/55 | 55/55 |
| Deepest nested `SELECT` | 23, then rejects | at least 199 |
| Parse and validate, simple / 3,100-character `IN` list (median) | 0.048 / 3.3 ms | 0.015 / 1.1 ms |
| First import and parse | 63 ms CPU | 15 ms CPU |
| Peak process memory | 102 MB | 96 MB |

Benchmarks ran in `python:3.11-slim` limited to 0.1 CPU and 512 MB, the size of a Render free instance, with the parser behind a test route in the real app. p95 over HTTP was about 95 to 105 ms for both, which is CPU throttling rather than parsing. This is local hardware, not Render.

Both fail closed. **Recommendation: `postgast`**, pinned, behind a small interface: the license fits an MIT project and its speed is sufficient. Its low adoption is the main risk, so keep the corpus as a regression test. Choose `pglast` if GPL is acceptable and maturity matters more. Before Phase 2, match the grammar version to the Neon server version.

## Unresolved risks

1. The live service stays exposed until mitigated.
2. Limits are in memory and reset when the service restarts or wakes from sleep. Provider free-tier quotas are the hard ceiling.
3. `CLIENT_IP_HEADER=CF-Connecting-IP` relies on Cloudflare overwriting client values. Not verified on a deployment. If the header is not set in the Render dashboard, all visitors share one per-address limit.
4. `X-Session-ID` is client-chosen and only an extra limit.
5. Slow providers can hold a concurrency slot for a long time, so four slow requests block others.
6. `/chat?q=...` sends on page load, so a link can spend a visitor's quota.
7. NVIDIA-hosted DeepSeek and Qwen free eligibility is not verified.

## Deployment checklist

1. In the Render dashboard set `CLIENT_IP_HEADER=CF-Connecting-IP`, `ALLOWED_ORIGINS=https://db-pilot-ai.vercel.app`, and a `:free` `OPENROUTER_MODEL`.
2. Remove any `ALLOWED_HOSTS=*`; production now refuses to start with it.
3. Consider new provider keys, since the old ones served an open endpoint and the Gemini key could appear in error text.
4. Deploy backend and frontend, then repeat the live checks above.
