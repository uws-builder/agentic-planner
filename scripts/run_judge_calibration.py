"""Check the judge itself against labeled examples, before trusting it to grade anything.

Usage:  .venv/bin/python scripts/run_judge_calibration.py [--repeat N]
Needs ANTHROPIC_API_KEY. Uses PLANNER_JUDGE_MODEL if set, else the default model.

judge_cases/ holds good outputs and planted-bad ones, each with a label a person gave. The judge
grades each one (N times) and this prints where it disagrees. The number that matters most is
FALSE PASSES: a bad output the judge let through. Exit status is 0 only when the judge is
trustworthy: no false passes, at least 90% agreement, and every case gradable.
"""

from __future__ import annotations

import sys

from planner.cases import discover_judge_dirs, load_judge_case
from planner.config import load_env
from planner.judge import calibrate, format_calibration, make_judge_client
from planner.model import ModelCallError


def main(argv: list[str]) -> int:
    repeat = int(argv[argv.index("--repeat") + 1]) if "--repeat" in argv else 3
    load_env()
    try:
        client = make_judge_client()
    except ModelCallError as err:
        print(f"cannot start: {err}")
        return 2
    cases = [load_judge_case(d) for d in discover_judge_dirs()]
    print(f"judge model: {client.model}; {len(cases)} labeled cases, each graded {repeat} time(s)\n")
    cal = calibrate(cases, client, repeat=repeat)
    print(format_calibration(cal))
    return 0 if cal.trustworthy() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
