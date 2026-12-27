# AGENTWISE — Interview Defence Notes

## 30-second pitch

"AGENTWISE is an agent evaluation and observability platform. Teams send every agent run in
as a trace, keep a golden dataset of cases with expected behaviour, and run evals on each
prompt or model version. It diffs two runs to name regressions — pass rate, cost, latency,
and exactly which cases flipped — and queues failures for human review. The demo uses a
synthetic football scout agent with intentional v1 failures so you can watch v2 fix them."

## Questions you will get, and honest answers

**Why not just use LangSmith?**
Building it proves I understand the primitives: trace schema, eval design, regression
diffing, tenant isolation. It's an own implementation, positioned as a learning-grade
platform, not a LangSmith clone with fake customers.

**How do evals actually score?**
Deterministic checks first — exact, contains, regex, JSON validity, latency and cost
thresholds. They're reproducible and explainable. The judge layer is an interface; the
built-in one is a labelled mock (keyword overlap) because a real LLM judge costs money
and can itself hallucinate. A provider plugs in behind the same signature.

**How does async work?**
One `execute_run` function, three triggers: sync for demo/tests, BackgroundTasks by
default, Redis queue + separate worker when `REDIS_URL` is set. If Redis is down it
falls back in-process instead of failing. Run status and errors persist on the run row.

**How is multi-tenancy enforced?**
Every tenant row has `workspace_id`, every query scopes by it, membership is checked
server-side, and non-members get 404 so workspace existence doesn't leak. Roles:
viewer reads, member writes, owner manages keys/members. Isolation has dedicated tests.

**API key security?**
Plaintext shown once, SHA-256 hash at rest, display prefix only, revocable, per-key
rate limit on ingestion. Passwords are PBKDF2 with per-user salt; sessions are HS256 JWTs.

**SQLite in a "production" project?**
Local/demo only. Same SQLAlchemy models run on PostgreSQL via `DATABASE_URL`; Docker
Compose ships Postgres + Redis + worker. Neon/Render URL formats are normalised in code.

**What's synthetic here?**
The demo workspace, scout agent, traces and dataset — all labelled. v1 fails on purpose:
vague pressing answer, invalid JSON, unsupported 40-goals claim, slow latency. v2 fixes
them, which is what makes the compare view meaningful. No invented customers or metrics;
pass rates shown are computed live from the seeded cases.

**What would you build next?**
Real LLM judge provider, trace full-text search, pagination cursors, Python SDK,
webhook/CI regression gates (fail a PR when pass rate drops), and per-agent cost budgets.

**Weakest point?**
The mock judge isn't semantic, and the rate limiter is in-memory per instance. Both are
documented with the production path (provider judge, Redis counters).
