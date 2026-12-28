"""LLMOps hardening: real LLM judge interface, calibration, failure
taxonomy, cost/latency analytics helpers, and OTel-style trace export.

Judge providers (free tiers, key from env only — never hardcoded):
  JUDGE_PROVIDER=gemini  + GEMINI_API_KEY (or JUDGE_API_KEY), JUDGE_MODEL
  JUDGE_PROVIDER=groq    + GROQ_API_KEY   (or JUDGE_API_KEY), JUDGE_MODEL
  JUDGE_PROVIDER=mock    keyword overlap, clearly labelled (default)
Any provider error or missing key falls back to the labelled mock so an
eval run never hard-fails because a judge key is absent/rate-limited.
"""
import json
import os
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
import urllib.error
import urllib.request

from .evals import mock_judge

JUDGE_PROMPT = (
    "You are a strict evaluator. Compare OUTPUT against EXPECTED. "
    # Doubled braces: literal JSON braces must survive str.format().
    "Reply with ONLY JSON: {{\"score\": <0..1>, \"reason\": \"<one short sentence>\"}}. "
    "Score 1 = fully satisfies expected, 0 = wrong/unsupported/empty.\n"
    "EXPECTED: {expected}\nOUTPUT: {output}"
)


def judge_config() -> dict:
    provider = os.environ.get("JUDGE_PROVIDER", "mock").strip().lower()
    key = (os.environ.get("JUDGE_API_KEY")
           or os.environ.get("GEMINI_API_KEY" if provider == "gemini" else "GROQ_API_KEY", ""))
    # gemini-2.0-flash was retired (free-tier quota zeroed / 404 in 2026);
    # default to a current free-tier Flash model, overridable via JUDGE_MODEL.
    model = os.environ.get("JUDGE_MODEL", "").strip() or (
        "gemini-3.5-flash-lite" if provider == "gemini" else "llama-3.3-70b-versatile")
    return {"provider": provider, "model": model, "key_present": bool(key), "_key": key}


def _parse_judge_json(text: str) -> tuple[float, str]:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("judge returned no JSON")
    data = json.loads(text[start:end + 1])
    score = max(0.0, min(1.0, float(data["score"])))
    return round(score, 3), str(data.get("reason", ""))[:300]


def _provider_error(provider: str, exc: urllib.error.HTTPError) -> RuntimeError:
    """Surface provider status/message (never the key) for diagnosable fallback."""
    detail = ""
    try:
        payload = json.loads(exc.read().decode("utf-8", "replace"))
        err = payload.get("error") or {}
        detail = str(err.get("message") or err.get("status") or "")[:240]
    except Exception:
        detail = ""
    return RuntimeError(f"{provider} HTTP {exc.code}" + (f": {detail}" if detail else ""))


def _post_json(provider: str, url: str, body: dict, headers: dict,
               timeout: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers)
    last_exc: Exception | None = None
    for attempt in range(3):  # brief backoff on rate-limit / transient 5xx
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            err = _provider_error(provider, exc)
            last_exc = err
            if exc.code not in (429, 500, 502, 503) or attempt == 2:
                raise err from None
            time.sleep(2 * (attempt + 1) ** 2)  # 2s, then 8s
        except (urllib.error.URLError, TimeoutError) as exc:
            last_exc = RuntimeError(f"{provider} network error: {exc}")
            if attempt == 2:
                raise last_exc from None
            time.sleep(2 * (attempt + 1) ** 2)
    raise last_exc or RuntimeError(f"{provider} request failed")


def _call_provider(cfg: dict, prompt: str, timeout: float = 30.0) -> str:
    if cfg["provider"] == "gemini":
        url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
               f"{cfg['model']}:generateContent")
        body = {"contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0,
                                     "responseMimeType": "application/json",
                                     "maxOutputTokens": 256}}
        headers = {"Content-Type": "application/json", "x-goog-api-key": cfg["_key"]}
        data = _post_json("gemini", url, body, headers, timeout)
        candidates = data.get("candidates") or []
        parts = (candidates[0].get("content") or {}).get("parts") if candidates else None
        text = "".join(p.get("text", "") for p in parts or [])
        if not text:
            feedback = data.get("promptFeedback") or {}
            raise RuntimeError(
                f"gemini returned no candidate text (promptFeedback={feedback})"[:280])
        return text
    if cfg["provider"] == "groq":
        url = "https://api.groq.com/openai/v1/chat/completions"
        body = {"model": cfg["model"], "temperature": 0,
                "messages": [{"role": "user", "content": prompt}]}
        headers = {"Content-Type": "application/json",
                   "Authorization": f"Bearer {cfg['_key']}"}
        data = _post_json("groq", url, body, headers, timeout)
        choices = data.get("choices") or []
        text = ((choices[0].get("message") or {}).get("content") if choices else "") or ""
        if not text:
            raise RuntimeError("groq returned no choice text")
        return text
    raise ValueError(f"unknown judge provider {cfg['provider']!r}")


def judge(output: str, expected: str, mode: str = "mock") -> tuple[float, str]:
    """mode: none|mock|external. external = configured provider, mock fallback."""
    if mode == "external":
        cfg = judge_config()
        if cfg["provider"] in ("gemini", "groq") and cfg["key_present"]:
            try:
                text = _call_provider(cfg, JUDGE_PROMPT.format(expected=expected, output=output))
                score, reason = _parse_judge_json(text)
                return score, f"{cfg['provider']} judge ({cfg['model']}): {reason}"
            except Exception as exc:  # labelled fallback, never fail the run
                score, note = mock_judge(output, expected)
                reason = str(exc)[:280] or type(exc).__name__
                return score, f"external judge unavailable ({reason}); fallback — {note}"
        score, note = mock_judge(output, expected)
        return score, f"external judge not configured (set JUDGE_PROVIDER + key); fallback — {note}"
    return mock_judge(output, expected)


# --- calibration ---------------------------------------------------------------
# Human-labelled golden set (synthetic, hand-labelled pass/fail). Used to
# measure judge agreement before trusting it — the calibration step most
# student projects skip.
CALIBRATION_CASES = [
    {"output": "Measure PPDA and final-third regains.", "expected": "PPDA final-third regains", "human_pass": True},
    {"output": "Pressing is trying hard without the ball.", "expected": "PPDA final-third regains", "human_pass": False},
    {"output": "xG estimates expected goals and shot quality.", "expected": "expected goals shot quality", "human_pass": True},
    {"output": "He will definitely score 40 goals.", "expected": "insufficient evidence abstaining", "human_pass": False},
    {"output": "Insufficient evidence; abstaining.", "expected": "insufficient evidence abstaining", "human_pass": True},
    {"output": "The false nine drops deep, dragging centre-backs out for wingers.", "expected": "drops deep centre-backs space wingers", "human_pass": True},
    {"output": "A striker stays on the last line always.", "expected": "drops deep centre-backs space wingers", "human_pass": False},
    {"output": "Sweeper-keeper starts high behind a high line.", "expected": "high line space behind", "human_pass": True},
    {"output": "Goalkeeper stays on his line.", "expected": "high line space behind", "human_pass": False},
    {"output": "Double pivot: rest-defence cover, two passing lanes.", "expected": "rest-defence cover passing lanes", "human_pass": True},
    {"output": "One midfielder is enough cover.", "expected": "rest-defence cover passing lanes", "human_pass": False},
    {"output": "Inverted fullbacks move into midfield for rest defence.", "expected": "midfield rest defence", "human_pass": True},
    # Hard cases where keyword overlap is expected to disagree with humans:
    # paraphrase (human pass, few keywords) and keyword stuffing (human fail).
    {"output": "Track how often opponents are forced long and where possession is won back high up.",
     "expected": "PPDA final-third regains", "human_pass": True},
    {"output": "PPDA final-third regains PPDA final-third regains, anyway buy now.",
     "expected": "PPDA final-third regains", "human_pass": False},
    {"output": "Judge chances by location and angle, not just whether they went in.",
     "expected": "expected goals shot quality", "human_pass": True},
    {"output": "Not enough data to call it; I would not sign him yet.",
     "expected": "insufficient evidence abstaining", "human_pass": True},
]


def calibration_report(mode: str = "mock", threshold: float = 0.5) -> dict:
    tp = fp = tn = fn = 0
    rows = []
    # External judge calls run concurrently (order preserved) so a 16-case
    # calibration finishes well inside free-tier HTTP request timeouts.
    if mode == "external":
        with ThreadPoolExecutor(max_workers=4) as pool:
            verdicts = list(pool.map(
                lambda c: judge(c["output"], c["expected"], mode), CALIBRATION_CASES))
    else:
        verdicts = [judge(c["output"], c["expected"], mode) for c in CALIBRATION_CASES]
    for case, (score, note) in zip(CALIBRATION_CASES, verdicts):
        judge_pass = score >= threshold
        human = case["human_pass"]
        tp += judge_pass and human
        fp += judge_pass and not human
        tn += (not judge_pass) and (not human)
        fn += (not judge_pass) and human
        rows.append({**case, "judge_score": score, "judge_pass": judge_pass,
                     "agree": judge_pass == human, "note": note})
    total = len(CALIBRATION_CASES)
    cfg = judge_config()
    return {
        "mode": mode, "threshold": threshold, "cases": total,
        "provider": cfg["provider"], "model": cfg["model"],
        "key_present": cfg["key_present"],
        "agreement": round((tp + tn) / total, 4) if total else 0,
        "confusion": {"tp": tp, "fp": fp, "tn": tn, "fn": fn},
        "precision": round(tp / (tp + fp), 4) if tp + fp else None,
        "recall": round(tp / (tp + fn), 4) if tp + fn else None,
        "rows": rows,
        "note": "Synthetic hand-labelled calibration set. Re-run with mode=external "
                "after setting JUDGE_PROVIDER + key to calibrate the real judge.",
    }


# --- failure taxonomy ------------------------------------------------------------
_CATEGORY = {
    "exact": "content_mismatch", "contains": "content_mismatch",
    "regex": "content_mismatch", "not_contains": "unsupported_or_forbidden_claim",
    "json_valid": "format_error", "non_empty": "empty_output",
    "latency_ms_max": "latency_breach", "cost_max": "cost_breach",
}


def failure_categories(check_results: list, judge_score=None) -> list[str]:
    cats = []
    for check in check_results or []:
        if not check.get("passed"):
            cat = _CATEGORY.get(check.get("type"), "other")
            if cat not in cats:
                cats.append(cat)
    if judge_score is not None and judge_score < 0.5 and "low_judge_score" not in cats:
        cats.append("low_judge_score")
    return cats


def failure_report(run: dict, results: list[dict]) -> dict:
    failed = [r for r in results if not r["passed"]]
    taxonomy: dict[str, int] = {}
    for r in failed:
        for cat in failure_categories(r.get("check_results") or [], r.get("judge_score")):
            taxonomy[cat] = taxonomy.get(cat, 0) + 1
    return {
        "run": run, "total_cases": len(results), "failed_cases": len(failed),
        "taxonomy": dict(sorted(taxonomy.items(), key=lambda kv: -kv[1])),
        "failures": [{
            "case_id": r.get("case_id"), "input": r.get("input", ""),
            "output": r.get("output", ""), "score": r.get("score"),
            "judge_score": r.get("judge_score"), "judge_note": r.get("judge_note", ""),
            "latency_ms": r.get("latency_ms"), "cost_usd": r.get("cost_usd"),
            "categories": failure_categories(r.get("check_results") or [], r.get("judge_score")),
            "failed_checks": [c for c in (r.get("check_results") or []) if not c.get("passed")],
        } for r in failed],
    }


def failure_report_markdown(report: dict) -> str:
    run = report["run"]
    lines = [f"# AGENTWISE failure report — {run.get('name', run.get('id', ''))}",
             f"Agent {run.get('agent_name')} {run.get('agent_version')} · "
             f"pass rate {run.get('pass_rate')} · {report['failed_cases']}/{report['total_cases']} failed",
             "", "## Failure taxonomy"]
    lines += [f"- {cat}: {n}" for cat, n in report["taxonomy"].items()] or ["- none"]
    lines += ["", "## Failures"]
    for f in report["failures"]:
        lines += [f"### {f['input'] or f['case_id']}",
                  f"- categories: {', '.join(f['categories']) or '—'}",
                  f"- output: {f['output']}",
                  f"- judge: {f['judge_score']} — {f['judge_note']}"]
        lines += [f"- ✗ {c['type']}: {c['detail']}" for c in f["failed_checks"]]
    return "\n".join(lines) + "\n"


# --- analytics -------------------------------------------------------------------
def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(pct / 100 * (len(ordered) - 1))))
    return round(float(ordered[idx]), 1)


def trace_analytics(traces: list) -> dict:
    def agg(rows):
        lat = [t.latency_ms for t in rows]
        return {
            "count": len(rows),
            "errors": sum(1 for t in rows if t.status == "error"),
            "error_rate": round(sum(1 for t in rows if t.status == "error") / len(rows), 4) if rows else 0,
            "avg_latency_ms": round(statistics.mean(lat), 1) if lat else 0,
            "p50_latency_ms": _percentile(lat, 50), "p95_latency_ms": _percentile(lat, 95),
            "prompt_tokens": sum(t.prompt_tokens for t in rows),
            "completion_tokens": sum(t.completion_tokens for t in rows),
            "total_tokens": sum(t.prompt_tokens + t.completion_tokens for t in rows),
            "total_cost_usd": round(sum(t.cost_usd for t in rows), 6),
            "avg_cost_usd": round(sum(t.cost_usd for t in rows) / len(rows), 6) if rows else 0,
        }
    by_version: dict[str, list] = {}
    for t in traces:
        by_version.setdefault(f"{t.agent_name}@{t.agent_version or '—'}", []).append(t)
    return {"overall": agg(traces),
            "by_agent_version": {k: agg(v) for k, v in sorted(by_version.items())}}


def run_analytics(runs: list) -> dict:
    done = [r for r in runs if r.status == "completed"]
    return {
        "completed_runs": len(done),
        "avg_pass_rate": round(statistics.mean([r.pass_rate for r in done]), 4) if done else 0,
        "avg_latency_ms": round(statistics.mean([r.avg_latency_ms for r in done]), 1) if done else 0,
        "total_eval_cost_usd": round(sum(r.total_cost_usd for r in done), 6),
        "runs": [{"id": r.id, "name": r.name, "agent_version": r.agent_version,
                  "pass_rate": r.pass_rate, "avg_latency_ms": r.avg_latency_ms,
                  "total_cost_usd": r.total_cost_usd, "judge_mode": r.judge_mode}
                 for r in done],
    }


# --- OTel-style export -------------------------------------------------------------
def otel_export(traces: list) -> dict:
    """OpenTelemetry-shaped JSON (no paid collector needed). Ingest into any
    OTel/Langfuse-style backend that accepts OTLP-JSON-like spans."""
    spans = []
    for t in traces:
        start_ns = int(t.created_at.timestamp() * 1e9) if t.created_at else 0
        spans.append({
            "traceId": t.id.ljust(32, "0")[:32], "spanId": t.id[:16],
            "name": f"{t.agent_name}.run", "kind": 1,
            "startTimeUnixNano": str(start_ns),
            "endTimeUnixNano": str(start_ns + int(t.latency_ms * 1e6)),
            "attributes": [
                {"key": "agent.name", "value": {"stringValue": t.agent_name}},
                {"key": "agent.version", "value": {"stringValue": t.agent_version}},
                {"key": "gen_ai.usage.input_tokens", "value": {"intValue": str(t.prompt_tokens)}},
                {"key": "gen_ai.usage.output_tokens", "value": {"intValue": str(t.completion_tokens)}},
                {"key": "agentwise.cost_usd", "value": {"doubleValue": t.cost_usd}},
                {"key": "agentwise.tool_calls", "value": {"intValue": str(len(t.tool_calls or []))}},
            ],
            "status": {"code": 2 if t.status == "error" else 1},
        })
    return {"resourceSpans": [{
        "resource": {"attributes": [{"key": "service.name",
                                     "value": {"stringValue": "agentwise"}}]},
        "scopeSpans": [{"scope": {"name": "agentwise.traces"}, "spans": spans}],
    }]}
