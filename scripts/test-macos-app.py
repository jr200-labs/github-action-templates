"""Offline contract tests for configurable app packaging and canonical adoption."""

import base64
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "consumers/files/.shared/package-macos-app.py"
spec = importlib.util.spec_from_file_location("macos_package", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
APPCAST_SCRIPT = ROOT / "consumers/files/.shared/generate-sparkle-appcast.py"
appcast_spec = importlib.util.spec_from_file_location("sparkle_appcast", APPCAST_SCRIPT)
appcast_module = importlib.util.module_from_spec(appcast_spec)
appcast_spec.loader.exec_module(appcast_module)
RELEASE_SCRIPT = ROOT / "actions/macos-release/release.py"
release_spec = importlib.util.spec_from_file_location("macos_release", RELEASE_SCRIPT)
release_module = importlib.util.module_from_spec(release_spec)
release_spec.loader.exec_module(release_module)


class PackagingTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        previous = Path.cwd()
        os.chdir(temporary.name)
        self.addCleanup(os.chdir, previous)
        self.config = dict(app="dist/Example.app", artifact="example-macos", build=["build-fixture"])
        self.output = Path("assets")
        build = patch.object(module, "run_build", side_effect=lambda command, **options: self.run_command(command))
        self.build = build.start()
        self.addCleanup(build.stop)

    def run_command(self, command, **kwargs):
        if command == ["build-fixture"]:
            contents = Path(self.config["app"]) / "Contents"
            contents.mkdir(parents=True)
            (contents / "Info.plist").write_bytes(plistlib.dumps(dict(CFBundleShortVersionString="1.2.3")))
        elif command[0] == "/usr/bin/ditto":
            Path(command[-1]).write_bytes(b"fixture archive")
        return subprocess.CompletedProcess(command, 0)

    def test_portable_checks_gate_native_work_on_the_same_commit(self):
        action = json.loads(subprocess.check_output(['yq', '-o=json', str(ROOT / 'actions/macos-prepare/action.yml')]))
        steps = action['runs']['steps']
        names = [step.get('name') for step in steps]
        self.assertLess(names.index('Verify portable inputs'), names.index('Ensure Metal toolchain'))
        self.assertLess(names.index('Run configured verification'), names.index('Build package'))
        guard = steps[names.index("Verify portable inputs")]["run"]
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        for release, required in [("false", "false"), ("true", "true")]:
            for commit in [sha, "", "0" * 40]:
                result = subprocess.run(["bash", "-c", guard], cwd=ROOT, capture_output=True,
                                        env=dict(os.environ, MACOS_PACKAGE_RELEASE_ASSETS=release,
                                                 MACOS_PORTABLE_REQUIRED=required, MACOS_PORTABLE_COMMIT=commit))
                self.assertEqual(result.returncode == 0, commit == sha)
        workflow = json.loads(subprocess.check_output(["yq", "-o=json", str(ROOT / ".github/workflows/build_macos_app.yaml")]))
        preflight, native = (workflow["jobs"][key] for key in ("portable", "package"))
        self.assertEqual(preflight["runs-on"], "${{ fromJSON(vars.RUNNER_PROFILES)[vars.RUNNER_PROFILE].default }}")
        self.assertEqual(preflight["permissions"], {"contents": "read"})
        self.assertIn('/check-apple-runner@', native["steps"][0]["uses"])
        self.assertEqual(preflight["steps"][0]["with"]["ref"], native["steps"][1]["with"]["ref"])
        release = workflow["jobs"]["release"]
        self.assertEqual(release["needs"], "portable")
        self.assertIn("needs.portable.result == 'success'", release["if"])
        self.assertEqual(release["with"]["portable-commit"], "${{ needs.portable.outputs.commit }}")
        publish = json.loads(subprocess.check_output(
            ["yq", "-o=json", str(ROOT / ".github/workflows/publish_macos_app.yaml")]
        ))["jobs"]["publish"]
        self.assertEqual(publish["env"]["MACOS_PORTABLE_COMMIT"], "${{ inputs.portable-commit }}")
        self.assertEqual(publish["env"]["MACOS_PORTABLE_REQUIRED"], "${{ inputs.require-portable }}")
        self.assertEqual(native["needs"], "portable")
        self.assertIn("needs.portable.result == 'success'", native["if"])
        self.assertIn("!inputs.portable-preflight && needs.portable.result == 'skipped'", native["if"])
        self.assertEqual(
            native["env"]["MACOS_PORTABLE_COMMIT"],
            "${{ needs.portable.outputs.commit || !inputs.portable-preflight && inputs.portable-verified-commit }}",
        )
        self.assertIn(
            "!inputs.publish-release && !inputs.portable-preflight && inputs.portable-verified-commit",
            native["steps"][1]["with"]["ref"],
        )
        rust = json.loads(subprocess.check_output(["yq", "-o=json", str(ROOT / ".github/workflows/ci_rust.yaml")]))
        checks = rust["jobs"]["check"]
        self.assertEqual(checks["outputs"]["portable-commit"], "${{ steps.portable.outputs.commit }}")
        rust_steps = [step.get("name") for step in checks["steps"]]
        self.assertLess(rust_steps.index("Build, lint, and test with Bazel"),
                        rust_steps.index("Verify portable inputs using the Rust build"))
        self.assertNotIn("upload-artifact", json.dumps(rust))
        self.assertNotIn("download-artifact", json.dumps(rust))
        self.assertNotIn("upload-artifact", json.dumps(workflow))
        self.assertNotIn("download-artifact", json.dumps(workflow))
        self.assertIn('MACOS_VERIFICATION_EXECUTION_SECONDS', json.dumps(steps))
        self.config['portable'] = ['python3', 'scripts/check.py']
        Path('config.json').write_text(json.dumps(self.config))
        self.assertEqual(module.configuration('config.json')['portable'], self.config['portable'])

    def test_verification_and_packaging_share_the_execution_budget(self):
        self.config['verify'] = ['verify-fixture']
        Path('config.json').write_text(json.dumps(self.config))
        output = Path('github-output')
        with patch.dict(os.environ, GITHUB_OUTPUT=str(output)), \
             patch('sys.argv', ['package','verify','--config','config.json']), \
             patch.object(module, 'run_build', return_value=42.5):
            module.main()
        self.assertEqual(output.read_text(), 'execution-seconds=42.5\n')
        with patch.dict(os.environ, MACOS_VERIFICATION_EXECUTION_SECONDS='42.5'), \
             patch.object(module.subprocess, 'run', side_effect=self.run_command):
            module.package(self.config, self.output, 'v1.2.3')
        self.assertEqual(self.build.call_args.kwargs['timeout'], 1157.5)
        for value in ('nan', '-1', '1200'):
            self.build.reset_mock()
            invalid = dict(self.config, app='uncreated/Example.app')
            with patch.dict(os.environ, MACOS_VERIFICATION_EXECUTION_SECONDS=value), self.assertRaisesRegex(ValueError, 'execution time'):
                module.package(invalid, Path('another-output'), 'v1.2.3')
            self.build.assert_not_called()

    def test_archive_checksum_version_and_signing(self):
        with patch.object(module.subprocess, "run", side_effect=self.run_command) as run:
            module.package(self.config, self.output, "v1.2.3")
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(commands[0][:4], ["/usr/bin/codesign", "--verify", "--deep", "--strict"])
        self.assertIn("--keepParent", commands[1])
        self.assertEqual((self.output / "example-macos.zip.sha256").read_text(),
                         hashlib.sha256(b"fixture archive").hexdigest() + "  example-macos.zip\n")
        with self.assertRaisesRegex(ValueError, "never overwritten"):
            module.package(self.config, self.output)

    def test_pr_build_verifies_without_creating_release_assets(self):
        with patch.object(module.subprocess, "run", side_effect=self.run_command) as run:
            module.package(self.config, self.output, create_release_assets=False)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(commands[0][:4], ["/usr/bin/codesign", "--verify", "--deep", "--strict"])
        self.assertFalse(any(command[0] == "/usr/bin/ditto" for command in commands))
        self.assertFalse(self.output.exists())

    def test_sparkle_appcast_uses_verified_archive_and_bounded_generator(self):
        self.config["sparkle"] = dict(appcast="appcast.xml", generate=["sign-fixture"])
        with patch.object(module.subprocess, "run", side_effect=self.run_command):
            module.package(self.config, self.output, "v1.2.3")
        observed = []
        def generate(command, **kwargs):
            observed.append((command, kwargs))
            Path(command[command.index("--output") + 1]).write_text("<rss/>")
            return subprocess.CompletedProcess(command, 0)
        with patch.object(module.subprocess, "run", side_effect=generate):
            module.appcast(self.config, self.output, "v1.2.3", "example/app")
        command, kwargs = observed[0]
        self.assertEqual(command[0], "sign-fixture")
        self.assertEqual(Path(command[command.index("--archive") + 1]).name, "example-macos.zip")
        self.assertEqual(command[command.index("--download-url-prefix") + 1],
                         "https://github.com/example/app/releases/download/v1.2.3/")
        self.assertEqual(kwargs["timeout"], 300)
        self.assertEqual((self.output / "appcast.xml").read_text(), "<rss/>")
        with self.assertRaisesRegex(ValueError, "new output"):
            module.appcast(self.config, self.output, "v1.2.3", "example/app")

    def test_default_sparkle_generator_rejects_malformed_private_keys(self):
        Path("archive.zip").write_bytes(b"archive")
        arguments = [
            "generate-sparkle-appcast.py",
            "--archive",
            "archive.zip",
            "--output",
            "appcast.xml",
            "--download-url-prefix",
            "https://github.com/example/app/releases/download/v1.2.3/",
        ]
        for private_key in ("not-base64", "YWJj"):
            with (
                self.subTest(private_key=private_key),
                patch.object(sys, "argv", arguments),
                patch.dict(os.environ, {"SPARKLE_EDDSA_PRIVATE_KEY": private_key}),
                self.assertRaises(SystemExit),
            ):
                appcast_module.main()

    def test_failed_build_signature_or_version_cannot_produce_assets(self):
        for failure in ("build", "signature", "version"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory(dir=Path.cwd()) as work:
                config = dict(self.config, app=str(Path(work).relative_to(Path.cwd()) / "Example.app"))
                original = self.config
                self.config = config
                def run(command, **kwargs):
                    if (failure == "build" and command == ["build-fixture"]) or (failure == "signature" and command[0] == "/usr/bin/codesign"):
                        raise subprocess.CalledProcessError(1, command)
                    return self.run_command(command, **kwargs)
                with patch.object(module.subprocess, "run", side_effect=run), patch.object(module, "run_build", side_effect=run):
                    with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                        module.package(config, self.output, "v9.9.9" if failure == "version" else "v1.2.3")
                self.assertFalse(self.output.exists())
                self.config = original

    def test_config_rejects_unsafe_paths_and_output_injection(self):
        for change in ({"app": "../outside.app"}, {"app": "/outside.app"}, {"artifact": "x\nsetup_uv=true"},
                       {"artifact": "../x"}, {"build": "sh -c injected"}, {"setup_uv": "false"},
                       {"sparkle": {"appcast": "../feed.xml", "generate": ["sign"]}},
                       {"sparkle": {"appcast": "feed.txt", "generate": ["sign"]}},
                       {"sparkle": {"appcast": "feed.xml", "generate": "sh -c injected"}}, {"unknown": 1}):
            Path("config.json").write_text(json.dumps(dict(self.config, **change)))
            with self.assertRaises(ValueError):
                module.configuration("config.json")
        Path("config.json").write_text(json.dumps(self.config))
        self.assertEqual(module.configuration("config.json"), self.config)

    def test_group_sync_and_drift(self):
        Path(".github").mkdir()
        Path(".github/.shared-config.yaml").write_text(
            "ref: shared-v0.1.0\nworkflows:\n  - macos-app\n  - sparkle-development\n"
        )
        Path("release-please-config.json").write_bytes((ROOT / "shared/release-please-config.base.json").read_bytes())
        env = dict(os.environ, STRICT="1", SYNC_BASE_URL=(ROOT / "consumers").as_uri())
        sync = ["bash", str(ROOT / "consumers/scripts/sync-shared")]
        retired = Path(".github/workflows/publish-macos-app.yaml")
        retired.parent.mkdir(parents=True, exist_ok=True)
        retired.write_text("# GENERATED/SHARED WORKFLOW: copied into consuming repos by sync-shared.\nname: retired\n")
        subprocess.run(sync, check=True, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        caller = Path(".github/workflows/macos-app.yaml")
        publisher = Path(".github/workflows/publish-macos-app.yaml")
        self.assertEqual(caller.read_bytes(), (ROOT / "consumers/workflows/macos-app.yaml").read_bytes().replace(b"@master", b"@shared-v0.1.0"))
        self.assertFalse(publisher.exists(), "Sync must remove the retired generated publisher")
        self.assertEqual(Path(".shared/package-macos-app.py").read_bytes(), SCRIPT.read_bytes())
        app = Path(".github/macos-app.json")
        app.write_text("{}")
        subprocess.run(sync, check=True, env=env, capture_output=True)
        self.assertIn("portable-preflight: false", caller.read_text())
        app.write_text(json.dumps({"portable": ["python3", "scripts/check.py"]}))
        subprocess.run(sync, check=True, env=env, capture_output=True)
        self.assertNotIn("portable-preflight: false", caller.read_text())
        self.assertEqual(
            Path(".sparkle-public-key").read_bytes(),
            (ROOT / "consumers/files/.sparkle-public-key").read_bytes(),
        )
        self.assertEqual(len(base64.b64decode(Path(".sparkle-public-key").read_text().strip(), validate=True)), 32)
        for helper in ("fetch-sparkle.py", "generate-sparkle-appcast.py", "sparkle.json"):
            self.assertEqual(
                Path(".shared", helper).read_bytes(),
                (ROOT / "consumers/files/.shared" / helper).read_bytes(),
            )
        caller_data = subprocess.check_output(["yq", "-o=json", ".", str(caller)], text=True)
        self.assertIn("repository_dispatch", caller_data)
        publisher_secret = subprocess.check_output(
            ["yq", "-r", ".jobs.release.secrets.SPARKLE_EDDSA_PRIVATE_KEY", str(caller)], text=True
        ).strip()
        self.assertEqual(publisher_secret, "${{ secrets.SPARKLE_EDDSA_PRIVATE_KEY }}")
        release_config = json.loads(Path("release-please-config.json").read_text())
        self.assertIs(release_config["draft"], True)
        self.assertIs(release_config["force-tag-creation"], True)
        subprocess.run(sync + ["--check"], check=True, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        Path(".sparkle-public-key").write_text("different\n")
        public_drift = subprocess.run(
            sync + ["--check"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        self.assertNotEqual(public_drift.returncode, 0)
        self.assertIn(".sparkle-public-key differs from canonical", public_drift.stdout)
        subprocess.run(sync, check=True, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        release_config.pop("draft")
        Path("release-please-config.json").write_text(json.dumps(release_config))
        drift = subprocess.run(sync + ["--check"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertNotEqual(drift.returncode, 0)
        self.assertIn("must set draft and force-tag-creation", drift.stdout)
        subprocess.run(sync, check=True, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        Path(".shared/package-macos-app.py").write_text("drift")
        self.assertNotEqual(subprocess.run(sync + ["--check"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE).returncode, 0)

    def test_sync_keeps_generated_workflows_when_a_group_cannot_be_resolved(self):
        Path(".github/workflows").mkdir(parents=True)
        Path(".github/.shared-config.yaml").write_text("ref: shared-v0.1.0\nworkflows:\n  - hygiene\n  - missing-group\n")
        old = Path(".github/workflows/previous.yaml")
        old.write_text("# GENERATED/SHARED WORKFLOW: copied into consuming repos by sync-shared.\nname: previous\n")
        result = subprocess.run(["bash", str(ROOT / "consumers/scripts/sync-shared")],
            env=dict(os.environ, STRICT="0", SYNC_BASE_URL=(ROOT / "consumers").as_uri()),
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(old.exists(), "Partial group resolution must not delete generated workflows")

    def test_macos_release_config_requires_atomic_draft_publication(self):
        Path(".github").mkdir()
        Path(".github/macos-app.json").write_text("{}\n")
        config = json.loads((ROOT / "shared/release-please-config.base.json").read_text())
        config["release-type"] = "simple"
        Path("release-please-config.json").write_text(json.dumps(config))
        lint = ["bash", str(ROOT / "shared/lint-release-please-config.sh")]
        rejected = subprocess.run(lint, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("must be created as drafts", rejected.stdout)
        config.update(draft=True, **{"force-tag-creation": True})
        Path("release-please-config.json").write_text(json.dumps(config))
        subprocess.run(lint, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def release_api(self, release):
        calls = []

        def request(repository, token, path, method="GET", body=None, upload=False):
            calls.append((method, path, upload))
            if method == "POST":
                name = path.split("?name=", 1)[1]
                release["assets"].append({
                    "name": name, "state": "uploaded",
                    "digest": "sha256:" + hashlib.sha256(body).hexdigest(),
                })
                return release["assets"][-1]
            if method == "PATCH":
                self.assertEqual(body, {"draft": False, "make_latest": "true"})
                release["draft"] = False
                return release
            return dict(release, assets=[dict(asset) for asset in release["assets"]])

        return request, calls

    def test_publish_checks_checksum_before_upload_and_never_clobbers(self):
        with patch.object(module.subprocess, "run", side_effect=self.run_command):
            module.package(self.config, Path("macos-release"), "v1.2.3")
        release = {
            "id": 123, "tag_name": "v1.2.3", "draft": True,
            "upload_url": "https://uploads.github.com/repos/example/app/releases/123/assets{?name,label}",
            "assets": [],
        }
        api, calls = self.release_api(release)
        with patch.dict(os.environ, DEFER_PUBLICATION="true", GITHUB_OUTPUT="assets.out"), \
                patch.object(release_module, "api_request", side_effect=api):
            release_module.publish_release("example/app", "v1.2.3", 123, "test-token-which-is-long", Path("macos-release"), "example-macos")
        self.assertTrue(release["draft"])
        self.assertEqual(json.loads(Path("assets.out").read_text().removeprefix("assets=")),
                         {asset["name"]: asset["digest"] for asset in release["assets"]})
        self.assertNotIn("PATCH", [call[0] for call in calls])
        with patch.object(release_module, "api_request", side_effect=api):
            release_module.publish_release("example/app", "v1.2.3", 123, "test-token-which-is-long", Path("macos-release"), "example-macos")
        self.assertFalse(release["draft"])
        self.assertEqual(sorted(asset["name"] for asset in release["assets"]),
                         ["example-macos.zip", "example-macos.zip.sha256"])
        self.assertEqual(sum(method == "POST" for method, _, _ in calls), 2)
        self.assertEqual(calls[-1][0], "PATCH")

        calls.clear()
        with patch.object(release_module, "api_request", side_effect=api):
            release_module.publish_release("example/app", "v1.2.3", 123, "test-token-which-is-long", Path("macos-release"), "example-macos")
        self.assertTrue(all(method == "GET" for method, _, _ in calls), calls)
        release["draft"] = True
        calls.clear()
        with patch.object(release_module, "api_request", side_effect=api):
            release_module.publish_release("example/app", "v1.2.3", 123, "test-token-which-is-long", Path("macos-release"), "example-macos")
        self.assertEqual(sum(method == "POST" for method, _, _ in calls), 0)

        release["draft"] = True
        release["assets"].append({"name": "unverified.zip", "state": "uploaded", "digest": "sha256:bad"})
        with patch.object(release_module, "api_request", side_effect=api), self.assertRaisesRegex(ValueError, "outside"):
            release_module.publish_release("example/app", "v1.2.3", 123, "test-token-which-is-long", Path("macos-release"), "example-macos")

        release["assets"].pop()
        Path("macos-release/example-macos.zip").write_bytes(b"corrupt")
        with patch.object(release_module, "api_request", side_effect=api), self.assertRaisesRegex(ValueError, "checksum"):
            release_module.publish_release("example/app", "v1.2.3", 123, "test-token-which-is-long", Path("macos-release"), "example-macos")

    def test_publish_resolves_release_identity_without_host_cli(self):
        release = {
            "id": 123, "tag_name": "v1.2.3", "draft": True,
            "upload_url": "https://uploads.github.com/repos/example/app/releases/123/assets{?name,label}",
            "assets": [],
        }
        with patch.object(release_module, "api_request", return_value=[release]) as request:
            self.assertEqual(release_module.resolve_release("example/app", "v1.2.3", "", "test-token-which-is-long"), 123)
        request.assert_called_once_with("example/app", "test-token-which-is-long",
                                        "/repos/example/app/releases?per_page=100&page=1")
        with patch.object(release_module, "api_request", return_value=release) as request:
            self.assertEqual(release_module.resolve_release("example/app", "v1.2.3", "123", "test-token-which-is-long"), 123)
        request.assert_called_once_with("example/app", "test-token-which-is-long", "/repos/example/app/releases/123")

    def test_signing_secret_is_limited_to_release_appcast_step(self):
        workflow = json.loads(subprocess.check_output(['yq', '-o=json', str(ROOT / '.github/workflows/publish_macos_app.yaml')], text=True))
        sign = workflow['jobs']['publish']
        self.assertEqual(json.dumps(sign).count('secrets.SPARKLE_EDDSA_PRIVATE_KEY'), 1)
        step = next(step for step in sign['steps'] if step.get('name') == 'Generate signed Sparkle appcast')
        self.assertEqual(step['env']['SPARKLE_EDDSA_PRIVATE_KEY'], '${{ secrets.SPARKLE_EDDSA_PRIVATE_KEY }}')
        jobs = json.loads(subprocess.check_output(['yq', '-o=json', str(ROOT / '.github/workflows/build_macos_app.yaml')], text=True))['jobs']
        self.assertNotIn('SPARKLE_EDDSA_PRIVATE_KEY', json.dumps(jobs['package']))
        self.assertIn('release-please--branches--', json.dumps(jobs['package']))

    def test_generic_xcode_lane_owns_toolchain_preparation(self):
        workflow = json.loads(subprocess.check_output(
            ['yq', '-o=json', str(ROOT / '.github/workflows/ci_swift.yaml')], text=True))
        step = next(s for s in workflow['jobs']['build-and-test']['steps'] if s.get('name') == 'Ensure Metal toolchain')
        self.assertEqual(step['if'], '${{ !inputs.runner-verifier }}')
        self.assertIn('xcodebuild -downloadComponent MetalToolchain', step['run'])

    def test_swift_ci_reuses_and_cleans_up_the_test_destination(self):
        workflow = ROOT / ".github/workflows/ci_swift.yaml"
        steps = json.loads(subprocess.check_output(
            ["yq", "-o=json", ".jobs.build-and-test.steps", str(workflow)],
            text=True,
        ))
        for name in ("Build", "Test"):
            run = next(step["run"] for step in steps if step.get("name") == name)
            self.assertIn('-destination "$XCODE_DESTINATION"', run)
        cleanup = next(step for step in steps if step.get("name") == "Delete ephemeral iOS Simulator")
        self.assertEqual(cleanup["if"], "always() && steps.xcode.outputs.simulator-id != ''")
        self.assertIn("xcrun simctl delete", cleanup["run"])

        job = json.loads(subprocess.check_output(
            ["yq", "-o=json", ".jobs.build-and-test", str(workflow)],
            text=True,
        ))
        self.assertEqual(job["timeout-minutes"], "${{ inputs.runner-verifier && 360 || 20 }}")

    def test_macos_reusable_graph_never_elevates_caller_permissions(self):
        def read(path):
            return json.loads(subprocess.check_output(['yq', '-o=json', str(ROOT / path)], text=True))

        levels = {'none': 0, 'read': 1, 'write': 2}

        def visit(path, ceiling, trail):
            workflow = read(path)
            for name, job in workflow['jobs'].items():
                # GitHub validates skipped jobs too, before scheduling any work.
                granted = job.get('permissions', workflow.get('permissions', ceiling))
                for scope, value in granted.items():
                    self.assertLessEqual(levels[value], levels[ceiling.get(scope, 'none')],
                                         f'{trail}/{name} elevates {scope} from {ceiling.get(scope, "none")} to {value}')
                uses = job.get('uses', '')
                prefix = 'jr200-labs/github-action-templates/'
                if uses.startswith(prefix):
                    visit(uses[len(prefix):].split('@')[0], granted, f'{trail}/{name}')

        visit('consumers/workflows/macos-app.yaml', {'contents': 'write', 'actions': 'read', 'pull-requests': 'read'}, 'consumer')
        visit('.github/workflows/publish_macos_app.yaml', {'contents': 'write', 'actions': 'read', 'pull-requests': 'read'}, 'release-wrapper')

    def test_draft_release_resolution_uses_the_publication_permission_boundary(self):
        workflow = json.loads(subprocess.check_output(['yq', '-o=json', str(ROOT / '.github/workflows/publish_macos_app.yaml')], text=True))
        resolutions = [(name, step) for name, job in workflow['jobs'].items()
                       for step in job.get('steps', [])
                       if step.get('with', {}).get('mode') == 'resolve' and 'macos-release@' in step.get('uses', '')]
        self.assertEqual([name for name, _ in resolutions], ['publish'])
        self.assertEqual(set(workflow['jobs']), {'publish'})
        publisher = workflow['jobs']['publish']
        self.assertNotIn('permissions', publisher)  # inherit from the trusted caller
        steps = publisher['steps']
        self.assertEqual(steps[-1]['with']['release-id'], '${{ steps.release.outputs.release-id }}')
        self.assertEqual(steps[-1]['with']['release-sha'], '${{ steps.source.outputs.sha }}')
        self.assertEqual(steps[-1]['with']['mode'], 'publish')
        self.assertIn('git merge-base --is-ancestor', json.dumps(steps[:4]))
        self.assertIn('/check-apple-runner@', steps[4]['uses'])
        self.assertEqual(steps[5]['id'], 'prepare')
        self.assertIn('shasum -a 256 -c', steps[-2]['run'])
        self.assertNotIn('upload-artifact', json.dumps(steps))
        self.assertNotIn('download-artifact', json.dumps(steps))

    def test_single_macos_workflow_routes_validation_and_publication(self):
        caller = ROOT / "consumers/workflows/macos-app.yaml"
        workflow = json.loads(subprocess.check_output(["yq", "-o=json", str(caller)], text=True))
        self.assertFalse((ROOT / "consumers/workflows/publish-macos-app.yaml").exists())
        self.assertEqual(workflow["on"]["repository_dispatch"]["types"], ["release-published"])
        self.assertIs(workflow["on"]["workflow_dispatch"]["inputs"]["publish-release"]["default"], False)
        self.assertEqual(set(workflow["jobs"]), {"app", "release"})
        ci, release = workflow["jobs"]["app"], workflow["jobs"]["release"]
        self.assertEqual(ci["permissions"], {"contents": "read"})
        self.assertNotIn("secrets", ci)
        self.assertIs(ci["with"]["publish-release"], False)
        self.assertIs(release["with"]["publish-release"], True)
        self.assertIs(release["with"]["generate-appcast"], True)
        self.assertIn("repository_dispatch", release["if"])
        self.assertIn("inputs.publish-release", release["if"])
        self.assertNotIn("pull_request", release["if"])
        self.assertIn("!inputs.publish-release", ci["if"])
        self.assertIn("pull_request", ci["if"])
        for job in (ci, release):
            self.assertEqual(job["uses"], "jr200-labs/github-action-templates/.github/workflows/build_macos_app.yaml@master")
        build = ROOT / ".github/workflows/build_macos_app.yaml"
        shared = json.loads(subprocess.check_output(["yq", "-o=json", str(build)], text=True))
        self.assertIn('!inputs.publish-release', shared['jobs']['package']['if'])
        release_assets = json.dumps(shared['jobs']['package'])
        self.assertIn('release-please--branches--', release_assets)
        self.assertIn("github.event.pull_request.user.type == 'Bot'", release_assets)
        self.assertIn('github.event.pull_request.head.repo.full_name == github.repository', release_assets)
        self.assertNotIn("reuse-verified-build", shared["on"]["workflow_call"]["inputs"])



class BuildQueueTest(unittest.TestCase):
    def test_parent_and_child_clock_origins_can_differ(self):
        for origin in ('100.', '1000000000.'):
            with self.subTest(origin=origin):
                module.run_build([sys.executable, '-c', """
import os, struct, sys, time
fd = int(os.environ.pop('MACOS_BUILD_ADMISSION_FD'))
base = time.monotonic()
clock = lambda: float(sys.argv[1]) + time.monotonic() - base
os.write(fd, struct.pack('!cd', b'W', clock()))
time.sleep(.4)
os.write(fd, struct.pack('!cd', b'R', clock()))
""", origin], timeout=.25)

    def test_child_clock_must_be_ordered_and_duration_must_fit_job_lifetime(self):
        for resumed in ('99.', '1000000000.', 'nan', 'inf'):
            with self.subTest(resumed=resumed), self.assertRaises(ValueError):
                module.run_build([sys.executable, '-c', """
import os, struct, sys
fd = int(os.environ.pop('MACOS_BUILD_ADMISSION_FD'))
os.write(fd, struct.pack('!cd', b'W', 100.))
os.write(fd, struct.pack('!cd', b'R', float(sys.argv[1])))
""", resumed])

    def test_timeout_releases_native_lease_held_by_a_descendant(self):
        with tempfile.TemporaryDirectory() as temporary:
            lease = str(Path(temporary) / 'native.lock')
            ready = str(Path(temporary) / 'ready')
            child = """
import fcntl, signal, sys, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
with open(sys.argv[1], 'a') as lease:
    fcntl.flock(lease, fcntl.LOCK_EX)
    Path(sys.argv[2]).touch()
    time.sleep(30)
"""
            parent = """
import subprocess, sys, time
from pathlib import Path
subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2], sys.argv[3]])
while not Path(sys.argv[3]).exists():
    time.sleep(.01)
time.sleep(30)
"""
            with self.assertRaises(subprocess.TimeoutExpired):
                module.run_build([sys.executable, '-c', parent, child, lease, ready], timeout=.5)
            self.assertTrue(Path(ready).is_file(), 'descendant must have held the native lease')
            with open(lease, 'a') as released:
                # SIGKILL delivery and descriptor close can trail waitpid on
                # the group leader. Bound observation of the descendant exit.
                deadline = time.monotonic() + 2
                while True:
                    try:
                        fcntl.flock(released, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            self.fail('timed-out descendant retained native capacity')
                        time.sleep(.01)

    def test_wait_exceeds_execution_budget_then_build_finishes(self):
        command = [sys.executable, "-c", """
import os, struct, time
fd = int(os.environ.pop('MACOS_BUILD_ADMISSION_FD'))
os.write(fd, struct.pack('!cd', b'W', time.monotonic()))
time.sleep(.4)
os.write(fd, struct.pack('!cd', b'R', time.monotonic()))
"""]
        started = time.monotonic()
        module.run_build(command, timeout=.25)
        self.assertGreater(time.monotonic() - started, .4)

    def test_wait_does_not_disable_execution_timeout(self):
        command = [sys.executable, "-c", """
import os, struct, time
fd = int(os.environ.pop('MACOS_BUILD_ADMISSION_FD'))
os.write(fd, struct.pack('!cd', b'W', time.monotonic()))
time.sleep(.4)
os.write(fd, struct.pack('!cd', b'R', time.monotonic()))
time.sleep(10)
"""]
        with self.assertRaises(subprocess.TimeoutExpired):
            module.run_build(command, timeout=.25)

    def test_uncoordinated_build_remains_bounded_and_failure_propagates(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            module.run_build([sys.executable, '-c', 'import time; time.sleep(10)'], timeout=.1)
        with self.assertRaises(subprocess.CalledProcessError):
            module.run_build([sys.executable, '-c', 'raise SystemExit(7)'])

    def test_malformed_or_unfinished_wait_cannot_certify_build(self):
        for payload in ("b'bad'", "struct.pack('!cd', b'R', time.monotonic())", "struct.pack('!cd', b'W', time.monotonic())"):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                module.run_build([sys.executable, '-c',
                    "import os, struct, time; os.write(int(os.environ['MACOS_BUILD_ADMISSION_FD']), " + payload + ")"])


if __name__ == "__main__":
    unittest.main()
