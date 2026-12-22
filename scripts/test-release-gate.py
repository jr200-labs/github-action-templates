"""Exercise the generated release graph and draft barrier without a live registry."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("promotion", ROOT / "actions/promote-release/promote.py")
promotion = importlib.util.module_from_spec(spec)
spec.loader.exec_module(promotion)


class ReleaseGate(unittest.TestCase):
    def test_generated_plan(self):
        cases = [
            ("release", []),
            ("release, wheel, docker", ["docker", "pypi"]),
            ("release, docker, helm-chart, rust-crate, npm-package, oci-artifact, wheel, helm-oci, macos-app",
             ["docker", "helm", "cargo", "npm", "oci", "pypi", "helm-oci", "macos"]),
        ]
        for groups, lanes in cases:
            with self.subTest(groups=groups), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                subprocess.run(["git", "init", "-q"], cwd=root, check=True)
                (root / ".github").mkdir()
                (root / ".github/.shared-config.yaml").write_text(f"ref: fixture\nworkflows: [{groups}]\n")
                config = root / "release-please-config.json"
                config.write_text('{"release-type":"simple","packages":{".":{}}}')
                env = dict(os.environ, STRICT="1", SYNC_BASE_URL=(ROOT / "consumers").as_uri())
                sync = ["bash", str(ROOT / "consumers/scripts/sync-shared")]
                for flags in ([], ["--check"]):
                    subprocess.run(sync + flags, cwd=root, env=env, check=True, stdout=subprocess.PIPE)
                settings = json.loads(config.read_text())
                self.assertIs(settings["draft"], True)
                self.assertIs(settings["force-tag-creation"], True)
                workflows = root / ".github/workflows"
                plan = workflows / "release-artifacts.yaml"
                jobs = json.loads(subprocess.check_output(["yq", "-o=json", ".jobs", plan]))
                inline = subprocess.check_output([
                    "yq", "-r", '.jobs."release-please".steps[] | select(.id == "inline").run',
                    ROOT / ".github/workflows/release_please.yaml",
                ], text=True)
                output = root / "output"
                output.touch()
                subprocess.run(["bash", "-c", inline], cwd=root, env=dict(env, GITHUB_OUTPUT=str(output)), check=True)
                self.assertEqual(output.read_text().strip(), "" if lanes else "promoted=true")
                notify = jobs.pop("notify")
                self.assertEqual(list(jobs), lanes)
                self.assertEqual(notify.get("needs", []), lanes)
                self.assertNotIn("if", notify)
                self.assertEqual(notify["with"]["publisher"].split(), ["release", *lanes])
                self.assertEqual("assets" in notify["with"], "macos" in lanes)
                for job in jobs.values():
                    caller = root / job["uses"]
                    self.assertIn("workflow_call:", caller.read_text())
                    self.assertNotIn("preconfigure.yaml", caller.read_text())
                if shutil.which("actionlint"):
                    subprocess.run(["actionlint", "-shellcheck="], cwd=root, check=True)

    def test_promotion_and_retry(self):
        sha = "a" * 40
        expected = dict(release_id=4, tag_name="app-v1.0.0", sha=sha)
        assets = {"app.zip": "sha256:123"}
        draft = dict(id=4, tag_name="app-v1.0.0", draft=True,
                     assets=[dict(name="app.zip", digest="sha256:123", state="uploaded")])
        published = dict(draft, draft=False)
        with patch.object(promotion, "request", side_effect=[draft, dict(sha=sha), published]) as api:
            promotion.promote(expected, assets)
            api.assert_called_with("releases/4", {"draft": False})
        with patch.object(promotion, "request", side_effect=[published, dict(sha=sha)]) as api:
            promotion.promote(expected, assets)
            self.assertEqual(api.call_count, 2)
        for release, commit, proof in [
            (dict(draft, id=5), sha, assets),
            (dict(draft, tag_name="other"), sha, assets),
            (draft, "b" * 40, assets),
            (draft, sha, None),
            (dict(draft, assets=[]), sha, assets),
            (draft, sha, {"app.zip": "different"}),
            (dict(draft, assets=[dict(state="starter")]), sha, {}),
        ]:
            with self.subTest(release=release, commit=commit, proof=proof), \
                    patch.object(promotion, "request", side_effect=[release, dict(sha=commit)]) as api:
                with self.assertRaises(ValueError):
                    promotion.promote(expected, proof)
                self.assertTrue(all(len(call.args) == 1 for call in api.call_args_list))


if __name__ == "__main__":
    unittest.main()
