#!/usr/bin/env python3
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ACTION = Path(__file__).resolve().parents[1] / "actions/reuse-rust-verification/lookup.sh"
TREE = "a" * 40
COMMIT = "b" * 40
REFS = [{"path": "example/templates/.github/workflows/ci_rust.yaml@channel", "sha": "c" * 40}]


class VerificationReuseTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.output = self.root / "outputs"
        self.routes = self.root / "routes.json"
        self.env = os.environ | {
            "PATH": f"{self.root}:{os.environ['PATH']}",
            "EXPECTED_TREE": TREE,
            "GITHUB_OUTPUT": str(self.output),
            "GITHUB_API_URL": "https://fixture.invalid",
            "GITHUB_REPOSITORY": "example/source",
            "GITHUB_RUN_ID": "2",
            "GITHUB_RUN_ATTEMPT": "1",
            "GH_TOKEN": "fixture-token",
            "DEFAULT_BRANCH": "main",
            "RUNNER_OS": "Linux",
            "RUNNER_LABEL": "fixture-runner",
            "BAZEL_TARGETS": '["//:all"]',
            "BAZEL_CACHE_WRITER": "true",
            "ROUTES": str(self.routes),
        }
        for name, output in {
            "git": TREE,
            "dpkg-query": "package amd64 1.0",
            "rustc": "rustc fixture",
            "rustfmt": "rustfmt fixture",
            "bazel": "bazel fixture",
        }.items():
            self.command(name, f"#!/bin/sh\nprintf '%s\\n' '{output}'\n")
        self.command("curl", """#!/usr/bin/env python3
import json, os, sys
url = sys.argv[-1].split("/repos/example/source/", 1)[1]
routes = json.load(open(os.environ["ROUTES"]))
if url not in routes:
    sys.exit(22)
print(json.dumps(routes[url]))
""")
        self.current = {"workflow_id": 42, "referenced_workflows": REFS}
        self.responses = {"actions/runs/2/attempts/1": self.current}
        identity = self.lookup()["identity"]
        self.prior = self.current | {
            "event": "push",
            "head_branch": "main",
            "head_repository": {"full_name": "example/source"},
            "head_sha": COMMIT,
        }
        self.job = {
            "name": "ci / check-cache-writer",
            "run_id": 1,
            "head_sha": COMMIT,
            "conclusion": "success",
            "steps": [{"name": f"Verified Rust tree {identity}", "conclusion": "success"}],
        }
        self.commit = {"tree": {"sha": TREE}}
        self.responses.update({
            "actions/workflows/42/runs?branch=main&event=push&per_page=8": {
                "workflow_runs": [{
                    "id": 1, "run_attempt": 1, "head_sha": COMMIT, "event": "push",
                    "head_commit": {"tree_id": TREE},
                }]
            },
            "actions/runs/1/attempts/1": self.prior,
            "actions/runs/1/attempts/1/jobs": {"jobs": [self.job]},
            f"git/commits/{COMMIT}": self.commit,
        })

    def command(self, name, text):
        command = self.root / name
        command.write_text(text)
        command.chmod(0o755)

    def lookup(self):
        self.routes.write_text(json.dumps(self.responses))
        self.output.write_text("")
        subprocess.run(["bash", ACTION], env=self.env, check=True, capture_output=True, timeout=10)
        return dict(line.split("=", 1) for line in self.output.read_text().splitlines())

    def test_reuses_success_from_another_commit_with_the_same_tree(self):
        self.assertEqual(self.lookup()["result"], "1")

    def test_does_not_accept_a_failed_job(self):
        self.job["conclusion"] = "failure"
        self.assertNotIn("result", self.lookup())

    def test_does_not_accept_a_changed_shared_workflow(self):
        self.prior["referenced_workflows"] = [REFS[0] | {"sha": "d" * 40}]
        self.assertNotIn("result", self.lookup())

    def test_does_not_accept_a_different_tree(self):
        self.commit["tree"]["sha"] = "e" * 40
        self.assertNotIn("result", self.lookup())

    def test_does_not_reuse_when_writer_policy_changes(self):
        self.env["BAZEL_CACHE_WRITER"] = "false"
        self.assertNotIn("result", self.lookup())

    def test_denied_actions_read_permission_runs_verification(self):
        self.responses.clear()
        self.assertEqual(self.lookup(), {})


if __name__ == "__main__":
    unittest.main()
