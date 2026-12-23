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


spec = importlib.util.spec_from_file_location("planner", ROOT / "actions/plan-release/plan.py")
planner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(planner)


class ReleaseGate(unittest.TestCase):
    def test_generated_plan(self):
        cases = [
            ("release", []),
            ("release, wheel", ["pypi"]),
            ("release, macos-app", ["macos"]),
            ("release, docker", ["docker"]),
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
                subprocess.run(["git", "add", "."], cwd=root, check=True)
                subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                                "-c", "core.hooksPath=/dev/null", "commit", "-qm", "test: plan"], cwd=root, check=True)
                sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
                output = root / "output"
                env.update(CONFIG=config.name, RELEASES=json.dumps([dict(sha=sha, path=".", component=".")]),
                           GITHUB_OUTPUT=str(output))
                subprocess.run(["python3", planner.__file__], cwd=root, env=env, check=True)
                self.assertEqual("promoted=true" in output.read_text(), not lanes)
                planned = json.loads(output.read_text().splitlines()[0].split("=", 1)[1])[0]
                self.assertEqual(planned["inline"], lanes in (["pypi"], ["macos"]))
                if "macos" in lanes:
                    self.assertIn("!fromJSON(inputs.release).inline", (workflows / "macos-app.yaml").read_text())
                finish = jobs.pop("finish")
                self.assertEqual(list(jobs), lanes)
                self.assertEqual(finish.get("needs", []), lanes)
                self.assertIn("!failure()", finish["if"])
                self.assertEqual("assets" in finish["with"], "macos" in lanes)
                for job in jobs.values():
                    caller = root / job["uses"]
                    self.assertIn("workflow_call:", caller.read_text())
                    self.assertNotIn("preconfigure.yaml", caller.read_text())
                if shutil.which("actionlint"):
                    subprocess.run(["actionlint", "-shellcheck="], cwd=root, check=True)

    def test_owner_selection_and_revision_guard(self):
        packages = [".", "worker"]
        owners = planner.owners(["cargo", "npm", "pypi"], packages, {"npm": ["worker"]})
        self.assertEqual(owners, {"cargo": packages, "npm": ["worker"], "pypi": ["."]})
        with self.assertRaises(ValueError):
            planner.owners(["npm"], packages, {"npm": packages})
        with patch.object(planner.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)):
            with self.assertRaisesRegex(ValueError, "Replay"):
                planner.validate_revision("a" * 40, "config.json")

    def test_selected_publisher_must_succeed(self):
        script = subprocess.check_output(["yq", "-r", ".jobs.finish.steps[0].run",
                                          ROOT / ".github/workflows/finish_release.yaml"], text=True)
        for result in ["success", "skipped", "failure", "cancelled", None]:
            jobs = {"docker": {"result": "skipped"}, "npm": {"result": result}}
            env = dict(os.environ, RESULTS=json.dumps(jobs), RELEASE='{"publishers":["npm"],"targets":[]}')
            proc = subprocess.run(["bash", "-c", script], env=env)
            self.assertEqual(proc.returncode == 0, result == "success")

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
