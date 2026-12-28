# AGENTWISE Architecture

## Shape

```
Next.js (TypeScript) ──REST/JWT──> FastAPI ──SQLAlchemy──> SQLite (local) / PostgreSQL (prod)
                                      │
                                      ├─ eval execution: Redis queue + worker (optional)
                                      └─ in-process BackgroundTasks fallback (demo / free tier)
Agents / SDKs ──X-API-Key──> POST /ingest/traces (rate-limited)
```

One repo, two deployables (`frontend/`, `backend/`), Docker Compose for the full local stack
(Postgres + Redis + API + worker + web).

## Data model

`users`, `workspaces`, `memberships` (owner/member/viewer), `api_keys` (hash only),
`traces`, `datasets`, `dataset_cases`, `eval_runs`, `eval_results`, `reviews`.
Every tenant-owned row carries `workspace_id`; every query is scoped by it.

## Key decisions

- **Workspace isolation returns 404, not 403**, for non-members: existence of another
  tenant's workspace is not leaked. Role violations inside your own workspace return 403.
  Both behaviours are tested.
- **API keys**: `aw_live_…` plaintext shown once; only SHA-256 hash + display prefix stored.
  Revocation is a flag checked on every ingest. Per-key in-memory rate limit
  (default 120/min; move to Redis counters when running multiple API replicas).
- **Passwords**: PBKDF2-HMAC-SHA256, 240k iterations, per-user salt. **Sessions**: HS256 JWT,
  7-day expiry, secret from env. No secrets in code; dev default is labelled as such.
- **Eval execution**: `execute_run` is one function with three triggers — synchronous
  (`sync: true`, used by the demo button and tests), FastAPI BackgroundTasks (default),
  or a Redis list consumed by `python -m app.worker`. Same code path, so behaviour cannot
  drift between demo and production. Run status and errors are persisted on the run row;
  failures are surfaced, never swallowed.
- **Checks before judge**: deterministic checks (exact/contains/regex/JSON/latency/cost) are
  cheap, reproducible and explainable. Judge modes: `mock` = keyword overlap, labelled
  everywhere; `external` = Gemini/Groq free-tier via env (`JUDGE_PROVIDER`, key, `JUDGE_MODEL`)
  with labelled mock fallback on missing key/provider error, so runs never hard-fail on a judge.
- **Judge calibration before trust**: 16 hand-labelled cases (incl. paraphrase and
  keyword-stuffing hard cases) measure agreement/precision/recall/confusion. Mock judge:
  75% agreement — reported, not hidden. Re-run with `mode=external` to calibrate a real judge.
- **CI eval gate**: golden-set pass rate + calibration agreement thresholds in
  `backend/scripts/eval_gate.py`, wired into GitHub Actions; a regression fails the build.
- **Failure taxonomy**: every failed check maps to a category (content/format/latency/cost/
  unsupported/empty/low-judge); per-run report exports as JSON or Markdown.
- **Analytics + export**: p50/p95 latency, tokens, cost and error rate per agent version;
  traces export as OpenTelemetry-shaped JSON for Langfuse/OTel-style backends, no paid account.
- **Demo agent**: rule-based football scout, deterministic, with intentional v1 failures
  (vague answer, invalid JSON, unsupported claim, slow latency) that v2 fixes. This makes
  regression compare demonstrable offline and reproducible in tests.
- **SQLite locally, PostgreSQL in production**: SQLAlchemy models are dialect-portable;
  `DATABASE_URL` switches engines, `postgres://` URLs are normalised for Neon/Render.
  JSON columns hold tool calls, checks and metadata — queryable enough at MVP scale,
  with a clear path to typed tables if trace volume grows.
- **No billing, no multi-language SDKs, no websockets in MVP**: scope locked to the
  trace → dataset → eval → compare → review loop. Dashboard polls/refreshes on action.

## Failure modes handled

- Redis configured but unreachable → eval falls back to in-process instead of hard-failing.
- Eval crash mid-run → run marked `failed` with the error text stored.
- Invalid regex / unparseable import → check/import fails with a named reason, not a 500.
- Revoked or wrong API key → 401; ingestion flood → 429.
- Cross-workspace IDs in URLs → 404 (tested for traces, datasets, runs, reviews, members).

## Known limits (honest)

- Rate limiter and JWT are single-instance friendly; horizontal scaling needs Redis counters
  and shared secret management (already env-based).
- Mock judge is not semantic (75% calibration agreement); real judge quality depends on the
  provider/model plugged in and must be re-calibrated per model change.
- Trace search is substring `ILIKE`, not full-text/vector search.
- No pagination cursors yet (limit-capped lists); fine at demo scale.
