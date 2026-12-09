"""Replay synthetic scenarios through Gemini and write a scored CSV."""

import argparse
import csv
import json
import os
from pathlib import Path
from unittest.mock import patch

import django

COLUMNS = ("scenario", "given data", "question", "answer", "expected", "results")


def main():
    django.setup()
    from . import agent
    from .evaluate_recommendation import evaluate_answer
    from .test_recommendations import LAT, LON, NOW, SCENARIOS, fixed_sources, scenario_context

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenarios", nargs="*", metavar="SCENARIO")
    parser.add_argument("--output", type=Path, default=Path("recommendation_results.csv"))
    parser.add_argument("--judge-model", default=os.getenv("GEMINI_JUDGE_MODEL") or "gemini/gemini-2.5-flash")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args()
    if args.list:
        print("\n".join(SCENARIOS))
        return

    names = args.scenarios or list(SCENARIOS)
    unknown = [name for name in names if name not in SCENARIOS]
    if unknown:
        parser.error(f"Unknown scenarios: {', '.join(unknown)}")
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        parser.error("GEMINI_API_KEY is not configured")

    lm_class = agent.dspy.LM
    judge = lm_class(args.judge_model, api_key=api_key, cache=False, temperature=0)
    failures = 0
    with args.output.open("w", encoding="utf-8-sig", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=COLUMNS)
        writer.writeheader()
        for name in names:
            fixture = SCENARIOS[name]
            row = {
                "scenario": name,
                "question": fixture.message,
                "expected": fixture.expected_reply,
                "answer": "",
            }
            stage = "Agent"
            try:
                with fixed_sources(fixture), patch.object(
                    agent.dspy, "LM", side_effect=lambda *a, **kw: lm_class(*a, cache=False, **kw)
                ):
                    row["given data"] = json.dumps({
                        "current_time": NOW.isoformat(),
                        "device_gps": {"latitude": LAT, "longitude": LON},
                        "lookup": scenario_context(),
                    }, ensure_ascii=False, indent=2)
                    result = agent.run_agent(
                        current_time=NOW.isoformat(), history="", message=fixture.message, lat=LAT, lon=LON,
                    )
                row["answer"] = str(result.agent_reply or "")
                stage = "LLM evaluator"
                verdict, reason = evaluate_answer(judge, row)
                if result.reports_incident != fixture.reports_incident:
                    verdict = "FAIL"
                    reason += (
                        f" | reports_incident={result.reports_incident} "
                        f"แต่คาดว่าเป็น {fixture.reports_incident}"
                    )
                if not row["answer"].strip():
                    verdict = "FAIL"
                    reason += " | Agent ไม่ส่งคำตอบ"
                row["results"] = f"{verdict} | {reason}"
            except Exception as error:
                verdict = "ERROR"
                row["results"] = f"ERROR | {stage} ({type(error).__name__})"
            writer.writerow(row)
            output.flush()
            print(f"{name}: {row['results']}", flush=True)
            failures += verdict != "PASS"

    print(f"CSV: {args.output} ({len(names)} scenarios)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
