"""Run the task-tagged evals over cases/ and print the grid (the doc's table, executable).

Usage:
  .venv/bin/python scripts/run_evals.py                 free: canned model replies, no API
  .venv/bin/python scripts/run_evals.py --live          real model (needs ANTHROPIC_API_KEY)
  .venv/bin/python scripts/run_evals.py case_name ...   only these cases
  .venv/bin/python scripts/run_evals.py --judge         also grade with a judge model (uses your key)

The free mode proves the code around the model (reconcile, rules, summary). Only --live
measures the model. Exit status is 1 if any check fails.
"""

from __future__ import annotations

import sys

from planner.cases import discover_case_dirs, discover_compile_dirs, load_case, load_compile_case
from planner.checks import failures, format_grid, run_case, run_compile_case
from planner.config import load_env
from planner.judge import make_judge_client
from planner.demo import compile_client, has_canned, scripted_client
from planner.model import AnthropicClient, ModelCallError


def main(argv: list[str]) -> int:
    live = "--live" in argv
    judged = "--judge" in argv
    names = [a for a in argv if not a.startswith("--")]

    judge_client = None
    if judged:  # grade free text and mapping relevance with a judge model (see judge_cases/)
        load_env()
        try:
            judge_client = make_judge_client()
        except ModelCallError as err:
            print(f"cannot start the judge: {err}")
            return 2
        print(f"judge model: {judge_client.model}  (calibrate it first: scripts/run_judge_calibration.py)\n")
    client_for = None
    live_client = None
    client_for_compile = lambda c: compile_client(c.name)  # noqa: E731
    if live:
        load_env()
        try:
            client = AnthropicClient()
        except ModelCallError as err:
            print(f"cannot start: {err}")
            return 2
        print(f"model: {client.model}\n")
        client_for = lambda case: client  # noqa: E731
        live_client = client
    else:
        def client_for(case):
            return scripted_client(case.name)

    results = {}
    skipped = []
    for case_dir in discover_case_dirs():
        if names and case_dir.name not in names:
            continue
        if not live and not has_canned(case_dir.name):
            skipped.append(case_dir.name)
            continue
        case = load_case(case_dir)
        results[case.name] = run_case(case, client_for(case), judge_client=judge_client)

    for case_dir in discover_compile_dirs():
        if names and case_dir.name not in names and f"compile:{case_dir.name}" not in names:
            continue
        compile_case = load_compile_case(case_dir)
        client = client_for_compile(compile_case) if not live else live_client
        results[f"compile:{compile_case.name}"] = run_compile_case(compile_case, client)

    if not results:
        print("no cases to run")
        return 2
    print(format_grid(results))
    if skipped:
        print(f"\nSkipped (no canned reply; use --live): {', '.join(skipped)}")
    bad = failures(results)
    if bad:
        print("\nFailures:")
        for line in bad:
            print(f"  - {line}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
