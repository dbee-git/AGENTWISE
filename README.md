# AGENTWISE — LLM Agent Evaluation & Observability

Know if your agent is actually good, what broke between versions, and what each run costs.

AGENTWISE ingests agent traces, runs golden-dataset evals (deterministic checks + a clearly
labelled mock judge), diffs two runs for regressions, and queues failures for human review.
Built by Thiphees Priyan R as a production-style full-stack AI platform.

> **Honest labelling:** the one-click demo uses a synthetic football-scout agent and seeded
> demo data with intentional v1 failures. There are no fake customers and no invented metrics.
> The "mock judge" is keyword overlap, not an LLM, and is labelled as such everywhere it appears.

## Features

- **Auth + workspaces + roles** — owner / member / viewer, enforced server-side; workspace
  isolation covered by tests (cross-workspace access returns 404).
- **Hashed API keys** — shown once, SHA-256 hash at rest, revocable, per-key ingestion rate limit.
- **Trace ingestion** — `POST /ingest/traces` with agent name/version, input, output, tool calls,
  latency, tokens, cost, status, metadata. List / filter / detail in the dashboard.
- **Datasets** — create, add cases (input, expected, checks), import JSON or CSV.
- **Eval runs** — async via Redis worker when `REDIS_URL` is set, in-process fallback otherwise.
  Deterministic checks: exact, contains, not-contains, regex, JSON-valid, latency and cost
  thresholds. Optional mock judge with a documented interface for a real LLM judge.
- **Regression compare** — pass-rate / score / latency / cost deltas, newly failing and newly
  passing cases named with both outputs.
- **Human review queue** — failed cases auto-queued; approve / reject / annotate.
- **One-click demo** — seeded synthetic workspace + football scout agent; run eval v1 → v2 →
  compare, no external LLM key needed.

## Stack

Next.js + TypeScript frontend · FastAPI backend · SQLAlchemy (SQLite local, PostgreSQL in
production) · optional Redis worker · Docker Compose · GitHub Actions CI · pytest.

## Run locally (no Docker)

Backend:

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000
```

Frontend (second terminal):

```bash
cd frontend
npm install
npm run dev   # http://localhost:3000
```

Open http://localhost:3000 and click **One-click demo**, then Run eval v1 → Run eval v2 → Compare.

## Run with Docker (PostgreSQL + Redis + worker)

```bash
docker compose up --build
# web http://localhost:3000 · api http://localhost:8000/docs
```

## Tests

```bash
cd backend && python -m pytest tests -q
cd frontend && npm run typecheck && npm run build
```

## Free-tier deploy plan (₹0)

| Piece | Service | Notes |
|---|---|---|
| Frontend | Vercel Hobby | `NEXT_PUBLIC_API_URL` → Render API URL |
| API + worker | Render free web service | in-process eval fallback; worker optional |
| PostgreSQL | Neon free | set `DATABASE_URL` |
| Redis (optional) | Upstash free | set `REDIS_URL`; skip it and evals still run in-process |

Set `JWT_SECRET` to a long random string and `CORS_ORIGINS` to the Vercel domain in production.
Free tiers sleep/cold-start; the demo flow still works after wake-up.

## API sketch

```
POST /demo/seed                                  one-click synthetic demo
POST /auth/register | /auth/login
POST /ingest/traces            (X-API-Key)       trace ingestion, rate-limited
GET  /workspaces/{id}/traces|datasets|eval-runs|reviews|overview
POST /workspaces/{id}/eval-runs                  {dataset_id, agent_version, sync?}
GET  /workspaces/{id}/compare?run_a=&run_b=      regression diff
PATCH /workspaces/{id}/reviews/{id}              approve / reject / annotate
```

Full interactive docs at `/docs` on the API.

See [ARCHITECTURE.md](ARCHITECTURE.md) for design decisions and [INTERVIEW.md](INTERVIEW.md)
for how to defend them.
