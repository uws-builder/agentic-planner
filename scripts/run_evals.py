"""Run the task-tagged evals over cases/ and print the grid (the doc's table, executable).

Usage:
  .venv/bin/python scripts/run_evals.py                 free: canned model replies, no API
  .venv/bin/python scripts/run_evals.py --live          real model (needs ANTHROPIC_API_KEY)
  .venv/bin/python scripts/run_evals.py case_name ...   only these cases

The free mode proves the code around the model (reconcile, rules, summary). Only --live
measures the model. Exit status is 1 if any check fails.
"""

from __future__ import annotations

import copy
import sys

from planner.cases import discover_case_dirs, load_case
from planner.checks import failures, format_grid, run_case
from planner.config import load_env
from planner.demo import canned_mapping, demo_response, has_canned
from planner.model import AnthropicClient, ModelCallError, ScriptedClient


def main(argv: list[str]) -> int:
    live = "--live" in argv
    names = [a for a in argv if not a.startswith("--")]

    client_for = None
    if live:
        load_env()
        try:
            client = AnthropicClient()
        except ModelCallError as err:
            print(f"cannot start: {err}")
            return 2
        print(f"model: {client.model}\n")
        client_for = lambda case: client  # noqa: E731
    else:
        def client_for(case):
            replies = [demo_response(case.name)]
            if canned_mapping(case.name) is not None:
                replies.append(canned_mapping(case.name))
            return ScriptedClient(copy.deepcopy(replies))

    results = {}
    skipped = []
    for case_dir in discover_case_dirs():
        if names and case_dir.name not in names:
            continue
        if not live and not has_canned(case_dir.name):
            skipped.append(case_dir.name)
            continue
        case = load_case(case_dir)
        results[case.name] = run_case(case, client_for(case))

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
