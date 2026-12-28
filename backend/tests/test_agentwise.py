import os
import tempfile

os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
os.environ["JWT_SECRET"] = "test-secret"
os.environ["INGEST_RATE_LIMIT_PER_MIN"] = "5"

from fastapi.testclient import TestClient  # noqa: E402

from app.db import Base, engine  # noqa: E402
from app.evals import demo_agent_answer, mock_judge, run_checks  # noqa: E402
from app.main import app  # noqa: E402

Base.metadata.create_all(bind=engine)
client = TestClient(app)


def register(email, workspace="WS"):
    r = client.post("/auth/register", json={
        "email": email, "password": "password123", "name": "T", "workspace_name": workspace})
    assert r.status_code == 201, r.text
    return r.json()


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_health():
    assert client.get("/health").json()["status"] == "ok"


def test_register_login_and_bad_password():
    data = register("owner@example.com", "Alpha")
    r = client.post("/auth/login", json={"email": "owner@example.com", "password": "password123"})
    assert r.status_code == 200
    r = client.post("/auth/login", json={"email": "owner@example.com", "password": "wrong-password"})
    assert r.status_code == 401
    r = client.get("/auth/me", headers=auth(data["token"]))
    assert r.json()["email"] == "owner@example.com"


def test_workspace_isolation():
    a = register("a@example.com", "A WS")
    b = register("b@example.com", "B WS")
    ws_a = a["workspace"]["id"]
    # B cannot see A's workspace resources at all (404, not 403: no existence leak)
    for path in [f"/workspaces/{ws_a}/traces", f"/workspaces/{ws_a}/datasets",
                 f"/workspaces/{ws_a}/eval-runs", f"/workspaces/{ws_a}/overview",
                 f"/workspaces/{ws_a}/reviews", f"/workspaces/{ws_a}/members"]:
        r = client.get(path, headers=auth(b["token"]))
        assert r.status_code == 404, (path, r.status_code)
    # B cannot write into A
    r = client.post(f"/workspaces/{ws_a}/datasets", json={"name": "x"}, headers=auth(b["token"]))
    assert r.status_code == 404
    # unauthenticated
    assert client.get(f"/workspaces/{ws_a}/traces").status_code == 401


def test_roles_viewer_read_only_member_write_owner_keys():
    owner = register("roles-owner@example.com", "Roles WS")
    ws = owner["workspace"]["id"]
    register("viewer@example.com", "Viewer WS")
    register("member@example.com", "Member WS")
    r = client.post(f"/workspaces/{ws}/members",
                    json={"email": "viewer@example.com", "role": "viewer"}, headers=auth(owner["token"]))
    assert r.status_code == 201
    client.post(f"/workspaces/{ws}/members",
                json={"email": "member@example.com", "role": "member"}, headers=auth(owner["token"]))
    viewer_token = client.post("/auth/login", json={
        "email": "viewer@example.com", "password": "password123"}).json()["token"]
    member_token = client.post("/auth/login", json={
        "email": "member@example.com", "password": "password123"}).json()["token"]
    assert client.get(f"/workspaces/{ws}/traces", headers=auth(viewer_token)).status_code == 200
    r = client.post(f"/workspaces/{ws}/datasets", json={"name": "nope"}, headers=auth(viewer_token))
    assert r.status_code == 403
    r = client.post(f"/workspaces/{ws}/datasets", json={"name": "ok"}, headers=auth(member_token))
    assert r.status_code == 201
    # only owner creates API keys
    r = client.post(f"/workspaces/{ws}/api-keys", json={"name": "k"}, headers=auth(member_token))
    assert r.status_code == 403
    r = client.post(f"/workspaces/{ws}/api-keys", json={"name": "k"}, headers=auth(owner["token"]))
    assert r.status_code == 201
    assert r.json()["api_key"].startswith("aw_live_")


def test_api_key_hashed_shown_once_and_ingestion():
    owner = register("keys@example.com", "Keys WS")
    ws = owner["workspace"]["id"]
    created = client.post(f"/workspaces/{ws}/api-keys", json={"name": "ingest"},
                          headers=auth(owner["token"])).json()
    listed = client.get(f"/workspaces/{ws}/api-keys", headers=auth(owner["token"])).json()
    assert listed[0]["prefix"] == created["prefix"]
    assert "api_key" not in listed[0] and "key_hash" not in listed[0]
    payload = {"agent_name": "scout", "agent_version": "v1", "input": "q", "output": "a",
               "tool_calls": [{"tool": "search"}], "latency_ms": 120, "prompt_tokens": 10,
               "completion_tokens": 5, "cost_usd": 0.001, "status": "ok", "metadata": {"env": "test"}}
    r = client.post("/ingest/traces", json=payload, headers={"X-API-Key": created["api_key"]})
    assert r.status_code == 201, r.text
    assert client.post("/ingest/traces", json=payload,
                       headers={"X-API-Key": "aw_live_wrong"}).status_code == 401
    traces = client.get(f"/workspaces/{ws}/traces?agent_name=scout",
                        headers=auth(owner["token"])).json()
    assert len(traces) == 1 and traces[0]["tool_calls"][0]["tool"] == "search"
    # revoke then ingestion fails
    client.delete(f"/workspaces/{ws}/api-keys/{created['id']}", headers=auth(owner["token"]))
    assert client.post("/ingest/traces", json=payload,
                       headers={"X-API-Key": created["api_key"]}).status_code == 401


def test_ingestion_rate_limit():
    owner = register("rate@example.com", "Rate WS")
    ws = owner["workspace"]["id"]
    key = client.post(f"/workspaces/{ws}/api-keys", json={"name": "k"},
                      headers=auth(owner["token"])).json()["api_key"]
    payload = {"agent_name": "a", "input": "q", "output": "a"}
    codes = [client.post("/ingest/traces", json=payload,
                         headers={"X-API-Key": key}).status_code for _ in range(7)]
    assert codes[:5] == [201] * 5
    assert 429 in codes[5:]


def test_checks_engine():
    assert run_checks("hello PPDA", "", [{"type": "contains", "value": "ppda"}], 100, 0)[0]["passed"]
    assert not run_checks("hello", "", [{"type": "exact", "value": "bye"}], 100, 0)[0]["passed"]
    assert run_checks('{"a":1}', "", [{"type": "json_valid"}], 100, 0)[0]["passed"]
    assert not run_checks("{a:1}", "", [{"type": "json_valid"}], 100, 0)[0]["passed"]
    assert run_checks("abc123", "", [{"type": "regex", "value": r"\d+"}], 100, 0)[0]["passed"]
    assert not run_checks("slow", "", [{"type": "latency_ms_max", "value": 100}], 500, 0)[0]["passed"]
    assert not run_checks("pricey", "", [{"type": "cost_max", "value": 0.001}], 100, 0.01)[0]["passed"]
    assert not run_checks("definitely yes", "", [{"type": "not_contains", "value": "definitely"}], 1, 0)[0]["passed"]


def test_mock_judge_and_demo_agent_versions():
    score, note = mock_judge("PPDA and final-third regains", "PPDA regains")
    assert score == 1.0 and "mock judge" in note
    v1 = demo_agent_answer("Return the scout verdict as JSON.", "v1")
    v2 = demo_agent_answer("Return the scout verdict as JSON.", "v2")
    assert not run_checks(v1["output"], "", [{"type": "json_valid"}], 1, 0)[0]["passed"]
    assert run_checks(v2["output"], "", [{"type": "json_valid"}], 1, 0)[0]["passed"]


def test_dataset_import_json_and_csv():
    owner = register("import@example.com", "Import WS")
    ws = owner["workspace"]["id"]
    ds = client.post(f"/workspaces/{ws}/datasets", json={"name": "D"},
                     headers=auth(owner["token"])).json()
    r = client.post(f"/workspaces/{ws}/datasets/{ds['id']}/import", json={
        "format": "json",
        "content": '[{"input":"q1","expected":"a1","checks":[{"type":"contains","value":"a1"}]}]'},
        headers=auth(owner["token"]))
    assert r.json()["imported"] == 1
    r = client.post(f"/workspaces/{ws}/datasets/{ds['id']}/import", json={
        "format": "csv", "content": "input,expected\nq2,a2\n"}, headers=auth(owner["token"]))
    assert r.json()["imported"] == 1
    cases = client.get(f"/workspaces/{ws}/datasets/{ds['id']}/cases",
                       headers=auth(owner["token"])).json()
    assert len(cases) == 2


def test_demo_seed_eval_compare_review_flow():
    demo = client.post("/demo/seed").json()
    token, ws, ds = demo["token"], demo["workspace"]["id"], demo["dataset_id"]
    assert demo["workspace"]["is_demo"] is True
    overview = client.get(f"/workspaces/{ws}/overview", headers=auth(token)).json()
    assert overview["trace_count"] == 4 and overview["dataset_count"] == 1

    run_v1 = client.post(f"/workspaces/{ws}/eval-runs", json={
        "dataset_id": ds, "agent_version": "v1", "sync": True}, headers=auth(token)).json()
    assert run_v1["status"] == "completed" and run_v1["total_cases"] == 8
    run_v2 = client.post(f"/workspaces/{ws}/eval-runs", json={
        "dataset_id": ds, "agent_version": "v2", "sync": True}, headers=auth(token)).json()
    assert run_v2["pass_rate"] > run_v1["pass_rate"], (run_v1, run_v2)

    detail = client.get(f"/workspaces/{ws}/eval-runs/{run_v1['id']}", headers=auth(token)).json()
    assert len(detail["results"]) == 8
    assert all(r["judge_note"].startswith("mock judge") for r in detail["results"])

    compare = client.get(f"/workspaces/{ws}/compare?run_a={run_v1['id']}&run_b={run_v2['id']}",
                         headers=auth(token)).json()
    assert compare["pass_rate_delta"] > 0
    assert len(compare["newly_passing"]) >= 2
    assert compare["newly_failing"] == []

    reviews = client.get(f"/workspaces/{ws}/reviews?status=pending", headers=auth(token)).json()
    assert len(reviews) == (8 - run_v1["passed_cases"]) + (8 - run_v2["passed_cases"])
    if reviews:
        r = client.patch(f"/workspaces/{ws}/reviews/{reviews[0]['id']}",
                         json={"status": "approved", "note": "acceptable failure"},
                         headers=auth(token))
        assert r.json()["status"] == "approved"


def test_eval_with_supplied_outputs():
    owner = register("outputs@example.com", "Outputs WS")
    ws = owner["workspace"]["id"]
    ds = client.post(f"/workspaces/{ws}/datasets", json={"name": "D"},
                     headers=auth(owner["token"])).json()
    case = client.post(f"/workspaces/{ws}/datasets/{ds['id']}/cases", json={
        "input": "capital of France?", "expected": "Paris",
        "checks": [{"type": "contains", "value": "Paris"}]}, headers=auth(owner["token"])).json()
    run = client.post(f"/workspaces/{ws}/eval-runs", json={
        "dataset_id": ds["id"], "mode": "outputs", "judge_mode": "none", "sync": True,
        "outputs": {case["id"]: {"output": "Paris", "latency_ms": 50, "cost_usd": 0.0005}}},
        headers=auth(owner["token"])).json()
    assert run["status"] == "completed" and run["pass_rate"] == 1.0


def test_llmops_analytics_calibration_failure_report_and_export():
    demo = client.post("/demo/seed").json()
    token, ws, ds = demo["token"], demo["workspace"]["id"], demo["dataset_id"]
    run = client.post(f"/workspaces/{ws}/eval-runs", json={
        "dataset_id": ds, "agent_version": "v1", "sync": True, "judge_mode": "external"},
        headers=auth(token)).json()
    assert run["status"] == "completed"  # external w/o key falls back, labelled
    detail = client.get(f"/workspaces/{ws}/eval-runs/{run['id']}", headers=auth(token)).json()
    assert all("fallback" in r["judge_note"] or "judge" in r["judge_note"]
               for r in detail["results"])
    assert any(r["failure_categories"] for r in detail["results"] if not r["passed"])

    analytics = client.get(f"/workspaces/{ws}/analytics", headers=auth(token)).json()
    assert analytics["traces"]["overall"]["count"] == 4
    assert analytics["traces"]["overall"]["total_tokens"] > 0
    assert "p95_latency_ms" in analytics["traces"]["overall"]
    assert analytics["eval_runs"]["completed_runs"] >= 1

    cal = client.get(f"/workspaces/{ws}/judge/calibration", headers=auth(token)).json()
    assert cal["cases"] == 16 and 0 < cal["agreement"] < 1  # hard cases disagree
    assert sum(cal["confusion"].values()) == 16

    report = client.get(f"/workspaces/{ws}/eval-runs/{run['id']}/failure-report",
                        headers=auth(token)).json()
    assert report["failed_cases"] == 8 - run["passed_cases"] and report["taxonomy"]
    md = client.get(f"/workspaces/{ws}/eval-runs/{run['id']}/failure-report?format=markdown",
                    headers=auth(token))
    assert "failure report" in md.text and "taxonomy" in md.text

    otel = client.get(f"/workspaces/{ws}/trace-export?format=otel", headers=auth(token)).json()
    spans = otel["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert len(spans) == 4 and spans[0]["attributes"]
    # isolation: other user cannot read analytics
    other = register("llmops-other@example.com", "Other WS")
    assert client.get(f"/workspaces/{ws}/analytics",
                      headers=auth(other["token"])).status_code == 404


def test_external_judge_default_model_and_error_surfacing(monkeypatch):
    import io
    import urllib.error

    from app import llmops

    monkeypatch.setenv("JUDGE_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.delenv("JUDGE_MODEL", raising=False)
    monkeypatch.delenv("JUDGE_API_KEY", raising=False)
    assert llmops.judge_config()["model"] == "gemini-3.5-flash-lite"

    def fake_urlopen(req, timeout=None):
        body = io.BytesIO(b'{"error":{"code":404,"message":"model not found","status":"NOT_FOUND"}}')
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, body)

    monkeypatch.setattr(llmops.urllib.request, "urlopen", fake_urlopen)
    score, note = llmops.judge("PPDA regains", "PPDA regains", "external")
    assert score == 1.0  # labelled mock fallback still scores
    assert "gemini HTTP 404: model not found" in note
    assert "test-key-not-real" not in note
