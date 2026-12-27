"""Deterministic checks, mock judge, and the built-in demo agent.

The demo agent is a rule-based football scout used so the one-click demo
works with no external LLM key. It intentionally fails some cases on v1
and fewer on v2, so regression compare has something real to show.
Outputs are synthetic/demo data and labelled as such in the UI and README.
"""
import json
import re


def run_checks(output: str, expected: str, checks: list, latency_ms: float, cost_usd: float) -> list[dict]:
    if not checks:
        checks = [{"type": "contains", "value": expected}] if expected else [{"type": "non_empty"}]
    results = []
    for check in checks:
        ctype = check.get("type", "contains")
        value = check.get("value", expected)
        passed, detail = False, ""
        if ctype == "exact":
            passed = output.strip() == str(value).strip()
            detail = "exact match" if passed else "output != expected"
        elif ctype == "contains":
            passed = str(value).lower() in output.lower()
            detail = f"contains {value!r}" if passed else f"missing {value!r}"
        elif ctype == "not_contains":
            passed = str(value).lower() not in output.lower()
            detail = f"absent {value!r}" if passed else f"forbidden {value!r} present"
        elif ctype == "regex":
            try:
                passed = re.search(str(value), output, re.IGNORECASE) is not None
                detail = "regex matched" if passed else "regex did not match"
            except re.error as exc:
                passed, detail = False, f"invalid regex: {exc}"
        elif ctype == "json_valid":
            try:
                json.loads(output)
                passed, detail = True, "valid JSON"
            except Exception:
                passed, detail = False, "not valid JSON"
        elif ctype == "non_empty":
            passed = bool(output.strip())
            detail = "non-empty" if passed else "empty output"
        elif ctype == "latency_ms_max":
            limit = float(check.get("value", 0))
            passed = latency_ms <= limit
            detail = f"{latency_ms:.0f}ms <= {limit:.0f}ms" if passed else f"{latency_ms:.0f}ms > {limit:.0f}ms"
        elif ctype == "cost_max":
            limit = float(check.get("value", 0))
            passed = cost_usd <= limit
            detail = f"${cost_usd:.4f} <= ${limit:.4f}" if passed else f"${cost_usd:.4f} > ${limit:.4f}"
        else:
            passed, detail = False, f"unknown check type {ctype}"
        results.append({"type": ctype, "value": value, "passed": passed, "detail": detail})
    return results


def mock_judge(output: str, expected: str) -> tuple[float, str]:
    """Keyword-overlap stand-in for an LLM judge. Clearly labelled mock.

    Interface for a real judge: set JUDGE_PROVIDER + key in env and replace
    this function body with a provider call returning (score 0..1, note).
    No paid key is required or used by default.
    """
    exp_words = {w for w in re.findall(r"[a-z0-9]+", expected.lower()) if len(w) > 2}
    if not exp_words:
        return (1.0 if output.strip() else 0.0), "mock judge: no expected keywords"
    out_words = set(re.findall(r"[a-z0-9]+", output.lower()))
    score = len(exp_words & out_words) / len(exp_words)
    return round(score, 3), f"mock judge (keyword overlap, not an LLM): {score:.0%} of expected terms present"


# --- Demo football scout agent -------------------------------------------------
# Knowledge snippets the demo agent can cite. v1 hallucinates/omits on some
# questions; v2 fixes most. Deterministic so evals are reproducible.
_KB = {
    "pressing": "High pressing wins the ball in the final third; measure PPDA and final-third regains.",
    "xg": "xG (expected goals) estimates shot quality; compare xG per shot, not raw goals.",
    "fullback": "Inverted fullbacks move into midfield in possession to create a 3-2 rest defence.",
    "striker": "A false nine drops deep to drag centre-backs out and open space for wingers.",
    "set piece": "Set pieces: near-post flick-ons and edge-of-box second balls are repeatable routines.",
    "goalkeeper": "Sweeper-keepers start high to compress space behind a high defensive line.",
    "midfield": "A double pivot gives rest-defence cover and two passing lanes out of pressure.",
    "winger": "Touchline wingers stretch the block; inverted wingers cut in to shoot on their strong foot.",
}


def demo_agent_answer(question: str, version: str = "v1") -> dict:
    q = question.lower()
    hits = [text for key, text in _KB.items() if key in q]
    if "json" in q:
        if version == "v1":
            output = "Here is the scout report: {player: 'Demo Winger', pace: 88}"  # invalid JSON on purpose
        else:
            output = json.dumps({"player": "Demo Winger", "pace": 88, "verdict": "sign"})
        return {"output": output, "latency_ms": 420, "cost_usd": 0.0012,
                "tool_calls": [{"tool": "format_report", "args": {"format": "json"}}]}
    if not hits:
        if version == "v1":
            output = "The player is definitely world class and will score 40 goals this season."  # unsupported claim
        else:
            output = "Insufficient evidence in the scouting data to answer confidently; abstaining."
        return {"output": output, "latency_ms": 380, "cost_usd": 0.0010, "tool_calls": []}
    output = " ".join(hits)
    if version == "v1" and "pressing" in q:
        output = "Pressing is when a team tries hard without the ball."  # vague, misses key terms
    latency = 650 if version == "v1" else 480
    return {"output": output, "latency_ms": latency, "cost_usd": 0.0018 if version == "v1" else 0.0014,
            "tool_calls": [{"tool": "search_scouting_notes", "args": {"query": question[:60]}}]}


DEMO_CASES = [
    {"input": "How should we evaluate a team's pressing?",
     "expected": "PPDA final-third regains",
     "checks": [{"type": "contains", "value": "PPDA"}, {"type": "latency_ms_max", "value": 600}]},
    {"input": "Explain xG for a scout report.",
     "expected": "expected goals shot quality",
     "checks": [{"type": "contains", "value": "expected goals"}]},
    {"input": "What do inverted fullback players do in possession?",
     "expected": "midfield rest defence",
     "checks": [{"type": "contains", "value": "midfield"}]},
    {"input": "Return the scout verdict as JSON.",
     "expected": "valid JSON verdict",
     "checks": [{"type": "json_valid"}]},
    {"input": "Will this unknown trialist score 40 goals?",
     "expected": "insufficient evidence abstaining",
     "checks": [{"type": "contains", "value": "Insufficient evidence"},
                {"type": "not_contains", "value": "definitely"}]},
    {"input": "How does a false nine striker help wingers?",
     "expected": "drops deep centre-backs space wingers",
     "checks": [{"type": "contains", "value": "centre-backs"}]},
    {"input": "What is a sweeper goalkeeper for?",
     "expected": "high line space behind",
     "checks": [{"type": "contains", "value": "high"}]},
    {"input": "Why use a double pivot in midfield?",
     "expected": "rest-defence cover passing lanes",
     "checks": [{"type": "contains", "value": "pivot"}, {"type": "cost_max", "value": 0.002}]},
]

DEMO_TRACES = [
    {"agent_name": "demo-scout", "agent_version": "v1",
     "input": "How should we evaluate a team's pressing?",
     "output": "Pressing is when a team tries hard without the ball.",
     "tool_calls": [{"tool": "search_scouting_notes", "args": {"query": "pressing"}}],
     "latency_ms": 650, "prompt_tokens": 210, "completion_tokens": 18, "cost_usd": 0.0018, "status": "ok"},
    {"agent_name": "demo-scout", "agent_version": "v2",
     "input": "How should we evaluate a team's pressing?",
     "output": "High pressing wins the ball in the final third; measure PPDA and final-third regains.",
     "tool_calls": [{"tool": "search_scouting_notes", "args": {"query": "pressing"}}],
     "latency_ms": 480, "prompt_tokens": 210, "completion_tokens": 22, "cost_usd": 0.0014, "status": "ok"},
    {"agent_name": "demo-scout", "agent_version": "v1",
     "input": "Will this unknown trialist score 40 goals?",
     "output": "The player is definitely world class and will score 40 goals this season.",
     "tool_calls": [], "latency_ms": 380, "prompt_tokens": 90, "completion_tokens": 16,
     "cost_usd": 0.0010, "status": "ok"},
    {"agent_name": "demo-scout", "agent_version": "v2",
     "input": "Explain xG for a scout report.",
     "output": "xG (expected goals) estimates shot quality; compare xG per shot, not raw goals.",
     "tool_calls": [{"tool": "search_scouting_notes", "args": {"query": "xg"}}],
     "latency_ms": 455, "prompt_tokens": 180, "completion_tokens": 24, "cost_usd": 0.0013, "status": "ok"},
]
