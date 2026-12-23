"""Offline storage authorization and byte-limit regression checks."""
import base64
import io
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
policy = runpy.run_path(str(ROOT / "consumers/scripts/storage-policy.py"))
parse, permission = policy["parse"], policy["permission"]
stage = runpy.run_path(str(ROOT / "actions/upload-artifact/stage.py"))
CONFIG = b"storage: {artifacts: {enabled: true, allow: [test-reports]}, cache: {enabled: true}}"


class Storage(unittest.TestCase):
    def test_release_names_and_benchmark_permissions(self):
        for prefix in ("macos-release-candidate-", "macos-appcast-", "macos-promoted-"):
            self.assertEqual(policy["artifact_name"]("release-candidates", prefix + "1"), prefix + "1")
        self.assertFalse(permission(parse(CONFIG), "benchmarks"))
        grant = parse(b"storage: {artifacts: {enabled: true, allow: [benchmarks]}}")
        self.assertTrue(permission(grant, "benchmarks"))
        self.assertFalse(permission(grant, "cache"))

    def test_default_and_independent_grants(self):
        self.assertEqual(parse(b"workflows: [hygiene]"), {})
        parsed = parse(CONFIG)
        for category in ("docker-images", "docker-build-records", "screenshots", "release-candidates"):
            self.assertFalse(permission(parsed, category))
        self.assertEqual(permission(parsed, "test-reports")["retention-days"], 1)
        self.assertEqual(permission(parsed, "test-reports")["max-size-mib"], 50)
        self.assertTrue(permission(parsed, "cache"))
        self.assertFalse(permission(parse(b"storage: {docker-images: {enabled: true}}"), "cache"))

    def test_invalid_and_duplicate_settings(self):
        for field in ["{artifacts: {enabled: true}}", "{max-total-mib: false}", "false", "{unlimited: {enabled: true}}", "{cache: {enabled: 'true'}}",
                      "{cache: {enabled: false, enabled: true}}", "{artifacts: {enabled: true, allow: []}}",
                      "{artifacts: {enabled: true, max-size-mib: true}}",
                      "{artifacts: {enabled: true, retention-days: 6}}",
                      "{artifacts: {enabled: true, allow: [docker-images]}}"]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                parse(("storage: " + field).encode())

    def test_pull_request_and_failover(self):
        for profile in ("github-hosted", "self-hosted"):
            for config, denied in ((b"{}", "true"), (CONFIG, "false")):
                with tempfile.TemporaryDirectory() as tmp:
                    output = Path(tmp, "job")
                    env = dict(GITHUB_REPOSITORY="o/r", DEFAULT_BRANCH="main", POLICY_TOKEN="fixture",
                               RUNNER_PROFILE=profile, GITHUB_REF="refs/pull/42/merge",
                               GITHUB_ENV=str(output), CATEGORY="", LOCAL_ONLY="false")
                    reply = dict(type="file", encoding="base64", content=base64.b64encode(config).decode())
                    with patch.dict(os.environ, env), patch("urllib.request.urlopen",
                            return_value=io.BytesIO(json.dumps(reply).encode())) as request:
                        policy["resolve"]()
                    self.assertIn("ref=refs%2Fheads%2Fmain", request.call_args.args[0].full_url)
                    self.assertIn("GAT_MANAGED_CACHE=" + denied, output.read_text())
                    self.assertIn("GAT_ALLOW_DOCKER_IMAGES=false", output.read_text())

    def test_repository_allowance(self):
        grant = parse(b"storage: {max-total-mib: 1, docker-images: {enabled: true}}")["docker-images"]
        items = [dict(id=i, size_in_bytes=1000, expired=i == 0) for i in range(101)]
        def reply(page):
            return io.BytesIO(json.dumps(dict(total_count=101, artifacts=page)).encode())
        with patch("urllib.request.urlopen", side_effect=[reply(items[:100]), reply(items[100:])]):
            self.assertEqual(policy["remaining_bytes"]("o/r", "fixture", grant["max-total-mib"]), 948576)
        with patch("urllib.request.urlopen", return_value=reply([])), self.assertRaises(ValueError):
            policy["remaining_bytes"]("o/r", "fixture", 1)

    def test_required_denied(self):
        with patch.dict(os.environ, dict(GITHUB_REPOSITORY="o/r", DEFAULT_BRANCH="main",
                        POLICY_TOKEN="fixture", CATEGORY="docker-images", REQUIRED="true")), \
                patch.dict(policy["resolve"].__globals__, approved=lambda *args: {}):
            with self.assertRaisesRegex(ValueError, "required storage denied"):
                policy["resolve"]()

    def test_snapshot_size_links_and_retention(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp, "source")
            src.mkdir()
            (src / "a").write_bytes(b"a" * 600000)
            dest = Path(tmp, "dest")
            dest.mkdir()
            (src / "b").write_bytes(b"b" * 600000)
            with self.assertRaisesRegex(ValueError, "exceeds"):
                stage["stage"]([src], dest, 1048576)
            link = Path(tmp, "link")
            link.symlink_to(src)
            with self.assertRaises(ValueError):
                stage["stage"]([link], dest, 1048576)
            output = Path(tmp, "output")
            stage["main"](dict(NAME="report", CATEGORY="test-reports", BYTES="2097152", DAYS="5",
                               CEILING="1", RUNNER_TEMP=tmp, MISSING="error", PATHS=str(src),
                               GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(Path(tmp, "summary"))))
            self.assertIn("days=1", output.read_text())
            snapshot = Path(output.read_text().splitlines()[0].split("=", 1)[1])
            (src / "a").unlink()
            self.assertEqual((snapshot / "a").stat().st_size, 600000)


if __name__ == "__main__":
    unittest.main()
