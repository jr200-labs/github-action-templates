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
from gat_seed import staging_image_ref, staging_receipt_ref, verified_release_eligible

SHA = re.compile(r'[a-f0-9]{40}')
DIGEST = re.compile(r'sha256:[a-f0-9]{64}')
ACTIVE = ('queued', 'requested', 'waiting', 'pending', 'in_progress')


def gh_json(endpoint):
    return json.loads(subprocess.check_output(['gh', 'api', endpoint], text=True))


def find_candidate(repository, branch, revision, retrieve):
    query = f'event=push&head_sha={revision}&per_page=20'
    endpoint = f'repos/{repository}/actions/workflows/ci-docker.yaml/runs?{query}'
    deadline = time.monotonic() + 45 * 60
    attempted = set()
    while True:
        runs = gh_json(endpoint)['workflow_runs']
        matching_runs = [
            run for run in runs
            if run.get('event') == 'push' and run.get('head_branch') == branch
            and run.get('head_sha') == revision
            and (run.get('head_repository') or {}).get('full_name') == repository
            and run.get('path', '').split('@', 1)[0] == '.github/workflows/ci-docker.yaml'
            and type(run.get('id')) is int
        ]
        for run in matching_runs:
            if run['status'] != 'completed' or run['conclusion'] != 'success' or run['id'] in attempted:
                continue
            attempted.add(run['id'])
            if retrieve(run):
                print('Using verified Docker images from successful CI.', flush=True)
                return True, matching_runs
        if not any(run['status'] in ACTIVE for run in matching_runs) or time.monotonic() >= deadline:
            return False, matching_runs
        print('Waiting for Docker CI on the exact release commit.', flush=True)
        time.sleep(20)


def find_archive(repository, branch, revision, directory):
    def download(run):
        result = subprocess.run(['gh', 'run', 'download', str(run['id']), '--repo', repository,
                                 '--name', f'docker-verified-v1-{revision}', '--dir', directory], check=False)
        return result.returncode == 0

    found, _ = find_candidate(repository, branch, revision, download)
    return found


def find_staged_images(repository, branch, revision, sources, platforms, registry):
    if len(platforms) != 1 or platforms[0] not in ('linux/amd64', 'linux/arm64'):
        raise ValueError('Zot release handoff requires one verified native platform')
    arch = platforms[0].split('/')[1]

    def retrieve(run):
        results = []
        for entry in sources:
            image = staging_image_ref(registry, repository, entry['name'], revision, arch)
            ref = staging_receipt_ref(image, run['id'], run['run_attempt'])
            with TemporaryDirectory() as directory:
                if subprocess.run(['oras', 'pull', ref, '--output', directory],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False).returncode:
                    print(f'Could not read the Zot receipt for {entry["name"]}.', flush=True)
                    return False
                receipt = Path(directory) / 'proof.json'
                try:
                    proof = json.loads(receipt.read_text()) if receipt.stat().st_size <= 4096 else None
                except (OSError, ValueError):
                    proof = None
            if not isinstance(proof, dict):
                print(f'Invalid Zot receipt for {entry["name"]}.', flush=True)
                return False
            digest = proof.get('digest', '')
            if (proof.get('revision') != revision or proof.get('name') != entry['name']
                    or proof.get('architecture') != arch or not isinstance(digest, str)
                    or not DIGEST.fullmatch(digest)):
                print(f'Zot receipt does not match the release image {entry["name"]}.', flush=True)
                return False
            image_digest = f'{image.rsplit(":", 1)[0]}@{digest}'
            if subprocess.run(['oras', 'manifest', 'fetch', '--descriptor', image_digest],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False).returncode:
                print(f'Could not read the verified image manifest from Zot for {entry["name"]}.', flush=True)
                return False
            results.append((entry, digest, image_digest))
        for entry, digest, ref in results:
            entry.update({'verified-architecture': arch, 'verified-digest': digest, 'verified-source': ref})
        return True

    found, runs = find_candidate(repository, branch, revision, retrieve)
    if found:
        return True

    server = os.environ.get('GITHUB_SERVER_URL', 'https://github.com')
    actions = f'{server}/{repository}/actions'
    print(f'::error title=Verified Zot image unavailable::Expected images from ci-docker on {branch} at {revision}.',
          flush=True)
    if runs:
        run = runs[0]
        url = f'{actions}/runs/{run["id"]}'
        if run['status'] in ACTIVE:
            print(f'Wait for ci-docker to finish at {url}.', flush=True)
        else:
            print(f'Open {url} and select Re-run all jobs for ci-docker. '
                  'The image-cache-writer job builds, tests, and stores the release image in Zot.', flush=True)
        print('After ci-docker succeeds and logs "Staged verified image receipt", '
              'rerun this build-docker-image workflow.', flush=True)
    else:
        print(f'No ci-docker push run exists for this commit. Check {actions}/workflows/ci-docker.yaml '
              f'and confirm ci-docker is enabled for pushes to {branch}. '
              'Publish from a commit with a successful ci-docker push run that staged its images in Zot.', flush=True)
    return False


def publish_candidate(entry, directory, owner, revision, platforms):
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
    if 'transport' in proof or not archive.is_file():
        return
    subprocess.run(['oras', 'cp', '--from-oci-layout', f'{archive}@{digest}', ref], check=True)
    descriptor = json.loads(subprocess.check_output(
        ['oras', 'manifest', 'fetch', '--descriptor', ref], text=True))
    if descriptor['digest'] != digest:
        raise ValueError('Registry digest differs from the verified OCI digest')
    entry.update({'verified-architecture': arch, 'verified-digest': digest})


def main(env):
    matrix = json.loads(env['IMAGE_MATRIX'])
    revision = env['RELEASE_SHA']
    sources = [entry for entry in matrix['include'] if verified_release_eligible(entry)]
    registry = env.get('GAT_DOCKER_STAGING_REGISTRY', '')
    if not sources:
        return
    if not SHA.fullmatch(revision) or revision != subprocess.check_output(
            ['git', 'rev-parse', 'HEAD'], text=True).strip():
        if registry:
            raise ValueError('Zot release checkout does not match the source revision')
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
        if registry:
            raise ValueError('Invalid Zot release platform selection')
        return
    repository, branch = env['GITHUB_REPOSITORY'], env['DEFAULT_BRANCH']
    if registry:
        if not find_staged_images(repository, branch, revision, sources, platforms, registry):
            return 1
    else:
        with TemporaryDirectory() as directory:
            if not find_archive(repository, branch, revision, directory):
                print('No verified image artifact for this release commit.')
                return
            for entry in sources:
                try:
                    publish_candidate(entry, directory, env['GITHUB_REPOSITORY_OWNER'], revision, platforms)
                except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError):
                    print('::warning::Could not promote a verified image. The publisher will build it.')
    with open(env['GITHUB_OUTPUT'], 'a') as out:
        print(f'matrix={json.dumps(matrix, separators=(",", ":"))}', file=out)


def check_eligibility(env):
    matrix = json.loads(env['IMAGE_MATRIX'])
    if not any(verified_release_eligible(entry) for entry in matrix['include']):
        return 0
    if env.get('DOCKER_STAGING_REQUIRED') == 'true' and not env.get('DOCKER_STAGING_REGISTRY'):
        print('::error title=Zot staging is required::Configure DOCKER_STAGING_OIDC_REGISTRY '
              'for the organization, then rerun the release CI. The GitHub artifact handoff '
              'requires DOCKER_STAGING_MODE=artifact.', flush=True)
        return 1
    with open(env['GITHUB_OUTPUT'], 'a') as out:
        print('value=true', file=out)
    return 0


if __name__ == '__main__':
    sys.exit(check_eligibility(os.environ) if sys.argv[1:] == ['eligible'] else main(os.environ))
