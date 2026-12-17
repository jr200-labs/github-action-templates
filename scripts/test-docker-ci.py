"""Exercise the distributed verifier through real sync and fake Docker."""
from contextlib import redirect_stdout
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import platform
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class DockerCI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / '.github').mkdir()
        (self.root / '.github/.shared-config.yaml').write_text('ref: fixture\nworkflows: [docker-ci]\n')
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        self.env = dict(os.environ, SYNC_BASE_URL=(ROOT / 'consumers').as_uri(),
                        SYNC_SHARED_BASE_URL=(ROOT / 'shared').as_uri(), STRICT='1')
        self.sync()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.log = self.root / 'calls'
        tool = self.bin / 'docker'
        tool.write_text('''#!/usr/bin/env python3
import json, os, sys
with open(os.environ['CALLS'], 'a') as out:
    out.write(json.dumps(sys.argv[1:]) + '\\n')
if sys.argv[1] == 'build' and os.environ.get('FAIL_BUILD'):
    sys.exit(17)
''')
        tool.chmod(0o755)
        self.env.update(PATH=str(self.bin) + os.pathsep + os.environ['PATH'], CALLS=str(self.log))

    def sync(self, *args):
        return subprocess.run(['bash', str(ROOT / 'consumers/scripts/sync-shared'), *args],
                              cwd=self.root, env=self.env, capture_output=True, text=True, check=True)

    def run_verifier(self):
        return subprocess.run(['python3', '.shared/check-docker-images.py'], cwd=self.root,
                              env=self.env, capture_output=True, text=True)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def catalog(self, entries):
        (self.root / '.github/images.yaml').write_text(json.dumps({'images': entries}))

    def test_bazel_image_ci_keeps_formatting_and_passes_build_arguments(self):
        (self.root / '.github/.shared-config.yaml').write_text(
            'ref: fixture\nworkflows: [rust, docker-ci, rust-release-image]\n'
        )
        rust_workflow = self.root / '.github/workflows/ci-rust.yaml'
        docker_workflow = self.root / '.github/workflows/ci-docker.yaml'
        self.sync()
        self.assertTrue(rust_workflow.is_file())
        self.assertNotIn('rust-format:', docker_workflow.read_text())
        (self.root / 'Dockerfile').write_text(
            'ARG GAT_BAZEL_TEST_TARGETS\nARG GAT_BAZEL_CLIPPY\nARG GAT_BAZEL_CI_ARTIFACTS\n'
        )
        self.catalog([{
            'ci-bazel-test-targets': ['//:service_test', '//lib:all'],
            'ci-bazel-clippy': True,
            'ci-bazel-artifacts': True,
            'ci-build-target': 'ci-runtime-tests',
        }])
        self.sync()
        self.sync('--check')
        self.assertFalse(rust_workflow.exists())
        self.assertIn('rust-format: true', docker_workflow.read_text())
        self.assertIn('push:', docker_workflow.read_text())
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        build, cleanup = self.calls()
        self.assertEqual(build[0], 'build')
        self.assertIn('GAT_BAZEL_TEST_TARGETS=//:service_test //lib:all', build)
        self.assertIn('GAT_BAZEL_CLIPPY=1', build)
        self.assertIn('GAT_BAZEL_CI_ARTIFACTS=1', build)
        self.assertEqual(build[build.index('--target') + 1], 'ci-runtime-tests')
        self.assertEqual(cleanup[:2], ['image', 'rm'])

    def test_bazel_build_helper_tests_and_exports_in_one_invocation(self):
        (self.root / '.bazel-release').write_text('//:service service service\n')
        (self.root / '.bazel-ci-artifacts').write_text('//:runtime_suite runtime_test runtime-test\n')
        tool = self.bin / 'bazel'
        tool.write_text(
            '#!/bin/bash\n'
            'printf "%s\\n" "$@" >> "$CALLS"\n'
            'if [[ "${FAIL_TEST:-}" ]]; then exit 3; fi\n'
            'mkdir -p bazel-bin\n'
            'printf "optimized binary" > bazel-bin/service\n'
            'cp bazel-bin/service bazel-bin/runtime_test\n'
            'chmod +x bazel-bin/{service,runtime_test}\n'
        )
        tool.chmod(0o755)
        helper = ROOT / 'consumers/files/.shared/build-bazel-release.sh'
        command = ['bash', str(helper)]
        env = dict(self.env, GAT_BAZEL_TEST_TARGETS='//:service_test', GAT_BAZEL_CLIPPY='1',
                   GAT_BAZEL_DISK_CACHE='/var/cache/gat-bazel', GAT_BAZEL_CI_ARTIFACTS='1')
        subprocess.run([*command, 'out'], cwd=self.root, env=env, check=True)
        self.assertEqual(self.log.read_text().splitlines(), [
            '--batch', 'test', '--compilation_mode=opt', '--lockfile_mode=error',
            '--disk_cache=/var/cache/gat-bazel',
            '--aspects=@rules_rust//rust:defs.bzl%rust_clippy_aspect',
            '--output_groups=+clippy_checks', '--@rules_rust//rust/settings:clippy_flag=-Dwarnings',
            '--nobuild_tests_only', '--test_output=errors', '--', '//:service', '//:runtime_suite', '//:service_test',
        ])
        self.assertEqual((self.root / 'out/service').read_text(), 'optimized binary')
        self.assertTrue((self.root / 'out/ci/runtime-test').is_file())
        subprocess.run([*command, 'release'], cwd=self.root, env=self.env, check=True)
        self.assertFalse((self.root / 'release/ci').exists())
        failed = subprocess.run([*command, 'failed'], cwd=self.root, env=dict(env, FAIL_TEST='1'))
        self.assertEqual(failed.returncode, 3)
        self.assertFalse((self.root / 'failed').exists())

    def test_bazel_cache_arguments_are_forwarded_to_docker(self):
        self.env['GAT_BAZEL_DISK_CACHE'] = 'true'
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('GAT_BAZEL_DISK_CACHE=/var/cache/gat-bazel', self.calls()[0])
        self.log.unlink()
        self.env.pop('GAT_BAZEL_DISK_CACHE')
        self.env['GAT_BAZEL_REMOTE_CACHE'] = 'true'
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        build = self.calls()[0]
        self.assertIn('id=gat_bazel_cache_rc,src=/etc/bazel-cache/remote.bazelrc', build)
        self.assertIn('id=gat_bazel_cache_ca,src=/etc/bazel-cache/ca.crt', build)
        self.assertNotIn('GAT_BAZEL_DISK_CACHE=/var/cache/gat-bazel', build)
        self.log.unlink()
        writer_rc = self.root / 'writer.bazelrc'
        self.env['GAT_BAZEL_CACHE_WRITE_RC'] = str(writer_rc)
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'id=gat_bazel_cache_rc,src={writer_rc}', self.calls()[0])

    def test_cache_writer_is_scoped_to_protected_default_branch_builds(self):
        reader = self.root / 'reader.bazelrc'
        reader.write_text('build --remote_upload_local_results=false\n')
        wrapper = ((ROOT / 'actions/ci-docker-verify/run-verifier.sh').read_text()
                   .replace('/etc/bazel-cache/remote.bazelrc', str(reader)))
        (self.root / '.shared/check-docker-images.py').write_text("""
import json
import os
from pathlib import Path

config = os.environ.get('GAT_BAZEL_CACHE_WRITE_RC')
path = Path(config) if config else None
print(json.dumps({
    'authorization_exported': 'BAZEL_CACHE_AUTHORIZATION' in os.environ,
    'path': config,
    'config': path.read_text() if path else None,
    'mode': path.stat().st_mode & 0o777 if path else None,
}))
""")
        env = dict(self.env, GITHUB_EVENT_NAME='push', GITHUB_REF='refs/heads/main',
                   GAT_DEFAULT_BRANCH_REF='refs/heads/main', GAT_BAZEL_REMOTE_CACHE='true',
                   GAT_DOCKER_SEED_MODE='read', RUNNER_TEMP=str(self.root),
                   BAZEL_CACHE_AUTHORIZATION='Basic dGVzdA==')
        for event, mode in [('push', 'read'), ('push', 'write'), ('workflow_dispatch', 'write')]:
            with self.subTest(event=event, mode=mode):
                result = subprocess.run(['bash', '-c', wrapper], cwd=self.root,
                                        env={**env, 'GITHUB_EVENT_NAME': event, 'GAT_DOCKER_SEED_MODE': mode},
                                        text=True, capture_output=True, check=True)
                output = json.loads(result.stdout)
                self.assertIn('remote read/write for protected default-branch build', result.stderr)
                self.assertNotIn(env['BAZEL_CACHE_AUTHORIZATION'], result.stderr)
                self.assertFalse(output['authorization_exported'])
                self.assertEqual(output['mode'], 0o600)
                self.assertIn('build --remote_cache_header="Authorization=Basic dGVzdA=="', output['config'])
                self.assertTrue(output['config'].endswith('build --remote_upload_local_results=true\n'))
                self.assertFalse(Path(output['path']).exists())

        for overrides in [{'GITHUB_EVENT_NAME': 'pull_request', 'GAT_DOCKER_SEED_MODE': 'write'},
                          {'GITHUB_REF': 'refs/heads/Main', 'GAT_DOCKER_SEED_MODE': 'write'},
                          {'GAT_BAZEL_REMOTE_CACHE': 'false'},
                          {'BAZEL_CACHE_AUTHORIZATION': '', 'GAT_DOCKER_SEED_MODE': 'write'},
                          {'GAT_BAZEL_CACHE_WRITE_POLICY': 'false', 'GAT_DOCKER_SEED_MODE': 'write'}]:
            with self.subTest(overrides=overrides):
                result = subprocess.run(['bash', '-c', wrapper], cwd=self.root,
                                        env={**env, **overrides}, text=True, capture_output=True, check=True)
                output = json.loads(result.stdout)
                self.assertFalse(output['authorization_exported'])
                self.assertIsNone(output['path'])
                if overrides.get('GAT_BAZEL_CACHE_WRITE_POLICY') == 'false':
                    self.assertIn('uploads disabled by BAZEL_CACHE_WRITE', result.stderr)

        result = subprocess.run(['bash', '-c', wrapper], cwd=self.root,
                                env={**env, 'BAZEL_CACHE_AUTHORIZATION': 'invalid\noption'},
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout.strip(), '::error::Invalid Bazel cache authorization header')

    def test_group_sync_and_check_install_canonical_files(self):
        self.sync('--check')
        for relative, source in [('.github/workflows/ci-docker.yaml', 'consumers/workflows/ci-docker.yaml'),
                                 ('.shared/check-docker-images.py', 'consumers/files/.shared/check-docker-images.py')]:
            self.assertEqual((self.root / relative).read_bytes(), (ROOT / source).read_bytes())
        self.assertFalse(list((self.root / '.github/workflows').glob('bespoke*')))

    def test_rust_release_group_installs_helpers_and_exports_declared_binaries(self):
        (self.root / '.github/.shared-config.yaml').write_text(
            'ref: fixture\nworkflows: [docker-ci, rust-release-image]\n')
        self.sync()
        self.sync('--check')
        for name in ['install-ci-bazel.sh', 'build-bazel-release.sh', 'Dockerfile.rust',
                     'bazel/BUILD.bazel', 'bazel/rust_test_flags.bzl']:
            relative = Path('.shared') / name
            self.assertEqual((self.root / relative).read_bytes(),
                             (ROOT / 'consumers/files' / relative).read_bytes())

        bazel = self.bin / 'bazel'
        bazel.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > bazel-args\n')
        bazel.chmod(0o755)
        manifest = self.root / '.bazel-release'
        manifest.write_text('# Executable artifacts\n//:app app service\n//tools:probe tools/probe probe')
        command = ['bash', '.shared/build-bazel-release.sh', 'out']
        env = dict(self.env, SOURCE_REVISION='fixture-sha')
        (self.root / 'bazel-bin/tools').mkdir(parents=True)
        for binary in ['app', 'tools/probe']:
            path = self.root / 'bazel-bin' / binary
            path.write_text(binary)
            path.chmod(0o755)
        result = subprocess.run(command, cwd=self.root, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / 'bazel-args').read_text().splitlines(), [
            '--batch', 'build', '--compilation_mode=opt', '--lockfile_mode=error',
            '--define=SOURCE_REVISION=fixture-sha', '//:app', '//tools:probe',
        ])
        self.assertEqual((self.root / 'out/service').read_text(), 'app')
        self.assertEqual((self.root / 'out/probe').read_text(), 'tools/probe')
        self.assertEqual((self.root / 'out/probe').stat().st_mode & 0o777, 0o755)

        for line, message in [
            ('//tools:probe ../probe service', 'Invalid release artifact declaration'),
            ('//tools:probe tools/probe service', 'Duplicate release output name'),
            ('//tools:probe tools/missing probe', 'Bazel did not produce the expected executable'),
        ]:
            with self.subTest(line=line):
                manifest.write_text(f'//:app app service\n{line}\n')
                result = subprocess.run([*command[:-1], 'invalid-export'], cwd=self.root,
                                        env=env, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertFalse((self.root / 'invalid-export').exists())

    def test_rust_release_installer_verifies_the_pinned_checksum(self):
        architecture = {'x86_64': 'x86_64', 'aarch64': 'arm64'}.get(platform.machine())
        if architecture is None:
            self.skipTest('installer supports Linux on amd64 and arm64')
        source = ROOT / 'consumers/files/.shared/install-ci-bazel.sh'
        asset = 'bazel-9.3.3-linux-' + architecture
        payload = b'#!/bin/sh\n'
        (self.root / '.bazelversion').write_text('9.3.3\n')
        (self.root / 'payload').write_bytes(payload)
        curl = self.bin / 'curl'
        curl.write_text('#!/bin/sh\ncp payload "$5"\n')
        curl.chmod(0o755)
        checksums = self.root / '.bazel-checksums'
        command = ['bash', str(source), 'installed-bazel']
        checksums.write_text(f'{"0" * 64}  {asset}\n')
        rejected = subprocess.run(command, cwd=self.root, env=self.env, capture_output=True)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertFalse((self.root / 'installed-bazel').exists())
        checksums.write_text(f'{hashlib.sha256(payload).hexdigest()}  {asset}\n')
        installed = subprocess.run(command, cwd=self.root, env=self.env, capture_output=True)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertEqual((self.root / 'installed-bazel').read_bytes(), payload)

    def test_default_build_and_cleanup_without_publication(self):
        (self.root / 'Dockerfile').touch()
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        build, cleanup = self.calls()
        self.assertEqual(build[:2], ['build', '--tag'])
        self.assertEqual(build[3:], ['--file', 'Dockerfile', '.'])
        self.assertEqual(cleanup, ['image', 'rm', build[2]])

    def test_external_image_and_revision_argument(self):
        subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'user.name=Fixture', '-c', 'user.email=test@example.org',
                        'commit', '--allow-empty', '-qm', 'fixture'], cwd=self.root, check=True)
        sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=self.root, text=True).strip()
        self.catalog([{'ci-external': True}, {'ci-revision-arg': 'APP_REVISION'}])
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        build, cleanup = self.calls()
        self.assertEqual(build[-3:], ['--build-arg', f'APP_REVISION={sha}', '.'])

    def test_parallel_smokes_overlap_and_failure_cleans_up_both_images(self):
        smoke = self.root / 'smoke'
        smoke.write_text("""#!/usr/bin/env python3
from pathlib import Path
import sys, time
name, peer = sys.argv[1:3]
Path(name).touch()
for _ in range(100):
    if Path(peer).exists():
        break
    time.sleep(.05)
else:
    sys.exit(71)
sys.exit(23 if name == 'first' else 0)
""")
        smoke.chmod(0o755)
        (self.root / '.github/images.yaml').write_text(json.dumps({
            'ci-image-parallelism': 2,
            'images': [{'smoke-test': ['./smoke', 'first', 'second']},
                       {'smoke-test': ['./smoke', 'second', 'first']}],
        }))
        result = self.run_verifier()
        self.assertIn('exit status 23', result.stderr)
        self.assertNotIn('exit status 71', result.stderr)
        builds = [call[2] for call in self.calls() if call[0] == 'build']
        cleanups = [call[2] for call in self.calls() if call[:2] == ['image', 'rm']]
        self.assertEqual(len(set(builds)), 2)
        self.assertCountEqual(builds, cleanups)

    def test_workspace_check_overlaps_image_and_propagates_failure(self):
        (self.root / '.github/images.yaml').write_text(json.dumps({
            'ci-workspace-check': ['timeout', '7', 'sh', '-c', 'touch started; while ! test -f smoked; do sleep .1; done; exit 37'],
            'images': [{'smoke-test': ['timeout', '5', 'sh', '-c',
                       'while ! test -f started; do sleep .1; done; touch smoked']}],
        }))
        self.assertIn('exit status 37', self.run_verifier().stderr)
        self.assertEqual(self.calls()[-1][:2], ['image', 'rm'])
        self.env['GAT_DOCKER_SEED_MODE'] = 'write'
        self.assertEqual(self.run_verifier().returncode, 0)

    def test_workspace_seed_check_runs_only_during_preparation(self):
        catalog = self.root / '.github/images.yaml'
        data = {'ci-workspace-check': ['touch', 'checked'],
                'ci-workspace-seed-check': ['touch', 'prepared'],
                'images': [{}]}
        catalog.write_text(json.dumps(data))
        self.assertEqual(self.run_verifier().returncode, 0)
        self.assertFalse((self.root / 'prepared').exists())
        (self.root / 'checked').unlink()
        self.env['GAT_DOCKER_SEED_MODE'] = 'write'
        self.assertEqual(self.run_verifier().returncode, 0)
        self.assertTrue((self.root / 'prepared').is_file())
        self.assertFalse((self.root / 'checked').exists())
        data['ci-workspace-seed-check'] = ['sh', '-c', 'exit 41']
        catalog.write_text(json.dumps(data))
        self.assertIn('exit status 41', self.run_verifier().stderr)

    def test_docker_callers_forward_only_the_named_cache_writer_secret(self):
        config = self.root / '.github/.shared-config.yaml'
        caller = self.root / '.github/workflows/ci-docker.yaml'

        def workflow(path):
            return json.loads(subprocess.check_output(['yq', '-o=json', str(path)], text=True))

        for ghcr_read in (False, True):
            with self.subTest(ghcr_read=ghcr_read):
                config.write_text('ref: fixture\nworkflows: [docker-ci]\n'
                                  f'docker-ci-ghcr-read: {str(ghcr_read).lower()}\n')
                self.sync()
                job = workflow(caller)['jobs']['ci']
                self.assertEqual(job['secrets'], {
                    'BAZEL_CACHE_AUTHORIZATION': '${{ secrets.BAZEL_CACHE_AUTHORIZATION }}',
                    'DOCKER_STAGING_WRITE_PASSWORD': '${{ secrets.DOCKER_STAGING_WRITE_PASSWORD }}',
                })
                reusable = ROOT / job['uses'].split('/', 2)[2].partition('@')[0]
                definition = workflow(reusable)
                self.assertEqual(definition['on']['workflow_call']['secrets']
                                 ['BAZEL_CACHE_AUTHORIZATION']['required'], False)
                writer = definition['jobs']['image-cache-writer']
                self.assertEqual(writer['environment']['name'], 'bazel-cache-writer')
                self.assertIn("github.ref == format('refs/heads/{0}', github.event.repository.default_branch)",
                              writer['if'])
                verify = next(step for step in writer['steps']
                              if '/actions/ci-docker-verify@' in step.get('uses', ''))
                self.assertIn("github.job == 'image-cache-writer'",
                              verify['with']['bazel-cache-authorization'])
                self.assertIn("github.job == 'image-cache-writer'", verify['with']['staging-password'])
                self.assertIn("inputs.seed-before-verify", writer['if'])
                self.assertIn("vars.DOCKER_STAGING_OIDC_REGISTRY || vars.DOCKER_STAGING_REGISTRY", writer['if'])
                self.assertIn("vars.DOCKER_STAGING_MODE != 'artifact'", writer['if'])
                self.assertEqual(workflow(caller)['permissions']['id-token'], 'write')

    def test_zot_helper_refreshes_credentials_for_only_the_configured_registry(self):
        action = ROOT / 'actions/zot-release-login'
        registry = 'registry.example:5001'
        config_dir = self.root / 'docker-config'
        config_dir.mkdir()
        config = config_dir / 'config.json'
        config.write_text(json.dumps({'auths': {'ghcr.io': {'auth': 'fixture'}}}))
        path_file = self.root / 'github-path'
        (self.bin / 'curl').write_text(
            '#!/bin/sh\nset -eu\ncat >/dev/null\n'
            'test "$*" = "--config - --proto =https --fail --silent --show-error '
            '--max-time 15 --get --data-urlencode audience=https://registry.example:5001 https://issuer.example/job"\n'
            'echo x >> "$CALLS"\nprintf \'%s\\n\' \'{"value":"fixture-token"}\'\n'
        )
        (self.bin / 'curl').chmod(0o755)
        calls = self.root / 'token-calls'
        env = dict(self.env, STAGING_REGISTRY=registry, GITHUB_PATH=str(path_file),
                   RUNNER_TEMP=str(self.root), DOCKER_CONFIG=str(config_dir), CALLS=str(calls),
                   ACTIONS_ID_TOKEN_REQUEST_URL='https://issuer.example/job',
                   ACTIONS_ID_TOKEN_REQUEST_TOKEN='fixture-request-token')

        subprocess.run(['bash', str(action / 'configure.sh')], env=env, check=True)
        self.assertEqual(json.loads(config.read_text())['credHelpers'], {registry: 'gat-zot'})
        self.assertEqual(json.loads(config.read_text())['auths']['ghcr.io']['auth'], 'fixture')
        helper = Path(path_file.read_text().strip()) / 'docker-credential-gat-zot'
        result = subprocess.run([str(helper), 'get'], env=env, input='unrelated.example\n',
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(calls.exists())
        for _ in range(2):
            credential = subprocess.check_output([str(helper), 'get'], env=env,
                                                 input=registry + '\n', text=True)
            self.assertEqual(json.loads(credential)['Secret'], 'fixture-token')
        self.assertEqual(calls.read_text().splitlines(), ['x', 'x'])

    def test_seed_preparation_receives_the_protected_cache_configuration(self):
        action = ROOT / 'actions/ci-docker-verify/action.yml'
        steps = json.loads(subprocess.check_output(['yq', '-o=json', str(action)], text=True))['runs']['steps']
        names = [step.get('name') for step in steps]
        before = names.index('Prepare the current default-branch seed')
        verify = names.index('Build and smoke-test production images')
        after = names.index('Prepare the current default-branch seed from verified outputs')
        self.assertLess(before, verify)
        self.assertLess(verify, after)
        self.assertEqual(steps[before]['if'], "steps.push-seed.outputs.prepare-first == 'true'")
        self.assertEqual(steps[after]['if'], "steps.push-seed.outputs.seed-revision != '' && "
                         "steps.push-seed.outputs.prepare-first != 'true'")
        for seed in (steps[before], steps[after]):
            self.assertEqual(seed['env']['BAZEL_CACHE_AUTHORIZATION'], '${{ inputs.bazel-cache-authorization }}')
            self.assertEqual(seed['env']['GAT_DEFAULT_BRANCH_REF'], 'refs/heads/${{ github.event.repository.default_branch }}')
            self.assertEqual(seed['env']['GAT_DOCKER_SEED_MODE'], 'write')
            self.assertEqual(seed['env']['GAT_DOCKER_SEED_REVISION'], '${{ steps.push-seed.outputs.seed-revision }}')

    def test_opt_in_caller_is_one_job_with_a_cold_build_budget(self):
        (self.root / '.github/.shared-config.yaml').write_text(
            'ref: fixture\nworkflows: [docker-ci, docker-ci-seed]\n'
            'docker-ci-ghcr-read: true\ndocker-ci-timeout-minutes: 45\n'
            'docker-ci-paths-ignore: ["docs/*.md"]\n')
        old_caller = self.root / '.github/workflows/ci-docker-seed.yaml'
        old_caller.write_text('# GENERATED/SHARED WORKFLOW: copied into consuming repos by sync-shared.\n')
        self.sync()
        self.sync('--check')
        self.assertFalse(old_caller.exists())

        def caller(name):
            return json.loads(subprocess.check_output(
                ['yq', '-o=json', str(self.root / f'.github/workflows/{name}.yaml')], text=True))
        pr = caller('ci-docker')
        self.assertEqual(list(pr['jobs']), ['ci'])
        self.assertEqual(pr['jobs']['ci']['with']['timeout-minutes'], 45)
        self.assertEqual(pr['permissions']['packages'], 'read')
        self.assertIn('ci_docker_ghcr.yaml', pr['jobs']['ci']['uses'])
        self.assertTrue(pr['jobs']['ci']['with']['seed-before-verify'])
        self.assertIn('github.event.repository.default_branch', pr['jobs']['ci']['if'])
        self.assertEqual(pr['on']['pull_request']['paths-ignore'], ['docs/*.md'])
        self.assertEqual(pr['on']['push']['paths-ignore'], ['docs/*.md'])
        self.assertEqual(pr['on']['push']['branches'], ['**'])
        self.assertIn('workflow_dispatch', pr['on'])

    def test_nested_default_dockerfile(self):
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls()[0][3:], ['--file', 'docker/Dockerfile', '.'])

    def test_multiple_images_contexts_and_literal_smoke_arguments(self):
        smoke = self.root / 'smoke'
        smoke.write_text('#!/usr/bin/env python3\nimport json, os, sys\n'
                         'with open(os.environ["CALLS"], "a") as out: out.write(json.dumps(["smoke", *sys.argv[1:]]) + "\\n")\n')
        smoke.chmod(0o755)
        self.catalog([{'dockerfile': 'images/one/Dockerfile', 'context': 'images/one',
                       'build_contexts': 'base=docker-image://example/base:1\n',
                       'smoke-test': ['./smoke', '$(touch unexpected)']}, {'dockerfile': 'two/Dockerfile'}])
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        first, assertion, cleanup, second, second_cleanup = self.calls()
        self.assertEqual(first[3:], ['--file', 'images/one/Dockerfile', '--build-context',
                                    'base=docker-image://example/base:1', 'images/one'])
        self.assertEqual(assertion, ['smoke', '$(touch unexpected)', first[2]])
        self.assertEqual(cleanup, ['image', 'rm', first[2]])
        self.assertEqual(second_cleanup, ['image', 'rm', second[2]])
        self.assertNotEqual(first[2], second[2])
        self.assertFalse((self.root / 'unexpected').exists())

    def test_cache_import_and_export_keep_smoke_and_cleanup(self):
        self.catalog([{}, {'dockerfile': 'two/Dockerfile', 'smoke-test': ['/bin/true']}])
        cache = self.root / 'cache'
        restored = cache / 'import' / '0'
        restored.mkdir(parents=True)
        (restored / 'index.json').write_text('{}')
        self.env.update(GAT_DOCKER_BUILDER='ci-builder', GAT_DOCKER_CACHE_DIR=str(cache),
                        GAT_DOCKER_CACHE_EXPORT='true')
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        first, cleanup, second, second_cleanup = self.calls()
        self.assertEqual(first[:7], ['buildx', 'build', '--builder', 'ci-builder', '--load',
                                     '--progress=plain', '--tag'])
        self.assertIn(f'type=local,src={restored}', first)
        self.assertNotIn('--cache-from', second)
        for index, command in enumerate((first, second)):
            destination = cache / 'export' / str(index)
            self.assertIn(f'type=local,dest={destination},mode=max,ignore-error=true', command)
        self.assertIn('Image 2 smoke test:', result.stdout)
        self.assertEqual(cleanup, ['image', 'rm', first[7]])
        self.assertEqual(second_cleanup, ['image', 'rm', second[7]])

        self.log.unlink()
        self.env['GAT_DOCKER_CACHE_EXPORT'] = 'false'
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--cache-from', self.calls()[0])
        self.assertNotIn('--cache-to', self.calls()[0])

    def test_cache_policy_variables_are_resolved_by_workflows(self):
        def yaml(path):
            return json.loads(subprocess.check_output(['yq', '-o=json', str(ROOT / path)], text=True))

        for name in ('ci-docker-verify', 'docker-bazel-cache'):
            self.assertNotIn('${{ vars.', (ROOT / 'actions' / name / 'action.yml').read_text())
        for filename in ('ci_docker.yaml', 'ci_docker_ghcr.yaml'):
            steps = yaml(f'.github/workflows/{filename}')['jobs']['image']['steps']
            verify = next(step for step in steps if '/actions/ci-docker-verify@' in step.get('uses', ''))
            self.assertEqual(verify['env']['GAT_BAZEL_CACHE_WRITE_POLICY'], '${{ vars.BAZEL_CACHE_WRITE }}')
            self.assertEqual(verify['env']['BAZEL_CACHE_DIAGNOSTICS'], '${{ vars.BAZEL_CACHE_DIAGNOSTICS }}')
        steps = yaml('.github/workflows/build_docker_image_multiplatform.yaml')['jobs']['publish']['steps']
        select = next(step for step in steps if step.get('id') == 'runner-bazel')
        self.assertEqual(select['env']['BAZEL_CACHE_DIAGNOSTICS'], '${{ vars.BAZEL_CACHE_DIAGNOSTICS }}')

    def test_cache_diagnostics_reports_comparable_actions_without_raw_data(self):
        config = self.root / 'remote.bazelrc'
        config.write_text('# gat-bazel-cache-diagnostics-v1\n')
        wrapper = self.root / 'build-bazel-release.sh'
        wrapper.write_text((ROOT / 'consumers/files/.shared/build-bazel-release.sh').read_text()
                           .replace('/run/secrets/gat_bazel_cache_rc', str(config)))
        tool = self.bin / 'bazel'
        tool.write_text("""#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

rc = Path(sys.argv[1].split('=', 1)[1])
trace = Path(rc.read_text().strip().split('=', 1)[1])
Path(os.environ['CALLS']).write_text(str(trace))
spawn = {
    'digest': {'hash': 'a' * 64},
    'targetLabel': '//private:secret_target',
    'listedOutputs': ['private-output'],
    'inputs': [{'path': 'private-input', 'digest': {'hash': os.environ['INPUT_DIGEST']}}],
    'mnemonic': 'CppCompile',
    'runner': os.environ['RESULT'],
    'cacheable': True,
    'commandArgs': ['credential-in-argument'],
    'environmentVariables': [{'name': 'HEADER', 'value': 'credential-in-environment'}],
}
trace.write_text(json.dumps(spawn, indent=2) + '\\n' + json.dumps(spawn) + '\\n')
sys.exit(int(os.environ['BAZEL_STATUS']))
""")
        tool.chmod(0o755)

        def evidence(input_digest, runner, status):
            result = subprocess.run(['bash', str(wrapper), '--bazel', 'build', '//:example'],
                                    cwd=self.root, env={**self.env, 'INPUT_DIGEST': input_digest,
                                                        'RESULT': runner, 'BAZEL_STATUS': str(status)},
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, status, result.stderr)
            for secret in ['secret_target', 'private-output', 'private-input', 'credential-in-argument',
                           'credential-in-environment']:
                self.assertNotIn(secret, result.stdout + result.stderr)
            self.assertFalse(Path(self.log.read_text()).exists())
            self.assertIn('Bazel action evidence: 2 records.', result.stdout)
            line = next(line for line in result.stdout.splitlines() if line.startswith('Bazel action evidence v1:'))
            return dict(field.split('=', 1) for field in line.split()[4:])

        writer = evidence('b' * 64, 'processwrapper-sandbox', 0)
        reader = evidence('c' * 64, 'remote cache hit', 17)
        self.assertEqual(writer['action'], reader['action'])
        self.assertNotEqual(writer['inputs'], reader['inputs'])
        self.assertEqual(writer['digest'], 'a' * 64)
        self.assertEqual(writer['result'], 'executed-cacheable')
        self.assertEqual(reader['result'], 'remote-hit')

    def test_docker_runner_bazel_cache_defaults_and_opt_out(self):
        cache = self.root / 'runner-cache'
        cache.mkdir()
        (cache / 'remote.bazelrc').touch()
        (cache / 'ca.crt').touch()
        script = subprocess.check_output(
            ['yq', '.runs.steps[] | select(.id == "cache").run',
             str(ROOT / 'actions/docker-bazel-cache/action.yml')],
            text=True,
        ).replace('/etc/bazel-cache', str(cache))
        output = self.root / 'outputs'
        env = dict(self.env, GITHUB_OUTPUT=str(output), BUILD_CONTEXT='.')
        catalog = self.root / '.github/images.yaml'
        subprocess.run(['bash', '-e', '-c', script], cwd=self.root, env=env, check=True)
        self.assertIn('mode=remote', output.read_text())
        output.unlink()
        subprocess.run(['bash', '-e', '-c', script], cwd=self.root,
                       env={**env, 'BAZEL_CACHE_DIAGNOSTICS': 'true', 'RUNNER_TEMP': str(self.root)}, check=True)
        config_name = next(line.partition('=')[2] for line in output.read_text().splitlines()
                           if line.startswith('config-file='))
        self.assertIn('# gat-bazel-cache-diagnostics-v1', Path(config_name).read_text())
        self.assertIn(f'gat_bazel_cache_rc={config_name}', output.read_text())
        output.unlink()

        self.catalog([{}])
        subprocess.run(['bash', '-e', '-c', script], cwd=self.root, env=env, check=True)
        self.assertIn(f'gat_bazel_cache_rc={cache}/remote.bazelrc', output.read_text())
        self.assertIn(f'gat_bazel_cache_ca={cache}/ca.crt', output.read_text())
        catalog.write_text('ci-bazel-cache: false\n')
        output.unlink()
        subprocess.run(['bash', '-e', '-c', script], cwd=self.root, env=env, check=True)
        self.assertEqual(output.read_text().strip(), 'mode=disabled')

        output.unlink()
        catalog.unlink()
        subprocess.run(['bash', '-e', '-c', script], cwd=self.root,
                       env={**env, 'BUILD_CONTEXT': 'https://example.invalid/repo.git'}, check=True)
        self.assertFalse(output.exists())
        (cache / 'ca.crt').unlink()
        subprocess.run(['bash', '-e', '-c', script], cwd=self.root, env=env, check=True)
        self.assertFalse(output.exists())

    def test_push_seed_uses_the_first_parent_without_changing_checkout(self):
        script = subprocess.check_output(
            ['yq', '.runs.steps[] | select(.id == "push-seed").run',
             str(ROOT / 'actions/ci-docker-verify/action.yml')],
            text=True,
        )
        output = self.root / 'outputs'
        env = dict(self.env, GITHUB_OUTPUT=str(output), GITHUB_REF='refs/heads/main',
                   DEFAULT_BRANCH_REF='refs/heads/main', SEED_BEFORE_VERIFY='false')
        git = ['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
               '-c', 'core.hooksPath=/dev/null']

        subprocess.run([*git, 'commit', '--allow-empty', '-qm', 'test: base'], cwd=self.root, check=True)
        base = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=self.root, text=True).strip()
        subprocess.run(['bash', '-e', '-c', script], cwd=self.root, env=env, check=True)
        self.assertFalse(output.exists())

        subprocess.run([*git, 'commit', '--allow-empty', '-qm', 'test: merged revision'],
                       cwd=self.root, check=True)
        merged = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=self.root, text=True).strip()
        subprocess.run(['bash', '-e', '-c', script], cwd=self.root, env=env, check=True)
        self.assertEqual(output.read_text().strip(), f'revision={base}')
        self.assertEqual(subprocess.check_output(['git', 'rev-parse', 'HEAD'],
                                                 cwd=self.root, text=True).strip(), merged)

        output.unlink()
        env['SEED_BEFORE_VERIFY'] = 'true'
        cases = (
            ('ordinary writer', 'true', '', [f'revision={base}']),
            ('release writer', 'true', 'true', [f'revision={merged}', 'prepare-first=true']),
            ('no writable remote cache', 'false', '', [f'revision={merged}', 'prepare-first=true']),
        )
        for label, writable, release, expected in cases:
            with self.subTest(label=label):
                subprocess.run(['bash', '-e', '-c', script], cwd=self.root, check=True,
                               env={**env, 'BAZEL_CACHE_WRITABLE': writable, 'RELEASE_IMAGES': release})
                self.assertEqual(output.read_text().splitlines(), [f'seed-revision={merged}', *expected])
                output.unlink()

        env['GITHUB_REF'] = 'refs/heads/MAIN'
        subprocess.run(['bash', '-e', '-c', script], cwd=self.root, env=env, check=True)
        self.assertFalse(output.exists())

    def seed_fixture(self, *, explicit_inputs=True, **entry):
        seed = {'ci-seed-inputs': ['Cargo.lock']} if explicit_inputs else {}
        self.catalog([{**seed, 'smoke-test': ['/bin/true'], **entry}])
        (self.root / 'Dockerfile').touch()
        (self.root / 'Cargo.lock').touch()
        subprocess.run(['git', 'add', '.'], cwd=self.root, check=True)
        subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                        '-c', 'core.hooksPath=/dev/null', 'commit', '-qm', 'test: prepare seed fixture'], cwd=self.root, check=True)
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=self.root, text=True).strip()
        self.env.update(GAT_DOCKER_SEED_REVISION=revision, GAT_DOCKER_SEED_BUILDER='managed',
                        GAT_DOCKER_BUILDER='managed', GAT_DOCKER_CACHE_DIR=str(self.root / 'cache'))
        tool = self.bin / 'docker'
        with tool.open('a') as f:
            f.write("""
if sys.argv[1:3] == ['buildx', 'bake']:
    definition = json.load(sys.stdin)
    with open(os.environ['CALLS'] + '.bakes', 'a') as out:
        out.write(json.dumps(definition) + chr(10))
    if sys.argv[-1] == 'smoke' and os.environ.get('FAIL_BUILDER_SMOKE'):
        sys.exit(19)
    if sys.argv[-1] == 'seed' and (
        os.environ.get('MISS_SEED')
        or os.path.isfile(os.path.join(definition['target']['seed']['context'], 'seed-pending'))
    ):
        sys.exit(1)
""")

    def test_seed_writer_and_reader_use_distinct_permissions(self):
        self.seed_fixture()
        self.env['GAT_BAZEL_REMOTE_CACHE'] = 'true'
        writer_rc = self.root / 'writer.bazelrc'
        self.env['GAT_BAZEL_CACHE_WRITE_RC'] = str(writer_rc)
        self.env['GAT_DOCKER_SEED_MODE'] = 'write'
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.env['GAT_DOCKER_SEED_MODE'] = 'read'
        self.env.pop('GAT_BAZEL_CACHE_WRITE_RC')
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        writer, probe, hit = [json.loads(line)['target'] for line in
                              (self.root / 'calls.bakes').read_text().splitlines()]
        self.assertEqual([secret['id'] for secret in writer['seed']['secret']],
                         ['gat_seed_writer', 'gat_bazel_cache_rc', 'gat_bazel_cache_ca'])
        self.assertEqual(writer['seed']['secret'][1]['src'], str(writer_rc))
        self.assertNotIn('secret', probe['seed'])
        self.assertNotIn('secret', hit['seed'])
        self.assertEqual(hit['image']['contexts']['gat-seed'], 'target:seed')
        self.assertEqual(hit['image']['target'], 'ci-seeded-image')
        self.assertIn({'id': 'gat_bazel_cache_rc', 'src': '/etc/bazel-cache/remote.bazelrc'},
                      hit['image']['secret'])

    def test_rust_bazel_seed_preset_detects_release_manifest_drift(self):
        manifest = self.root / '.bazel-release'
        manifest.write_text('//:app app service\n')
        self.seed_fixture(explicit_inputs=False, **{'ci-seed-preset': 'rust-bazel'})
        self.env['GAT_DOCKER_SEED_MODE'] = 'read'
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Building from immutable base seed', result.stdout)

        manifest.write_text('//:app app renamed\n')
        subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                        '-c', 'core.hooksPath=/dev/null', 'commit', '-qam', 'change manifest'],
                       cwd=self.root, check=True)
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Base seed unavailable or incompatible', result.stdout)
        self.assertEqual(self.calls()[-2][:3], ['buildx', 'build', '--builder'])

    def test_separate_seed_dockerfile_reuses_base_for_runtime_edits(self):
        seed = self.root / 'Dockerfile.seed'
        seed.write_text('FROM scratch AS ci-base-seed\n')
        self.seed_fixture(**{'ci-seed-dockerfile': seed.name})

        def commit(path, contents):
            (self.root / path).write_text(contents)
            subprocess.run(['git', 'add', path], cwd=self.root, check=True)
            subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                            '-c', 'core.hooksPath=/dev/null', 'commit', '-qm', 'test: change input'],
                           cwd=self.root, check=True)

        commit('Dockerfile', 'FROM scratch AS ci-seeded-image\n')
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Building from immutable base seed', result.stdout)
        graph = json.loads((self.root / 'calls.bakes').read_text().splitlines()[-1])['target']
        self.assertEqual(graph['seed']['dockerfile'], 'Dockerfile.seed')
        self.assertEqual(graph['image']['dockerfile'], 'Dockerfile')

        for path in ('Dockerfile.seed.dockerignore', 'Dockerfile.seed'):
            with self.subTest(path=path):
                self.env['GAT_DOCKER_SEED_REVISION'] = subprocess.check_output(
                    ['git', 'rev-parse', 'HEAD'], cwd=self.root, text=True).strip()
                commit(path, '# modified seed input\n')
                result = self.run_verifier()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('seed inputs differ', result.stdout)
                self.assertEqual(self.calls()[-2][:3], ['buildx', 'build', '--builder'])

    def test_builder_smoke_checks_the_seeded_image_without_export(self):
        self.seed_fixture()
        self.catalog([{'ci-seed-inputs': ['Cargo.lock'], 'ci-seeded-smoke-target': 'ci-smoke',
                       'smoke-test': ['/bin/false']}])
        # The catalog is a compatibility input, so record it as part of the base.
        subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                        '-c', 'core.hooksPath=/dev/null', 'commit', '-qam', 'test: enable builder smoke'],
                       cwd=self.root, check=True)
        self.env['GAT_DOCKER_SEED_REVISION'] = subprocess.check_output(
            ['git', 'rev-parse', 'HEAD'], cwd=self.root, text=True).strip()
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([cmd[-1] for cmd in self.calls()], ['seed', 'smoke'])
        graph = json.loads((self.root / 'calls.bakes').read_text().splitlines()[-1])['target']
        self.assertEqual(graph['image']['output'], ['type=cacheonly'])
        self.assertEqual(graph['smoke']['contexts']['gat-image'], 'target:image')
        self.assertEqual(graph['smoke']['no-cache-filter'], ['ci-smoke'])
        self.env['FAIL_BUILDER_SMOKE'] = '1'
        failure = self.run_verifier()
        self.assertIn('exit status 19', failure.stderr)
        self.assertNotEqual(failure.returncode, 0)
        self.env['MISS_SEED'] = '1'
        self.assertNotEqual(self.run_verifier().returncode, 0)  # fallback /bin/false ran

    def test_rust_bundle_checks_current_sources_without_seed_or_rebuild(self):
        (self.root / '.github/.shared-config.yaml').write_text(
            'ref: fixture\nworkflows: [docker-ci, rust-release-image]\n')
        self.sync()
        self.seed_fixture(explicit_inputs=False, name='service', **{
            'ci-rust-bundle': True, 'ci-build-target': 'ci-runtime-tests',
            'ci-bazel-test-targets': ['//...'], 'ci-bazel-artifacts': True,
            'ci-revision-arg': 'SOURCE_REVISION', 'ci-seeded-smoke-target': 'ci-smoke',
        })
        revision = self.env.pop('GAT_DOCKER_SEED_REVISION')
        self.env.update(GAT_DOCKER_SEED_MODE='write', GAT_BAZEL_REMOTE_CACHE='true')
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.log.exists())
        self.env.update(GAT_DOCKER_SEED_MODE='read')
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([cmd[-1] for cmd in self.calls()], ['smoke'])
        graph = json.loads((self.root / 'calls.bakes').read_text())['target']
        self.assertEqual(set(graph), {'inputs', 'bundle', 'image', 'smoke'})
        self.assertEqual(graph['bundle']['args']['SOURCE_REVISION'], revision)
        self.assertEqual(graph['bundle']['args']['GAT_BAZEL_TEST_TARGETS'], '//...')
        self.assertEqual(graph['bundle']['contexts']['gat-rust-inputs'], 'target:inputs')
        self.assertEqual(graph['image']['contexts']['gat-rust-bundle'], 'target:bundle')
        self.assertEqual(graph['smoke']['contexts']['gat-image'], 'target:image')
        self.assertEqual([k for k in graph if 'secret' in graph[k]], ['bundle'])
        self.env['FAIL_BUILDER_SMOKE'] = '1'
        self.assertNotEqual(self.run_verifier().returncode, 0)
        self.assertEqual([cmd[-1] for cmd in self.calls()], ['smoke', 'smoke'])
        self.env.update(GAT_DOCKER_RELEASE_CANDIDATES=str(self.root / 'release'), RUNNER_ARCH='X64',
                        GAT_DOCKER_SEED_REVISION='0' * 40)
        self.assertIn('requires the checked-out revision', self.run_verifier().stderr)

    def test_rust_bundle_exports_verified_digest(self):
        (self.root / '.github/.shared-config.yaml').write_text(
            'ref: fixture\nworkflows: [docker-ci, rust-release-image]\n')
        self.sync()
        self.seed_fixture(explicit_inputs=False, name='service', **{
            'ci-rust-bundle': True, 'ci-build-target': 'ci-runtime-tests',
            'ci-bazel-test-targets': ['//...'], 'ci-bazel-artifacts': True,
            'ci-revision-arg': 'SOURCE_REVISION', 'ci-seeded-smoke-target': 'ci-smoke',
        })
        self.check_candidate_export(bundle=True)

    def test_release_candidate_exports_image_and_smoke_in_one_bake(self):
        self.seed_fixture(name='service', **{
            'publish-seed': True, 'ci-seeded-smoke-target': 'ci-smoke',
        })
        self.check_candidate_export(bundle=False)

    def check_candidate_export(self, *, bundle):
        with (self.bin / 'docker').open('a') as tool:
            tool.write("""
if sys.argv[-2:] == ['image', 'smoke']:
    from pathlib import Path
    metadata = Path(sys.argv[sys.argv.index('--metadata-file') + 1])
    metadata.write_text(json.dumps({'image': {'containerimage.digest': os.environ['IMAGE_DIGEST']}}))
    image = definition['target']['image']
    if image['output'][0].startswith('type=oci,'):
        (metadata.parent / 'image.tar').touch()
""")
        archive = self.root / 'candidates'
        digest = 'sha256:' + 'a' * 64
        self.env.update(GAT_DOCKER_RELEASE_CANDIDATES=str(archive), RUNNER_ARCH='X64',
                        GITHUB_SERVER_URL='https://github.com', GITHUB_REPOSITORY='example/service',
                        IMAGE_DIGEST=digest)
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        if bundle:
            bake, = self.calls()
        else:
            probe, bake = self.calls()
            self.assertEqual(probe[-1], 'seed')
        self.assertEqual(bake[-2:], ['image', 'smoke'])
        graph = json.loads((self.root / 'calls.bakes').read_text().splitlines()[-1])['target']
        self.assertEqual(graph['smoke']['contexts']['gat-image'], 'target:image')
        self.assertEqual(graph['image']['platforms'], ['linux/amd64'])
        self.assertEqual(list(archive.glob('*/image.tar'))[0].name, 'image.tar')
        proof = json.loads(next(archive.glob('*/proof.json')).read_text())
        self.assertEqual(proof, dict(revision=self.env['GAT_DOCKER_SEED_REVISION'],
                                     name='service', architecture='amd64', digest=digest))

        (self.root / 'calls.bakes').unlink()
        self.log.unlink()
        oras = self.bin / 'oras'
        oras.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$ORAS_CALLS"\n')
        oras.chmod(0o755)
        self.env.update(GAT_DOCKER_STAGING_REGISTRY='registry.example:5000',
                        GAT_DOCKER_RELEASE_CANDIDATES=str(self.root / 'receipts'),
                        GITHUB_RUN_ID='12', GITHUB_RUN_ATTEMPT='2', ORAS_CALLS=str(self.root / 'oras.calls'))
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        graph = json.loads((self.root / 'calls.bakes').read_text().splitlines()[-1])['target']
        revision = self.env['GAT_DOCKER_SEED_REVISION']
        self.assertEqual(graph['image']['output'], ['type=registry,oci-mediatypes=true'])
        self.assertEqual(graph['image']['tags'], [
            f'registry.example:5000/ci-staging/example/service/service:verified-{revision}-amd64',
        ])
        self.assertEqual(graph['smoke']['contexts']['gat-image'], 'target:image')
        receipt = self.root / 'receipts'
        self.assertEqual([path.name for path in receipt.glob('*/*')], ['proof.json'])
        self.assertEqual(json.loads(next(receipt.glob('*/proof.json')).read_text()), proof)
        ref = f'registry.example:5000/ci-staging/example/service/service:verified-{revision}-amd64'
        self.assertEqual((self.root / 'oras.calls').read_text().splitlines()[:2],
                         ['push', f'{ref}-receipt-12-2'])

    def test_release_candidate_promotion_defaults_on_and_honors_opt_out(self):
        helper = runpy.run_path(str(ROOT / 'actions/promote-docker-candidate/promote.py'))
        eligible = helper['verified_release_eligible']
        entry = {'name': 'service', 'publish-seed': True, 'ci-seeded-smoke-target': 'ci-smoke'}
        self.assertTrue(eligible(entry))
        self.assertFalse(eligible({**entry, 'publish-verified': False}))
        self.assertFalse(eligible({**entry, 'publish-seed': False}))
        self.assertFalse(eligible({**entry, 'ci-seeded-smoke-target': ''}))
        self.assertFalse(eligible({**entry, 'build_contexts': 'upstream=docker-image://example/base'}))

    def test_promoter_requires_a_successful_ci_push_at_the_exact_revision(self):
        helper = runpy.run_path(str(ROOT / 'actions/promote-docker-candidate/promote.py'))
        revision = 'a' * 40
        valid = dict(event='push', head_branch='main', head_sha=revision, status='completed',
                     conclusion='success', head_repository={'full_name': 'example/service'},
                     path='.github/workflows/ci-docker.yaml', id=9)
        invalid = [
            dict(valid, event='pull_request', id=1),
            dict(valid, head_sha='b' * 40, id=2),
            dict(valid, head_branch='topic', id=3),
            dict(valid, head_repository={'full_name': 'other/service'}, id=4),
            dict(valid, conclusion='failure', id=5),
            dict(valid, path='.github/workflows/other.yaml', id=6),
        ]
        with patch.dict(helper['find_archive'].__globals__, {
            'gh_json': lambda _: {'workflow_runs': invalid + [valid]},
        }), patch('subprocess.run') as run:
            run.return_value.returncode = 0
            self.assertTrue(helper['find_archive']('example/service', 'main', revision, str(self.root)))
            self.assertEqual(run.call_args.args[0][:4], ['gh', 'run', 'download', '9'])
            run.assert_called_once()

    def test_promoter_copies_the_verified_digest_only_for_a_requested_platform(self):
        helper = runpy.run_path(str(ROOT / 'actions/promote-docker-candidate/promote.py'))
        revision, digest = 'a' * 40, 'sha256:' + 'b' * 64
        archive = self.root / hashlib.sha256(b'service').hexdigest()
        archive.mkdir()
        (archive / 'image.tar').touch()
        (archive / 'proof.json').write_text(json.dumps(dict(
            revision=revision, name='service', architecture='amd64', digest=digest,
        )))
        entry = {'name': 'service'}
        promote = helper['publish_candidate']
        with patch('subprocess.run') as run, patch('subprocess.check_output') as inspect:
            inspect.return_value = json.dumps({'digest': digest})
            promote(entry, self.root, 'example', 'c' * 40, ['linux/amd64'])
            promote(entry, self.root, 'example', revision, ['linux/arm64'])
            run.assert_not_called()
            promote(entry, self.root, 'example', revision, ['linux/amd64'])
            self.assertEqual(run.call_args.args[0][-2], f'{archive / "image.tar"}@{digest}')
            self.assertEqual(entry['verified-digest'], digest)
            inspect.return_value = json.dumps({'digest': 'sha256:' + 'c' * 64})
            with self.assertRaisesRegex(ValueError, 'Registry digest differs'):
                promote({'name': 'service'}, self.root, 'example', revision, ['linux/amd64'])

    def test_promoter_reads_only_the_successful_ci_attempts_zot_receipt(self):
        helper = runpy.run_path(str(ROOT / 'actions/promote-docker-candidate/promote.py'))
        revision, digest = 'a' * 40, 'sha256:' + 'b' * 64
        proof = dict(revision=revision, name='service', architecture='amd64', digest=digest)
        run = dict(event='push', head_branch='main', head_sha=revision, status='completed',
                   conclusion='success', head_repository={'full_name': 'example/service'},
                   path='.github/workflows/ci-docker.yaml', id=9, run_attempt=2)
        entry = {'name': 'service'}
        source = 'registry.example:5000/ci-staging/example/service/service'

        manifest_status = 0

        def receive(command, **kwargs):
            if command[:2] == ['oras', 'manifest']:
                self.assertEqual(command, ['oras', 'manifest', 'fetch', '--descriptor', f'{source}@{digest}'])
                return subprocess.CompletedProcess(command, manifest_status)
            self.assertEqual(command[:3], ['oras', 'pull', f'{source}:verified-{revision}-amd64-receipt-9-2'])
            (Path(command[-1]) / 'proof.json').write_text(json.dumps(proof))
            return subprocess.CompletedProcess(command, 0)

        resolve = helper['find_staged_images']
        checks = {'gh_json': lambda _: {'workflow_runs': [dict(run, conclusion='failure', run_attempt=1), run]}}
        with patch.dict(resolve.__globals__, checks), patch('subprocess.run', side_effect=receive) as invoke:
            args = ('example/service', 'main', revision, [entry], ['linux/amd64'], 'registry.example:5000')
            self.assertTrue(resolve(*args))
            self.assertEqual(entry['verified-source'], f'{source}@{digest}')
            self.assertEqual(invoke.call_count, 2)

            manifest_status = 1
            missing = {'name': 'service'}
            log = StringIO()
            with redirect_stdout(log):
                self.assertFalse(resolve(*args[:3], [missing], *args[4:]))
            self.assertNotIn('verified-source', missing)
            self.assertIn('Could not read the verified image manifest', log.getvalue())
            self.assertIn(f'Expected images from ci-docker on main at {revision}', log.getvalue())
            self.assertIn('https://github.com/example/service/actions/runs/9', log.getvalue())
            self.assertIn('Re-run all jobs', log.getvalue())
            self.assertIn('rerun this build-docker-image workflow', log.getvalue())
            self.assertNotIn('registry.example:5000', log.getvalue())

            proof['revision'] = 'c' * 40
            invalid = {'name': 'service'}
            log = StringIO()
            with redirect_stdout(log):
                self.assertFalse(resolve(*args[:3], [invalid], *args[4:]))
            self.assertIn('Zot receipt does not match the release image service', log.getvalue())
            self.assertNotIn('registry.example:5000', log.getvalue())
            self.assertNotIn('verified-source', invalid)

    def test_required_zot_handoff_rejects_missing_registry_before_selecting_artifact(self):
        command = ['python3', str(ROOT / 'actions/promote-docker-candidate/promote.py'), 'eligible']
        output = self.root / 'output'
        entry = {'name': 'service', 'publish-seed': True, 'ci-seeded-smoke-target': 'ci-smoke'}
        env = dict(self.env, GITHUB_OUTPUT=str(output),
                   IMAGE_MATRIX=json.dumps({'include': [entry]}),
                   DOCKER_STAGING_REQUIRED='true', DOCKER_STAGING_REGISTRY='')
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('Zot staging is required', result.stdout)
        self.assertFalse(output.exists())
        subprocess.run(command, env=dict(env, DOCKER_STAGING_REQUIRED='false'), check=True)
        self.assertEqual(output.read_text(), 'value=true\n')

    def test_pr_seed_miss_reuses_only_a_compatible_first_parent(self):
        self.seed_fixture(**{'ci-revision-arg': 'SOURCE_REVISION'})
        parent = self.env['GAT_DOCKER_SEED_REVISION']

        def commit(path, contents):
            (self.root / path).write_text(contents)
            subprocess.run(['git', 'add', path], cwd=self.root, check=True)
            subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                            '-c', 'core.hooksPath=/dev/null', 'commit', '-qm', 'test: update tree'],
                           cwd=self.root, check=True)
            return subprocess.check_output(['git', 'rev-parse', 'HEAD'],
                                           cwd=self.root, text=True).strip()

        base = commit('seed-pending', 'BuildKit has not prepared this base yet.')
        revision = commit('app.rs', '// PR source')
        self.env.update(GITHUB_EVENT_NAME='pull_request', GAT_DOCKER_SEED_REVISION=base)

        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'Building from immutable base seed {parent}', result.stdout)
        self.assertEqual([call[-1] for call in self.calls()[:3]], ['seed', 'seed', 'image'])
        bakes = [json.loads(line)['target'] for line in
                 (self.root / 'calls.bakes').read_text().splitlines()]
        self.assertTrue(all('secret' not in bake['seed'] for bake in bakes))
        self.assertEqual(bakes[-1]['image']['context'], str(self.root))
        self.assertEqual(bakes[-1]['image']['args']['SOURCE_REVISION'], revision)

        self.log.unlink()
        commit('Cargo.lock', 'incompatible dependency change')
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('seed inputs differ', result.stdout)
        self.assertEqual(self.calls()[0][:2], ['buildx', 'build'])

    def test_seed_miss_fails_the_zot_release_handoff(self):
        self.seed_fixture(name='service', **{'publish-seed': True, 'ci-seeded-smoke-target': 'ci-smoke'})
        self.env.update(MISS_SEED='1', GAT_DOCKER_STAGING_REGISTRY='registry.example:5000',
                        GAT_DOCKER_RELEASE_CANDIDATES=str(self.root / 'receipts'))
        result = self.run_verifier()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Could not stage the verified release image service in Zot', result.stderr)
        self.assertFalse(any(call[:2] == ['buildx', 'build'] for call in self.calls()))

    def test_seed_miss_falls_back_to_the_regular_image(self):
        self.seed_fixture()
        self.env['MISS_SEED'] = '1'
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        probe, build, cleanup = self.calls()
        self.assertEqual(probe[-1], 'seed')
        self.assertEqual(build[:2], ['buildx', 'build'])
        self.assertEqual(cleanup[:2], ['image', 'rm'])

    def test_release_seed_publishes_the_current_revision_and_falls_back_on_miss(self):
        self.seed_fixture(name='service', **{
            'publish-seed': True, 'ci-revision-arg': 'APP_REVISION',
        })
        subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                        '-c', 'core.hooksPath=/dev/null', 'commit', '--allow-empty', '-qm', 'release'],
                       cwd=self.root, check=True)
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'],
                                           cwd=self.root, text=True).strip()
        subprocess.run(['git', 'update-ref', 'refs/remotes/origin/main', revision],
                       cwd=self.root, check=True)
        digest = 'sha256:' + 'a' * 64
        with (self.bin / 'docker').open('a') as tool:
            tool.write("""
if sys.argv[-1] == 'image':
    from pathlib import Path
    metadata = Path(sys.argv[sys.argv.index('--metadata-file') + 1])
    metadata.write_text(json.dumps({'image': {'containerimage.digest': os.environ['IMAGE_DIGEST']}}))
""")
        output = self.root / 'outputs'
        self.env.update(
            RUNNER_ARCH='X64', PUBLISH_AMD64='true', PUBLISH_ARM64='false',
            PUBLISH_BUILD_ARGS='', PUBLISH_SECRETS='ghcr_token=fixture', PUBLISH_TOKEN='fixture',
            PUBLISH_IMAGE='example/service', PUBLISH_DOCKERFILE='Dockerfile',
            PUBLISH_CONTEXT='.', PUBLISH_CONTEXTS='', PUBLISH_DIRTY='false',
            PUBLISH_SOURCE_SHA=revision, PUBLISH_DEFAULT_BRANCH='main',
            PUBLISH_BUILDER='managed', PUBLISH_LABELS='{"labels":{}}',
            REGISTRY_IMAGE='ghcr.io/example/service', IMAGE_DIGEST=digest, GITHUB_OUTPUT=str(output),
            GAT_BAZEL_REMOTE_CACHE='true',
        )
        command = ['python3', str(ROOT / 'actions/publish-docker-seed/publish.py')]
        result = subprocess.run(command, cwd=self.root, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'digest={digest}', output.read_text())
        self.assertEqual([command[-1] for command in self.calls()], ['seed', 'image'])
        probe, image = self.calls()
        cache_sources = ['/etc/bazel-cache/remote.bazelrc', '/etc/bazel-cache/ca.crt']
        for source in cache_sources:
            self.assertNotIn(f'fs.read={source}', probe)
            self.assertIn(f'fs.read={source}', image)
        graph = json.loads((self.root / 'calls.bakes').read_text().splitlines()[-1])['target']
        self.assertNotIn('secret', graph['seed'])
        self.assertEqual(graph['image']['contexts']['gat-seed'], 'target:seed')
        self.assertEqual(graph['image']['args']['APP_REVISION'], revision)
        self.assertEqual(graph['image']['args']['SOURCE_REVISION'], revision)
        self.assertIn('id=ghcr_token,env=PUBLISH_TOKEN', graph['image']['secret'])
        self.assertIn(f'id=gat_bazel_cache_rc,src={cache_sources[0]}', graph['image']['secret'])
        self.assertIn(f'id=gat_bazel_cache_ca,src={cache_sources[1]}', graph['image']['secret'])
        self.assertIn('push-by-digest=true', graph['image']['output'][0])

        (self.root / 'calls.bakes').unlink()
        result = subprocess.run(command, cwd=self.root, env={**self.env, 'GAT_BAZEL_REMOTE_CACHE': 'false'},
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        graph = json.loads((self.root / 'calls.bakes').read_text().splitlines()[-1])['target']
        self.assertFalse(any('gat_bazel_cache_' in secret for secret in graph['image']['secret']))

        output.unlink()
        self.log.unlink()
        result = subprocess.run(command, cwd=self.root, env={**self.env, 'MISS_SEED': '1'},
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([command[-1] for command in self.calls()], ['seed'])
        self.assertFalse(output.exists())

    def test_failed_build_stops_before_smoke_and_cleans_up(self):
        self.catalog([{'smoke-test': ['./missing-smoke']}])
        self.env['FAIL_BUILD'] = '1'
        result = self.run_verifier()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('exit status 17', result.stderr)
        build, cleanup = self.calls()
        self.assertEqual(cleanup, ['image', 'rm', build[2]])

    def test_failed_smoke_fails_check_and_cleans_up(self):
        self.catalog([{'smoke-test': ['/bin/sh', '-c', 'exit 23']}])
        result = self.run_verifier()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('exit status 23', result.stderr)
        build, cleanup = self.calls()
        self.assertEqual(cleanup, ['image', 'rm', build[2]])

    def test_invalid_later_entry_fails_before_any_build(self):
        self.catalog([{}, {'smoke-test': 'echo not-an-argv'}])
        result = self.run_verifier()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('smoke-test must be a nonempty argv array', result.stderr)
        self.assertFalse(self.log.exists())


if __name__ == '__main__':
    unittest.main()
