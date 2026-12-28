"""CI eval gate: run the golden demo set (v2) + judge calibration.

Fails (exit 1) if pass rate < EVAL_GATE_MIN_PASS_RATE (default 0.9) or
mock-judge calibration agreement < EVAL_GATE_MIN_AGREEMENT (default 0.75).
No DB, no keys, deterministic — safe for CI on every push.
Usage: python backend/scripts/eval_gate.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.evals import DEMO_CASES, demo_agent_answer, run_checks  # noqa: E402
from app.llmops import calibration_report, failure_categories  # noqa: E402


def main() -> int:
    version = os.environ.get("EVAL_GATE_AGENT_VERSION", "v2")
    min_pass = float(os.environ.get("EVAL_GATE_MIN_PASS_RATE", "0.9"))
    min_agree = float(os.environ.get("EVAL_GATE_MIN_AGREEMENT", "0.75"))
    passed, failures = 0, []
    for case in DEMO_CASES:
        ans = demo_agent_answer(case["input"], version)
        checks = run_checks(ans["output"], case["expected"], case["checks"],
                            ans["latency_ms"], ans["cost_usd"])
        ok = all(c["passed"] for c in checks)
        passed += ok
        if not ok:
            failures.append((case["input"], failure_categories(checks)))
    rate = passed / len(DEMO_CASES)
    cal = calibration_report("mock")
    print(f"eval gate: agent {version} pass {passed}/{len(DEMO_CASES)} = {rate:.0%} "
          f"(min {min_pass:.0%}); judge calibration agreement {cal['agreement']:.0%} "
          f"(min {min_agree:.0%}, confusion {cal['confusion']})")
    for inp, cats in failures:
        print(f"  FAIL {inp} -> {cats}")
    if rate < min_pass or cal["agreement"] < min_agree:
        print("eval gate: FAILED")
        return 1
    print("eval gate: PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
