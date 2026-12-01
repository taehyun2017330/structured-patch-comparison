"""Run a unittest suite and emit the shared screening/evaluation JSON receipt.

Run from the source checkout: python /absolute/path/to/unittest_receipt.py
--start tests [--pattern test*.py]. The final stdout line is the receipt. Test
errors, empty collection, and skips remain unknown to the consuming stages.
"""
import argparse
import json
import os
import sys
import unittest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default="tests")
    parser.add_argument("--pattern", default="test*.py")
    parser.add_argument("--top-level")
    args = parser.parse_args()
    sys.path.insert(0, os.getcwd())
    try:
        suite = unittest.TestLoader().discover(args.start, args.pattern, args.top_level)
        result = unittest.TextTestRunner(stream=sys.stderr, verbosity=2).run(suite)
        failures = len(result.failures) + len(result.unexpectedSuccesses)
        errors = len(result.errors)
        skipped = len(result.skipped) + len(result.expectedFailures)
        count = result.testsRun
        status = "error" if errors or skipped or not count else "fail" if failures else "pass"
        record = {"evaluation_status": status, "tests_executed": count,
                  "failures": failures, "errors": errors, "skipped": skipped}
    except Exception as error:
        record = {"evaluation_status": "error", "tests_executed": 0,
                  "failures": 0, "errors": 1, "skipped": 0,
                  "collection_error": type(error).__name__ + ": " + str(error)}
    print(json.dumps(record, sort_keys=True))
    return {"pass": 0, "fail": 1, "error": 2}[record["evaluation_status"]]


if __name__ == "__main__":
    raise SystemExit(main())
