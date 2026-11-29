import importlib.util
from pathlib import Path
import tempfile
import subprocess
import sys
import unittest

spec = importlib.util.spec_from_file_location("ci_timing_report", Path(__file__).with_name("report.py"))
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)


class TimingReportTests(unittest.TestCase):
    def test_budget_cli_fails_and_preserves_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build, tests, output, summary = [root / name for name in ['build.log', 'test.log', 'report.json', 'summary.md']]
            build.write_text('CI command elapsed: 117.0s\n')
            tests.write_text("Test Case '-[StudyTests testSlow]' passed (61.0 seconds).\nCI command elapsed: 70.0s\n")
            result = subprocess.run([sys.executable, str(Path(report.__file__)),
                                     '--build-log', str(build), '--test-log', str(tests),
                                     '--output', str(output), '--summary', str(summary),
                                     '--max-test-seconds', '60', '--max-case-seconds', '10'],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn('Test phase 70.0s exceeds 60s budget', result.stdout)
            self.assertIn('budgetFailures', output.read_text())
            self.assertIn('Runtime budget failed', summary.read_text())
            self.assertIn('117.0', summary.read_text())

    def test_fast_budget_rejects_growth_and_missing_measurements(self):
        phases = {'test': {'state': 'recorded', 'seconds': 59, 'tests': [
            {'id': 'fast', 'status': 'passed', 'seconds': 0.2}]}}
        self.assertEqual(report.budget_failures(phases, 60, 10), [])
        phases['test']['seconds'] = 61
        self.assertTrue(report.budget_failures(phases, 60, 10))
        phases['test']['seconds'] = 59
        phases['test']['tests'][0]['seconds'] = 11
        self.assertTrue(report.budget_failures(phases, 60, 10))
        for phase in [{'state': 'missing', 'seconds': None, 'tests': []},
                      {'state': 'interrupted', 'seconds': None, 'tests': []},
                      {'state': 'recorded', 'seconds': 1, 'tests': []}]:
            self.assertTrue(report.budget_failures({'test': phase}, 60, 10))

    def test_slow_failed_and_successful_tests_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.log"
            path.write_text("Test Case '-[StudyTests testFont]' passed (61.827 seconds).\n"
                            "Test Case '-[StudyTests testMissingInk]' failed (0.002 seconds).\n"
                            "CI command elapsed: 356.3s\n")
            phase = report.read_phase(path)
            self.assertEqual(phase["seconds"], 356.3)
            self.assertEqual([test["status"] for test in phase["tests"]], ["passed", "failed"])
            self.assertEqual(phase["tests"][0]["seconds"], 61.827)
            text = report.summary({"revision": "test", "phases": {"test": phase}})
            self.assertIn("61.827", text)
            self.assertIn("Complete timing evidence", text)

    def test_interruption_and_missing_logs_are_not_zero_second_success(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.log"
            self.assertEqual(report.read_phase(path)["state"], "missing")
            path.write_text("Test Case 'StudyTests.testFont' started\n")
            self.assertEqual(report.read_phase(path)["state"], "interrupted")
            self.assertIsNone(report.read_phase(path)["seconds"])
