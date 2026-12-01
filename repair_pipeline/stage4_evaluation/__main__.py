"""Explicit independent-evaluation entry point; no generation import or action."""

import argparse
import json
from pathlib import Path

from . import aggregate, evaluate


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    run = commands.add_parser("evaluate")
    run.add_argument("--selection", type=Path, required=True)
    run.add_argument("--plan", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    compare = commands.add_parser("aggregate")
    compare.add_argument("--records", type=Path, required=True)
    compare.add_argument("--output", type=Path, required=True)
    compare.add_argument("--expected-cases", type=Path,
                         help="JSON list of all intended case IDs, including wholly missing cases")
    args = parser.parse_args()
    if args.action == "evaluate":
        report = evaluate(args.selection, json.loads(args.plan.read_text()), args.output)
        summary = {key: report[key] for key in ("controls_valid", "pool_contains_successful_candidate", "selection_success")}
        print(json.dumps(summary, sort_keys=True))
    else:
        expected = json.loads(args.expected_cases.read_text()) if args.expected_cases else None
        report = aggregate(json.loads(args.records.read_text()), expected_cases=expected)
        with args.output.open("x") as stream:
            json.dump(report, stream, indent=2, sort_keys=True)
            stream.write("\n")
        print(json.dumps({"comparable_cases": report["comparable_cases"]}))


if __name__ == "__main__":
    main()
