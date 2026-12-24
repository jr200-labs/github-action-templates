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

    def test_prebuilt_runner_starts_priority_targets_and_keeps_all_coverage(self):
        runner = ROOT / 'consumers/files/.shared/run-rust-tests.py'
        events = []
        for name, priority in [('normal_a', False), ('normal_b', False),
                               ('slow_a', True), ('slow_b', True)]:
            label = f'//:{name}'
            runfiles = self.root / 'bazel-bin' / f'{name}.runfiles/_main'
            runfiles.mkdir(parents=True)
            exe = runfiles / name
            threads = 2 if name == 'slow_a' else 1
            exe.write_text(f'#!/bin/sh\ntest "$RUST_TEST_THREADS" = {threads} || exit 1\nsleep 0.1\n')
            exe.chmod(0o755)
            (runfiles.parent.parent / name).symlink_to(exe)
            tags = ['gat-test-priority'] if priority else []
            if threads == 2:
                tags.append('gat-test-threads-2')
            events.append({'id': {'targetConfigured': {'label': label}},
                           'configured': {'targetKind': 'rust_test rule', 'testSize': 'SMALL',
                                          'tag': tags}})
        events.append({'finished': {'overallSuccess': True}})
        fixture = self.root / 'events.jsonl'
        fixture.write_text('\n'.join(map(json.dumps, events)))
        result = subprocess.run(['python3', str(runner), str(fixture)],
                                cwd=self.root, capture_output=True, text=True, check=True)
        starts = [line for line in result.stdout.splitlines() if line.startswith('START ')]
        self.assertEqual(set(starts[:2]), {'START //:slow_a', 'START //:slow_b'})
        self.assertEqual(set(starts[2:]), {'START //:normal_a', 'START //:normal_b'})
        for name in ('slow_a', 'slow_b', 'normal_a', 'normal_b'):
            self.assertRegex(result.stdout, rf'PASS //:{name} \(\d+\.\d+s\)')
        self.assertIn('4/4 Rust test targets passed', result.stdout)

    def test_rust_graph(self):
        (self.root / '.github/.shared-config.yaml').write_text(
            'ref: fixture\nworkflows: [rust, docker-ci, rust-release-image]\n')
        catalog = self.root / '.github/images.yaml'
        data = {'rust': {'unit-targets': ['//:suite'], 'integration-targets': ['integration']},
                'images': [{'name': name, 'ci-smoke-target': 'smoke', 'ci-build-target': name}
                           for name in ('worker', 'app')]}
        catalog.write_text(json.dumps(data))
        self.sync()
        self.sync('--check')
        self.assertFalse((self.root / '.github/workflows/ci-rust.yaml').exists())
        caller = (self.root / '.github/workflows/ci-docker.yaml').read_text()
        self.assertIn('rust-format: true', caller)
        self.assertIn('push:', caller)
        subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'user.name=Test', '-c', 'user.email=test@example.org',
                        'commit', '--allow-empty', '-qm', 'test: fixture'], cwd=self.root, check=True)
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=self.root, text=True).strip()
        (self.bin / 'docker').write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
with open('calls', 'a') as f:
    print(json.dumps(sys.argv[1:]), file=f)
Path('graph').write_text(sys.stdin.read())
if '--metadata-file' in sys.argv:
    Path(sys.argv[sys.argv.index('--metadata-file')+1]).write_text(json.dumps({
        k: {'containerimage.digest': 'sha256:' + 'a'*64} for k in ['image0','image1']}))
sys.exit(int(os.getenv('FAIL', '0')))
""")
        self.env.update(GAT_BAZEL_REMOTE_CACHE='true')
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.calls()[0][-3:], ['unit', 'smoke0', 'smoke1'])
        graph = json.loads((self.root / 'graph').read_text())['target']
        self.assertEqual([key for key in graph if 'secret' in graph[key]], ['compile'])
        self.assertNotIn('SOURCE_REVISION', graph['compile']['args'])
        self.assertEqual(graph['image0']['args']['SOURCE_REVISION'], revision)
        self.assertEqual(graph['unit']['no-cache-filter'], ['unit'])
        for key in ['bundle', 'unit']:
            self.assertEqual(graph[key]['contexts']['gat-compiled'], 'target:compile')
        for key in ['image0', 'image1']:
            self.assertEqual(graph[key]['contexts']['gat-rust-bundle'], 'target:bundle')
            self.assertEqual(graph[key]['no-cache-filter'], ['integration'])
        (self.root / 'Dockerfile').write_text(
            'ARG GAT_RUST_BUILDER=rust:1.100.1-slim-bookworm\n'
            'FROM ${GAT_RUST_BUILDER} AS ci-rust-inputs-prebuilt\n')
        self.env['GITHUB_ACTIONS'] = 'true'
        missing = self.run_verifier()
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn('requires the published release digest', missing.stderr)
        image = 'registry.example:5001/jr200-labs/gat-rust-builder@sha256:' + 'b'*64
        self.env['GAT_RUST_BUILDER_IMAGE'] = image
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        inputs = json.loads((self.root / 'graph').read_text())['target']['inputs']
        self.assertEqual(inputs['target'], 'ci-rust-inputs-prebuilt')
        self.assertEqual(inputs['args'], {'GAT_RUST_BUILDER': image})
        (self.root / 'calls').unlink()
        # Preserve the existing release assertions against the first graph.
        self.assertEqual(self.run_verifier().returncode, 0)
        self.env.update(GAT_DOCKER_RELEASE_CANDIDATES=str(self.root / 'release'), RUNNER_ARCH='X64',
                        GITHUB_SHA='0'*40, GITHUB_REPOSITORY='org/app', GITHUB_RUN_ID='7',
                        GITHUB_RUN_ATTEMPT='1', GITHUB_SERVER_URL='https://github.com',
                        GAT_DOCKER_STAGING_REGISTRY='zot.example')
        self.assertNotEqual(self.run_verifier().returncode, 0)
        self.assertEqual(len(self.calls()), 1)
        self.env.update(GITHUB_SHA=revision, FAIL='9')
        self.assertNotEqual(self.run_verifier().returncode, 0)
        self.assertFalse(list(self.root.rglob('proof.json')))
        self.env.pop('FAIL')
        oras = self.bin / 'oras'
        oras.write_text('#!/bin/sh\ntest "$1" = push && test -f proof.json\n')
        oras.chmod(0o755)
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        proofs = [json.loads(path.read_text()) for path in self.root.rglob('proof.json')]
        self.assertEqual({p['name'] for p in proofs}, {'worker', 'app'})
        self.assertTrue(all(p['digest'] == 'sha256:' + 'a'*64 for p in proofs))
        self.env.pop('GAT_DOCKER_STAGING_REGISTRY')
        self.env.update(GAT_HOSTED_ARTIFACT='true')
        oras.write_text('#!/bin/sh\nexit 1\n')
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        hosted = json.loads((self.root / 'graph').read_text())['target']
        self.assertEqual(hosted['image0']['contexts'], {'gat-rust-bundle': 'target:bundle'})
        self.assertNotIn('tags', hosted['image0'])
        self.assertTrue(hosted['image0']['output'][0].startswith('type=oci,tar=false,dest='))
        data['images'][0]['publish-seed'] = True
        catalog.write_text(json.dumps(data))
        self.assertNotEqual(self.run_verifier().returncode, 0)
        self.assertEqual(len(self.calls()), 4)

    def test_bazel_build_helper_tests_and_exports_in_one_invocation(self):
        (self.root / '.bazel-release').write_text('//:service service service\n')
        (self.root / '.bazel-ci-artifacts').write_text('//:runtime_suite runtime_test runtime-test\n')
        tool = self.bin / 'bazel'
        tool.write_text(
            '#!/bin/bash\n'
            'printf "%s\\n" "$@" >> "$CALLS"\n'
            'if [[ "${FAIL_TEST:-}" ]]; then exit 3; fi\n'
            'for arg in "$@"; do\n'
            '  if [[ "$arg" == --profile=* ]]; then gzip -c "$TIMING_FIXTURE" > "${arg#*=}"; fi\n'
            'done\n'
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
        fixture = self.root / 'timings.json'
        fixture.write_text(json.dumps({'traceEvents': [
            {'cat': 'build phase marker', 'name': 'Initialize command', 'ph': 'i', 'ts': 0},
            {'cat': 'build phase marker', 'name': 'Execute', 'ph': 'i', 'ts': 2_000_000},
            {'cat': 'build phase marker', 'name': 'Complete build', 'ph': 'i', 'ts': 10_000_000},
            {'cat': 'action processing', 'name': 'Compiling Rust rlib service (10 files)',
             'ph': 'X', 'dur': 7_000_000, 'args': {'mnemonic': 'Rustc', 'command': 'private path'}},
        ]}))
        env['TIMING_FIXTURE'] = str(fixture)
        built = subprocess.run([*command, 'out'], cwd=self.root, env=env, check=True,
                               capture_output=True, text=True)
        self.assertIn('Bazel timing: command 10.00s', built.stdout)
        self.assertIn('Bazel timing: before execution 2.00s', built.stdout)
        self.assertIn('Bazel timing: Rustc service 7.00s', built.stdout)
        self.assertNotIn('private path', built.stdout)
        argv = self.log.read_text().splitlines()
        profile, = [arg for arg in argv if arg.startswith('--profile=')]
        self.assertFalse(Path(profile.split('=', 1)[1]).exists())
        self.assertEqual([arg for arg in argv if arg != profile], [
            '--batch', 'build', '--compilation_mode=opt', '--lockfile_mode=error',
            '--disk_cache=/var/cache/gat-bazel',
            '--aspects=@rules_rust//rust:defs.bzl%rust_clippy_aspect',
            '--output_groups=+clippy_checks', '--@rules_rust//rust/settings:clippy_flag=-Dwarnings',
            '--build_event_json_file=/tmp/rust-events.json', '--nobuild_event_json_file_path_conversion',
            '--experimental_build_event_upload_strategy=local', '--', '//:service', '//:runtime_suite', '//:service_test',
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
                   RUNNER_TEMP=str(self.root),
                   BAZEL_CACHE_AUTHORIZATION='Basic dGVzdA==')
        for event in ['push', 'workflow_dispatch']:
            with self.subTest(event=event):
                result = subprocess.run(['bash', '-c', wrapper], cwd=self.root,
                                        env={**env, 'GITHUB_EVENT_NAME': event},
                                        text=True, capture_output=True, check=True)
                output = json.loads(result.stdout)
                self.assertIn('remote read/write for protected default-branch build', result.stderr)
                self.assertNotIn(env['BAZEL_CACHE_AUTHORIZATION'], result.stderr)
                self.assertFalse(output['authorization_exported'])
                self.assertEqual(output['mode'], 0o600)
                self.assertIn('build --remote_cache_header="Authorization=Basic dGVzdA=="', output['config'])
                self.assertTrue(output['config'].endswith('build --remote_upload_local_results=true\n'))
                self.assertFalse(Path(output['path']).exists())

        for overrides in [{'GITHUB_EVENT_NAME': 'pull_request'},
                          {'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_REF': 'refs/heads/feature'},
                          {'GITHUB_REF': 'refs/heads/Main'},
                          {'GAT_BAZEL_REMOTE_CACHE': 'false'},
                          {'BAZEL_CACHE_AUTHORIZATION': ''},
                          {'GAT_BAZEL_CACHE_WRITE_POLICY': 'false'}]:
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

    def test_rust_release_group_installs_helpers_and_exports_declared_binaries(self):
        (self.root / '.github/.shared-config.yaml').write_text(
            'ref: fixture\nworkflows: [docker-ci, rust-release-image]\n')
        self.sync()
        self.sync('--check')
        for name in ['install-ci-bazel.sh', 'build-bazel-release.sh', 'Dockerfile.rust', 'run-rust-tests.py',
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
            '//:app', '//tools:probe',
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

    def test_image_capacity(self):
        import sys
        with patch.object(sys, "path", [str(self.root / ".shared"), *sys.path]):
            workers = runpy.run_path(str(self.root / ".shared/check-docker-images.py"))["image_workers"]
        with patch("os.sched_getaffinity", return_value=set(range(8)), create=True):
            for quota, memory, expected in [("max 100", "max", 2), ("200 100", "max", 1),
                                            ("max 100", str(2**30), 1)]:
                with patch.object(Path, "read_text", side_effect=["MemAvailable: 16000000 kB", quota, memory, "0"]):
                    self.assertEqual(workers(), expected)
            with patch.object(Path, "read_text", side_effect=OSError):
                self.assertEqual(workers(), 1)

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

    def test_builder_publisher_reuses_unchanged_inputs_and_builds_on_miss(self):
        script = ROOT / 'scripts/publish-gat-rust-builder.sh'
        paths = ('builders/rust/Dockerfile',
                 'consumers/files/.shared/install-ci-bazel.sh',
                 'consumers/files/.shared/rust-toolchain.MODULE.bazel')
        for path in paths:
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(path)
        docker = self.bin / 'docker'
        docker.write_text("""#!/usr/bin/env python3
import os, sys, json
from pathlib import Path
args = sys.argv[2:]
digest = 'sha256:' + 'a'*64
with open('calls', 'a') as calls:
    print(json.dumps(args), file=calls)
if args[:2] == ['imagetools', 'inspect']:
    if ':inputs-' in args[-1] and os.environ.get('LOOKUP') == 'missing':
        print('ERROR: ' + args[-1] + ': not found', file=sys.stderr)
        sys.exit(1)
    if ':inputs-' in args[-1] and os.environ.get('LOOKUP') == 'forbidden':
        print('ERROR: 403 Forbidden', file=sys.stderr)
        sys.exit(1)
    print(digest)
elif args[:1] == ['build']:
    Path(args[args.index('--metadata-file')+1]).write_text(
        json.dumps({'containerimage.digest': digest}))
else:
    sys.exit(2)
""")
        docker.chmod(0o755)
        env = dict(self.env, GIT_AUTHOR_NAME='Test', GIT_AUTHOR_EMAIL='test@example.org',
                   GIT_COMMITTER_NAME='Test', GIT_COMMITTER_EMAIL='test@example.org')
        def commit(message):
            subprocess.run(['git', 'add', '-f', '--', *paths], cwd=self.root, env=env, check=True)
            subprocess.run(['git', 'add', '.'], cwd=self.root, env=env, check=True)
            tree = subprocess.check_output(['git', 'write-tree'], cwd=self.root, env=env, text=True).strip()
            return subprocess.check_output(['git', 'commit-tree', tree, '-m', message],
                                           cwd=self.root, env=env, text=True).strip()
        first = commit('initial inputs')
        (self.root / 'docs.md').write_text('Unrelated revision')
        second = commit('documentation-only change')
        receipt = self.root / 'rust-builder.json'
        def publish(revision, tag, lookup='hit'):
            (self.root / 'calls').unlink(missing_ok=True)
            return subprocess.run(['bash', str(script), revision, tag, str(receipt)],
                                  cwd=self.root, env=dict(env, LOOKUP=lookup), capture_output=True, text=True)
        result = publish(first, 'shared-v9.0.1')
        self.assertEqual(result.returncode, 0, result.stderr)
        old = json.loads(receipt.read_text())
        self.assertFalse(any(c[0] == 'build' for c in self.calls()))
        result = publish(second, 'shared-v9.0.2')
        self.assertEqual(result.returncode, 0, result.stderr)
        current = json.loads(receipt.read_text())
        self.assertEqual(current['inputs'], old['inputs'])
        self.assertEqual(current['image'], old['image'])
        self.assertEqual(current['commit'], second)
        self.assertFalse(any(c[0] == 'build' for c in self.calls()))

        (self.root / paths[0]).write_text('New builder input')
        third = commit('builder input change')
        result = publish(third, 'shared-v9.0.3', 'missing')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(json.loads(receipt.read_text())['inputs'], old['inputs'])
        self.assertEqual(sum(c[0] == 'build' for c in self.calls()), 1)
        result = publish(third, 'shared-v9.0.3', 'forbidden')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(c[0] == 'build' for c in self.calls()))

    def test_builder_resolver_reads_digest_from_immutable_release_asset(self):
        script = ROOT / 'actions/resolve-rust-builder/resolve.sh'
        self.root.joinpath('Dockerfile').write_text('FROM ${GAT_RUST_BUILDER} AS ci-rust-inputs-prebuilt\n')
        workflows = self.root / '.github/workflows'
        workflows.mkdir(exist_ok=True)
        workflows.joinpath('ci-docker.yaml').write_text('jobs: {ci: {uses: owner/repo@shared-v9.0.1}}\n')
        self.root.joinpath('.github/.shared-config.yaml').write_text('ref: org-channel-1\ncaller-ref: shared-v9.0.1\n')
        digest = 'sha256:' + 'e'*64
        commit = 'a'*40
        curl = self.bin / 'curl'
        curl.write_text("""#!/bin/bash
set -eu
case "$*" in
  *api.github.com*) printf '%s\n' "$RELEASE" ;;
  *github.com*rust-builder.json) printf '%s\n' "$RECEIPT" ;;
  *) exit 2 ;;
esac
""")
        git = self.bin / 'git'
        git.write_text('#!/bin/bash\nprintf "%s\trefs/tags/shared-v9.0.1^{}\n" "$COMMIT"\n')
        curl.chmod(0o755)
        git.chmod(0o755)
        release = {'tag_name': 'shared-v9.0.1', 'immutable': True, 'draft': False, 'prerelease': False,
                   'author': {'id': 273732104}, 'assets': [{'name': 'rust-builder.json', 'state': 'uploaded'}]}
        receipt = {'tag': 'shared-v9.0.1', 'commit': commit, 'platform': 'linux/amd64',
                   'image': f'ghcr.io/jr200-labs/gat-rust-builder@{digest}'}
        output = self.root / 'output'
        env = dict(self.env, RUNNER_ARCH='X64', COMMIT=commit, GITHUB_OUTPUT=str(output),
                   GAT_RUST_BUILDER_REGISTRY='registry.example:5001')
        for valid, record, asset in ((True, release, receipt),
                                     (False, {**release, 'immutable': False}, receipt),
                                     (False, release, {**receipt, 'commit': 'b'*40}),
                                     (False, release, {**receipt, 'image': f'ghcr.io/other/image@{digest}'})):
            output.unlink(missing_ok=True)
            result = subprocess.run(['bash', str(script)], cwd=self.root,
                                    env=dict(env, RELEASE=json.dumps(record), RECEIPT=json.dumps(asset)),
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode == 0, valid, result.stdout + result.stderr)
            if valid:
                self.assertEqual(output.read_text(), f'image=registry.example:5001/jr200-labs/gat-rust-builder@{digest}\n')
            else:
                self.assertFalse(output.exists())

        config = self.root / '.github/.shared-config.yaml'
        config.write_text(config.read_text() + 'docker-use-channel: true\n')
        for ci, publisher, ok in [('org-channel-1', 'org-channel-1', True),
                                  ('org-channel-2', 'org-channel-1', False),
                                  ('org-channel-1', 'shared-v9.0.1', False)]:
            with self.subTest(ci=ci, publisher=publisher):
                output.unlink(missing_ok=True)
                for file, job, ref in [('ci-docker', 'ci', ci), ('build-docker-image', 'main', publisher)]:
                    (workflows / f'{file}.yaml').write_text(f'jobs:\n  {job}:\n    uses: owner/repo@{ref}\n')
                result = subprocess.run(['bash', str(script)], cwd=self.root, capture_output=True, text=True,
                                        env=dict(env, RELEASE=json.dumps(release), RECEIPT=json.dumps(receipt)))
                self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
                self.assertEqual(output.exists(), ok)
                if ok:
                    self.assertIn(digest, output.read_text())

    def test_zot_upgrade_requires_verified_release_tag_and_commit(self):
        action = ROOT / 'actions/ci-docker-verify'
        steps = json.loads(subprocess.check_output(['yq', '-o=json', str(action / 'action.yml')]))['runs']['steps']
        self.assertIn('check-zot-trust.sh', steps[0]['run'])
        self.assertIn('github.event.pull_request.head.repo.full_name == github.repository', steps[0]['if'])
        self.assertIn("github.event_name == 'pull_request'", steps[0]['if'])
        caller = self.root / '.github/workflows/ci-docker.yaml'
        caller.parent.mkdir(exist_ok=True)
        caller.write_text('jobs: {ci: {uses: org/reusable@shared-v1.2.3}}\n')
        summary = self.root / 'summary'
        env = dict(self.env, GITHUB_STEP_SUMMARY=str(summary), BASE_SHA='',
                   GIT_AUTHOR_NAME='Bot', GIT_AUTHOR_EMAIL='bot@example.org',
                   GIT_COMMITTER_NAME='Bot', GIT_COMMITTER_EMAIL='bot@example.org')
        def git(*args):
            return subprocess.check_output(['git', *args], cwd=self.root, env=env, text=True).strip()
        git('add', '.github')
        git('update-ref', 'HEAD', git('commit-tree', git('write-tree'), '-m', 'test: prepare release fixture'))
        git('tag', '-a', 'shared-v1.2.3', '-m', 'release')
        obj, commit = git('rev-parse', 'shared-v1.2.3'), git('rev-parse', 'HEAD')
        probe = (action / 'check-zot-trust.sh').read_text().replace(
            'https://github.com/jr200-labs/github-action-templates.git', '.')
        curl = self.bin / 'curl'
        curl.write_text('#!/bin/bash\nset -eu\n'
                        '[[ "$*" == *"/gat/releases/shared-v1.2.3"* ]]\n'
                        '[[ "$CODE" == 200 ]] || exit 22\n'
                        'echo "$RESPONSE"\n')
        curl.chmod(0o755)
        identity = {'tag': 'shared-v1.2.3', 'tag_object': obj, 'commit': commit}
        for code, response, ok in [(200, identity, True), (200, {}, False),
                                   (200, {**identity, 'commit': obj}, False),
                                   (200, {**identity, 'tag': 'shared-v9.9.9'}, False),
                                   (404, identity, False), (503, identity, False)]:
            with self.subTest(code=code, response=response):
                result = subprocess.run(['bash', '-c', probe], cwd=self.root,
                                        env=dict(env, CODE=str(code), RESPONSE=json.dumps(response)),
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, ok, result.stderr)
        self.assertIn('shared-v1.2.3', summary.read_text())
        publisher = caller.with_name('build-docker-image.yaml')
        publisher.write_text('jobs: {main: {uses: org/publish@shared-v1.2.4}}\n')
        result = subprocess.run(['bash', '-c', probe], cwd=self.root, env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('pins differ', result.stdout)
        publisher.unlink()
        # Unrelated PRs should not need network access to either service.
        subprocess.run(['bash', '-c', probe], cwd=self.root, env=dict(env, BASE_SHA=commit), check=True)

    def test_managed_builder_selection(self):
        action = ROOT / 'actions/ci-docker-builder/action.yml'
        definition = json.loads(subprocess.check_output(['yq', '-o=json', str(action)]))
        select, setup, confirm = definition['runs']['steps']
        self.assertNotIn('if', select)
        self.assertFalse(setup.get('continue-on-error'))
        self.assertEqual(setup['with']['driver'], 'remote')
        self.assertEqual(setup['if'], "steps.managed-config.outputs.endpoint != ''")
        self.assertEqual(confirm['if'], setup['if'])
        catalog = self.root / '.github/images.yaml'
        catalog.write_text('ci-managed-buildkit: true\n')
        summary, output = self.root / 'summary', self.root / 'output'
        for name in ('ca.crt', 'tls.crt', 'tls.key'):
            (self.root / name).write_text('fixture')
        env = dict(self.env, GITHUB_REPOSITORY='org/app', DEFAULT_BRANCH_REF='refs/heads/main',
                   GITHUB_STEP_SUMMARY=str(summary), GITHUB_OUTPUT=str(output),
                   BUILDKIT_TLS_DIR=str(self.root), BUILDKIT_SERVER_NAME='builder',
                   BUILDKIT_ENDPOINT='tcp://builder:1234')
        subprocess.run(['bash', '-c', select['run']], cwd=self.root, check=True,
                       env=dict(env, GAT_RUNNER_ENVIRONMENT='github-hosted', GITHUB_EVENT_NAME='push',
                                GITHUB_REF='refs/heads/main'))
        self.assertFalse(output.exists())
        self.assertIn('per-job (GitHub-hosted runner)', summary.read_text())
        summary.unlink()

        def choose(event='workflow_dispatch', ref='refs/heads/topic', head='', **overrides):
            output.write_text('')
            summary.write_text('')
            return subprocess.run(['bash', '-c', select['run']], cwd=self.root,
                                  env=dict(env, GITHUB_EVENT_NAME=event, GITHUB_REF=ref,
                                           PR_HEAD_REPO=head, **overrides), capture_output=True, text=True)

        for event, ref, head, managed in [
            ('pull_request', 'refs/pull/1/merge', 'org/app', True),
            ('pull_request', 'refs/pull/1/merge', 'fork/app', False),
            ('pull_request_target', 'refs/heads/main', 'org/app', False),
            ('push', 'refs/heads/main', '', True),
            ('push', 'refs/heads/Main', '', False),
            ('workflow_dispatch', 'refs/heads/topic/one', '', True),
            ('workflow_dispatch', 'refs/heads/main', '', True),
            ('workflow_dispatch', 'refs/tags/main', '', False),
            ('workflow_dispatch', 'refs/pull/1/head', '', False),
        ]:
            with self.subTest(event=event, ref=ref, head=head):
                result = choose(event, ref, head)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('managed remote' if managed else 'per-job', summary.read_text())
                if managed:
                    self.assertIn('endpoint=tcp://builder:1234', output.read_text())
                else:
                    self.assertEqual(output.read_text(), '')

        self.assertNotEqual(choose(BUILDKIT_ENDPOINT='').returncode, 0)
        (self.root / 'tls.key').unlink()
        self.assertNotEqual(choose().returncode, 0)
        self.assertEqual(choose('pull_request', head='fork/app').returncode, 0)
        for contents in ('ci-managed-buildkit: false', 'images: []', None):
            if contents:
                catalog.write_text(contents)
            else:
                catalog.unlink()
            self.assertEqual(choose().returncode, 0)
            self.assertEqual(output.read_text(), '')
        for builder in ('', 'remote-builder'):
            result = subprocess.run(['bash', '-c', confirm['run']], env=dict(env, BUILDER=builder),
                                    capture_output=True)
            self.assertEqual(result.returncode == 0, bool(builder))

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
                jobs = definition['jobs']
                self.assertNotIn('rust-format', jobs)
                self.assertEqual(jobs['image']['steps'][0]['with'].get('ref'),
                                 '${{ github.event.pull_request.head.sha || github.sha }}' if ghcr_read else None)
                self.assertNotIn('needs', jobs['image'])
                writer = definition['jobs']['image-cache-writer']
                self.assertEqual(writer['environment']['name'], 'bazel-cache-writer')
                self.assertIn("github.ref == format('refs/heads/{0}', github.event.repository.default_branch)",
                              writer['if'])
                verify = next(step for step in writer['steps']
                              if '/actions/ci-docker-verify@' in step.get('uses', ''))
                connect = next(step for step in writer['steps'] if step.get('id') == 'managed')
                self.assertFalse(connect.get('continue-on-error'))
                self.assertEqual(verify['with']['managed-builder'], '${{ steps.managed.outputs.builder }}')
                self.assertEqual(verify['with']['rust-format'], '${{ inputs.rust-format }}')
                self.assertNotIn('check-rust-format', verify['with'])
                action = workflow(ROOT / 'actions/ci-docker-verify/action.yml')
                self.assertEqual(action['inputs']['check-rust-format']['default'], 'true')
                self.assertIn("github.job == 'image-cache-writer'",
                              verify['with']['bazel-cache-authorization'])
                self.assertIn("github.job == 'image-cache-writer'", verify['with']['staging-password'])
                self.assertIn("inputs.rust-format", writer['if'])
                self.assertEqual(workflow(caller)['permissions']['id-token'], 'write')
                self.assertEqual(workflow(caller)['permissions']['actions'], 'read')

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

    def test_hosted_profile_isolates_staging_and_protected_writer(self):
        def workflow(path):
            return json.loads(subprocess.check_output(['yq', '-o=json', str(ROOT / path)]))

        gate = "vars.RUNNER_PROFILE != 'github-hosted' && "
        caller = workflow('consumers/workflows/build-docker-image.yaml')
        publish = caller['jobs']['main']
        for key in ('staging-registry', 'staging-oidc'):
            self.assertTrue(publish['with'][key].startswith('${{ ' + gate))
        self.assertTrue(publish['secrets']['staging_read_password'].startswith('${{ ' + gate))
        for name in ('ci_docker.yaml', 'ci_docker_ghcr.yaml'):
            jobs = workflow('.github/workflows/' + name)['jobs']
            writer = ' '.join(jobs['image-cache-writer']['if'].split())
            self.assertTrue(writer.startswith(gate))
            self.assertEqual(' '.join(jobs['image']['if'].split()), '!(' + writer + ')')
            verify = next(s for s in jobs['image']['steps'] if 'ci-docker-verify' in s.get('uses', ''))
            for key in ('DOCKER_STAGING_REGISTRY', 'DOCKER_STAGING_OIDC'):
                self.assertTrue(verify['env'][key].startswith('${{ ' + gate))

    def test_cache_policy_variables_are_resolved_by_workflows(self):
        def yaml(path):
            return json.loads(subprocess.check_output(['yq', '-o=json', str(ROOT / path)], text=True))

        for name in ('ci-docker-verify', 'docker-bazel-cache'):
            self.assertNotIn('${{ vars.', (ROOT / 'actions' / name / 'action.yml').read_text())
        for filename in ('ci_docker.yaml', 'ci_docker_ghcr.yaml'):
            steps = yaml(f'.github/workflows/{filename}')['jobs']['image']['steps']
            verify = next(step for step in steps if '/actions/ci-docker-verify@' in step.get('uses', ''))
            self.assertEqual(verify['env']['GAT_BAZEL_CACHE_WRITE_POLICY'], "${{ vars.RUNNER_PROFILE == 'github-hosted' && 'false' || vars.BAZEL_CACHE_WRITE }}")
            self.assertEqual(verify['env']['BAZEL_CACHE_DIAGNOSTICS'], '${{ vars.BAZEL_CACHE_DIAGNOSTICS }}')
        steps = yaml('.github/workflows/build_docker_image_multiplatform.yaml')['jobs']['publish']['steps']
        select = next(step for step in steps if step.get('id') == 'runner-bazel')
        self.assertEqual(select['env']['BAZEL_CACHE_DIAGNOSTICS'], '${{ vars.BAZEL_CACHE_DIAGNOSTICS }}')

    def test_builder_registry_variables_are_resolved_by_workflows(self):
        action = ROOT / 'actions/resolve-rust-builder/action.yml'
        self.assertNotIn('${{ vars.', action.read_text())
        for filename in ('ci_docker.yaml', 'ci_docker_ghcr.yaml'):
            workflow = ROOT / '.github/workflows' / filename
            parsed = json.loads(subprocess.check_output(['yq', '-o=json', str(workflow)], text=True))
            self.assertEqual(
                parsed['env']['GAT_RUST_BUILDER_REGISTRY'],
                "${{ vars.GAT_RUST_BUILDER_REGISTRY || vars.DOCKER_STAGING_OIDC_REGISTRY || 'ghcr.io' }}",
            )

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

    def test_promotion_uses_the_workflow_cache_policy(self):
        action = ROOT / 'actions/promote-docker-candidate/action.yml'
        caller = ROOT / 'consumers/workflows/build-docker-image.yaml'
        self.assertNotIn('vars.', action.read_text())
        definition = json.loads(subprocess.check_output(['yq', '-o=json', str(action)]))
        workflow = json.loads(subprocess.check_output(['yq', '-o=json', str(caller)]))
        policy = workflow['env']['GAT_MANAGED_CACHE']
        self.assertEqual(policy, 'true')
        self.assertTrue(any('resolve-storage-policy@' in s.get('uses', '')
                            for s in workflow['jobs']['discover-images']['steps']))
        steps = definition['runs']['steps']
        self.assertIn("env.GAT_ALLOW_DOCKER_IMAGES == 'true'", steps[1]['if'])
        fixture = self.root / '.github/images.yaml'
        fixture.parent.mkdir(exist_ok=True)
        fixture.write_text('rust: {}\n')
        helper = self.root / 'promote.py'
        helper.write_text('import sys; print(sys.argv[1])\n')
        for state, expected in [('', 1), ('true', 0), ('false', 1)]:
            with self.subTest(managed_cache=state):
                result = subprocess.run(['bash', '-c', steps[0]['run']], cwd=self.root,
                                        env=dict(self.env, GITHUB_ACTION_PATH=str(self.root),
                                                 GAT_RUNNER_ENVIRONMENT='github-hosted',
                                                 GAT_ALLOW_DOCKER_IMAGES=state),
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                if expected == 0:
                    self.assertEqual(result.stdout.strip(), 'artifact')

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
        with patch.dict(helper['find_candidate'].__globals__, {
            'gh_json': lambda _: {'workflow_runs': invalid + [valid]},
        }):
            seen = []
            found, _ = helper['find_candidate']('example/service', 'main', revision,
                                                lambda run: seen.append(run['id']) or True)
            self.assertTrue(found)
            self.assertEqual(seen, [9])

    def test_rust_image_handoff_follows_runner_environment(self):
        action = ROOT / 'actions/ci-docker-verify/action.yml'
        script = subprocess.check_output(
            ['yq', '-r', '.runs.steps[] | select(.id == "image-cache").run', str(action)], text=True)
        catalog = self.root / '.github/images.yaml'
        output = self.root / 'cache-output'
        catalog.write_text(json.dumps({'rust': {}, 'images': [], 'ci-cache': True}))
        for runner, managed in [('self-hosted', 'true'), ('self-hosted', 'false'),
                                ('github-hosted', 'true'), ('github-hosted', 'false')]:
            output.write_text('')
            env = dict(self.env, GAT_RUNNER_ENVIRONMENT=runner, GITHUB_OUTPUT=str(output),
                       GAT_MANAGED_CACHE=managed, RUST_FORMAT="true",
                       RUNNER_BAZEL_MODE='remote' if runner == 'self-hosted' else '')
            result = subprocess.run(['bash', '-e', '-c', script], cwd=self.root, env=env)
            expected = runner == 'github-hosted'
            self.assertEqual(result.returncode == 0, expected or runner == 'self-hosted')
            self.assertEqual('hosted=true' in output.read_text(), expected)
            self.assertEqual('bazel=disk' in output.read_text(), expected)


    def test_release_pr_requires_trusted_actor_exact_tree_and_parent(self):
        import sys
        with patch.object(sys, 'path', [str(ROOT / 'actions/promote-docker-candidate'), *sys.path]):
            helper = runpy.run_path(str(ROOT / 'actions/promote-docker-candidate/release_pr.py'))
        repo = 'example/service'
        head, release, parent, tree = (letter * 40 for letter in 'abcd')
        image = {'name': 'service'}
        run = dict(event='pull_request', head_branch='release-please--branches--main--components--service',
                   head_sha=head, status='completed', conclusion='success', actor={'id': 45},
                   head_repository={'full_name': repo}, path='.github/workflows/ci-docker.yaml',
                   id=19, run_attempt=2)
        output = self.root / 'outputs'
        env = dict(GITHUB_REPOSITORY=repo, DEFAULT_BRANCH='main', RELEASE_SHA=release,
                   GITHUB_SHA=release, GITHUB_REF='refs/heads/main', GITHUB_EVENT_NAME='push',
                   IMAGE_MATRIX=json.dumps({'include': [image]}), GITHUB_OUTPUT=str(output))
        commit = dict(tree={'sha': tree}, parents=[{'sha': parent}])
        files = [{'filename': '.release-please-manifest.json', 'status': 'modified'}]
        def api(path):
            if path.endswith('/git/commits/'+release):
                return commit
            if path.endswith('/git/commits/'+head):
                return candidate
            if path.endswith('/commits/'+release):
                return {'files': files}
            return {'workflow_runs': [attempt]}

        with patch.dict(helper['select'].__globals__, {
                'gh_json': api, 'catalog': lambda: (45, image), 'git': lambda *args: release,
        }), patch.dict(os.environ, env):
            candidate = commit
            for mismatch in [dict(head_repository={'full_name': 'other/service'}), dict(actor={'id': 46}),
                             dict(head_branch='feature'), dict(event='push'), dict(conclusion='failure'),
                             dict(path='other.yaml'), dict(run_attempt=0)]:
                attempt = dict(run, **mismatch)
                helper['select'](env)
                self.assertFalse(output.exists())
            attempt = run
            for candidate in [dict(commit, tree={'sha': 'e'*40}), dict(commit, parents=[{'sha': 'f'*40}])]:
                helper['select'](env)
                self.assertFalse(output.exists())
            candidate = commit
            files.append({'filename': 'Dockerfile', 'status': 'modified'})
            helper['select'](env)
            self.assertFalse(output.exists())
            files.pop()
            helper['select'](env)
            self.assertEqual(output.read_text().splitlines(), ['run-id=19', 'attempt=2', 'pr-sha='+head])

    def test_hosted_release_checks_revision_attempt_platform_and_digest(self):
        helper = runpy.run_path(str(ROOT / 'actions/promote-docker-candidate/promote.py'))
        revision = 'a' * 40
        digest = 'sha256:' + 'b' * 64
        run = dict(event='push', head_branch='main', head_sha=revision, status='completed',
                   conclusion='success', head_repository={'full_name': 'example/service'},
                   path='.github/workflows/ci-docker.yaml', id=19, run_attempt=2)
        output = self.root / 'output'
        env = dict(RELEASE_SHA=revision, GITHUB_REPOSITORY='example/service',
                   DEFAULT_BRANCH='main', GITHUB_OUTPUT=str(output))
        with patch.dict(helper['select_artifact_run'].__globals__, {
            'gh_json': lambda _: {'workflow_runs': [run]},
        }):
            helper['select_artifact_run'](env)
            self.assertEqual(output.read_text().splitlines(), ['run-id=19', 'attempt=2'])
            run['conclusion'] = 'failure'
            with self.assertRaises(ValueError):
                helper['select_artifact_run'](env)

        path = self.root / hashlib.sha256(b'service').hexdigest()
        path.mkdir()
        proof = dict(name='service', revision=revision, architecture='amd64', digest=digest)
        entry = {'name': 'service'}
        args = (self.root, 'example', revision, [entry], ['linux/amd64'])
        with patch('subprocess.run') as copy, patch('subprocess.check_output') as fetch:
            for wrong in [dict(revision='c' * 40), dict(architecture='arm64'), dict(name='other'),
                          dict(digest='bad')]:
                (path / 'proof.json').write_text(json.dumps(dict(proof, **wrong)))
                with self.assertRaises(ValueError):
                    helper['publish_artifacts'](*args)
            copy.assert_not_called()
            (path / 'proof.json').write_text(json.dumps(proof))
            fetch.return_value = json.dumps({'digest': 'sha256:' + 'c' * 64})
            with self.assertRaises(ValueError):
                helper['publish_artifacts'](*args)
            self.assertNotIn('verified-digest', entry)
            fetch.return_value = json.dumps({'digest': digest})
            helper['publish_artifacts'](*args)
            self.assertEqual(entry['verified-digest'], digest)
            self.assertEqual(entry['verified-architecture'], 'amd64')
            self.assertNotIn('verified-source', entry)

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
        entry = {'name': 'service', 'ci-smoke-target': 'ci-smoke'}
        env = dict(self.env, GITHUB_OUTPUT=str(output),
                   IMAGE_MATRIX=json.dumps({'include': [entry]}),
                   DOCKER_STAGING_REGISTRY='')
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('Zot staging is required', result.stdout)
        self.assertFalse(output.exists())
        subprocess.run(command, env=dict(env, DOCKER_STAGING_REGISTRY='zot.example'), check=True)
        self.assertEqual(output.read_text(), 'value=true\n')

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
