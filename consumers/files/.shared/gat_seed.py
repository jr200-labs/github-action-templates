"""Shared BuildKit seed operations for image and workspace checks."""
import json
import subprocess
import time


def verified_release_eligible(entry):
    return (entry.get('publish-verified') is not False
            and entry.get('publish-seed') is True
            and bool(entry.get('name'))
            and bool(entry.get('ci-seeded-smoke-target'))
            and not entry.get('build_contexts', '').strip())


def seed_inputs_match(revision, inputs):
    return subprocess.run(['git', 'diff', '--quiet', revision, 'HEAD', '--', *inputs]).returncode == 0


def bake_target(builder, targets, name, read_paths, metadata_file=None, *, write_path=None):
    command = ['docker', 'buildx', 'bake', '--builder', builder, '--progress=plain']
    if metadata_file is not None:
        command.extend(['--metadata-file', str(metadata_file)])
    for path in read_paths:
        command.extend(['--allow', f'fs.read={path}'])
    if write_path is not None:
        command.extend(['--allow', f'fs.write={write_path}'])
    names = [name] if isinstance(name, str) else name
    return subprocess.run([*command, '-f', '-', *names], text=True,
                          input=json.dumps({'target': targets}))


def probe_seed(bake, write):
    phase = 'prepare' if write else 'probe'
    started = time.monotonic()
    print(f'BuildKit seed {phase} started.', flush=True)
    result = bake('seed')
    elapsed = time.monotonic() - started
    print(f'BuildKit seed {phase} finished in {elapsed:.1f}s (exit {result.returncode}).', flush=True)
    if write:
        result.check_returncode()
    return result.returncode == 0


def build_with_seed(bake, name, write=False):
    result = bake(name)
    if result.returncode and not write and not probe_seed(bake, write=False):
        # A reader may fall back only if the base disappeared during the build.
        return False
    result.check_returncode()
    return True
