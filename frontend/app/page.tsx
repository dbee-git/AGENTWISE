"use client";

import { useCallback, useEffect, useState } from "react";

const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

type Any = Record<string, any>;
type View = "overview" | "traces" | "datasets" | "runs" | "compare" | "review" | "keys" | "settings";

async function api(path: string, token: string | null, options: RequestInit = {}): Promise<any> {
  const res = await fetch(`${API}${path}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(options.headers || {}),
    },
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
  return data;
}

const pct = (v: number) => `${Math.round((v || 0) * 100)}%`;
const money = (v: number) => `$${(v || 0).toFixed(4)}`;

export default function Home() {
  const [token, setToken] = useState<string | null>(null);
  const [user, setUser] = useState<Any | null>(null);
  const [workspace, setWorkspace] = useState<Any | null>(null);
  const [view, setView] = useState<View>("overview");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  const [overview, setOverview] = useState<Any | null>(null);
  const [analytics, setAnalytics] = useState<Any | null>(null);
  const [traces, setTraces] = useState<Any[]>([]);
  const [datasets, setDatasets] = useState<Any[]>([]);
  const [runs, setRuns] = useState<Any[]>([]);
  const [reviews, setReviews] = useState<Any[]>([]);
  const [keys, setKeys] = useState<Any[]>([]);
  const [members, setMembers] = useState<Any[]>([]);
  const [cases, setCases] = useState<Any[]>([]);
  const [selectedDataset, setSelectedDataset] = useState("");
  const [selectedRun, setSelectedRun] = useState<Any | null>(null);
  const [compare, setCompare] = useState<Any | null>(null);
  const [runA, setRunA] = useState("");
  const [runB, setRunB] = useState("");
  const [traceFilter, setTraceFilter] = useState("");
  const [newKey, setNewKey] = useState("");

  const [authForm, setAuthForm] = useState({ email: "", password: "", name: "", workspace_name: "My Workspace" });
  const [datasetForm, setDatasetForm] = useState({ name: "", description: "" });
  const [caseForm, setCaseForm] = useState({ input: "", expected: "", checkValue: "" });
  const [importForm, setImportForm] = useState({ format: "json", content: "" });
  const [memberForm, setMemberForm] = useState({ email: "", role: "member" });

  useEffect(() => {
    const saved = localStorage.getItem("agentwise-session");
    if (saved) {
      try {
        const s = JSON.parse(saved);
        setToken(s.token); setUser(s.user); setWorkspace(s.workspace);
      } catch { /* ignore */ }
    }
  }, []);

  const saveSession = (t: string, u: Any, w: Any) => {
    setToken(t); setUser(u); setWorkspace(w);
    localStorage.setItem("agentwise-session", JSON.stringify({ token: t, user: u, workspace: w }));
  };

  const refresh = useCallback(async () => {
    if (!token || !workspace) return;
    const ws = workspace.id;
    const [ov, tr, ds, rn, rv, ky, mb, an] = await Promise.all([
      api(`/workspaces/${ws}/overview`, token),
      api(`/workspaces/${ws}/traces`, token),
      api(`/workspaces/${ws}/datasets`, token),
      api(`/workspaces/${ws}/eval-runs`, token),
      api(`/workspaces/${ws}/reviews`, token),
      api(`/workspaces/${ws}/api-keys`, token).catch(() => []),
      api(`/workspaces/${ws}/members`, token).catch(() => []),
      api(`/workspaces/${ws}/analytics`, token).catch(() => null),
    ]);
    setOverview(ov); setAnalytics(an); setTraces(tr); setDatasets(ds); setRuns(rn);
    setReviews(rv); setKeys(ky); setMembers(mb);
    if (ds.length && !selectedDataset) setSelectedDataset(ds[0].id);
    if (rn.length >= 2) { setRunA(rn[rn.length - 1].id); setRunB(rn[0].id); }
  }, [token, workspace, selectedDataset]);

  useEffect(() => {
    refresh().catch((e) => setError(e.message));
  }, [refresh]);

  useEffect(() => {
    if (!token || !workspace || !selectedDataset) return;
    api(`/workspaces/${workspace.id}/datasets/${selectedDataset}/cases`, token)
      .then(setCases).catch((e) => setError(e.message));
  }, [token, workspace, selectedDataset]);

  async function act(fn: () => Promise<void>, okMsg?: string) {
    setBusy(true); setError("");
    try {
      await fn();
      if (okMsg) setNotice(okMsg);
      await refresh();
    } catch (e: any) {
      setError(e.message || "Something failed");
    } finally { setBusy(false); }
  }

  const demo = () => act(async () => {
    const data = await api("/demo/seed", null, { method: "POST" });
    saveSession(data.token, data.user, data.workspace);
    setSelectedDataset(data.dataset_id);
    setView("overview");
  }, "Synthetic demo workspace ready. Run eval v1, then v2, then compare.");

  const register = () => act(async () => {
    const data = await api("/auth/register", null, { method: "POST", body: JSON.stringify(authForm) });
    saveSession(data.token, data.user, data.workspace);
  });

  const login = () => act(async () => {
    const data = await api("/auth/login", null, {
      method: "POST", body: JSON.stringify({ email: authForm.email, password: authForm.password }),
    });
    const workspaces = await api("/workspaces", data.token);
    saveSession(data.token, data.user, workspaces[0]);
  });

  const runEval = (version: string) => act(async () => {
    if (!selectedDataset) throw new Error("Create or select a dataset first");
    const run = await api(`/workspaces/${workspace!.id}/eval-runs`, token, {
      method: "POST",
      body: JSON.stringify({ dataset_id: selectedDataset, agent_version: version, sync: true }),
    });
    const detail = await api(`/workspaces/${workspace!.id}/eval-runs/${run.id}`, token);
    setSelectedRun(detail);
    setView("runs");
  }, `Eval ${version} finished.`);

  const doCompare = () => act(async () => {
    const data = await api(`/workspaces/${workspace!.id}/compare?run_a=${runA}&run_b=${runB}`, token);
    setCompare(data);
  });

  if (!token || !workspace) {
    return (
      <main className="hero">
        <div className="logo">AGENT<span>WISE</span></div>
        <p className="tagline">Agent evaluation &amp; observability</p>
        <h1>Know if your agent is <em>actually good</em> — before users find out.</h1>
        <p className="sub" style={{ fontSize: 18 }}>
          Ingest traces, build golden datasets, run deterministic + judge evals,
          compare versions for regressions, and review failures with a human in the loop.
        </p>
        {error && <div className="error">{error}</div>}
        <div className="row" style={{ marginTop: 22 }}>
          <button className="btn" disabled={busy} onClick={demo}>
            {busy ? "Seeding…" : "▶ One-click demo (no API key needed)"}
          </button>
          <span className="muted small">Football scout demo agent · synthetic data, labelled · intentional v1 failures</span>
        </div>
        <div className="authgrid">
          <div className="grid" style={{ margin: 0 }}>
            {[
              ["Traces", "Prompts, tool calls, latency, tokens and cost per run, via hashed API keys."],
              ["Evals", "Exact / contains / regex / JSON / latency / cost checks + labelled mock judge."],
              ["Regressions", "v1 vs v2: pass-rate, cost and latency deltas, newly failing cases named."],
              ["Review queue", "Failed cases land here for approve / reject / annotate."],
            ].map(([t, d]) => (
              <div className="feature" key={t}><h3>{t}</h3><p className="muted small" style={{ margin: 0 }}>{d}</p></div>
            ))}
          </div>
          <div className="panel" style={{ margin: 0 }}>
            <h2>Sign in or create workspace</h2>
            <label>Email</label>
            <input value={authForm.email} onChange={(e) => setAuthForm({ ...authForm, email: e.target.value })} />
            <label>Password</label>
            <input type="password" value={authForm.password}
              onChange={(e) => setAuthForm({ ...authForm, password: e.target.value })} />
            <label>Name (register)</label>
            <input value={authForm.name} onChange={(e) => setAuthForm({ ...authForm, name: e.target.value })} />
            <label>Workspace (register)</label>
            <input value={authForm.workspace_name}
              onChange={(e) => setAuthForm({ ...authForm, workspace_name: e.target.value })} />
            <div className="row" style={{ marginTop: 16 }}>
              <button className="btn" disabled={busy} onClick={register}>Create account</button>
              <button className="btn alt" disabled={busy} onClick={login}>Sign in</button>
            </div>
          </div>
        </div>
      </main>
    );
  }

  const nav: [View, string, number?][] = [
    ["overview", "Overview"], ["traces", "Traces", traces.length],
    ["datasets", "Datasets", datasets.length], ["runs", "Eval runs", runs.length],
    ["compare", "Compare"], ["review", "Review queue", reviews.filter((r) => r.status === "pending").length],
    ["keys", "API keys"], ["settings", "Settings"],
  ];

  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="logo">AGENT<span>WISE</span></div>
        <div className="tagline">{workspace.name}{workspace.is_demo ? " · synthetic demo" : ""}</div>
        {nav.map(([v, label, count]) => (
          <button key={v} className={`navbtn ${view === v ? "active" : ""}`} onClick={() => setView(v)}>
            <span>{label}</span>{count !== undefined && <span className="badge">{count}</span>}
          </button>
        ))}
        <div className="sidefoot">
          {user?.email}<br />role: {workspace.role}<br />
          <button className="btn alt small" style={{ marginTop: 10 }} onClick={() => {
            localStorage.removeItem("agentwise-session");
            setToken(null); setWorkspace(null); setUser(null);
          }}>Sign out</button>
        </div>
      </aside>

      <main className="main">
        <div className="topbar">
          <div>
            <h1>{nav.find(([v]) => v === view)?.[1]}</h1>
            <p className="sub">
              {view === "overview" && "Trace health, eval quality and review backlog at a glance."}
              {view === "traces" && "Every agent run: input, output, tools, latency, tokens, cost."}
              {view === "datasets" && "Golden cases with expected behaviour and checks."}
              {view === "runs" && "Deterministic checks + judge (mock labelled, or external Gemini/Groq free-tier via env key)."}
              {view === "compare" && "Regression diff between two runs on the same dataset."}
              {view === "review" && "Human judgement on failed cases."}
              {view === "keys" && "Hashed at rest, shown once, revocable."}
              {view === "settings" && "Workspace members and roles."}
            </p>
          </div>
          <div className="row">
            <select value={selectedDataset} onChange={(e) => setSelectedDataset(e.target.value)}
              style={{ width: 240 }} aria-label="Dataset">
              <option value="">Select dataset…</option>
              {datasets.map((d) => <option key={d.id} value={d.id}>{d.name} ({d.case_count})</option>)}
            </select>
            <button className="btn alt" disabled={busy} onClick={() => runEval("v1")}>Run eval v1</button>
            <button className="btn" disabled={busy} onClick={() => runEval("v2")}>Run eval v2</button>
          </div>
        </div>

        {error && <div className="error">{error}</div>}
        {notice && <div className="notice">{notice}</div>}

        {view === "overview" && overview && (
          <>
            <div className="grid">
              <div className="card stat"><b>{overview.trace_count}</b><span>traces ingested</span></div>
              <div className="card stat"><b>{overview.avg_latency_ms}ms</b><span>avg trace latency</span></div>
              <div className="card stat"><b>{money(overview.total_cost_usd)}</b><span>trace cost tracked</span></div>
              <div className="card stat"><b>{overview.pending_reviews}</b><span>reviews pending</span></div>
              <div className="card stat">
                <b>{overview.latest_run ? pct(overview.latest_run.pass_rate) : "—"}</b>
                <span>latest eval pass rate{overview.latest_run ? ` (${overview.latest_run.agent_version})` : ""}</span>
              </div>
            </div>
            {analytics && (
              <div className="panel">
                <h2>Cost &amp; latency analytics</h2>
                <div className="grid">
                  <div className="card stat"><b>{analytics.traces.overall.p50_latency_ms}ms</b><span>p50 trace latency</span></div>
                  <div className="card stat"><b>{analytics.traces.overall.p95_latency_ms}ms</b><span>p95 trace latency</span></div>
                  <div className="card stat"><b>{analytics.traces.overall.total_tokens}</b><span>tokens tracked</span></div>
                  <div className="card stat"><b>{money(analytics.traces.overall.avg_cost_usd)}</b><span>avg cost / trace</span></div>
                  <div className="card stat"><b>{pct(analytics.traces.overall.error_rate)}</b><span>trace error rate</span></div>
                </div>
                <table><thead><tr><th>Agent version</th><th>Traces</th><th>p95</th><th>Tokens</th><th>Cost</th></tr></thead>
                  <tbody>{Object.entries(analytics.traces.by_agent_version).map(([k, v]: [string, any]) => (
                    <tr key={k}><td>{k}</td><td>{v.count}</td><td>{v.p95_latency_ms}ms</td>
                      <td>{v.total_tokens}</td><td>{money(v.total_cost_usd)}</td></tr>))}
                  </tbody></table>
                <p className="muted small">Eval cost tracked: {money(analytics.eval_runs.total_eval_cost_usd)} across {analytics.eval_runs.completed_runs} completed runs.</p>
              </div>
            )}
            <div className="panel">
              <h2>Demo flow</h2>
              <p className="muted">1. Run eval <b>v1</b> (intentional failures) → 2. Run eval <b>v2</b> →
                3. Open <b>Compare</b> → 4. Clear the <b>Review queue</b>. All demo data is synthetic.</p>
              <div className="row">
                <button className="btn alt" disabled={busy} onClick={() => runEval("v1")}>1 · Eval v1</button>
                <button className="btn alt" disabled={busy} onClick={() => runEval("v2")}>2 · Eval v2</button>
                <button className="btn" onClick={() => setView("compare")}>3 · Compare</button>
              </div>
            </div>
          </>
        )}

        {view === "traces" && (
          <div className="panel">
            <input placeholder="Filter traces…" value={traceFilter}
              onChange={(e) => setTraceFilter(e.target.value)} style={{ maxWidth: 360, marginBottom: 14 }} />
            <table><thead><tr><th>Agent</th><th>Input → Output</th><th>Tools</th><th>Latency</th><th>Cost</th><th>Status</th></tr></thead>
              <tbody>
                {traces.filter((t) => JSON.stringify(t).toLowerCase().includes(traceFilter.toLowerCase())).map((t) => (
                  <tr key={t.id}>
                    <td><b>{t.agent_name}</b><br /><span className="pill grey">{t.agent_version || "—"}</span></td>
                    <td><div>{t.input}</div><div className="muted small">{t.output}</div></td>
                    <td className="mono">{(t.tool_calls || []).map((c: Any) => c.tool).join(", ") || "—"}</td>
                    <td>{Math.round(t.latency_ms)}ms</td><td>{money(t.cost_usd)}</td>
                    <td><span className={`pill ${t.status === "ok" ? "ok" : "bad"}`}>{t.status}</span></td>
                  </tr>
                ))}
              </tbody></table>
            {!traces.length && <p className="muted">No traces yet. POST to <span className="mono">/ingest/traces</span> with an API key.</p>}
          </div>
        )}

        {view === "datasets" && (
          <>
            <div className="split">
              <div className="panel">
                <h2>New dataset</h2>
                <label>Name</label>
                <input value={datasetForm.name} onChange={(e) => setDatasetForm({ ...datasetForm, name: e.target.value })} />
                <label>Description</label>
                <input value={datasetForm.description}
                  onChange={(e) => setDatasetForm({ ...datasetForm, description: e.target.value })} />
                <button className="btn" style={{ marginTop: 14 }} disabled={busy} onClick={() => act(async () => {
                  const d = await api(`/workspaces/${workspace.id}/datasets`, token,
                    { method: "POST", body: JSON.stringify(datasetForm) });
                  setSelectedDataset(d.id); setDatasetForm({ name: "", description: "" });
                })}>Create dataset</button>
              </div>
              <div className="panel">
                <h2>Add case</h2>
                <label>Input</label>
                <input value={caseForm.input} onChange={(e) => setCaseForm({ ...caseForm, input: e.target.value })} />
                <label>Expected</label>
                <input value={caseForm.expected} onChange={(e) => setCaseForm({ ...caseForm, expected: e.target.value })} />
                <label>Must contain (check)</label>
                <input value={caseForm.checkValue} onChange={(e) => setCaseForm({ ...caseForm, checkValue: e.target.value })} />
                <button className="btn" style={{ marginTop: 14 }} disabled={busy || !selectedDataset} onClick={() => act(async () => {
                  await api(`/workspaces/${workspace.id}/datasets/${selectedDataset}/cases`, token, {
                    method: "POST",
                    body: JSON.stringify({
                      input: caseForm.input, expected: caseForm.expected,
                      checks: caseForm.checkValue ? [{ type: "contains", value: caseForm.checkValue }] : [],
                    }),
                  });
                  setCaseForm({ input: "", expected: "", checkValue: "" });
                  setCases(await api(`/workspaces/${workspace.id}/datasets/${selectedDataset}/cases`, token));
                })}>Add case</button>
              </div>
            </div>
            <div className="panel">
              <h2>Import cases (JSON / CSV)</h2>
              <div className="row">
                <select value={importForm.format} style={{ width: 120 }}
                  onChange={(e) => setImportForm({ ...importForm, format: e.target.value })}>
                  <option value="json">JSON</option><option value="csv">CSV</option>
                </select>
              </div>
              <label>Content — JSON list of {"{input, expected, checks}"} or CSV with input,expected columns</label>
              <textarea rows={4} value={importForm.content}
                onChange={(e) => setImportForm({ ...importForm, content: e.target.value })} />
              <button className="btn alt" style={{ marginTop: 12 }} disabled={busy || !selectedDataset}
                onClick={() => act(async () => {
                  const r = await api(`/workspaces/${workspace.id}/datasets/${selectedDataset}/import`, token,
                    { method: "POST", body: JSON.stringify(importForm) });
                  setNotice(`Imported ${r.imported} cases.`);
                  setCases(await api(`/workspaces/${workspace.id}/datasets/${selectedDataset}/cases`, token));
                })}>Import</button>
            </div>
            <div className="panel">
              <h2>Cases in selected dataset ({cases.length})</h2>
              <table><thead><tr><th>Input</th><th>Expected</th><th>Checks</th></tr></thead>
                <tbody>{cases.map((c) => (
                  <tr key={c.id}><td>{c.input}</td><td className="muted">{c.expected}</td>
                    <td className="mono">{(c.checks || []).map((x: Any) => `${x.type}:${x.value ?? ""}`).join(" · ")}</td></tr>
                ))}</tbody></table>
            </div>
          </>
        )}

        {view === "runs" && (
          <>
            <div className="panel">
              <table><thead><tr><th>Run</th><th>Version</th><th>Status</th><th>Pass rate</th><th>Avg score</th><th>Latency</th><th>Cost</th><th></th></tr></thead>
                <tbody>{runs.map((r) => (
                  <tr key={r.id}>
                    <td><b>{r.name}</b><br /><span className="muted small">{new Date(r.created_at).toLocaleString()}</span></td>
                    <td><span className="pill info">{r.agent_version}</span></td>
                    <td><span className={`pill ${r.status === "completed" ? "ok" : r.status === "failed" ? "bad" : "warn"}`}>{r.status}</span></td>
                    <td><div className="row"><div className="bar"><i style={{ width: pct(r.pass_rate) }} /></div>{pct(r.pass_rate)} ({r.passed_cases}/{r.total_cases})</div></td>
                    <td>{pct(r.avg_score)}</td><td>{Math.round(r.avg_latency_ms)}ms</td><td>{money(r.total_cost_usd)}</td>
                    <td><button className="btn alt small" onClick={() => act(async () => {
                      setSelectedRun(await api(`/workspaces/${workspace!.id}/eval-runs/${r.id}`, token));
                    })}>Results</button></td>
                  </tr>
                ))}</tbody></table>
              {!runs.length && <p className="muted">No eval runs yet — use Run eval v1 above.</p>}
            </div>
            {selectedRun && (
              <div className="panel">
                <h2>{selectedRun.name} — per-case results</h2>
                <p className="muted small">Judge: {selectedRun.judge_mode} (mock = keyword overlap, not an LLM; labelled honestly).</p>
                <table><thead><tr><th>Result</th><th>Output</th><th>Checks</th><th>Judge</th></tr></thead>
                  <tbody>{(selectedRun.results || []).map((r: Any) => (
                    <tr key={r.id}>
                      <td><span className={`pill ${r.passed ? "ok" : "bad"}`}>{r.passed ? "pass" : "fail"}</span>{(r.failure_categories || []).map((c: string) => <div key={c} className="muted small">{c}</div>)}</td>
                      <td>{r.output}</td>
                      <td className="small">{r.check_results.map((c: Any, i: number) => (
                        <div key={i}>{c.passed ? "✓" : "✗"} {c.type}: {c.detail}</div>))}</td>
                      <td>{r.judge_score === null ? "—" : pct(r.judge_score)}<div className="muted small">{r.judge_note}</div></td>
                    </tr>
                  ))}</tbody></table>
              </div>
            )}
          </>
        )}

        {view === "compare" && (
          <div className="panel">
            <div className="row">
              <select value={runA} onChange={(e) => setRunA(e.target.value)} style={{ width: 300 }}>
                <option value="">Run A (baseline)…</option>
                {runs.map((r) => <option key={r.id} value={r.id}>{r.agent_version} · {pct(r.pass_rate)} · {new Date(r.created_at).toLocaleTimeString()}</option>)}
              </select>
              <span className="muted">→</span>
              <select value={runB} onChange={(e) => setRunB(e.target.value)} style={{ width: 300 }}>
                <option value="">Run B (candidate)…</option>
                {runs.map((r) => <option key={r.id} value={r.id}>{r.agent_version} · {pct(r.pass_rate)} · {new Date(r.created_at).toLocaleTimeString()}</option>)}
              </select>
              <button className="btn" disabled={busy || !runA || !runB} onClick={doCompare}>Compare</button>
            </div>
            {compare && (
              <>
                <div className="grid">
                  <div className="card stat"><b>{compare.pass_rate_delta >= 0 ? "+" : ""}{pct(compare.pass_rate_delta)}</b><span>pass-rate delta</span></div>
                  <div className="card stat"><b>{compare.avg_latency_ms_delta}ms</b><span>avg latency delta</span></div>
                  <div className="card stat"><b>{money(compare.total_cost_usd_delta)}</b><span>total cost delta</span></div>
                  <div className="card stat"><b>{compare.newly_passing.length} / {compare.newly_failing.length}</b><span>newly passing / failing</span></div>
                </div>
                <h3>Newly passing</h3>
                {compare.newly_passing.map((c: Any) => (
                  <div className="feature" key={c.case_id} style={{ marginBottom: 8 }}>
                    <b>{c.input}</b><div className="muted small">A: {c.output_a}</div><div className="small">B: {c.output_b}</div>
                  </div>))}
                {!compare.newly_passing.length && <p className="muted">None.</p>}
                <h3 style={{ marginTop: 18 }}>Newly failing (regressions)</h3>
                {compare.newly_failing.map((c: Any) => (
                  <div className="feature" key={c.case_id} style={{ marginBottom: 8 }}>
                    <b>{c.input}</b><div className="muted small">A: {c.output_a}</div><div className="small">B: {c.output_b}</div>
                  </div>))}
                {!compare.newly_failing.length && <p className="muted">No regressions. 🎉</p>}
              </>
            )}
          </div>
        )}

        {view === "review" && (
          <div className="panel">
            {reviews.map((r) => (
              <div className="feature" key={r.id} style={{ marginBottom: 12 }}>
                <div className="row" style={{ justifyContent: "space-between" }}>
                  <b>{r.input}</b>
                  <span className={`pill ${r.status === "pending" ? "warn" : r.status === "approved" ? "ok" : "bad"}`}>{r.status}</span>
                </div>
                <p className="small" style={{ margin: "8px 0" }}>Output: {r.output}</p>
                <p className="muted small" style={{ margin: 0 }}>Expected: {r.expected} · score {pct(r.score)}
                  {r.note ? ` · note: ${r.note}` : ""}</p>
                <div className="row" style={{ marginTop: 10 }}>
                  <button className="btn small" disabled={busy} onClick={() => act(async () => {
                    await api(`/workspaces/${workspace.id}/reviews/${r.id}`, token,
                      { method: "PATCH", body: JSON.stringify({ status: "approved", note: "acceptable" }) });
                  })}>Approve</button>
                  <button className="btn danger small" disabled={busy} onClick={() => act(async () => {
                    await api(`/workspaces/${workspace.id}/reviews/${r.id}`, token,
                      { method: "PATCH", body: JSON.stringify({ status: "rejected", note: "real failure" }) });
                  })}>Reject</button>
                </div>
              </div>
            ))}
            {!reviews.length && <p className="muted">Queue empty. Failed eval cases land here automatically.</p>}
          </div>
        )}

        {view === "keys" && (
          <div className="panel">
            <div className="row" style={{ justifyContent: "space-between" }}>
              <h2>API keys</h2>
              <button className="btn" disabled={busy} onClick={() => act(async () => {
                const k = await api(`/workspaces/${workspace.id}/api-keys`, token,
                  { method: "POST", body: JSON.stringify({ name: "ingest" }) });
                setNewKey(k.api_key);
              })}>Create key (owner)</button>
            </div>
            {newKey && <div className="notice">Shown once — store it now:<div className="mono">{newKey}</div></div>}
            <table><thead><tr><th>Name</th><th>Prefix</th><th>Last used</th><th>Status</th><th></th></tr></thead>
              <tbody>{keys.map((k) => (
                <tr key={k.id}><td>{k.name}</td><td className="mono">{k.prefix}…</td>
                  <td>{k.last_used_at ? new Date(k.last_used_at).toLocaleString() : "never"}</td>
                  <td><span className={`pill ${k.revoked ? "bad" : "ok"}`}>{k.revoked ? "revoked" : "active"}</span></td>
                  <td>{!k.revoked && <button className="btn danger small" disabled={busy} onClick={() => act(async () => {
                    await api(`/workspaces/${workspace.id}/api-keys/${k.id}`, token, { method: "DELETE" });
                  })}>Revoke</button>}</td></tr>
              ))}</tbody></table>
            <p className="muted small">Ingest: <span className="mono">POST {API}/ingest/traces</span> with
              header <span className="mono">X-API-Key</span>. Rate-limited per key.</p>
          </div>
        )}

        {view === "settings" && (
          <div className="panel">
            <h2>Members</h2>
            <table><thead><tr><th>Email</th><th>Name</th><th>Role</th></tr></thead>
              <tbody>{members.map((m) => (
                <tr key={m.user_id}><td>{m.email}</td><td>{m.name || "—"}</td>
                  <td><span className="pill info">{m.role}</span></td></tr>))}</tbody></table>
            <h3 style={{ marginTop: 22 }}>Add member (owner)</h3>
            <div className="row">
              <input placeholder="registered user email" style={{ width: 280 }} value={memberForm.email}
                onChange={(e) => setMemberForm({ ...memberForm, email: e.target.value })} />
              <select value={memberForm.role} style={{ width: 140 }}
                onChange={(e) => setMemberForm({ ...memberForm, role: e.target.value })}>
                <option>member</option><option>viewer</option><option>owner</option>
              </select>
              <button className="btn" disabled={busy} onClick={() => act(async () => {
                await api(`/workspaces/${workspace.id}/members`, token,
                  { method: "POST", body: JSON.stringify(memberForm) });
              })}>Add</button>
            </div>
            <p className="muted small">Viewers read, members write, owners manage keys and members.
              Workspace isolation is enforced server-side and covered by tests.</p>
          </div>
        )}
      </main>
    </div>
  );
}
