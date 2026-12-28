import csv
import io
import json
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .db import Base, SessionLocal, engine, get_db
from .evals import DEMO_CASES, DEMO_TRACES, demo_agent_answer, run_checks
from .llmops import (calibration_report, failure_categories, failure_report,
                     failure_report_markdown, judge, otel_export, run_analytics,
                     trace_analytics)
from .models import (ApiKey, Dataset, DatasetCase, EvalResult, EvalRun,
                     Membership, Review, Trace, User, Workspace, now)
from .security import (create_token, decode_token, hash_api_key, hash_password,
                       new_api_key, verify_password)

from contextlib import asynccontextmanager


@asynccontextmanager
async def lifespan(_app):
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(title="AGENTWISE API", version="0.1.0", lifespan=lifespan,
              description="LLM agent evaluation & observability. Demo data is synthetic and labelled.")
_DEFAULT_CORS_ORIGINS = "https://agentwise-seven.vercel.app,http://localhost:3000"
_cors_origins = [
    origin.strip()
    for origin in os.environ.get("CORS_ORIGINS", _DEFAULT_CORS_ORIGINS).split(",")
    if origin.strip() and origin.strip() != "*"
] or _DEFAULT_CORS_ORIGINS.split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True, allow_methods=["*"], allow_headers=["*"],
)

RATE_LIMIT_PER_MIN = int(os.environ.get("INGEST_RATE_LIMIT_PER_MIN", "120"))
_rate_buckets: dict[str, deque] = defaultdict(deque)
_rate_lock = threading.Lock()


def rate_limit(key_id: str):
    cutoff = time.time() - 60
    with _rate_lock:
        bucket = _rate_buckets[key_id]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= RATE_LIMIT_PER_MIN:
            raise HTTPException(429, "ingestion rate limit exceeded")
        bucket.append(time.time())



# --- schemas ------------------------------------------------------------------
class RegisterIn(BaseModel):
    email: str
    password: str = Field(min_length=8)
    name: str = ""
    workspace_name: str = "My Workspace"


class LoginIn(BaseModel):
    email: str
    password: str


class WorkspaceIn(BaseModel):
    name: str


class MemberIn(BaseModel):
    email: str
    role: str = "member"


class ApiKeyIn(BaseModel):
    name: str = "default"


class TraceIn(BaseModel):
    agent_name: str
    agent_version: str = ""
    input: str = ""
    output: str = ""
    tool_calls: list = []
    latency_ms: float = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0
    status: str = "ok"
    metadata: dict = {}


class DatasetIn(BaseModel):
    name: str
    description: str = ""


class CaseIn(BaseModel):
    input: str
    expected: str = ""
    checks: list = []


class ImportIn(BaseModel):
    format: str  # json | csv
    content: str


class EvalRunIn(BaseModel):
    dataset_id: str
    name: str = ""
    agent_name: str = "demo-scout"
    agent_version: str = "v1"
    mode: str = "demo_agent"  # demo_agent | outputs
    judge_mode: str = "mock"  # none | mock | external
    outputs: dict = {}  # case_id -> {output, latency_ms, cost_usd}
    sync: bool = False


class ReviewIn(BaseModel):
    status: str  # approved | rejected | pending
    note: str = ""


# --- auth helpers ---------------------------------------------------------------
def current_user(authorization: str | None = Header(default=None),
                 db: Session = Depends(get_db)) -> User:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "missing bearer token")
    user_id = decode_token(authorization[7:])
    user = db.get(User, user_id) if user_id else None
    if not user:
        raise HTTPException(401, "invalid or expired token")
    return user


def membership(db: Session, workspace_id: str, user: User) -> Membership:
    m = db.scalar(select(Membership).where(
        Membership.workspace_id == workspace_id, Membership.user_id == user.id))
    if not m:
        raise HTTPException(404, "workspace not found")
    return m


def require_role(db: Session, workspace_id: str, user: User, roles: tuple[str, ...]) -> Membership:
    m = membership(db, workspace_id, user)
    if m.role not in roles:
        raise HTTPException(403, f"role {m.role} cannot do this; needs one of {roles}")
    return m


def slugify(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "workspace"
    return f"{base}-{secrets.token_hex(3)}"


def user_payload(user: User) -> dict:
    return {"id": user.id, "email": user.email, "name": user.name}


def workspace_payload(db: Session, ws: Workspace, user: User) -> dict:
    m = membership(db, ws.id, user)
    return {"id": ws.id, "name": ws.name, "slug": ws.slug, "is_demo": ws.is_demo, "role": m.role}


# --- auth & workspaces ----------------------------------------------------------
@app.get("/health")
def health():
    return {"status": "ok", "service": "agentwise-api"}


@app.post("/auth/register", status_code=201)
def register(body: RegisterIn, db: Session = Depends(get_db)):
    email = body.email.strip().lower()
    if "@" not in email:
        raise HTTPException(422, "invalid email")
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(409, "email already registered")
    user = User(email=email, name=body.name, password_hash=hash_password(body.password))
    db.add(user)
    db.flush()
    ws = Workspace(name=body.workspace_name, slug=slugify(body.workspace_name))
    db.add(ws)
    db.flush()
    db.add(Membership(workspace_id=ws.id, user_id=user.id, role="owner"))
    db.commit()
    return {"token": create_token(user.id), "user": user_payload(user),
            "workspace": workspace_payload(db, ws, user)}


@app.post("/auth/login")
def login(body: LoginIn, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == body.email.strip().lower()))
    if not user or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "incorrect email or password")
    return {"token": create_token(user.id), "user": user_payload(user)}


@app.get("/auth/me")
def me(user: User = Depends(current_user)):
    return user_payload(user)


@app.get("/workspaces")
def list_workspaces(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(Workspace).join(Membership).where(Membership.user_id == user.id)).all()
    return [workspace_payload(db, ws, user) for ws in rows]


@app.post("/workspaces", status_code=201)
def create_workspace(body: WorkspaceIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    ws = Workspace(name=body.name, slug=slugify(body.name))
    db.add(ws)
    db.flush()
    db.add(Membership(workspace_id=ws.id, user_id=user.id, role="owner"))
    db.commit()
    return workspace_payload(db, ws, user)


@app.get("/workspaces/{workspace_id}/members")
def list_members(workspace_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    membership(db, workspace_id, user)
    rows = db.execute(select(Membership, User).join(User, User.id == Membership.user_id)
                      .where(Membership.workspace_id == workspace_id)).all()
    return [{"user_id": u.id, "email": u.email, "name": u.name, "role": m.role} for m, u in rows]


@app.post("/workspaces/{workspace_id}/members", status_code=201)
def add_member(workspace_id: str, body: MemberIn, user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    require_role(db, workspace_id, user, ("owner",))
    if body.role not in ("owner", "member", "viewer"):
        raise HTTPException(422, "role must be owner, member or viewer")
    target = db.scalar(select(User).where(User.email == body.email.strip().lower()))
    if not target:
        raise HTTPException(404, "no registered user with that email")
    if db.scalar(select(Membership).where(Membership.workspace_id == workspace_id,
                                           Membership.user_id == target.id)):
        raise HTTPException(409, "already a member")
    db.add(Membership(workspace_id=workspace_id, user_id=target.id, role=body.role))
    db.commit()
    return {"user_id": target.id, "email": target.email, "role": body.role}


# --- API keys -------------------------------------------------------------------
@app.get("/workspaces/{workspace_id}/api-keys")
def list_api_keys(workspace_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_role(db, workspace_id, user, ("owner", "member"))
    keys = db.scalars(select(ApiKey).where(ApiKey.workspace_id == workspace_id)
                      .order_by(ApiKey.created_at.desc())).all()
    return [{"id": k.id, "name": k.name, "prefix": k.prefix, "revoked": k.revoked,
             "last_used_at": k.last_used_at, "created_at": k.created_at} for k in keys]


@app.post("/workspaces/{workspace_id}/api-keys", status_code=201)
def create_api_key(workspace_id: str, body: ApiKeyIn, user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    require_role(db, workspace_id, user, ("owner",))
    plaintext, prefix, key_hash = new_api_key()
    key = ApiKey(workspace_id=workspace_id, name=body.name, prefix=prefix, key_hash=key_hash)
    db.add(key)
    db.commit()
    return {"id": key.id, "name": key.name, "prefix": prefix, "api_key": plaintext,
            "warning": "Shown once. Store it now; only a hash is kept."}


@app.delete("/workspaces/{workspace_id}/api-keys/{key_id}")
def revoke_api_key(workspace_id: str, key_id: str, user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    require_role(db, workspace_id, user, ("owner",))
    key = db.scalar(select(ApiKey).where(ApiKey.id == key_id, ApiKey.workspace_id == workspace_id))
    if not key:
        raise HTTPException(404, "api key not found")
    key.revoked = True
    db.commit()
    return {"id": key.id, "revoked": True}


def workspace_from_api_key(db: Session, plaintext: str | None) -> Workspace:
    if not plaintext:
        raise HTTPException(401, "missing X-API-Key header")
    key = db.scalar(select(ApiKey).where(ApiKey.key_hash == hash_api_key(plaintext)))
    if not key or key.revoked:
        raise HTTPException(401, "invalid or revoked api key")
    rate_limit(key.id)
    key.last_used_at = now()
    db.commit()
    return db.get(Workspace, key.workspace_id)


# --- traces ---------------------------------------------------------------------
def trace_payload(t: Trace) -> dict:
    return {"id": t.id, "workspace_id": t.workspace_id, "agent_name": t.agent_name,
            "agent_version": t.agent_version, "input": t.input_text, "output": t.output_text,
            "tool_calls": t.tool_calls, "latency_ms": t.latency_ms,
            "prompt_tokens": t.prompt_tokens, "completion_tokens": t.completion_tokens,
            "cost_usd": t.cost_usd, "status": t.status, "metadata": t.trace_metadata,
            "created_at": t.created_at}


def _store_trace(db: Session, workspace_id: str, body: TraceIn) -> Trace:
    trace = Trace(workspace_id=workspace_id, agent_name=body.agent_name,
                  agent_version=body.agent_version, input_text=body.input,
                  output_text=body.output, tool_calls=body.tool_calls,
                  latency_ms=body.latency_ms, prompt_tokens=body.prompt_tokens,
                  completion_tokens=body.completion_tokens, cost_usd=body.cost_usd,
                  status=body.status if body.status in ("ok", "error") else "ok",
                  trace_metadata=body.metadata)
    db.add(trace)
    db.commit()
    db.refresh(trace)
    return trace


@app.post("/ingest/traces", status_code=201)
def ingest_trace(body: TraceIn, x_api_key: str | None = Header(default=None),
                 db: Session = Depends(get_db)):
    ws = workspace_from_api_key(db, x_api_key)
    return trace_payload(_store_trace(db, ws.id, body))


@app.post("/workspaces/{workspace_id}/traces", status_code=201)
def create_trace(workspace_id: str, body: TraceIn, user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    require_role(db, workspace_id, user, ("owner", "member"))
    return trace_payload(_store_trace(db, workspace_id, body))


@app.get("/workspaces/{workspace_id}/traces")
def list_traces(workspace_id: str, agent_name: str | None = None, agent_version: str | None = None,
                status: str | None = None, q: str | None = None, limit: int = Query(100, le=500),
                user: User = Depends(current_user), db: Session = Depends(get_db)):
    membership(db, workspace_id, user)
    stmt = select(Trace).where(Trace.workspace_id == workspace_id)
    if agent_name:
        stmt = stmt.where(Trace.agent_name == agent_name)
    if agent_version:
        stmt = stmt.where(Trace.agent_version == agent_version)
    if status:
        stmt = stmt.where(Trace.status == status)
    if q:
        stmt = stmt.where(Trace.input_text.ilike(f"%{q}%") | Trace.output_text.ilike(f"%{q}%"))
    rows = db.scalars(stmt.order_by(Trace.created_at.desc()).limit(limit)).all()
    return [trace_payload(t) for t in rows]


@app.get("/workspaces/{workspace_id}/traces/{trace_id}")
def get_trace(workspace_id: str, trace_id: str, user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    membership(db, workspace_id, user)
    trace = db.scalar(select(Trace).where(Trace.id == trace_id, Trace.workspace_id == workspace_id))
    if not trace:
        raise HTTPException(404, "trace not found")
    return trace_payload(trace)


# --- datasets -------------------------------------------------------------------
def dataset_payload(db: Session, d: Dataset) -> dict:
    count = db.scalar(select(func.count()).select_from(DatasetCase)
                      .where(DatasetCase.dataset_id == d.id)) or 0
    return {"id": d.id, "workspace_id": d.workspace_id, "name": d.name,
            "description": d.description, "case_count": count, "created_at": d.created_at}


def case_payload(c: DatasetCase) -> dict:
    return {"id": c.id, "dataset_id": c.dataset_id, "input": c.input_text,
            "expected": c.expected, "checks": c.checks, "created_at": c.created_at}


def _get_dataset(db: Session, workspace_id: str, dataset_id: str) -> Dataset:
    d = db.scalar(select(Dataset).where(Dataset.id == dataset_id,
                                        Dataset.workspace_id == workspace_id))
    if not d:
        raise HTTPException(404, "dataset not found")
    return d


@app.post("/workspaces/{workspace_id}/datasets", status_code=201)
def create_dataset(workspace_id: str, body: DatasetIn, user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    require_role(db, workspace_id, user, ("owner", "member"))
    d = Dataset(workspace_id=workspace_id, name=body.name, description=body.description)
    db.add(d)
    db.commit()
    return dataset_payload(db, d)


@app.get("/workspaces/{workspace_id}/datasets")
def list_datasets(workspace_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    membership(db, workspace_id, user)
    rows = db.scalars(select(Dataset).where(Dataset.workspace_id == workspace_id)
                      .order_by(Dataset.created_at.desc())).all()
    return [dataset_payload(db, d) for d in rows]


@app.get("/workspaces/{workspace_id}/datasets/{dataset_id}/cases")
def list_cases(workspace_id: str, dataset_id: str, user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    membership(db, workspace_id, user)
    _get_dataset(db, workspace_id, dataset_id)
    rows = db.scalars(select(DatasetCase).where(DatasetCase.dataset_id == dataset_id)
                      .order_by(DatasetCase.created_at)).all()
    return [case_payload(c) for c in rows]


@app.post("/workspaces/{workspace_id}/datasets/{dataset_id}/cases", status_code=201)
def add_case(workspace_id: str, dataset_id: str, body: CaseIn, user: User = Depends(current_user),
             db: Session = Depends(get_db)):
    require_role(db, workspace_id, user, ("owner", "member"))
    _get_dataset(db, workspace_id, dataset_id)
    case = DatasetCase(dataset_id=dataset_id, workspace_id=workspace_id, input_text=body.input,
                       expected=body.expected, checks=body.checks)
    db.add(case)
    db.commit()
    return case_payload(case)


@app.post("/workspaces/{workspace_id}/datasets/{dataset_id}/import", status_code=201)
def import_cases(workspace_id: str, dataset_id: str, body: ImportIn,
                 user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_role(db, workspace_id, user, ("owner", "member"))
    _get_dataset(db, workspace_id, dataset_id)
    rows: list[dict] = []
    try:
        if body.format == "json":
            data = json.loads(body.content)
            rows = data if isinstance(data, list) else data.get("cases", [])
        elif body.format == "csv":
            rows = list(csv.DictReader(io.StringIO(body.content)))
        else:
            raise HTTPException(422, "format must be json or csv")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(422, f"could not parse {body.format}: {exc}")
    created = 0
    for row in rows:
        checks = row.get("checks") or []
        if isinstance(checks, str) and checks:
            try:
                checks = json.loads(checks)
            except Exception:
                checks = []
        if not row.get("input"):
            continue
        db.add(DatasetCase(dataset_id=dataset_id, workspace_id=workspace_id,
                           input_text=str(row["input"]), expected=str(row.get("expected", "")),
                           checks=checks))
        created += 1
    db.commit()
    return {"imported": created}


# --- eval runs ------------------------------------------------------------------
def run_payload(r: EvalRun) -> dict:
    return {"id": r.id, "workspace_id": r.workspace_id, "dataset_id": r.dataset_id,
            "name": r.name, "agent_name": r.agent_name, "agent_version": r.agent_version,
            "mode": r.mode, "judge_mode": r.judge_mode, "status": r.status,
            "total_cases": r.total_cases, "passed_cases": r.passed_cases,
            "pass_rate": r.pass_rate, "avg_score": r.avg_score,
            "avg_latency_ms": r.avg_latency_ms, "total_cost_usd": r.total_cost_usd,
            "error": r.error, "created_at": r.created_at, "finished_at": r.finished_at}


def execute_run(run_id: str, outputs: dict | None = None):
    """Worker body. Runs in-process (BackgroundTasks) by default; if REDIS_URL
    is set, runs are pushed to a Redis list for `python -m app.worker`."""
    db = SessionLocal()
    try:
        run = db.get(EvalRun, run_id)
        if not run:
            return
        run.status = "running"
        db.commit()
        cases = db.scalars(select(DatasetCase).where(DatasetCase.dataset_id == run.dataset_id)
                           .order_by(DatasetCase.created_at)).all()
        outputs = outputs or {}
        passed = 0
        scores, latencies, total_cost = [], [], 0.0
        for case in cases:
            if run.mode == "outputs" and case.id in outputs:
                supplied = outputs[case.id]
                output = str(supplied.get("output", ""))
                latency = float(supplied.get("latency_ms", 0))
                cost = float(supplied.get("cost_usd", 0))
            else:
                answer = demo_agent_answer(case.input_text, run.agent_version)
                output, latency, cost = answer["output"], answer["latency_ms"], answer["cost_usd"]
            check_results = run_checks(output, case.expected, case.checks or [], latency, cost)
            case_passed = all(c["passed"] for c in check_results)
            score = (sum(c["passed"] for c in check_results) / len(check_results)) if check_results else 0
            judge_score, judge_note = (None, "")
            if run.judge_mode in ("mock", "external"):
                judge_score, judge_note = judge(output, case.expected, run.judge_mode)
            result = EvalResult(run_id=run.id, workspace_id=run.workspace_id, case_id=case.id,
                                output_text=output, passed=case_passed, score=round(score, 3),
                                check_results=check_results, judge_score=judge_score,
                                judge_note=judge_note, latency_ms=latency, cost_usd=cost)
            db.add(result)
            db.flush()
            if not case_passed:
                db.add(Review(workspace_id=run.workspace_id, result_id=result.id))
            passed += int(case_passed)
            scores.append(score)
            latencies.append(latency)
            total_cost += cost
        run.total_cases = len(cases)
        run.passed_cases = passed
        run.pass_rate = round(passed / len(cases), 4) if cases else 0
        run.avg_score = round(sum(scores) / len(scores), 4) if scores else 0
        run.avg_latency_ms = round(sum(latencies) / len(latencies), 1) if latencies else 0
        run.total_cost_usd = round(total_cost, 6)
        run.status = "completed"
        run.finished_at = now()
        db.commit()
    except Exception as exc:  # surfaced on the run, never silently swallowed
        db.rollback()
        run = db.get(EvalRun, run_id)
        if run:
            run.status = "failed"
            run.error = str(exc)
            run.finished_at = now()
            db.commit()
    finally:
        db.close()


def enqueue_run(run_id: str, outputs: dict, background: BackgroundTasks) -> str:
    redis_url = os.environ.get("REDIS_URL")
    if redis_url:
        try:
            import redis as redis_lib
            client = redis_lib.from_url(redis_url)
            client.rpush("agentwise:eval_runs", json.dumps({"run_id": run_id, "outputs": outputs}))
            return "redis"
        except Exception:
            pass  # fall back to in-process so the demo never hard-fails
    background.add_task(execute_run, run_id, outputs)
    return "in_process"


@app.post("/workspaces/{workspace_id}/eval-runs", status_code=201)
def create_eval_run(workspace_id: str, body: EvalRunIn, background: BackgroundTasks,
                    user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_role(db, workspace_id, user, ("owner", "member"))
    _get_dataset(db, workspace_id, body.dataset_id)
    if body.mode not in ("demo_agent", "outputs"):
        raise HTTPException(422, "mode must be demo_agent or outputs")
    if body.judge_mode not in ("none", "mock", "external"):
        raise HTTPException(422, "judge_mode must be none, mock or external")
    run = EvalRun(workspace_id=workspace_id, dataset_id=body.dataset_id,
                  name=body.name or f"{body.agent_name} {body.agent_version} eval",
                  agent_name=body.agent_name, agent_version=body.agent_version,
                  mode=body.mode, judge_mode=body.judge_mode)
    db.add(run)
    db.commit()
    db.refresh(run)
    if body.sync:
        execute_run(run.id, body.outputs)
        db.refresh(run)
        queue = "sync"
    else:
        queue = enqueue_run(run.id, body.outputs, background)
    payload = run_payload(run)
    payload["queue"] = queue
    return payload


@app.get("/workspaces/{workspace_id}/eval-runs")
def list_eval_runs(workspace_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    membership(db, workspace_id, user)
    rows = db.scalars(select(EvalRun).where(EvalRun.workspace_id == workspace_id)
                      .order_by(EvalRun.created_at.desc())).all()
    return [run_payload(r) for r in rows]


def _get_run(db: Session, workspace_id: str, run_id: str) -> EvalRun:
    run = db.scalar(select(EvalRun).where(EvalRun.id == run_id, EvalRun.workspace_id == workspace_id))
    if not run:
        raise HTTPException(404, "eval run not found")
    return run


@app.get("/workspaces/{workspace_id}/eval-runs/{run_id}")
def get_eval_run(workspace_id: str, run_id: str, user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    membership(db, workspace_id, user)
    run = _get_run(db, workspace_id, run_id)
    results = db.scalars(select(EvalResult).where(EvalResult.run_id == run_id)
                         .order_by(EvalResult.created_at)).all()
    payload = run_payload(run)
    payload["results"] = [{
        "id": r.id, "case_id": r.case_id, "output": r.output_text, "passed": r.passed,
        "score": r.score, "check_results": r.check_results, "judge_score": r.judge_score,
        "judge_note": r.judge_note, "latency_ms": r.latency_ms, "cost_usd": r.cost_usd,
        "failure_categories": failure_categories(r.check_results or [], r.judge_score),
    } for r in results]
    return payload


@app.get("/workspaces/{workspace_id}/compare")
def compare_runs(workspace_id: str, run_a: str, run_b: str,
                 user: User = Depends(current_user), db: Session = Depends(get_db)):
    membership(db, workspace_id, user)
    a = _get_run(db, workspace_id, run_a)
    b = _get_run(db, workspace_id, run_b)
    if a.dataset_id != b.dataset_id:
        raise HTTPException(422, "runs must share a dataset to compare case-by-case")
    results_a = {r.case_id: r for r in db.scalars(select(EvalResult).where(EvalResult.run_id == a.id))}
    results_b = {r.case_id: r for r in db.scalars(select(EvalResult).where(EvalResult.run_id == b.id))}
    cases = {c.id: c for c in db.scalars(select(DatasetCase).where(DatasetCase.dataset_id == a.dataset_id))}
    newly_failing, newly_passing = [], []
    for case_id, rb in results_b.items():
        ra = results_a.get(case_id)
        if not ra:
            continue
        entry = {"case_id": case_id, "input": cases[case_id].input_text if case_id in cases else "",
                 "output_a": ra.output_text, "output_b": rb.output_text}
        if ra.passed and not rb.passed:
            newly_failing.append(entry)
        if not ra.passed and rb.passed:
            newly_passing.append(entry)
    return {
        "run_a": run_payload(a), "run_b": run_payload(b),
        "pass_rate_delta": round(b.pass_rate - a.pass_rate, 4),
        "avg_score_delta": round(b.avg_score - a.avg_score, 4),
        "avg_latency_ms_delta": round(b.avg_latency_ms - a.avg_latency_ms, 1),
        "total_cost_usd_delta": round(b.total_cost_usd - a.total_cost_usd, 6),
        "newly_failing": newly_failing, "newly_passing": newly_passing,
    }


# --- review queue -----------------------------------------------------------------
@app.get("/workspaces/{workspace_id}/reviews")
def list_reviews(workspace_id: str, status: str | None = None,
                 user: User = Depends(current_user), db: Session = Depends(get_db)):
    membership(db, workspace_id, user)
    stmt = (select(Review, EvalResult, DatasetCase)
            .join(EvalResult, EvalResult.id == Review.result_id)
            .join(DatasetCase, DatasetCase.id == EvalResult.case_id)
            .where(Review.workspace_id == workspace_id))
    if status:
        stmt = stmt.where(Review.status == status)
    rows = db.execute(stmt.order_by(Review.created_at.desc())).all()
    return [{"id": rev.id, "status": rev.status, "note": rev.note, "result_id": res.id,
             "run_id": res.run_id, "case_id": case.id, "input": case.input_text,
             "expected": case.expected, "output": res.output_text, "score": res.score,
             "check_results": res.check_results, "created_at": rev.created_at}
            for rev, res, case in rows]


@app.patch("/workspaces/{workspace_id}/reviews/{review_id}")
def update_review(workspace_id: str, review_id: str, body: ReviewIn,
                  user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_role(db, workspace_id, user, ("owner", "member"))
    if body.status not in ("approved", "rejected", "pending"):
        raise HTTPException(422, "status must be approved, rejected or pending")
    review = db.scalar(select(Review).where(Review.id == review_id,
                                            Review.workspace_id == workspace_id))
    if not review:
        raise HTTPException(404, "review not found")
    review.status = body.status
    review.note = body.note
    review.reviewer_id = user.id
    db.commit()
    return {"id": review.id, "status": review.status, "note": review.note}



# --- LLMOps: analytics, calibration, failure report, trace export -----------------
@app.get("/workspaces/{workspace_id}/analytics")
def analytics(workspace_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    membership(db, workspace_id, user)
    traces = db.scalars(select(Trace).where(Trace.workspace_id == workspace_id)).all()
    runs = db.scalars(select(EvalRun).where(EvalRun.workspace_id == workspace_id)
                      .order_by(EvalRun.created_at.desc())).all()
    return {"traces": trace_analytics(list(traces)), "eval_runs": run_analytics(list(runs))}


@app.get("/workspaces/{workspace_id}/judge/calibration")
def judge_calibration(workspace_id: str, mode: str = "mock", threshold: float = 0.5,
                      user: User = Depends(current_user), db: Session = Depends(get_db)):
    membership(db, workspace_id, user)
    if mode not in ("mock", "external"):
        raise HTTPException(422, "mode must be mock or external")
    return calibration_report(mode, threshold)


@app.get("/workspaces/{workspace_id}/eval-runs/{run_id}/failure-report")
def get_failure_report(workspace_id: str, run_id: str, format: str = "json",
                       user: User = Depends(current_user), db: Session = Depends(get_db)):
    membership(db, workspace_id, user)
    run = _get_run(db, workspace_id, run_id)
    results = db.scalars(select(EvalResult).where(EvalResult.run_id == run_id)
                         .order_by(EvalResult.created_at)).all()
    cases = {c.id: c for c in db.scalars(select(DatasetCase)
                                         .where(DatasetCase.dataset_id == run.dataset_id))}
    rows = [{"case_id": r.case_id, "input": cases[r.case_id].input_text if r.case_id in cases else "",
             "output": r.output_text, "passed": r.passed, "score": r.score,
             "check_results": r.check_results, "judge_score": r.judge_score,
             "judge_note": r.judge_note, "latency_ms": r.latency_ms, "cost_usd": r.cost_usd}
            for r in results]
    report = failure_report(run_payload(run), rows)
    if format == "markdown":
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse(failure_report_markdown(report), media_type="text/markdown")
    return report


@app.get("/workspaces/{workspace_id}/trace-export")
def export_traces(workspace_id: str, format: str = "otel", limit: int = Query(500, le=2000),
                  user: User = Depends(current_user), db: Session = Depends(get_db)):
    membership(db, workspace_id, user)
    traces = list(db.scalars(select(Trace).where(Trace.workspace_id == workspace_id)
                             .order_by(Trace.created_at.desc()).limit(limit)).all())
    if format == "otel":
        return otel_export(traces)
    if format == "json":
        return {"traces": [trace_payload(t) for t in traces]}
    raise HTTPException(422, "format must be otel or json")


# --- overview & demo ---------------------------------------------------------------
@app.get("/workspaces/{workspace_id}/overview")
def overview(workspace_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    membership(db, workspace_id, user)
    trace_count = db.scalar(select(func.count()).select_from(Trace)
                            .where(Trace.workspace_id == workspace_id)) or 0
    error_count = db.scalar(select(func.count()).select_from(Trace)
                            .where(Trace.workspace_id == workspace_id, Trace.status == "error")) or 0
    avg_latency = db.scalar(select(func.avg(Trace.latency_ms))
                            .where(Trace.workspace_id == workspace_id)) or 0
    total_cost = db.scalar(select(func.sum(Trace.cost_usd))
                           .where(Trace.workspace_id == workspace_id)) or 0
    dataset_count = db.scalar(select(func.count()).select_from(Dataset)
                              .where(Dataset.workspace_id == workspace_id)) or 0
    run_count = db.scalar(select(func.count()).select_from(EvalRun)
                          .where(EvalRun.workspace_id == workspace_id)) or 0
    pending_reviews = db.scalar(select(func.count()).select_from(Review)
                                .where(Review.workspace_id == workspace_id,
                                       Review.status == "pending")) or 0
    latest = db.scalar(select(EvalRun).where(EvalRun.workspace_id == workspace_id,
                                             EvalRun.status == "completed")
                       .order_by(EvalRun.created_at.desc()))
    return {"trace_count": trace_count, "error_count": error_count,
            "avg_latency_ms": round(float(avg_latency), 1),
            "total_cost_usd": round(float(total_cost), 4),
            "dataset_count": dataset_count, "eval_run_count": run_count,
            "pending_reviews": pending_reviews,
            "latest_run": run_payload(latest) if latest else None}


@app.post("/demo/seed", status_code=201)
def seed_demo(db: Session = Depends(get_db)):
    """One-click demo: fresh synthetic workspace, football scout agent data.

    No external LLM key needed. Everything seeded here is demo/synthetic.
    """
    suffix = secrets.token_hex(4)
    user = User(email=f"demo-{suffix}@agentwise.local", name="Demo User",
                password_hash=hash_password(secrets.token_urlsafe(24)))
    db.add(user)
    db.flush()
    ws = Workspace(name="Demo — Football Scout Agent", slug=slugify("demo-scout"), is_demo=True)
    db.add(ws)
    db.flush()
    db.add(Membership(workspace_id=ws.id, user_id=user.id, role="owner"))
    plaintext, prefix, key_hash = new_api_key()
    db.add(ApiKey(workspace_id=ws.id, name="demo-ingest", prefix=prefix, key_hash=key_hash))
    dataset = Dataset(workspace_id=ws.id, name="Scout Agent Golden Set (demo)",
                      description="Synthetic demo cases with intentional v1 failures. Not real customer data.")
    db.add(dataset)
    db.flush()
    for case in DEMO_CASES:
        db.add(DatasetCase(dataset_id=dataset.id, workspace_id=ws.id, input_text=case["input"],
                           expected=case["expected"], checks=case["checks"]))
    for trace in DEMO_TRACES:
        db.add(Trace(workspace_id=ws.id, agent_name=trace["agent_name"],
                     agent_version=trace["agent_version"], input_text=trace["input"],
                     output_text=trace["output"], tool_calls=trace["tool_calls"],
                     latency_ms=trace["latency_ms"], prompt_tokens=trace["prompt_tokens"],
                     completion_tokens=trace["completion_tokens"], cost_usd=trace["cost_usd"],
                     status=trace["status"], trace_metadata={"demo": True, "synthetic": True}))
    db.commit()
    return {"token": create_token(user.id), "user": user_payload(user),
            "workspace": workspace_payload(db, ws, user), "dataset_id": dataset.id,
            "demo_api_key": plaintext,
            "note": "Synthetic demo workspace. Run an eval with agent_version v1, then v2, and compare."}
