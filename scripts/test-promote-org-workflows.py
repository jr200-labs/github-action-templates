"""Test refs and release validation with a local GitHub API fixture."""

import runpy
from pathlib import Path
import unittest
from unittest.mock import patch


class PromotionTest(unittest.TestCase):
    def setUp(self):
        script = Path(__file__).with_name("promote-org-workflows.py")
        self.promote = runpy.run_path(str(script))["promote"]
        self.globals = self.promote.__globals__
        self.versions = self.globals["load_versions"]()
        self.calls = []
        self.sha = "1" * 40
        self.immutable = True

    def api(self, path, **arguments):
        self.calls.append((path, arguments))
        if path.startswith("releases/tags/"):
            return {"immutable": self.immutable, "draft": False, "prerelease": False}
        if path.startswith("git/ref/tags/"):
            return {"object": {"type": "tag", "sha": "2" * 40}}
        if path.startswith("git/tags/"):
            return {"object": {"type": "commit", "sha": self.sha}}
        if path == "git/ref/heads/org-whengas":
            return {"object": {"sha": self.sha}}
        if path == "git/ref/heads/org-jr200-labs":
            return {"object": {"sha": "0" * 40}}
        return None

    def run_promotion(self):
        with patch.dict(self.globals, github=self.api, verify_branch_rules=lambda: None):
            self.promote(self.versions)

    def test_moves_only_changed_org_refs_to_exact_release_commit(self):
        self.run_promotion()
        writes = [(path, args["method"], args["payload"]) for path, args in self.calls if "method" in args]
        self.assertEqual(writes, [
            ("git/refs", "POST", {"ref": "refs/heads/org-janeway-labs", "sha": self.sha}),
            ("git/refs/heads/org-jr200-labs", "PATCH", {"sha": self.sha, "force": True}),
        ])

    def test_mutable_release_leaves_all_refs_unchanged(self):
        self.immutable = False
        with self.assertRaises(SystemExit):
            self.run_promotion()
        self.assertEqual(sum("method" in args for _, args in self.calls), 0)


if __name__ == "__main__":
    unittest.main()
