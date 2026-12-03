"""Run the 10 scenarios and write a report.

    python -m simulator                 # scripted LLM, no keys needed (same as CI)
    python -m simulator --live          # real Groq models (needs GROQ_API_KEY)
    python -m simulator --live --only 3 4 9
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
from datetime import datetime
from pathlib import Path

from shared.config import ROOT, get_settings


def _pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, max(0, round(p / 100 * (len(s) - 1))))]


def build_report(results: list[dict], mode: str) -> tuple[dict, str]:
    lat = [x for r in results for x in r["turn_latency_ms"]]
    passed = [r for r in results if r["passed"]]
    false_conf = [r["key"] for r in results if r["false_confirmation"]]
    ungrounded = {r["key"]: r["ungrounded_numbers"] for r in results if r["ungrounded_numbers"]}
    costs = [r["cost_usd"] for r in results if r["cost_usd"] is not None]
    routing = {"fast": 0, "strong": 0}
    for r in results:
        for k, v in (r.get("routing") or {}).items():
            routing[k] = routing.get(k, 0) + (v or 0)
    transfer = {"requested": 0, "delivered": 0}
    for r in results:
        for k in transfer:
            transfer[k] += (r.get("transfer") or {}).get(k, 0) or 0
    transfer["success_rate"] = round(transfer["delivered"] / transfer["requested"], 3) if transfer["requested"] else None
    req = [r.get("llm_requests") or {} for r in results]
    req_avgs = [(x["est_tokens_avg"], x["count"]) for x in req if x.get("est_tokens_avg")]
    llm_req = {
        "count": sum(c for _, c in req_avgs),
        "est_tokens_avg": round(sum(a * c for a, c in req_avgs) / sum(c for _, c in req_avgs)) if req_avgs else None,
        "est_tokens_max": max((x.get("est_tokens_max") or 0 for x in req), default=None) or None,
        "rate_limit_waits": sum(x.get("rate_limit_waits", 0) for x in req),
    }
    summary = {
        "mode": mode,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "scenarios": len(results),
        "passed": len(passed),
        "task_completion_rate": round(len(passed) / len(results), 3) if results else None,
        "false_confirmations": len(false_conf),
        "false_confirmation_scenarios": false_conf,
        "ungrounded_numbers": ungrounded,
        "turn_latency_ms": {"p50": _pct(lat, 50), "p95": _pct(lat, 95), "samples": len(lat)},
        "llm_routing": routing,
        "transfers": transfer,
        "llm_requests": llm_req,
        "avg_cost_usd": round(statistics.mean(costs), 5) if costs else None,
    }
    lines = [
        f"# Simulated caller report ({mode})",
        "",
        f"Generated {summary['generated_at']}. Mode **{mode}**: "
        + ("a deterministic stand-in replaces the LLM; everything else (prompt, tools, guardrails, API, database, "
           "faults, handoffs, knowledge base) is real." if mode == "scripted" else
           "real Groq models with fast/strong routing; caller lines are scripted text (what speech-to-text would produce)."),
        "",
        "| Metric | Result | Target |",
        "|---|---|---|",
        f"| Scenarios passed | {len(passed)} / {len(results)} | 10 / 10 |",
        f"| Task completion | {summary['task_completion_rate']:.0%} | ≥ 85% |" if results else None,
        f"| False booking confirmations | {len(false_conf)} | 0 |",
        f"| Answers with ungrounded numbers | {len(ungrounded)} | ≤ 2% |",
        f"| LLM request size, average / largest (estimated tokens) | {llm_req['est_tokens_avg']} / {llm_req['est_tokens_max']} | "
        "fits Groq free tier (8,000 tokens/min per model) |" if llm_req["est_tokens_avg"] else None,
        f"| Turns where every model was rate limited (caller heard a filler) | {llm_req['rate_limit_waits']} | |"
        if mode == "live" else None,
        f"| Handoffs delivered with a summary | {transfer['delivered']} / {transfer['requested']} | ≥ 98% |"
        if transfer["requested"] else None,
        f"| Turn latency p50 / p95 (text only, no audio) | {summary['turn_latency_ms']['p50']:.0f} / {summary['turn_latency_ms']['p95']:.0f} ms | p95 ≤ 2000 ms |"
        if lat and mode == "live" else None,
        f"| LLM calls fast / strong | {routing.get('fast', 0)} / {routing.get('strong', 0)} | |" if mode == "live" else None,
        f"| Avg LLM + transport cost per scenario | ₹{summary['avg_cost_usd'] * get_settings().usd_to_inr:.3f} | |" if mode == "live" and costs else None,
        "",
        "| # | Scenario | Result | Checks |",
        "|---|---|---|---|",
    ]
    for r in results:
        checks = "<br>".join(("✅ " if c["passed"] else "❌ ") + c["name"] + (f" ({c['detail']})" if not c["passed"] and c["detail"] else "")
                             for c in r["checks"]) or f"❌ {r['error']}"
        lines.append(f"| {r['id']} | {r['title']} | {'PASS' if r['passed'] else 'FAIL'} | {checks} |")
    lines += ["", "## Transcripts", ""]
    for r in results:
        lines.append(f"### {r['id']}. {r['title']}")
        lines.append("")
        for t in r["transcript"]:
            lines.append(f"- **{t['who']}**: {t['text']}")
        lines.append(f"- _tools_: {', '.join(r['tool_calls']) or 'none'}")
        lines.append("")
    return summary, "\n".join(x for x in lines if x is not None)


async def main() -> int:
    from simulator.harness import run_scenario
    from simulator.scenarios import SCENARIOS

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--live", action="store_true", help="use the real Groq models (needs GROQ_API_KEY)")
    ap.add_argument("--only", type=int, nargs="*", help="scenario numbers to run")
    ap.add_argument("--report", default=None, help="markdown report path (default docs/simulation-report[-live].md)")
    ap.add_argument("--pace", type=float, default=None,
                    help="seconds between caller turns (live default 3, or SIM_PACE_S)")
    ap.add_argument("--gap", type=float, default=None,
                    help="seconds between scenarios (live default 20) so Groq's per-minute budget recovers")
    args = ap.parse_args()
    mode = "live" if args.live else "scripted"
    chosen = [s for s in SCENARIOS if not args.only or s.id in args.only]

    results = []
    gap = (20.0 if mode == "live" else 0.0) if args.gap is None else args.gap
    for n, sc in enumerate(chosen):
        if n and gap:
            print(f"         (waiting {gap:.0f} s for Groq's per-minute limit)")
            await asyncio.sleep(gap)
        res = await run_scenario(sc, mode, pace_s=args.pace)
        d = res.as_dict()
        results.append(d)
        mark = "PASS" if d["passed"] else "FAIL"
        print(f"[{mark}] {sc.id:2d}. {sc.title}")
        for c in res.checks:
            if not c.passed:
                print(f"         x {c.name} {c.detail}")
        if res.error:
            print(f"         x {res.error}")

    summary, md = build_report(results, mode)
    report = Path(args.report) if args.report else ROOT / "docs" / ("simulation-report.md" if mode == "scripted" else "simulation-report-live.md")
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(md + "\n", encoding="utf-8")
    (ROOT / "data").mkdir(exist_ok=True)
    (ROOT / "data" / f"simulation-{mode}.json").write_text(
        json.dumps({"summary": summary, "results": results}, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n{summary['passed']}/{summary['scenarios']} passed, {summary['false_confirmations']} false confirmations. "
          f"Report: {report.relative_to(ROOT) if report.is_relative_to(ROOT) else report}")
    return 0 if summary["passed"] == summary["scenarios"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
