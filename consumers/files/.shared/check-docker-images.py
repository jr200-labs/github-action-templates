#!/usr/bin/env python3
"""Build local production images and run optional repository-owned assertions."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import uuid

from gat_seed import (bake_target, build_with_seed, probe_seed, seed_inputs_match,
                      staging_image_ref, staging_receipt_ref, verified_release_eligible)


RUST_BAZEL_SEED_INPUTS = (
    '.bazel-checksums',
    '.bazel-release',
    '.bazel-ci-artifacts',
    '.bazelignore',
    '.bazelrc',
    '.bazelversion',
    'MODULE.bazel',
    'MODULE.bazel.lock',
    ':(glob)**/BUILD',
    ':(glob)**/BUILD.bazel',
    ':(glob)**/*.bzl',
    ':(glob)**/Cargo.toml',
    'Cargo.lock',
    'rust-toolchain',
    'rust-toolchain.toml',
    '.cargo',
    '.shared/install-ci-bazel.sh',
    '.shared/build-bazel-release.sh',
)


def read_catalog():
    catalog = Path('.github/images.yaml')
    if catalog.exists():
        return json.loads(subprocess.check_output(['yq', '-o=json', str(catalog)], text=True))
    dockerfile = 'Dockerfile' if Path('Dockerfile').is_file() else 'docker/Dockerfile'
    return {'images': [{'dockerfile': dockerfile}]}


def image_plan(data=None):
    if data is None:
        data = read_catalog()
    parallelism = data.get('ci-image-parallelism', 1)
    if type(parallelism) is not int or not 1 <= parallelism <= 8:
        raise ValueError('ci-image-parallelism must be an integer from 1 to 8')
    entries = data['images']
    if not isinstance(entries, list) or not entries:
        raise ValueError('images must be a nonempty list')
    plan = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError('each image must be an object')
        for field, default in [('dockerfile', 'Dockerfile'), ('context', '.')]:
            value = entry.get(field, default)
            if not isinstance(value, str) or not value or value.startswith('-'):
                raise ValueError(f'{field} must be a nonempty path')
        contexts = entry.get('build_contexts', '')
        if not isinstance(contexts, str):
            raise ValueError('build_contexts must be a newline-delimited string')
        if 'ci-seed-inputs' in entry:
            inputs = entry['ci-seed-inputs']
            if not isinstance(inputs, list) or not inputs or not all(isinstance(item, str) and item for item in inputs):
                raise ValueError('ci-seed-inputs must be a nonempty list of compatibility paths')
        if 'ci-seed-preset' in entry:
            if entry['ci-seed-preset'] != 'rust-bazel':
                raise ValueError('ci-seed-preset must be rust-bazel')
            inputs = (*RUST_BAZEL_SEED_INPUTS, *entry.get('ci-seed-inputs', []))
            entry = {**entry, 'ci-seed-inputs': list(dict.fromkeys(inputs))}
        if 'ci-seed-dockerfile' in entry:
            seed_file = entry['ci-seed-dockerfile']
            if (not isinstance(seed_file, str) or not re.fullmatch(r'[A-Za-z0-9_.][A-Za-z0-9_./-]*', seed_file)
                    or '..' in Path(seed_file).parts or Path(seed_file) == Path('.')):
                raise ValueError('ci-seed-dockerfile must be a repository-relative file path')
            if 'ci-seed-inputs' not in entry:
                raise ValueError('ci-seed-dockerfile requires seed inputs')
        if not isinstance(entry.get('ci-external', False), bool):
            raise ValueError('ci-external must be a boolean')
        if entry.get('ci-external') and 'ci-seed-inputs' in entry:
            raise ValueError('externally checked images cannot request seed preparation')
        if 'ci-revision-arg' in entry and not (
            isinstance(entry['ci-revision-arg'], str)
            and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', entry['ci-revision-arg'])
        ):
            raise ValueError('ci-revision-arg must name a Docker build argument')
        if 'ci-rust-bundle' in entry and type(entry['ci-rust-bundle']) is not bool:
            raise ValueError('ci-rust-bundle must be a boolean')
        bundle = entry.get('ci-rust-bundle')
        if bundle:
            if ('ci-seed-inputs' in entry or entry.get('publish-seed') or contexts.strip()
                    or entry.get('context', '.') != '.' or not entry.get('ci-bazel-test-targets')
                    or not entry.get('ci-build-target') or not entry.get('ci-seeded-smoke-target')):
                raise ValueError('ci-rust-bundle requires root context, Bazel tests, build and smoke stages, and no seed')
        if 'ci-bazel-test-targets' in entry:
            targets = entry['ci-bazel-test-targets']
            if (not isinstance(targets, list) or not targets or any(
                not isinstance(target, str) or not re.fullmatch(r'//[A-Za-z0-9_./:+,@-]+', target)
                for target in targets
            )):
                raise ValueError('ci-bazel-test-targets must be a nonempty list of Bazel target patterns')
            if entry.get('ci-external'):
                raise ValueError('externally checked images cannot request Bazel tests')
            dockerfile = Path('.shared/Dockerfile.rust' if bundle else entry.get('dockerfile', 'Dockerfile')).read_text()
            if not re.search(r'^ARG GAT_BAZEL_TEST_TARGETS[ \t]*$', dockerfile, re.MULTILINE):
                raise ValueError('declare ARG GAT_BAZEL_TEST_TARGETS in the Bazel builder stage')
            if entry.get('ci-bazel-clippy') and not re.search(
                r'^ARG GAT_BAZEL_CLIPPY[ \t]*$', dockerfile, re.MULTILINE
            ):
                raise ValueError('declare ARG GAT_BAZEL_CLIPPY in the Bazel builder stage')
        if 'ci-bazel-clippy' in entry and (
            not isinstance(entry['ci-bazel-clippy'], bool) or 'ci-bazel-test-targets' not in entry
        ):
            raise ValueError('ci-bazel-clippy requires ci-bazel-test-targets and must be a boolean')
        if 'ci-bazel-artifacts' in entry:
            if type(entry['ci-bazel-artifacts']) is not bool:
                raise ValueError('ci-bazel-artifacts must be a boolean')
            if entry['ci-bazel-artifacts']:
                if not entry.get('ci-bazel-test-targets') or not entry.get('ci-build-target'):
                    raise ValueError('ci-bazel-artifacts requires ci-bazel-test-targets and ci-build-target')
                if not re.search(r'^ARG GAT_BAZEL_CI_ARTIFACTS[ \t]*$', dockerfile, re.MULTILINE):
                    raise ValueError('declare ARG GAT_BAZEL_CI_ARTIFACTS in the Bazel builder stage')
                if 'ci-seed-inputs' in entry and 'ci-seeded-smoke-target' not in entry:
                    raise ValueError('seeded CI artifacts require ci-seeded-smoke-target')
        if 'ci-build-target' in entry:
            stage = entry['ci-build-target']
            if entry.get('ci-external') or not isinstance(stage, str) or not re.fullmatch(r'[a-z][a-z0-9_-]*', stage):
                raise ValueError('ci-build-target must name a Dockerfile stage for a locally checked image')
        smoke = entry.get('smoke-test')
        if smoke is not None and (
            not isinstance(smoke, list) or not smoke
            or any(not isinstance(arg, str) or not arg for arg in smoke)
        ):
            raise ValueError('smoke-test must be a nonempty argv array')
        if 'ci-seeded-smoke-target' in entry:
            stage = entry['ci-seeded-smoke-target']
            if not isinstance(stage, str) or not re.fullmatch(r'[a-z][a-z0-9_-]*', stage):
                raise ValueError('ci-seeded-smoke-target must name a Dockerfile stage')
            if not smoke or (not bundle and 'ci-seed-inputs' not in entry):
                raise ValueError('builder smoke requires ci-seed-inputs and a fallback smoke-test')
        if 'publish-verified' in entry and type(entry['publish-verified']) is not bool:
            raise ValueError('publish-verified must be a boolean')
        plan.append(entry)
    return plan, parallelism


def build_command(entry, tag, index):
    dockerfile = entry.get('dockerfile', 'Dockerfile')
    builder = os.environ.get('GAT_DOCKER_BUILDER')
    if not builder:
        return ['docker', 'build', '--tag', tag, '--file', dockerfile]
    cache = Path(os.environ['GAT_DOCKER_CACHE_DIR'])
    cache_import = cache / 'import' / str(index)
    cache_export = cache / 'export' / str(index)
    command = ['docker', 'buildx', 'build', '--builder', builder, '--load', '--progress=plain',
               '--tag', tag, '--file', dockerfile]
    if (cache_import / 'index.json').is_file():
        command.extend(['--cache-from', f'type=local,src={cache_import}'])
    if os.environ.get('GAT_DOCKER_CACHE_EXPORT') == 'true':
        cache_export.mkdir(parents=True, exist_ok=True)
        command.extend(['--cache-to', f'type=local,dest={cache_export},mode=max,ignore-error=true'])
    return command


@contextmanager
def seed_targets(entry, revision, write):
    """Use the base tree as a separate Bake target, leaving the PR checkout intact."""
    dockerfile = Path(entry.get('dockerfile', 'Dockerfile'))
    seed_file = Path(entry.get('ci-seed-dockerfile', dockerfile))
    context = Path(entry.get('context', '.'))
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('expected a full base commit SHA')
    inputs = [str(seed_file), str(seed_file) + '.dockerignore', str(context / '.dockerignore'),
              '.github/images.yaml', *entry['ci-seed-inputs']]
    if not write and subprocess.run(['git', 'cat-file', '-e', f'{revision}^{{commit}}']).returncode:
        print('Base seed unavailable: the base commit is missing from the checkout.', flush=True)
        yield None
        return
    if not write and not seed_inputs_match(revision, inputs):
        print('Base seed unavailable or incompatible: seed inputs differ from the base commit.', flush=True)
        yield None
        return

    def target(root, stage, file=dockerfile):
        definition = {
            'context': str(root / context),
            'dockerfile': os.path.relpath(file, context),
            'target': stage,
        }
        contexts = {}
        for item in entry.get('build_contexts', '').splitlines():
            if item.strip():
                name, value = item.strip().split('=', 1)
                contexts[name] = value if '://' in value else str(root / value)
        if contexts:
            definition['contexts'] = contexts
        return definition

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp) / 'base'
        base.mkdir()
        archive = Path(tmp) / 'base.tar'
        # Archive only tracked base-revision files. A shallow clone may lack the base.
        result = subprocess.run(['git', 'archive', '-o', str(archive), revision])
        if result.returncode:
            if write:
                result.check_returncode()
            yield None
            return
        subprocess.run(['tar', '-xf', str(archive), '-C', str(base)], check=True)
        seed = target(base, 'ci-base-seed', seed_file)
        read_paths = [base]
        if write:
            # Presence authorizes an uncached compile. Its value is unused.
            marker = base.parent / 'writer'
            marker.write_text('default branch seed\n')
            cache_secrets = bazel_cache_secrets()
            seed['secret'] = [{'id': 'gat_seed_writer', 'src': str(marker)}, *cache_secrets]
            read_paths.append(marker)
            read_paths.extend(Path(secret['src']) for secret in cache_secrets)
        yield {'seed': seed, 'image': target(Path.cwd(), 'ci-seeded-image')}, read_paths, target


def candidate_destination(entry, revision):
    directory = os.environ.get('GAT_DOCKER_RELEASE_CANDIDATES')
    architecture = {'X64': 'amd64', 'ARM64': 'arm64'}.get(os.environ.get('RUNNER_ARCH'))
    if (not directory or not architecture or not verified_release_eligible(entry)
            or revision != checkout_revision()):
        return None
    key = hashlib.sha256(entry['name'].encode()).hexdigest()
    path = Path(directory) / key
    path.mkdir(parents=True, exist_ok=True)
    return path, architecture


def verify_rust_bundle(entry, builder, revision):
    if os.environ.get('GAT_DOCKER_RELEASE_CANDIDATES') and verified_release_eligible(entry):
        if revision != checkout_revision() or os.environ.get('RUNNER_ARCH') not in ('X64', 'ARM64'):
            raise ValueError('Rust release candidate requires the checked-out revision and a supported architecture')

    def target(root, stage):
        return {'context': str(root), 'dockerfile': entry.get('dockerfile', 'Dockerfile'), 'target': stage}

    inputs = target(Path.cwd(), 'ci-rust-inputs')
    bundle = {'context': str(Path.cwd()), 'dockerfile': '.shared/Dockerfile.rust',
              'target': 'bundle', 'contexts': {'gat-rust-inputs': 'target:inputs'}}
    image = target(Path.cwd(), entry['ci-build-target'])
    image['contexts'] = {'gat-rust-bundle': 'target:bundle'}
    definitions = {'inputs': inputs, 'bundle': bundle, 'image': image}
    return verify_bake(entry, None, builder, revision, definitions, [], target)


def seed_build(entry, tag, builder, revision, write):
    with seed_targets(entry, revision, write) as prepared:
        if prepared is None:
            return False
        definitions, read_paths, target = prepared

        def bake(name):
            return bake_target(builder, definitions, name, read_paths)

        print(f'BuildKit seed revision: {revision}.', flush=True)
        if not probe_seed(bake, write):
            print('No usable immutable base seed on this builder.', flush=True)
            return False
        if write:
            print(f'Prepared immutable base seed for {revision}.', flush=True)
            return True
        return verify_bake(entry, tag, builder, revision, definitions, read_paths, target)


def verify_bake(entry, tag, builder, revision, definitions, read_paths, target):
    def bake(name):
        return bake_target(builder, definitions, name, read_paths)

    def verify(run, name):
        if 'seed' in definitions:
            return build_with_seed(run, name)
        run(name).check_returncode()
        return True

    image = definitions['image']
    args = image_build_args(entry)
    if args:
        image['args'] = args
        if 'bundle' in definitions:
            definitions['bundle']['args'] = args
    if secrets := bazel_cache_secrets():
        definitions.get('bundle', image)['secret'] = secrets
        read_paths.extend(Path(secret['src']) for secret in secrets)
    if 'seed' in definitions:
        image.setdefault('contexts', {})['gat-seed'] = 'target:seed'
        print(f'Building from immutable base seed {revision}.', flush=True)
    smoke_stage = entry.get('ci-seeded-smoke-target')
    if smoke_stage:
        image['output'] = ['type=cacheonly']
    else:
        image.update(tags=[tag], output=['type=docker'])
    started = time.monotonic()
    if smoke_stage:
        smoke = target(Path.cwd(), smoke_stage)
        smoke.setdefault('contexts', {})['gat-image'] = 'target:image'
        smoke['no-cache-filter'] = [smoke_stage]
        smoke['output'] = ['type=cacheonly']
        definitions['smoke'] = smoke
    candidate = candidate_destination(entry, revision)
    if candidate:
        path, architecture = candidate
        image['platforms'] = smoke['platforms'] = [f'linux/{architecture}']
        if 'bundle' in definitions:
            definitions['inputs']['platforms'] = definitions['bundle']['platforms'] = image['platforms']
        image['args'] = {**args, 'BUILD_OS': 'linux', 'BUILD_ARCH': architecture,
                         'SOURCE_REVISION': revision, 'SOURCE_DIRTY': 'false',
                         'GAT_BUILD_TIMINGS': '1'}
        image['labels'] = {
            'org.opencontainers.image.revision': revision,
            'org.opencontainers.image.source': f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}",
        }
        image['attest'] = ['type=provenance,disabled=true', 'type=sbom,disabled=true']
        registry = os.environ.get('GAT_DOCKER_STAGING_REGISTRY')
        if registry:
            staged_image = staging_image_ref(registry, os.environ['GITHUB_REPOSITORY'],
                                             entry['name'], revision, architecture)
            image['tags'] = [staged_image]
            image['output'] = ['type=registry,oci-mediatypes=true']
        else:
            image['output'] = [f'type=oci,dest={path / "image.tar"}']
        metadata = path / 'metadata.json'
        # Export and smoke-test the same image target in a single solve.
        def export_bake(name):
            if name == 'candidate':
                return bake_target(builder, definitions, ['image', 'smoke'], read_paths,
                                   metadata, write_path=path)
            return bake(name)

        if not verify(export_bake, 'candidate'):
            (path / 'image.tar').unlink(missing_ok=True)
            metadata.unlink(missing_ok=True)
            print('Base seed evicted during the build.', flush=True)
            return False
        digest = json.loads(metadata.read_text())['image']['containerimage.digest']
        if not re.fullmatch(r'sha256:[a-f0-9]{64}', digest):
            raise ValueError('Verified image returned an invalid digest')
        metadata.unlink()
        receipt = path / 'proof.json'
        receipt.write_text(json.dumps({
            'revision': revision,
            'name': entry['name'],
            'architecture': architecture,
            'digest': digest,
        }))
        if registry:
            ref = staging_receipt_ref(staged_image, os.environ['GITHUB_RUN_ID'],
                                      os.environ['GITHUB_RUN_ATTEMPT'])
            subprocess.run(['oras', 'push', ref, '--artifact-type', 'application/vnd.gat.release-proof.v1+json',
                            'proof.json:application/json'], cwd=path, check=True)
            print(f'Staged verified image receipt {ref}.', flush=True)
    # Bake builds the image dependency as part of the smoke target.
    elif not verify(bake, 'smoke' if smoke_stage else 'image'):
        print('Base seed evicted during the build.', flush=True)
        return False
    if smoke_stage:
        print(f"Image build and smoke test on builder: {time.monotonic() - started:.1f}s", flush=True)
    return True


def bazel_cache_secrets():
    if os.environ.get('GAT_BAZEL_REMOTE_CACHE') != 'true':
        return []
    writer_rc = os.environ.get('GAT_BAZEL_CACHE_WRITE_RC')
    return [
        {'id': 'gat_bazel_cache_rc', 'src': writer_rc or os.environ.get('GAT_BAZEL_CACHE_READ_RC') or '/etc/bazel-cache/remote.bazelrc'},
        {'id': 'gat_bazel_cache_ca', 'src': '/etc/bazel-cache/ca.crt'},
    ]


def image_build_args(entry):
    args = {}
    if 'ci-revision-arg' in entry:
        args[entry['ci-revision-arg']] = checkout_revision()
    if os.environ.get('GAT_BAZEL_DISK_CACHE') == 'true':
        args['GAT_BAZEL_DISK_CACHE'] = '/var/cache/gat-bazel'
    if 'ci-bazel-test-targets' in entry:
        args['GAT_BAZEL_TEST_TARGETS'] = ' '.join(entry['ci-bazel-test-targets'])
        if entry.get('ci-bazel-clippy'):
            args['GAT_BAZEL_CLIPPY'] = '1'
    if entry.get('ci-bazel-artifacts'):
        args['GAT_BAZEL_CI_ARTIFACTS'] = '1'
    return args


def checkout_revision():
    return subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()


def build_from_available_seed(entry, tag, builder, revision):
    if seed_build(entry, tag, builder, revision, False):
        return True
    if (os.environ.get('GITHUB_EVENT_NAME') != 'pull_request'
            or os.environ.get('GAT_DOCKER_RELEASE_CANDIDATES')):
        return False

    parent = subprocess.run(['git', 'rev-parse', '--verify', f'{revision}^1'],
                            capture_output=True, text=True)
    if parent.returncode:
        return False
    print('Trying the first parent of the PR base as a seed.', flush=True)
    return seed_build(entry, tag, builder, parent.stdout.strip(), False)


def verify_image(index, entry):
    if entry.get('ci-external'):
        return
    write = os.environ.get('GAT_DOCKER_SEED_MODE') == 'write'
    revision = os.environ.get('GAT_DOCKER_SEED_REVISION')
    managed = os.environ.get('GAT_DOCKER_SEED_BUILDER')
    if entry.get('ci-rust-bundle'):
        if not write:
            verify_rust_bundle(entry, managed or os.environ.get('GAT_DOCKER_BUILDER') or 'default', revision)
        return
    if write:
        if 'ci-seed-inputs' in entry:
            if not managed or not revision:
                raise ValueError('seed refresh requires managed BuildKit and a base revision')
            seed_build(entry, None, managed, revision, True)
        return
    tag = f'gat-ci:{uuid.uuid4().hex}'
    command = build_command(entry, tag, index)
    if 'ci-build-target' in entry:
        command.extend(['--target', entry['ci-build-target']])
    for context in entry.get('build_contexts', '').splitlines():
        if context.strip():
            command.extend(['--build-context', context.strip()])
    for name, value in image_build_args(entry).items():
        command.extend(['--build-arg', f'{name}={value}'])
    context = entry.get('context', '.')
    if Path(context).is_dir():
        for secret in bazel_cache_secrets():
            command.extend(['--secret', f"id={secret['id']},src={secret['src']}"])
    command.append(context)
    builder_smoke_passed = False
    try:
        started = time.monotonic()
        seeded = managed and revision and 'ci-seed-inputs' in entry and build_from_available_seed(
            entry, tag, managed, revision)
        if (os.environ.get('GAT_DOCKER_STAGING_REGISTRY')
                and os.environ.get('GAT_DOCKER_RELEASE_CANDIDATES')
                and verified_release_eligible(entry)):
            candidate = candidate_destination(entry, revision) if seeded else None
            if candidate is None or not (candidate[0] / 'proof.json').is_file():
                raise ValueError(f'Could not stage the verified release image {entry["name"]} in Zot. '
                                 'Check managed BuildKit and rerun all jobs in ci-docker.')
        if seeded and 'ci-seeded-smoke-target' in entry:
            builder_smoke_passed = True
            return
        if not seeded:
            if 'ci-seed-inputs' not in entry:
                print('Using ordinary image build: seed inputs are not configured.', flush=True)
            elif not managed or not revision:
                print('Using ordinary image build: managed builder or base revision unavailable.', flush=True)
            else:
                print('Using ordinary image build: no compatible seed was available.', flush=True)
            subprocess.run(command, check=True)
        print(f"Image {index + 1} build and load: {time.monotonic() - started:.1f}s", flush=True)
        if entry.get('smoke-test'):
            started = time.monotonic()
            subprocess.run([*entry['smoke-test'], tag], check=True)
            print(f"Image {index + 1} smoke test: {time.monotonic() - started:.1f}s", flush=True)
    finally:
        if not builder_smoke_passed:
            subprocess.run(['docker', 'image', 'rm', tag], check=False)


def verify_images(entries, parallelism):
    if parallelism == 1:
        for index, entry in enumerate(entries):
            verify_image(index, entry)
        return

    with ThreadPoolExecutor(max_workers=parallelism) as workers:
        checks = [workers.submit(verify_image, index, entry) for index, entry in enumerate(entries)]
        for check in checks:
            check.result()


def main():
    data = read_catalog()
    entries, parallelism = image_plan(data)
    preparing_seed = os.environ.get('GAT_DOCKER_SEED_MODE') == 'write'
    field = 'ci-workspace-seed-check' if preparing_seed else 'ci-workspace-check'
    if field not in data:
        verify_images(entries, parallelism)
        return
    command = data[field]
    if not isinstance(command, list) or not command or not all(isinstance(arg, str) and arg for arg in command):
        raise ValueError(f'{field} must be a nonempty argv array')
    with ThreadPoolExecutor(max_workers=1) as pool:
        workspace = pool.submit(subprocess.run, command, check=True)
        verify_images(entries, parallelism)
        workspace.result()


if __name__ == '__main__':
    main()
