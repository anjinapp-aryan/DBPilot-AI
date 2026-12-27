# Phase 1.2: Security Closure and Production Readiness

Date: 2026-12-27. Branch: `bugfix/security-remediation`. Changes are uncommitted,
not pushed and not deployed.

## Verdict: PASS WITH LIMITATIONS

The code changes pass every gate that can be run locally. A full PASS is not met:

1. The CI workflows have **not run on GitHub Actions**. Their steps were reproduced
   in local containers.
2. The backend image has **16 HIGH CVEs in Debian packages with no fixed version**.
3. The trusted-IP model relies on observed, undocumented Render and Cloudflare
   behaviour.

**The live service is still exposed. Nothing here protects it until deployed.**
On 2026-12-27 `https://dbpilot-ai.onrender.com/api/v1/ai/health` still listed all
five providers as `UP`.

## 1. Phase 1.1 findings and resolutions

| Phase 1.1 remaining risk | Status | Resolution |
|---|---|---|
| 1. Live service exposed | **Open (owner)** | See owner actions |
| 2. Four addresses can use up the daily budget | **Open (accepted)** | Inherent in 50 per address and 200 per day. Both are configurable |
| 3. Per-address and per-session counters reset on restart | Closed | Stored in PostgreSQL with the global budget, atomically |
| 4. Database outage turns AI off | By design | Fail closed, now tested against a real server |
| 5. Slow reader holds a slot | Closed, with a bound | 10 s write deadline, 70 s total stream deadline, 2 concurrent requests per address |
| 6. `/health/ready` public, unbounded, opens a connection | Closed | One probe per 5 s, single-flight, 3 s deadline, bounded pool |
| 7. Chat responses name the provider | Closed | Field removed from API and UI. The model's own text may still name itself |
| 8. Container runs as root | Closed | UID 10001, code read-only |
| 9. CI has no PostgreSQL | Closed locally | Service added; a skipped test fails the run |
| 10. `postgast` has one maintainer | Open | Pinned, behind an interface, fails closed |
| 11. NVIDIA free eligibility not verified | Open (owner) | Not testable from code |
| 12. Half-open breaker has no trial owner | Open | Low impact; unchanged |

Also added:

- Production refuses to start without a trusted client IP header, or with
  `QUOTA_STORE=memory`.
- A refused start no longer prints settings values. Before this fix, the
  validation error echoed part of `SECRET_KEY` into the log.
- A 10 s deadline for request bodies (408).
- The web client now marks a stream that ends without `[DONE]` as cut off.

## 2. Changed files

| Area | Files |
|---|---|
| Health | `backend/app/api/health.py`, `core/readiness.py` (new), `core/dependencies.py`, `core/db.py` |
| Streaming and deadlines | `api/ai.py`, `middleware/write_deadline.py` (new), `middleware/body_limit.py`, `main.py` |
| Abuse controls | `core/usage.py`, `core/quota.py`, `api/ai.py` |
| Configuration and identity | `core/config.py`, `core/lifespan.py`, `middleware/rate_limit.py` |
| Tests | `tests/test_security_closure.py` (new), `conftest.py`, `test_health.py`, `test_security.py`, `test_deployment_hardening.py`, `core/test_config.py`, `ai/test_ai_api.py`, `sql/test_parser.py` |
| Image | `backend/Dockerfile`, `backend/.dockerignore`, `backend/constraints.txt` (new), `frontend/Dockerfile`, `frontend/.dockerignore` |
| CI | `.github/workflows/backend-tests.yml`, `lint.yml`, `build.yml` |
| Frontend | `types/api.ts`, `components/chat/{types.ts,MessageBubble.tsx,useChat.ts}`, `lib/api/ai.ts` and its test |
| Docs | `docs/api.md`, `docs/sql-parser.md`, `.env.example`, this report |

No new runtime dependency.

## 3. Test results

| Check | Result |
|---|---|
| Backend, Linux Python 3.11 and 3.12, PostgreSQL 16, no skips allowed | 333 passed on each |
| Backend, Windows Python 3.12, PostgreSQL 16 | 333 passed |
| Coverage of `app` | 98% (3.11), 99% (3.12) |
| `ruff`, `black --check`, `mypy app` | Clean |
| Frontend tests | 22 passed |
| Frontend type-check, lint, format check, production build | Clean |

Database tests cover: 40 concurrent requests across two store instances,
all-or-nothing rollback, restart persistence, UTC day rollover, 7-day retention,
a locked table, and an unreachable server.

Slow-reader tests use real sockets. With both deadlines disabled, three of them
fail, so they exercise the fix.

Production container with PostgreSQL:

- Runs as `uid=10001`, reports healthy, stops in 1.5 s with exit code 0.
- `/api/v1/ai/providers` and `/docs` return 404.
- Per-address and global limits held, and stayed spent after a restart.
- Stored scopes contain no raw IP address.
- With the database stopped: chat 503, readiness 503, `/health` 200.
- No key or database password in the logs.

The limit run used the image built before the last one-line configuration fix
(hiding input values in errors). The final image was rebuilt and checked for
refused start, health and readiness.

Two tests failed intermittently on a loaded machine because their time limits were
too tight. Both were fixed, followed by six consecutive clean runs.

Not done: browser end-to-end test, deployed smoke test, calls to real providers,
load test, test against Neon.

## 4. CI evidence

Configured, **not yet executed on GitHub**:

- `backend-tests.yml`: PostgreSQL 16 service, `TEST_DATABASE_URL` and
  `REQUIRE_DATABASE_TESTS=1`. With that flag, any skipped test fails the run.
- `lint.yml`: `npm audit` and `pip-audit` now fail the job. New job builds the
  image, rejects UID 0, and runs Trivy (fixable HIGH and CRITICAL, and secrets).

Local proof that the skip gate works: with the flag set and no database URL, the
run exited 1.

Neither workflow deploys. Render and Vercel deploy through their own Git
integrations, so a failing check does not stop them unless branch protection does.

## 5. Dependencies and container

| Scope | Result |
|---|---|
| `pip-audit`, runtime | No known vulnerabilities |
| `pip-audit`, development | No known vulnerabilities |
| `npm audit` | 0 |
| Trivy, Python packages in the image | Clean |
| Trivy, secrets in the image | None found |
| Trivy, fixable HIGH or CRITICAL | None (gate exit 0) |
| Trivy, Debian 13.8 packages, no fix available | 0 CRITICAL, 53 HIGH findings (16 CVEs), 83 MEDIUM, 68 LOW, 29 UNKNOWN |
| `gitleaks` on the uncommitted diff | No leaks |

Unfixed HIGH CVEs:

| Package | CVEs |
|---|---|
| util-linux family | CVE-2026-76642, -78408, -78409, -78410 |
| libc6, libc-bin | CVE-2026-146838 |
| libsqlite3-0 | CVE-2026-119373, -119374, -119379, -119586, -154739, -154740 |
| libsystemd0, libudev1 | CVE-2026-16742 |
| dpkg | CVE-2026-91094 |
| libacl1 | CVE-2026-54369 |
| ncurses | CVE-2025-69720 |
| perl-base | CVE-2026-9538 (fix deferred) |

Whether each is reachable from this application was not analysed. Running as a
non-root user limits what a local flaw could do. Rebuild regularly: the
Dockerfile applies OS updates at build time.

Runtime transitive versions are pinned in `backend/constraints.txt`, without
hashes. The base image tag is not pinned by digest. The frontend image was built
and checked for non-root but **not scanned**.

## 6. Proxy trust

Read-only requests to the live service on 2026-12-27:

| Request | Result |
|---|---|
| Forged `CF-Connecting-IP`, any letter case | 403 `error code: 1000` |
| Same, sent to the resolved edge IP | 403 |
| Same, over plain HTTP | 403 |
| Forged `X-Forwarded-For`, `True-Client-IP`, `X-Real-IP` | 200, passed through |

So on Render only `CF-Connecting-IP` is accepted. `X-Real-IP` and
`X-Forwarded-For` are forgeable there. A repeated header is treated as
unverified.

**Limitation:** origin protection cannot be proven. The app cannot verify that a
request came through Cloudflare. If a route to the instance ever bypasses the
edge (including Render's private network), a client can choose its own address and
escape the per-address limits. The global daily budget still applies. Render does
not document this behaviour, and a
[search](https://github.com/johnbeynon/header-test) found only community reports.

## 7. Remaining risks

1. The live service until the owner acts.
2. Unfixed OS CVEs (section 5).
3. Origin bypass, if one exists (section 6).
4. Two addresses can hold all four slots for up to 70 s at a time.
5. Four addresses can use up the day's budget, so others get nothing.
6. The session ID is chosen by the client. It is a courtesy limit, not protection.
7. Per-minute and concurrency limits are per instance and reset on restart.
8. Behind one NAT, users share the per-address limits.
9. No header-read deadline in uvicorn. `--limit-concurrency 100` bounds memory,
   but 100 idle connections would make the service answer 503, health included.
10. A stalled socket is closed by the app, but the kernel may keep it until
    buffered data is dropped.
11. A sleeping Neon database may make the first request fail closed.
12. Rotating `SECRET_KEY` resets per-address and per-session counters.
13. Parsing is not authorization. No SQL gate exists and nothing executes SQL.

## 8. Owner actions before deployment

Now:

1. Suspend the Render service, or delete the five provider keys and redeploy.
2. Revoke and reissue all five keys at the providers.

Before deploying:

3. Approve commit and push. Confirm both workflows pass on GitHub.
4. Make `backend-tests`, `lint` and the image scan required checks on `main`.
5. In the Render dashboard set:
   - `BACKEND_ENV=production` (without it, none of the startup checks apply)
   - `SECRET_KEY`: at least 16 random characters, kept stable
   - `CLIENT_IP_HEADER=CF-Connecting-IP`
   - `DATABASE_URL`: the Neon string; the role needs `CREATE` in its schema
   - `QUOTA_STORE=database`
   - `ALLOWED_ORIGINS=https://db-pilot-ai.vercel.app`
   - a `:free` `OPENROUTER_MODEL`, and optionally `ADMIN_TOKEN`

   If a required value is wrong the new deploy fails to start and Render keeps
   the **old, exposed** version running. This is why step 1 comes first.

After deploying:

6. Confirm the health URL shows only `UP` or `DOWN`, and `/health/ready` is 200.
7. Send 11 quick chat requests from one network; the 11th must be refused while
   another network still works. Check logs for `client_ip_header_unusable`.
8. Restart the service and confirm the counters in `ai_usage_daily` remain.
9. Run `select version();` on Neon and record it before Phase 2.

## 9. Independent review

One review of the application, test and frontend changes. Container and workflow
files were outside its scope. It was not re-run after the fixes.

| Finding | Severity | Outcome |
|---|---|---|
| `onrender.com` is a direct origin, so the IP header is forgeable | High | **Rejected as stated**: that host is the public edge and returned 403 for a forged header. The unproven-origin limitation remains |
| One address can hold all slots with a drip reader | Medium | Fixed: 2 concurrent requests per address |
| Session limit is client-controlled | Medium | Accepted and documented |
| No test drives a real upstream through the deadlines | Medium | Fixed: test added |
| Database tests can skip silently | Medium | CI sets the gate; run here with it set |

It found no defect in the readiness probe, the counter transaction, provider
secrecy, the production startup check or the write deadline placement.
