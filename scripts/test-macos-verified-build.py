"""Source and input receipts for release preparation."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('verified_build', ROOT / 'actions/macos-verified-build/reuse.py')
reuse = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reuse)


class VerifiedBuildTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        previous = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, previous)
        subprocess.run(['git', 'init', '-q', '-b', 'master'], check=True)
        Path('source').write_text('original')
        Path('.github').mkdir(exist_ok=True)
        Path('.github/macos-verification-inputs.json').write_text(json.dumps([sys.executable, '-c', 'print(\'{"compiler":"fixture-v1"}\')']))
        subprocess.run(['git', 'add', 'source', '.github'], check=True)
        subprocess.run(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                        'commit', '-qm', 'test: fixture'], check=True)
        subprocess.run(['git', 'tag', 'v1.2.3'], check=True)
        self.config = dict(artifact='example-macos', app='dist/Example.app', build=['build'], verify=['verify'])
        self.env = dict(GITHUB_EVENT_NAME='repository_dispatch', GITHUB_REPOSITORY='example/app')
        self.key = reuse.identity(self.config, 'v1.2.3', self.env)


    def test_input_changes_and_dirty_sources_change_verification_identity(self):
        self.assertEqual(reuse.identity(self.config, 'v1.2.3', self.env), self.key)
        original = reuse.command
        def changed(command, **kwargs):
            return '{"compiler":"fixture-v2"}' if command[0] == sys.executable else original(command, **kwargs)
        with patch.object(reuse, 'command', side_effect=changed):
            self.assertNotEqual(reuse.identity(self.config, 'v1.2.3', self.env), self.key)
        Path('source').write_text('edited')
        with self.assertRaisesRegex(ValueError, 'clean source'):
            reuse.identity(self.config, 'v1.2.3', self.env)
        subprocess.run(['git', 'add', 'source'], check=True)
        subprocess.run(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                        'commit', '-qm', 'test: changed'], check=True)
        with self.assertRaisesRegex(ValueError, 'exact release tag'):
            reuse.identity(self.config, 'v1.2.3', self.env)


    def test_verification_input_declaration_can_bound_cold_preparation(self):
        declaration = Path('.github/macos-verification-inputs.json')
        argv = json.loads(declaration.read_text())
        declaration.write_text(json.dumps({'argv': argv, 'timeout-seconds': 480}))
        subprocess.run(['git', 'add', str(declaration)], check=True)
        subprocess.run(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                        'commit', '-qm', 'test: declare preparation timeout'], check=True)
        with patch.object(reuse, 'command', wraps=reuse.command) as command:
            reuse.identity(self.config, '', self.env)
            command.assert_any_call(argv, timeout=480)
        for timeout in (0, True, 601, '480'):
            with self.subTest(timeout=timeout):
                declaration.write_text(json.dumps({'argv': argv, 'timeout-seconds': timeout}))
                with self.assertRaisesRegex(ValueError, 'timeout'):
                    reuse.identity(self.config, '', self.env)

    def test_receipt_binds_source_inputs_run_and_execution_budget(self):
        env = dict(self.env, GITHUB_RUN_ID='123', REUSE_SPENT='45')
        directory = self.root / 'validation'
        reuse.save_validation(self.config, directory, self.key, 'v1.2.3', env)
        receipt = json.loads((directory / 'validation.json').read_text())
        self.assertEqual(receipt['verification_run'], '123')
        self.assertEqual(receipt['key'], self.key)
        self.assertEqual(receipt['execution_seconds'], 45)
        self.assertEqual(receipt['source'], reuse.command(['git', 'rev-parse', 'HEAD']))
        with patch.object(reuse, 'identity', return_value='different-toolchain'):
            with self.assertRaisesRegex(ValueError, 'inputs changed'):
                reuse.save_validation(self.config, directory, self.key, 'v1.2.3', env)
        for spent in ('-1', 'nan', '1200'):
            with self.assertRaisesRegex(ValueError, 'execution'):
                reuse.save_validation(self.config, directory, self.key, 'v1.2.3', dict(env, REUSE_SPENT=spent))


if __name__ == '__main__':
    unittest.main()
