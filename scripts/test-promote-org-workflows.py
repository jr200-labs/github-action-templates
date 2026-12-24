"""Test refs and release validation with a local GitHub API fixture."""

import json
import runpy
from pathlib import Path
import unittest
from unittest.mock import patch


class PromotionTest(unittest.TestCase):
    def setUp(self):
        script = Path(__file__).with_name("promote-org-workflows.py")
        self.promote = runpy.run_path(str(script))["promote"]
        self.globals = self.promote.__globals__
        self.versions = self.globals["load_versions"](json.dumps({
            "org-channel-1": "shared-v0.1.163",
            "org-channel-2": "shared-v0.1.163",
            "org-channel-3": "shared-v0.1.163",
        }))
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
        if path == "git/ref/heads/org-channel-1":
            return {"object": {"sha": self.sha}}
        if path == "git/ref/heads/org-channel-2":
            return {"object": {"sha": "0" * 40}}
        return None

    def run_promotion(self):
        with patch.dict(self.globals, github=self.api, verify_branch_rules=lambda: None):
            self.promote(self.versions)

    def test_moves_only_changed_channel_refs_to_exact_release_commit(self):
        self.run_promotion()
        writes = [(path, args["method"], args["payload"]) for path, args in self.calls if "method" in args]
        self.assertEqual(writes, [
            ("git/refs/heads/org-channel-2", "PATCH", {"sha": self.sha, "force": True}),
            ("git/refs", "POST", {"ref": "refs/heads/org-channel-3", "sha": self.sha}),
        ])

    def test_checked_in_pins_use_the_numbered_channels(self):
        pins = self.globals["load_versions"](self.globals["VERSIONS_FILE"].read_text())
        self.assertEqual(set(pins), set(self.versions))

    def test_rejects_organization_names_in_channel_input(self):
        versions = self.versions.copy()
        versions["org-private-example"] = versions.pop("org-channel-1")
        with self.assertRaisesRegex(SystemExit, "supported channel"):
            self.globals["load_versions"](json.dumps(versions))

    def test_mutable_release_leaves_all_refs_unchanged(self):
        self.immutable = False
        with self.assertRaises(SystemExit):
            self.run_promotion()
        self.assertEqual(sum("method" in args for _, args in self.calls), 0)


if __name__ == "__main__":
    unittest.main()
