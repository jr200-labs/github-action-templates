"""Publish the checked-out revision using a read-only probe of its parent seed."""
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory

SHARED = Path(__file__).resolve().parents[2] / 'consumers/files/.shared'
sys.path.insert(0, str(SHARED))
from gat_seed import bake_target, build_with_seed, probe_seed


def fallback(reason):
    print(f'Using ordinary release image build: {reason}.', flush=True)


def publish():
    env = os.environ
    architecture = {'X64': 'amd64', 'ARM64': 'arm64'}.get(env['RUNNER_ARCH'])
    if not architecture or env[f'PUBLISH_{architecture.upper()}'] != 'true':
        return fallback('native seed platform is not selected')
    if env['PUBLISH_BUILD_ARGS'].strip():
        return fallback('custom build arguments require the standard publisher')
    # Custom secret formats still use the standard publisher. The normal
    # registry token is scoped to the release target, never to the seed probe.
    secrets = env['PUBLISH_SECRETS'].strip()
    token = env['PUBLISH_TOKEN']
    if secrets and (not token or secrets != f'ghcr_token={token}'):
        return fallback('custom build secrets require the standard publisher')
    if not Path('.github/images.yaml').is_file():
        return fallback('image catalog is missing')

    ci = runpy.run_path(str(SHARED / 'check-docker-images.py'))
    catalog = ci['read_catalog']()
    if not any(isinstance(item, dict) and item.get('publish-seed') is True
               for item in catalog.get('images', [])):
        return fallback('no images have release seed reuse enabled')
    entries, _ = ci['image_plan'](catalog)
    entry = next((item for item in entries if item.get('name') == env['PUBLISH_IMAGE'].split('/', 1)[-1]), {})
    if entry.get('publish-seed') is not True or not entry.get('ci-seed-inputs'):
        return fallback('the selected image has no release seed configuration')
    if (entry.get('dockerfile', 'Dockerfile') != env['PUBLISH_DOCKERFILE']
            or entry.get('context', '.') != env['PUBLISH_CONTEXT']
            or entry.get('build_contexts', '').strip() != env['PUBLISH_CONTEXTS'].strip()):
        return fallback('the Dockerfile or build context differs from the seed configuration')

    revision = ci['checkout_revision']()
    if (env['PUBLISH_DIRTY'] != 'false' or env['PUBLISH_SOURCE_SHA'] != revision
            or subprocess.run(['git', 'merge-base', '--is-ancestor', revision,
                               f"refs/remotes/origin/{env['PUBLISH_DEFAULT_BRANCH']}"]).returncode):
        return fallback('the checkout does not match the trusted release commit')
    parent = subprocess.run(['git', 'rev-parse', '--verify', 'HEAD^1'],
                            text=True, capture_output=True)
    if parent.returncode:
        return fallback('the release commit has no available first parent')
    base = parent.stdout.strip()
    with ci['seed_targets'](entry, base, False) as prepared, TemporaryDirectory() as tmp:
        if prepared is None:
            return fallback('the base seed inputs do not match or the base is unavailable')
        definitions, read_paths, _ = prepared
        definitions['seed']['platforms'] = [f'linux/{architecture}']
        metadata_file = Path(tmp) / 'metadata.json'

        def bake(target):
            return bake_target(env['PUBLISH_BUILDER'], definitions, target, read_paths,
                               metadata_file if target == 'image' else None)

        print(f'BuildKit publish seed revision: {base}.', flush=True)
        if not probe_seed(bake, write=False):
            print(f'No usable immutable publish seed for {base}; using the ordinary image build.', flush=True)
            return
        image = definitions['image']
        image.setdefault('contexts', {})['gat-seed'] = 'target:seed'
        image.update({
            'platforms': [f'linux/{architecture}'],
            'args': {
                'BUILD_OS': 'linux',
                'BUILD_ARCH': architecture,
                'GAT_BUILD_TIMINGS': '1',
                'SOURCE_REVISION': revision,
                'SOURCE_DIRTY': 'false',
            },
            'labels': json.loads(env['PUBLISH_LABELS'])['labels'],
            'attest': ['type=provenance,disabled=true'],
            'output': [f"type=image,name={env['REGISTRY_IMAGE']},push-by-digest=true,name-canonical=true,push=true"],
        })
        revision_arg = entry.get('ci-revision-arg')
        if revision_arg and revision_arg not in image['args']:
            image['args'][revision_arg] = revision
        image['secret'] = ['id=ghcr_token,env=PUBLISH_TOKEN'] if secrets else []
        for cache_secret in ci['bazel_cache_secrets']():
            source = cache_secret['src']
            read_paths.append(Path(source))
            image['secret'].append(f"id={cache_secret['id']},src={source}")
        netrc = Path('/tmp/.netrc')
        if netrc.is_file():
            read_paths.append(netrc)
            image['secret'].append(f'id=netrc,src={netrc}')

        print(f'Publishing linux/{architecture} from immutable base seed {base}.', flush=True)
        if not build_with_seed(bake, 'image'):
            print('Publish seed evicted during the build; using the ordinary image build.', flush=True)
            return
        metadata = json.loads(metadata_file.read_text())['image']
        digest = metadata['containerimage.digest']
        if not re.fullmatch('sha256:[0-9a-f]{64}', digest):
            raise ValueError('Seeded image build returned an invalid digest')
        with open(env['GITHUB_OUTPUT'], 'a') as outputs:
            print(f'architecture={architecture}', f'digest={digest}',
                  f'metadata={json.dumps(metadata, separators=(",", ":"))}', sep='\n', file=outputs)


if __name__ == '__main__':
    publish()
