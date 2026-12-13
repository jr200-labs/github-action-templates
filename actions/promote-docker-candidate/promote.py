"""Promote the exact native OCI images from a successful default-branch CI run."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import time


SHARED = Path(__file__).resolve().parents[2] / 'consumers/files/.shared'
sys.path.insert(0, str(SHARED))
from gat_seed import staging_image_ref, verified_release_eligible

SHA = re.compile(r'[a-f0-9]{40}')
DIGEST = re.compile(r'sha256:[a-f0-9]{64}')
ACTIVE = ('queued', 'requested', 'waiting', 'pending', 'in_progress')


def gh_json(endpoint):
    return json.loads(subprocess.check_output(['gh', 'api', endpoint], text=True))


def find_archive(repository, branch, revision, directory):
    name = f'docker-verified-v1-{revision}'
    query = f'event=push&head_sha={revision}&per_page=20'
    endpoint = f'repos/{repository}/actions/workflows/ci-docker.yaml/runs?{query}'
    deadline = time.monotonic() + 45 * 60
    attempted = set()
    while True:
        runs = gh_json(endpoint)['workflow_runs']
        trusted = [run for run in runs
                   if run.get('event') == 'push' and run.get('head_branch') == branch
                   and run.get('head_sha') == revision
                   and (run.get('head_repository') or {}).get('full_name') == repository
                   and run.get('path', '').split('@', 1)[0] == '.github/workflows/ci-docker.yaml'
                   and type(run.get('id')) is int]
        for run in trusted:
            if run['status'] != 'completed' or run['conclusion'] != 'success' or run['id'] in attempted:
                continue
            attempted.add(run['id'])
            result = subprocess.run(['gh', 'run', 'download', str(run['id']), '--repo', repository,
                                     '--name', name, '--dir', directory], check=False)
            if result.returncode == 0:
                print('Using verified Docker images from successful CI.', flush=True)
                return True
        if not any(run['status'] in ACTIVE for run in trusted) or time.monotonic() >= deadline:
            return False
        print('Waiting for Docker CI on the exact release commit.', flush=True)
        time.sleep(20)


def publish_candidate(entry, directory, owner, revision, platforms, *, repository='', registry=''):
    name = entry['name']
    if not re.fullmatch(r'[a-z0-9]+(?:[._/-][a-z0-9]+)*', name):
        return
    path = Path(directory) / hashlib.sha256(name.encode()).hexdigest()
    receipt = path / 'proof.json'
    archive = path / 'image.tar'
    if not receipt.is_file() or receipt.stat().st_size > 4096:
        return
    proof = json.loads(receipt.read_text())
    arch, digest = proof['architecture'], proof['digest']
    if (proof['revision'] != revision or proof['name'] != name
            or arch not in ('amd64', 'arm64') or f'linux/{arch}' not in platforms
            or not DIGEST.fullmatch(digest)):
        return
    # A deterministic staging tag keeps the uploaded digest available to the publisher.
    ref = f'ghcr.io/{owner.lower()}/{name}:verified-{revision}-{arch}'
    if proof.get('transport') == 'registry' and registry:
        staged = staging_image_ref(registry, repository, name, revision, arch)
        source = [f'{staged.rsplit(":", 1)[0]}@{digest}']
    elif 'transport' not in proof and archive.is_file():
        source = ['--from-oci-layout', f'{archive}@{digest}']
    else:
        return
    subprocess.run(['oras', 'cp', *source, ref], check=True)
    descriptor = json.loads(subprocess.check_output(
        ['oras', 'manifest', 'fetch', '--descriptor', ref], text=True))
    if descriptor['digest'] != digest:
        raise ValueError('Registry digest differs from the verified OCI digest')
    entry.update({'verified-architecture': arch, 'verified-digest': digest})


def main(env):
    matrix = json.loads(env['IMAGE_MATRIX'])
    revision = env['RELEASE_SHA']
    sources = [entry for entry in matrix['include'] if verified_release_eligible(entry)]
    if not sources or not SHA.fullmatch(revision) or revision != subprocess.check_output(
            ['git', 'rev-parse', 'HEAD'], text=True).strip():
        return
    platforms = env['RELEASE_PLATFORMS'].strip()
    try:
        platforms = json.loads(platforms)
    except json.JSONDecodeError:
        pass
    if isinstance(platforms, str):
        platforms = platforms.split(',')
    if isinstance(platforms, list):
        platforms = [platform.strip() for platform in platforms if isinstance(platform, str)]
    if not platforms or platforms == ['']:
        platforms = ['linux/amd64', 'linux/arm64']
    if not isinstance(platforms, list):
        return
    with TemporaryDirectory() as directory:
        if not find_archive(env['GITHUB_REPOSITORY'], env['DEFAULT_BRANCH'], revision, directory):
            print('No verified image artifact for this release commit.')
            return
        for entry in sources:
            try:
                publish_candidate(entry, directory, env['GITHUB_REPOSITORY_OWNER'], revision, platforms,
                                  repository=env['GITHUB_REPOSITORY'],
                                  registry=env.get('GAT_DOCKER_STAGING_REGISTRY', ''))
            except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError):
                print('::warning::Could not promote a verified image. The publisher will build it.')
    with open(env['GITHUB_OUTPUT'], 'a') as out:
        print(f'matrix={json.dumps(matrix, separators=(",", ":"))}', file=out)


if __name__ == '__main__':
    if sys.argv[1:] == ['eligible']:
        matrix = json.loads(os.environ['IMAGE_MATRIX'])
        if any(verified_release_eligible(entry) for entry in matrix['include']):
            with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
                print('value=true', file=out)
    else:
        main(os.environ)
