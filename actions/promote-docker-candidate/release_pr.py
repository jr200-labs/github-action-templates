"""Hosted, single-image release PRs. Trust the bot run only for an identical squash tree."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from promote import DIGEST, SHA, gh_json


def git(*args):
    return subprocess.check_output(['git', *args], text=True).strip()


def catalog():
    config = json.loads(subprocess.check_output(['yq', '-o=json', '.', '.github/images.yaml']))
    bot = config['release-pr-bot-id']
    image, = config['images']
    if (type(bot) is not int or bot <= 0 or set(config) - {
            'release-pr-bot-id', 'images', 'ci-cache', 'ci-managed-buildkit'}
            or set(image) - {'name', 'dockerfile', 'context', 'component', 'success-tag-prefix'}
            or image.get('context', '.') != '.' or image.get('dockerfile', 'Dockerfile') != 'Dockerfile'
            or not re.fullmatch(r'[a-z0-9][a-z0-9._-]*', image['name'])):
        raise ValueError('Release PR reuse requires one plain root Dockerfile with built-in tests')
    return bot, image


def output(**values):
    with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
        for key, value in values.items():
            print(f'{key}={value}', file=out)


def prepare(env):
    bot, _ = catalog()
    event = json.loads(Path(env['GITHUB_EVENT_PATH']).read_text())
    pr = event['pull_request']
    branch = event['repository']['default_branch']
    head = pr['head']['sha']
    if (pr['head']['repo']['full_name'] != env['GITHUB_REPOSITORY']
            or pr['base']['ref'] != branch or pr['user']['id'] != bot
            or event['sender']['id'] != bot
            or not pr['head']['ref'].startswith(f'release-please--branches--{branch}')):
        return
    if env.get('GAT_ALLOW_DOCKER_IMAGES') != 'true':
        raise ValueError('Enable storage.docker-images on the protected default branch first')
    if (not SHA.fullmatch(head) or git('rev-parse', 'HEAD^{tree}') != git('rev-parse', head+'^{tree}')
            or git('show', '-s', '--format=%P', head) != pr['base']['sha']):
        print('::warning::Release PR is behind its base. Using normal Docker verification.')
        return
    output(path=tempfile.mkdtemp(dir=env['RUNNER_TEMP']), revision=head)


def build(env):
    _, image = catalog()
    name, revision = image['name'], env['PR_REVISION']
    arch = {'X64': 'amd64', 'ARM64': 'arm64'}[env['RUNNER_ARCH']]
    dest = Path(env['PR_DIRECTORY']) / hashlib.sha256(name.encode()).hexdigest()
    dest.mkdir(parents=True)
    # Build tracked inputs only. Neither the synthetic merge SHA nor the later
    # squash SHA is part of the build context.
    with tempfile.TemporaryFile() as context:
        subprocess.run(['git', 'archive', '--format=tar', revision+'^{tree}'], stdout=context, check=True)
        context.seek(0)
        subprocess.run([
            'docker', 'buildx', 'build', '--builder', env['BUILDER'], '--platform', 'linux/'+arch,
            '--provenance=false', '--sbom=false', '--progress=plain',
            '--label', 'org.opencontainers.image.source='+env['GITHUB_SERVER_URL']+'/'+env['GITHUB_REPOSITORY'],
            '--label', 'org.opencontainers.image.revision='+revision,
            '--output', f'type=oci,tar=false,dest={dest}/image', '-',
        ], stdin=context, check=True)
    manifest, = json.loads((dest / 'image/index.json').read_text())['manifests']
    digest = manifest['digest']
    if not DIGEST.fullmatch(digest):
        raise ValueError('Invalid OCI manifest digest')
    (dest / 'proof.json').write_text(json.dumps(dict(name=name, architecture=arch,
                                                      revision=revision, digest=digest)))
    print(f'Verified {name} for release PR {revision} on linux/{arch}: {digest}')


def select(env):
    bot, image = catalog()
    repo, branch, revision = env['GITHUB_REPOSITORY'], env['DEFAULT_BRANCH'], env['RELEASE_SHA']
    if (env['GITHUB_EVENT_NAME'] != 'push' or env['GITHUB_REF'] != 'refs/heads/'+branch
            or revision != env['GITHUB_SHA'] or not SHA.fullmatch(revision)
            or git('rev-parse', 'HEAD') != revision
            or json.loads(env['IMAGE_MATRIX'])['include'] != [image]):
        raise ValueError('Expected the exact default-branch release and image')
    release = gh_json(f'repos/{repo}/git/commits/{revision}')
    parent, = release['parents']
    tree = release['tree']['sha']
    # Only release metadata may differ from the protected parent. In particular
    # the PR cannot replace the workflow, build inputs or trusted bot ID.
    files = gh_json(f'repos/{repo}/commits/{revision}')['files']
    if not files or any(f['status'] != 'modified' or f['filename'] not in {
            '.release-please-manifest.json', 'CHANGELOG.md'} for f in files):
        print('::warning::Release includes source changes. Building from the release commit.')
        return
    runs = gh_json(f'repos/{repo}/actions/workflows/ci-docker.yaml/runs?event=pull_request&per_page=100')
    for run in runs['workflow_runs']:
        head = run['head_sha']
        if (run['event'] != 'pull_request' or run['status'] != 'completed'
                or run['conclusion'] != 'success' or run['path'] != '.github/workflows/ci-docker.yaml'
                or (run.get('head_repository') or {}).get('full_name') != repo
                or (run.get('actor') or {}).get('id') != bot
                or not (run.get('head_branch') or '').startswith(f'release-please--branches--{branch}')
                or not SHA.fullmatch(head) or any(type(run[k]) is not int or run[k] < 1
                                                 for k in ('id', 'run_attempt'))):
            continue
        commit = gh_json(f'repos/{repo}/git/commits/{head}')
        if commit['tree']['sha'] == tree and [p['sha'] for p in commit['parents']] == [parent['sha']]:
            output(**{'run-id': run['id'], 'attempt': run['run_attempt'], 'pr-sha': head})
            print(f"Reusing Docker CI run {run['id']} attempt {run['run_attempt']} for tree {tree}")
            return
    print('::warning::No trusted PR build matches the release tree. Building from the release commit.')


if __name__ == '__main__':
    import sys
    {'prepare': prepare, 'build': build, 'select': select}[sys.argv[1]](os.environ)
