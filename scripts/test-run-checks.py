import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RUN = Path(__file__).resolve().parents[1] / "actions/run-checks/run.py"


class RunChecks(unittest.TestCase):
    def invoke(self, checks, timeout=5):
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp, "summary")
            result = subprocess.run(
                [sys.executable, RUN], cwd=tmp, text=True, capture_output=True,
                env=dict(os.environ, CHECKS=json.dumps(checks), CHECK_WORKERS="2",
                         CHECK_TIMEOUT=str(timeout), GITHUB_STEP_SUMMARY=str(summary)),
                timeout=15,
            )
            self.assertTrue(summary.exists(), result.stderr)
            return result, summary.read_text()

    def test_failure_and_timeout_keep_other_results(self):
        result, summary = self.invoke({
            "failure": ["false"], "missing": ["nonexistent-gat-command"],
            "slow": ["sleep", "10"], "last": ["echo", "$HOME"],
        }, timeout=1)
        self.assertEqual(result.returncode, 1)
        self.assertIn("failure | failed (1)", summary)
        self.assertIn("missing | failed to start", summary)
        self.assertIn("slow | timed out", summary)
        self.assertIn("last | passed", summary)
        self.assertIn("\n$HOME\n\n::endgroup::", result.stdout)

    def test_independent_commands_overlap(self):
        if hasattr(os, "sched_getaffinity") and len(os.sched_getaffinity(0)) < 2:
            self.skipTest("single CPU")
        result, summary = self.invoke({
            name: ["sh", "-c", f"touch {name}; until test -f {other}; do sleep .05; done"]
            for name, other in [("first", "second"), ("second", "first")]
        })
        self.assertEqual(result.returncode, 0, summary)
        self.assertEqual(summary.count("| passed |"), 2)


if __name__ == "__main__":
    unittest.main()
