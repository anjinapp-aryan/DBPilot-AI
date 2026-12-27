# Phase 0: Baseline and Integrated Roadmap

Date: 2026-12-27. Branch: `feature/ai-native-platform-shell` at `d093147`.

## 1. Verdict

**PASS WITH LIMITATIONS.** The baseline is established. No application code was changed. Phase 1 has not started and needs approval.

Limitations: the frontend production build was not run, no end-to-end tests exist, the application was not exercised in a browser, and nothing was measured on a deployed service.

## 2. Implementation baseline

| Capability | State | Evidence |
|---|---|---|
| LLM gateway: failover, retry, circuit breaker, health, metrics | IMPLEMENTED | `backend/app/ai/`, tests in `backend/tests/ai/` |
| SSE chat streaming | IMPLEMENTED | `backend/app/api/ai.py` |
| Error envelope, request ID, security headers, rate limit | IMPLEMENTED | `backend/app/middleware/`, `backend/tests/middleware/` |
| Chat UI and platform shell | IMPLEMENTED | `frontend/src/components/chat/`, `components/shell/`; thin test coverage |
| Voice input and waveform | PARTIALLY IMPLEMENTED | `components/voice/`, `hooks/useSpeechRecognition.ts`; defects below |
| Editable live transcript | PARTIALLY IMPLEMENTED | Interim text is collected but not displayed; edits are overwritten |
| Voice response (speech synthesis) | MISSING | No `speechSynthesis` use in `frontend/src` |
| SQL generation from chat | PARTIALLY IMPLEMENTED | General chat only, no schema context; `useChat.ts` system prompt says so |
| SQL Studio, ER diagram | UI MOCK | `LockedFeaturePanel` pages under `app/(shell)/database/` |
| Connections screen | UI MOCK | `components/database/connections/`; saving is disabled |
| Schema discovery | DOCUMENTED ONLY | `services/schema_service.py` raises `NotImplementedError` |
| Database layer | PARTIALLY IMPLEMENTED | `core/db.py` is a connectivity probe; `database/migrations/` is empty |
| SQL validation, execution, audit log, query history | MISSING | No source |
| Result tables, charts, schema graph, SQL editor | MISSING | No chart, graph or editor dependency in `frontend/package.json` |
| Authentication and authorization | MISSING | No auth dependency on any route |

### Reusable components

The gateway, middleware, DI container, logging, exception envelope, chat components, shell, voice hooks, mic button, waveform, shadcn UI primitives and CI workflows all stay. Schema graph, SQL editor and charts are the candidates to take from `supabase-community/database-build` (Apache-2.0; keep its license notices).

## 3. Test evidence

| Command | Result |
|---|---|
| `pytest --cov=app` in `backend/` | 132 passed, 4 failed; 97% coverage |
| `pytest` run from outside `backend/` | 136 passed |
| `ruff check .`, `black --check .`, `mypy app` | Clean |
| `npm run test` | 10 passed in 4 files |
| `npm run type-check`, `lint`, `format:check` | Clean |

The 4 failures come from test isolation: `Settings` reads the developer's `backend/.env`, so tests that expect unconfigured providers see real configuration. This is a test defect, to fix in Phase 1.

## 4. Cloudflare parser status

**Not verified on Cloudflare.** Only local `workerd` results exist (VoiceSQL-AI-Agent workspace, commit `196b0f3`): 49 of 49 cases correct; parse time with startup warm-up 0 to 1 ms median; without warm-up 6 to 17 ms, over the 10 ms free limit. A test deployment was never authorized. If the backend stays on FastAPI (decision D1), this check is no longer needed.

## 5. Security remediation status

**Not started.** No remediation branch exists in this repository, locally or on the remote, and no other clone with one was found. All findings were re-checked in current source.

| # | Finding | Status and evidence |
|---|---|---|
| 1 | AI endpoints unauthenticated | Open. `api/ai.py` |
| 2 | Client controls system prompt | Open. `ChatRequest.system`; `useChat.ts` sends it |
| 3 | Weak abuse controls | Open. In-memory 60/minute per address, no daily budget; behind a proxy, users may share one address |
| 4 | Transcript overwrites edits | Open. Inline `onTranscript` is an effect dependency in `VoiceButton.tsx` |
| 5 | Stale transcript returns after send | Open. Same cause. Confirmed by reading code, not reproduced |
| 6 | Gemini key in URL | Open. `providers/gemini.py` lines 65 and 82 |
| 7 | Raw exception text in stream errors | Open. `api/ai.py`, `str(exc)` |
| 8 | Half-open breaker admits all requests | Open. `circuit_breaker.py`, `allow_request` |
| 9 | `ALLOWED_HOSTS` defaults to `*` | Open. `core/config.py` line 32; not set in `deployment/render.yaml` |
| 10 | Frontend vulnerabilities | Open. See below |

New findings:

- `deployment/render.yaml` sets `OPENROUTER_MODEL=deepseek/deepseek-chat`, which is not a `:free` model. This conflicts with the no-paid-services rule.
- `VoiceButton.tsx` never shows the recognition `error`, so a denied microphone permission fails silently. `recognition.start()` is not guarded.

### Dependencies

- Frontend, all: 38 (4 critical, 16 high, 18 moderate).
- Frontend, production only: 27 (3 critical, 15 high, 9 moderate). `next` is a direct critical; `shadcn` and `zod` are direct high.
- Backend: `pip-audit -r requirements.txt` found none. The local virtualenv has advisories in `pip`, `pytest` and `urllib3`.

## 6. Architecture gap and conflict with earlier approval

The earlier Phase 0 approval chose `database-build` `apps/web` as the foundation in a separate VoiceSQL workspace, with Hono on Cloudflare Workers. The new master prompt makes DBPilot AI the only product, keeps Next.js and FastAPI, and forbids a second application. Both cannot hold.

**Recommendation:** follow the new prompt. Keep this repository, port only the needed `database-build` components into `frontend/`, and keep the gateway in Python. This replaces the earlier foundation and Workers decisions, so it needs explicit approval. The cost is building more of the database UI integration here.

### Hosting and cost (₹0 target)

| Part | Choice | Constraint |
|---|---|---|
| Frontend | Vercel Hobby | Non-commercial use only under Vercel's terms |
| Backend | Render free (`render.yaml` exists) | Sleeps after 15 minutes idle, about 1 minute to wake; 750 hours per workspace per month ([docs](https://render.com/docs/free)) |
| Database | Neon Free | 100 CU-hours and 1 GB per project per month |
| LLM | Groq, OpenRouter `:free`, Gemini | Small quotas: about 100 per day per Groq model, 50 per day on OpenRouter |

Quotas come from the earlier review dated today. Free eligibility of the NVIDIA-hosted DeepSeek and Qwen endpoints is **not verified**; DeepSeek is currently first in the chain. Gemini's free terms exclude serving users in the EEA, Switzerland and the UK.

### SQL parser for Python

| Option | License | Note |
|---|---|---|
| [pglast](https://pypi.org/project/pglast) | GPL-3.0-or-later | Established; copyleft inside an MIT project |
| [postgast](https://pypi.org/project/postgast/) | BSD-2-Clause | Same underlying `libpg_query`; young 0.x project, maintenance not verified |

Proposal: evaluate `postgast` against the 49-case corpus in Phase 2, pinned to the grammar matching the Neon server version. If it fails, bring the `pglast` license question back for a decision. No regex fallback.

## 7. Roadmap with dependencies and gates

The SQL gateway is moved ahead of text-to-SQL, because the master prompt's order would execute SQL before the gateway exists.

| Phase | Scope | Depends on | Exit gate |
|---|---|---|---|
| 1. Security and foundation | Findings 1 to 10, test isolation, paid-model default, microphone errors | D1, D3, D4 | All tests pass with and without a local `.env`; no critical or high in production dependencies, or each one documented; regression test per finding |
| 2. Database foundation | Neon, synthetic data, read-only role, schema discovery, parser evaluation | Phase 1, D2, a Neon project | Role cannot write (tested); discovery tested; parser passes corpus |
| 3. SQL security gateway | AST validation, allowlists, timeout, row and size caps, audit log with `tenant_id` | Phase 2 | Destructive and adversarial corpus rejected; database state unchanged |
| 4. Text-to-SQL | Schema context, generation, review, execution, explanation | Phase 3 | Prompt-injection tests pass; no execution path bypasses the gateway |
| 5. VoiceSQL experience | Orb, live editable transcript, speech output, fallbacks | Phase 1; integrates with Phase 4 | Voice regression and accessibility tests |
| 6. Results and visualization | Tables, charts, history, follow-ups, schema graph | Phase 4 | End-to-end flow test |
| 7. Premium UI | Themes, responsive layout, states, optional lazy 3D with 2D fallback | Phases 5 and 6 | Accessibility and performance budgets |
| 8. Production readiness | E2E, deployment smoke tests, documentation | All | Defined gates verified on the deployed service |

Phases 5 and 6 can run in parallel after Phase 4. Phase 1 is small and sequential enough to do without subagents, apart from one independent security review.

## 8. Decisions needed

- **D1.** Approve FastAPI and this repository, replacing the Workers and `database-build` foundation decisions?
- **D2.** Accept the parser proposal?
- **D3.** Public demo anonymous, with server-owned prompt, per-address limit and daily LLM budget, instead of login? Recommended. A key embedded in the frontend would not be authentication.
- **D4.** Approve Phase 1, on a local branch `bugfix/security-remediation`, with no push or deploy?

Also needed: is the Render backend live with provider keys now? If so, findings 1 to 3 are exposed today, and local fixes do not protect it until deployed.

## 9. Delivery summary

- **Implemented:** this document only.
- **Reused:** earlier Phase 0, parser and DBPilot review reports.
- **New dependencies:** none.
- **Files changed:** `docs/PHASE_0_BASELINE.md` (new, not committed).
- **Performance evidence:** local parser figures only.
- **Cost and deployment impact:** none.
- **Next recommended phase:** Phase 1.
