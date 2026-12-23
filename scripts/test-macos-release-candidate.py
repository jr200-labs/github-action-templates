"""Run trusted-release guards against real local branches without a Mac."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
STEPS = json.loads(subprocess.check_output(
    ["yq", "-o=json", ".jobs.publish.steps", ROOT / ".github/workflows/publish_macos_app.yaml"]))


class TrustedTag(unittest.TestCase):
    def test_event_boundary(self):
        for event, ref, allowed in [
            ("pull_request", "refs/heads/main", False),
            ("push", "refs/heads/main", True),
            ("workflow_dispatch", "refs/heads/feature", False),
            ("workflow_dispatch", "refs/tags/v1", True),
            ("workflow_dispatch", "refs/tags/other", False),
        ]:
            env = dict(os.environ, GITHUB_EVENT_NAME=event, GITHUB_REF=ref, DEFAULT_BRANCH="main", TAG="v1")
            self.assertEqual(subprocess.run(["bash", "-c", STEPS[0]["run"]], env=env).returncode == 0, allowed)

    def test_release_sha_and_default_branch_ancestry(self):
        with tempfile.TemporaryDirectory() as work:
            def git(*args):
                return subprocess.check_output(["git", "-c", "user.email=test@example.org",
                    "-c", "user.name=Test", "-c", "core.hooksPath=/dev/null", *args],
                    cwd=work, text=True).strip()
            def check(sha):
                env = dict(os.environ, EXPECTED=sha, DEFAULT_BRANCH="main", GITHUB_OUTPUT=os.devnull)
                return subprocess.run(["bash", "-c", STEPS[3]["run"]], cwd=work, env=env).returncode == 0
            git("init", "-q")
            git("commit", "--allow-empty", "-qm", "test: trusted source")
            git("update-ref", "refs/remotes/origin/main", "HEAD")
            self.assertTrue(check(git("rev-parse", "HEAD")))
            self.assertFalse(check("0" * 40))
            git("commit", "--allow-empty", "-qm", "test: unmerged source")
            self.assertFalse(check(git("rev-parse", "HEAD")))


if __name__ == "__main__":
    unittest.main()
