import unittest
from scripts.run_baseline import parse_summary


class BaselineSummaryTests(unittest.TestCase):
    def test_real_broad_suite_summary(self):
        parsed = parse_summary('tests finished: 420 passed, 4 skipped, 6 expected to fail, 5 exceptions,\nin 1.66 seconds')
        self.assertEqual(parsed, dict(summary_found=True, passed=420, skipped=4, xfailed=6, exceptions=5, xpassed=0, failed=0))

    def test_expected_pass_is_not_expected_failure(self):
        parsed = parse_summary('tests finished: 3 passed, 2 expected to fail but passed, in 0.2 seconds')
        self.assertEqual((parsed['xfailed'], parsed['xpassed']), (0, 2))

    def test_distinct_expected_pass_and_failure_counts(self):
        parsed = parse_summary('tests finished: 3 passed, 4 expected to fail, 2 expected to fail but passed, in 1 seconds')
        self.assertEqual((parsed['xfailed'], parsed['xpassed']), (4, 2))

    def test_missing_summary_cannot_report_success(self):
        parsed = parse_summary('prior unrelated output: 100 passed\nImportError')
        self.assertFalse(parsed['summary_found'])
        self.assertEqual(parsed['passed'], 0)
