#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Exercise retention enforcement through the real workflow scanner."""
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("retention", Path(__file__).with_name("lint-artifact-retention.py"))
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)

class RetentionTests(unittest.TestCase):
    def check(self, steps, env=""):
        with tempfile.TemporaryDirectory() as root:
            file = Path(root) / "ci.yaml"
            file.write_text("name: ci\non: push\n" + env + "jobs:\n  build:\n    runs-on: example\n    steps:\n" + steps)
            return policy.scan(file, managed=False)

    def test_old_app_bundle_policy_is_rejected(self):
        self.assertTrue(self.check("      - uses: actions/upload-artifact@v7\n        with:\n          retention-days: 14\n"))

    def test_implicit_and_dynamic_retention_are_rejected(self):
        for value in ["", "          retention-days: 0\n", "          retention-days: '${{ inputs.days }}'\n", "          retention-days: 365\n"]:
            self.assertTrue(self.check("      - uses: actions/upload-artifact@v7\n        with:\n          name: report\n" + value))

    def test_shorter_and_five_day_retention_are_allowed(self):
        for days in [1, 5]:
            self.assertEqual([], self.check(f"      - uses: actions/upload-artifact@v7\n        with:\n          retention-days: {days}\n"))

    def test_buildx_inherits_policy_but_cannot_override_it(self):
        step = "      - uses: docker/build-push-action@v7\n"
        self.assertTrue(self.check(step))
        self.assertEqual([], self.check(step, "env:\n  DOCKER_BUILD_RECORD_RETENTION_DAYS: 5\n"))
        self.assertTrue(self.check(step + "        env:\n          DOCKER_BUILD_RECORD_RETENTION_DAYS: 90\n", "env:\n  DOCKER_BUILD_RECORD_RETENTION_DAYS: 5\n"))
        self.assertEqual([], self.check(step, "env:\n  DOCKER_BUILD_RECORD_UPLOAD: false\n"))

    def test_pages_default_is_one_day_and_override_is_checked(self):
        self.assertEqual([], self.check("      - uses: actions/upload-pages-artifact@v5\n"))
        self.assertTrue(self.check("      - uses: actions/upload-pages-artifact@v5\n        with:\n          retention-days: 90\n"))

    def test_local_composite_uploads_are_checked(self):
        with tempfile.TemporaryDirectory() as root:
            file = Path(root) / "action.yml"
            file.write_text("runs:\n  using: composite\n  steps:\n    - uses: actions/upload-artifact@v7\n")
            self.assertTrue(policy.scan(file))

class StorageTests(unittest.TestCase):
    def test_cache_grant_cannot_authorize_transfers(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "action.yml"
            for op in ("upload-artifact", "download-artifact", "upload-pages-artifact"):
                path.write_text(f"runs:\n  using: composite\n  steps:\n    - uses: actions/{op}@v7\n"
                                "      if: env.GAT_MANAGED_CACHE == 'false'\n      with:\n        retention-days: 5\n")
                self.assertTrue(policy.scan(path, template=True))

    def test_consumer_storage(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "action.yml"
            def scan(step):
                path.write_text("runs:\n  using: composite\n  steps:\n    - " + step + "\n")
                return policy.scan(path, managed=True)

            for action in ("actions/cache", "actions/cache/save", "actions/cache/restore",
                           "actions/upload-artifact", "swatinem/rust-cache", "docker/setup-buildx-action",
                           "actions/setup-node", "astral-sh/setup-uv", "docker/setup-qemu-action"):
                with self.subTest(action=action):
                    self.assertTrue(scan(f"uses: {action}@v1\n      with: {{retention-days: 1}}"))
            self.assertTrue(scan("uses: actions/cache@v6\n      if: env.GAT_MANAGED_CACHE == 'false'"))
            self.assertTrue(scan("run: docker buildx build --cache-to type=gha ."))
            self.assertTrue(scan("uses: docker/build-push-action@v7\n      env: {DOCKER_BUILD_RECORD_RETENTION_DAYS: 1}"))
            self.assertEqual([], scan("uses: docker/setup-buildx-action@v4\n      with: {cache-binary: false}"))
            self.assertEqual([], scan("run: oras cp registry/image@sha256:abc ghcr.io/owner/image:1"))
            self.assertEqual([], scan("run: cargo publish --locked"))

    def test_staging_and_explicit_cache_opt_in(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "workflow.yml"
            path.write_text("jobs:\n  ci:\n    steps:\n      - uses: actions/cache@v6\n")
            for profile, registry, flag, status in (
                ("", "registry.example", "false", 1), ("custom", "", "true", 1),
                ("", "", "", 1), ("self-hosted", "registry.example", "true", 1),
                ("github-hosted", "registry.example", "true", 1),
                ("self-hosted", "registry.example", "true", 1),
            ):
                result = subprocess.run([sys.executable, policy.__file__, str(path)], capture_output=True,
                                        env=dict(os.environ, RUNNER_PROFILE=profile,
                                                 DOCKER_STAGING_OIDC_REGISTRY=registry, GAT_MANAGED_CACHE=flag))
                self.assertEqual(result.returncode, status, result.stderr)
                if status:
                    self.assertIn(b"managed cache policy", result.stderr)

    def test_bespoke_scripts_are_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, ".github/scripts/report.js")
            path.parent.mkdir(parents=True)
            path.write_text("require('@actions/artifact')")
            result = subprocess.run([sys.executable, policy.__file__], cwd=directory,
                                    env=dict(os.environ, GITHUB_REPOSITORY="example/project"),
                                    capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"report.js", result.stderr)

    def test_real_shared_workflows(self):
        root = Path(__file__).resolve().parents[1]
        for directory in (".github/workflows", "consumers/workflows", ".github/actions", "actions"):
            for path in (root / directory).rglob("*.y*ml"):
                with self.subTest(path=path):
                    self.assertEqual([], policy.scan(path, managed=True, template=True))

    def test_no_bazel_archive_fallback(self):
        path = Path(__file__).resolve().parents[1] / ".github/workflows/ci_rust.yaml"
        steps = policy.yaml.load(path.read_text(), Loader=policy.Loader)["jobs"]["check"]["steps"]
        select = next(s["run"] for s in steps if s.get("id") == "bazel-cache")
        for managed, expected in (("true", "false"), ("false", "true")):
            with tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "output"
                subprocess.run(["bash", "-ec", select], check=True,
                               env=dict(os.environ, RUNNER_OS="unknown", GAT_MANAGED_CACHE=managed,
                                        GITHUB_OUTPUT=str(output)))
                self.assertEqual(output.read_text().strip(), f"archives={expected}")


if __name__ == "__main__":
    unittest.main()
