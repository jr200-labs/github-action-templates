# github-action-templates

Reusable GitHub Actions workflows _and_ canonical caller workflows shared across consumer orgs, including native Swift/Xcode macOS app CI.

## Configure a repository

Edit `.github/.shared-config.yaml` in the consumer. Choose a published
`shared-vX.Y.Z` tag for `ref`. Replace the example version below with that tag.

```yaml
ref: shared-v1.2.3
workflows: [hygiene, python, release]
```

Run `./scripts/sync-shared` and `./scripts/sync-shared --check`. Commit the
configuration, generated callers and any updated release configuration together.
The tag pins generated callers, nested shared actions and helper scripts.
Renovate proposes later tag updates. Editing `master` alone leaves pinned consumers unchanged.

| Task | Where to change it |
|---|---|
| Run checks on a PR | [One lint job](#one-lint-job-per-pull-request) runs by default with `hygiene`. Use `lint` only for overrides. |
| Choose a runner | [Runner profiles](#switching-runner-fleets) select the fleet for new runs. |
| Allow an upload | [Storage settings](docs/storage.md) grant individual categories on the default branch. The default is off. |
| Publish a version | [Draft releases](#draft-releases-and-recovery) wait for required publishers and asset verification. |

### Migrate existing consumers

Use one shared tag across the migration. Remove `consolidate-hygiene` and move
any `hygiene-checks.version-downgrades` value to `lint.version-downgrades`.
Run sync and check as above. Sync removes retired generated callers. Review
`bespoke_*.yaml` for duplicate checks because sync preserves these files.
Require `commitlint / commitlint` for hygiene and remove separate hygiene
requirements in the same change. Keep unrelated build and test requirements.

Template maintainers edit `consumers/` for generated files and
`.github/workflows/` for reusable jobs. See [AGENTS.md](AGENTS.md) for checks.

### Shared workflow channels

[Channel version pins](shared-channel-versions.json) record the published
release each numbered channel follows. Renovate groups the numbered channel
updates into one PR. **Promote workflow channels** runs after the pin changes
merge and moves the protected branches. Consumer workflows pick up the new
version on their next run. Organization assignments belong in private configuration.

Use a channel for the shared runtime version and an exact release for the
generated files. Choose a `caller-ref` that supports channel refs.

```yaml
ref: org-channel-2
caller-ref: shared-vX.Y.Z
workflows: [hygiene]
```

`caller-ref` keeps generated callers and vendored scripts stable when a channel
moves. Update it when generated files need to change. For GitHub-hosted Docker
builds that do not use the staging registry, set `docker-use-channel: true`
in `.github/.shared-config.yaml` and run `./scripts/sync-shared` once. Docker CI,
image publishing and their helper actions then follow the same channel as
other jobs. Keep the default for staging registry users because the registry
verifies the exact workflow release tag. Changing the runner profile does
not regenerate workflows. Remove the option and sync before switching to
staging registry authentication.

A repository that needs its own version can set `ref: shared-vX.Y.Z` and omit
`caller-ref`. Renovate can still bump that exact pin.

Before the first promotion, apply the `gat-org-promotion` branch ruleset to
`org-channel-1`, `org-channel-2` and `org-channel-3`. Require the release App
for branch creation, updates and deletion. Run **Promote workflow channels**
on `master` to retry the versions in the merged file. The refs must exist
before consumer workflows start using them.

### Renovate scheduling

Daily Renovate runs are spread across 16:01–16:59 UTC (01:01–01:59 JST).
`sync-shared` hashes the lowercase `owner/repo` identity with POSIX `cksum`
(without a trailing newline), takes the remainder modulo 59, and adds one
to obtain the minute within the 16:00 UTC hour. This keeps starts in the first
hour after 01:00 JST, avoiding minute zero and leaving at least five hours
before the intended 07:00 JST completion target (22:00 UTC). Collisions remain
possible. The target is planning headroom, not an enforced deadline: native
GitHub schedule delays can exceed five hours, and this change does not skip
or cancel late jobs. Enforcing a cutoff requires a separate dispatcher and
an explicit policy for late and unfinished work.
CI uses `GITHUB_REPOSITORY`; local sync uses the GitHub `origin` URL, accepting
HTTPS and SSH forms. Missing identity fails rendering rather than choosing a
shared default. Write and check modes use the same renderer, so drift checks
enforce the repository's slot. Renaming a repository requires another sync.

Consumers adopt staggering when they update their pinned shared tag and run
`scripts/sync-shared`. This adds no waiting job and uses no runner to delay a
run. Manual and artifact-triggered Renovate remain unchanged. GitHub's native
scheduler can still delay or drop events; staggering mitigates simultaneous
demand and does not guarantee start times. The template repository's own
daily Renovate schedule at 12:17 UTC is independent of the consumer slots.

Shared release configuration enables `always-update` so release PR files refresh
from the target branch even when release notes are unchanged. Consumers inherit
this policy when they adopt the corresponding shared ref and regenerate their
committed configuration; no repository-local override is needed.

### Draft releases and recovery

Adopt the shared ref and run `scripts/sync-shared`. Commit the generated
workflows and release configuration together. The `release` group sets
`draft` and `force-tag-creation` so tags remain available to builds and Go
consumers while GitHub keeps the previous published release visible.

Sync generates `release-artifacts.yaml` from the installed publishers.
Each component has its own draft. Before publishing, the workflow checks the
release SHA, tag, draft ID, selected publisher results and required assets.

Tag-only releases without a catalog finish inside Release Please. An eligible
single publisher can finish on its own runner. Multiple publishers, Docker
matrices and downstream notifications use a completion job. After publication,
that job sends up to two notifications at a time on the same runner, grouping
dependencies by destination. If notification delivery fails, the release stays
published. Check which destinations received the event before retrying.

In multi-package repositories, repository-wide publishers such as npm and
PyPI default to the root package. For a different owner or a repository
without a root package, map each publisher to its Release Please path in
.github/.shared-config.yaml. Cargo and Docker can select multiple packages.

```yaml
release-publishers:
  npm: [web]
  pypi: [client]
  cargo: [crates/server, crates/worker]
  docker: [crates/server]
```

Registry writes and Git tags can be visible before
GitHub publication.

Use **Re-run failed jobs** on the release-please run to preserve successful
publishers. A failed or cancelled publisher leaves its release in draft.
Dispatching release-please at a tag replays all publishers for that tag.
Check registry state before a full replay because some registries reject
duplicate versions. Custom publishers that listened for the old
`release-published` dispatch need a workflow call in the release graph.

### macOS releases

The `macos-app` workflow runs read-only validation on PRs. A trusted release
checks the draft ID and the tagged commit on the default branch before running
project code. Portable checks, native verification, packaging, feed signing
and verified release uploads share one Mac and one checkout. No Actions
artifact transfer, identity service or signing secret is needed on PRs.
Shared sync removes the retired `publish-macos-app` caller on upgrade.

The reusable workflow runs the provider's `macos-package` action so execution
budget accounting matches the workflow even before a consumer refreshes its
synced helper. Verification and packaging share the same 1200-second execution budget. Cooperative
native-capacity waits use `MACOS_BUILD_ADMISSION_FD`: the coordinator writes
9-byte `!cd` records containing `W` (waiting) or `R` (resumed) and a monotonic
timestamp. Only these waiting intervals pause the execution timer.
The supervisor subtracts pairs of child timestamps to measure wait durations;
it never compares the child's clock origin with its own. This supports the
system Python 3.9 supervisor and uv-managed Python on macOS.
Other commands retain the ordinary wall timeout; malformed or incomplete records
fail the build. Cancellation or timeout terminates the build process group.
The separate six-hour Actions watchdog bounds the total job lifetime, including
queue time. A queue request belongs to its running Actions process, and does
not resume after that process ends. Existing test and cleanup budgets remain
unchanged.

A release retry rebuilds the tagged source on the trusted Mac. If an existing draft
asset differs from the new build, publication stops. Inspect the draft before
retrying. See [the macOS release contract](docs/macos-release-reuse.md).

## Merge Policy

Consumer organizations can enforce default-branch protection centrally: rulesets require PRs, repo settings disable auto-merge by default + enable branch auto-delete, and the auto-merge check in `hygiene` fails CI if any caller workflow invokes `gh pr merge`, `--auto-merge`, or `gh pr review --approve`. Shared-ref auto-merge guardrails live in config for a future opt-in, but the feature is currently disabled.

## Important

**Read [GOTCHAS.md](GOTCHAS.md) before wiring up a new consumer.** It
covers cross-org secrets, GitHub Free plan limitations, App token quirks,
and other issues that are poorly documented upstream.

## References

- [AGENTS.md](AGENTS.md) — Consumer pattern, group catalogue, how to add new groups
- [GOTCHAS.md](GOTCHAS.md) — Cross-org reusable workflow & GitHub App gotchas
- [GitHub: Reusing Workflows](https://docs.github.com/en/actions/sharing-automations/reusing-workflows)
- [GitHub: Accessing Workflows](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository#allowing-access-to-components-in-a-private-repository)

### Runner reuse

Node CI runs integration scripts in the unit job by default. Set
`config.ci_inline_integration` to `false` in package.json for a clean runner.
External integration still takes precedence. Bundle checks reuse the build,
and selecting both Node groups produces one `ci-node` caller. Docker CI
checks Rust formatting in the existing image verification step. Repositories
requiring the old size-limit, integration or rust-format checks should move
those requirements to the corresponding unit or image check during adoption.

### One lint job per pull request

Select the hygiene group in the repository's shared configuration and run
`scripts/sync-shared`. It installs `lint.yaml` and removes retired generated callers.
Require `commitlint / commitlint` for hygiene. The optional `lint` mapping
selects individual checks. Omit it to use the group defaults.

For a small repository, select the hygiene group and set
`lint: {project: true}` to run `bash -euo pipefail scripts/ci-check` on the
same runner after mandatory checks. Use this for quick, unprivileged tests
on trusted runners. No publish credentials are passed. Keep installation
and test commands in the repository, with a 15-minute limit. Existing
language workflows remain independent. Remove a redundant group only
after checking its required status, coverage and push triggers.

The job checks out the consumer once. Independent policy scripts run two at a time
with separate logs and timings. Checks continue after an earlier failure. Any failure fails the job. Commits,
PR title and metadata, auto-merge policy, runner profiles, artifact retention
and generated workflow drift are mandatory. Scheduled maintenance runs separately.

```yaml
workflows: [hygiene, python, docker, release]
lint:
  version-downgrades: true
  dockerfile: true
  ruff: true
  release-please: true
```

These four flags are optional booleans. Version downgrade checks default on.
Docker groups enable recursive Hadolint, Python enables Ruff lint and format,
and the release group or a release configuration enables Release Please lint.
Ruff uses the version in `uv.lock` when available. Language jobs keep checks
that need installed project dependencies, including ESLint, mypy and Go lint.
Go, Python and Node callers delegate release configuration checks on PRs,
and the Python caller delegates Ruff.

A PR cannot switch off a check enabled on its base. Newly enabled Docker,
Ruff and release checks run on the migration PR. Version downgrade policy
comes from the base commit.

### Managed cache policy

Shared CI denies GitHub Actions storage by default on every runner profile.
See [the storage contract](docs/storage.md) for reviewed repository exceptions.
`GAT_MANAGED_CACHE=true` and a configured Zot staging registry can further restrict cache transfers.
Changing runner profiles never grants storage permission.

Keep compiler outputs in Bazel and layers in BuildKit. Rust Docker releases
stage the tested image and receipt in Zot and copy only the final image to
GHCR. Standalone crates publish directly with Cargo. Renovate keeps its cache
inside the job, so scheduled runs may perform more upstream lookups.
Use job summaries and local files by default. Benchmark archives require the
`benchmarks` category even when cache transfers are enabled. Mac release files
stay on the trusted runner until final release upload.

The lint job checks workflow YAML and local composite actions for known
storage actions, implicit caches and Docker cache exports. Run the check locally
from the templates checkout with
`GITHUB_REPOSITORY=jr200-labs/github-action-templates uv run --script scripts/lint-artifact-retention.py`.
The check cannot inspect arbitrary third-party code or prevent an API call in
a separate script. Require the hygiene check before merging and keep workflow
pins current. Existing caches and artifacts retain their expiry dates.

### Artifact retention

Artifact retention is capped at five days. The shared lint job scans every consumer workflow and local composite action, including bespoke workflows, and rejects implicit or longer artifact retention and uncapped Buildx records. The `hygiene` group installs scheduled cleanup of artifacts older than five days from completed runs; manual runs default to a dry run. GitHub organization/repository retention settings must also be reconciled: workflow changes do not alter existing artifacts or erase already accrued storage billing. Release assets belong in releases rather than PR workflow artifacts.

The `release` group installs daily release-asset cleanup. Superseded assets expire after 14 days; the current release, the newest stable and prerelease for each versioned component, drafts, immutable releases, and explicitly protected tags are preserved. Release records and Git tags remain. Add versions still needed by deployments or other projects to `.github/release-asset-retention.json`, for example `{"protected_tags": ["v1.2.3"]}`. Unknown non-versioned tag families are preserved conservatively. Manual runs default to dry run. This release-asset cleanup is separate from Actions storage billing and its five-day artifact ceiling.

Both cleanup scripts stream timestamped progress to stderr immediately: inventory pages, candidate names/IDs/bytes, preservation decisions, deletions and verification. Pending API requests report a heartbeat every ten seconds and use a 30-second socket timeout. The final JSON receipt remains on stdout, so `> receipt.json` captures the result while progress stays visible. Tokens and request headers are never logged.

Actions artifact cleanup tolerates delayed deletion visibility: after one DELETE,
it checks absence immediately and retries GET after waits of 1, 2 and 4 seconds.
It counts reclaimed bytes only after absence is confirmed. Persistent visibility
or an API error still stops cleanup before the next deletion.

Manual `--apply` prints the exact deletion plan (IDs, names, release tags where applicable, sizes and total bytes) and requires typing `yes` before any deletion. Declining or EOF cancels with a JSON receipt and zero deletions. Noninteractive apply fails unless `--yes` is explicitly supplied. Automated workflows use `--apply --yes`; dry runs never prompt. The confirmed candidate inventory remains fixed and is revalidated before deletion.

Authentication uses `GH_TOKEN`, then `GITHUB_TOKEN`. Interactive manual runs without either token can reuse the existing local GitHub CLI login for `github.com`; credentials stay in memory and CLI output is captured without logging it. CI/noninteractive runs require an explicit environment token and never consult the local login. SSH Git keys alone cannot authorize REST API deletion. Cleanup does not log in, upload SSH keys, read private key files, or change accounts automatically.

To rank live Actions storage by repository, run `python3 scripts/report-actions-storage.py --owner YOUR_ORGANIZATION` from this templates checkout. It uses the same interactive authentication, paginates organization repositories and their artifacts directly, and prints live counts, MiB and bytes older than five days. It only makes GET requests. Add `--json` for a machine-readable report. Unreadable repositories are reported and produce a nonzero exit status; they are excluded from verified totals. These are current artifact bytes, not accrued billing, release assets, caches or package storage.

Publication-triggered Renovate runs filter by exact dependency name (`depName`)
while preserving the enabled/disabled policy from presets and repository rules.
They disable unrelated dependencies without re-enabling alternate scanners or
dependencies deliberately disabled by a consumer.

## Image source metadata

The Docker publisher supplies `SOURCE_REVISION` and `SOURCE_DIRTY` build arguments
from the actual checked-out Git tree, for both architectures. These reserved
arguments override caller-supplied values. They identify source, not the workflow
trigger commit; release and manual checkout refs can differ from that commit.
Dockerfiles may opt in with matching `ARG` declarations and embed the values in
their application's build metadata. Missing metadata must remain unknown.
No new labels, credentials or publication permissions are required.

## Rust CI

The `rust` group generates a CI workflow with Bazel enabled by default.
Commit a pinned `.bazelversion`, `MODULE.bazel`, `MODULE.bazel.lock`, and
`rules_rust` targets before syncing the group. The workflow runs formatting
and uses Bazel for builds, Clippy, and tests. The default target pattern is
`//...`. Set a narrower list or temporarily select Cargo in
`.github/.shared-config.yaml`:

```yaml
workflows:
  - rust
rust-bazel: true
rust-bazel-targets:
  - //:tool
  - //:tool_test
```

For a Bazel Rust and macOS app consumer with a configured portable command,
set `rust-macos-portable: true` to share the Linux build on PRs. The portable
command receives the local Bazel output directory as `GAT_PORTABLE_BAZEL_BIN`.
See [macOS verification](docs/macos-release-reuse.md).

Set `rust-bazel: false` to retain the Cargo build, lint, and test steps.
Shared Cargo CI sets `debug = "line-tables-only"` and `incremental = true`
for the dev profile. On Linux and macOS it also sets
`split-debuginfo = "unpacked"`. Cargo's test profile inherits these settings
unless it supplies its own. Incremental files can be reused within the CI job.
Existing generated workflows continue using Cargo until synced. Configure any
shared remote Bazel cache on the runners or in the repository's Bazel settings.
Outside managed mode, the Rust workflow can restore Bazel archives and save
them from the default branch when runner caches are unavailable.

## Rust release images

Add `rust-release-image` to the repository's `.github/.shared-config.yaml` and
run `./scripts/sync-shared` with a released GAT ref. The group installs
`.shared/install-ci-bazel.sh` and `.shared/build-bazel-release.sh`. The existing
`docker` and `docker-ci` groups handle publication and PR checks.

Keep `.bazelversion` and `.bazel-checksums` beside the Bazel workspace files.
The installer verifies the selected Linux amd64 or arm64 download against
its pinned SHA-256. Include both synced scripts and the pins in the Docker
build context, and install Bazel from the workspace root with
`bash .shared/install-ci-bazel.sh /usr/local/bin/bazel`.

Declare the executables in `.bazel-release`, one Bazel label, path relative to
`bazel-bin`, and exported filename per line.

```text
//:service service service
//tools:probe tools/probe probe
```

Run `bash .shared/build-bazel-release.sh /out` from the workspace root. It
builds all declared targets in one optimized invocation with strict lockfile
handling and exports the executable files to the new output directory.

To skip optimizer work on a measured slow Rust test executable, load
`unoptimized_rust_test_flags` from `//.shared/bazel:rust_test_flags.bzl` and
pass `rustc_flags = unoptimized_rust_test_flags()` to that `rust_test` target.
The helper applies in Bazel's optimized mode and preserves that mode's debug
assertion setting. Keep the synced `.shared/bazel/` package in Docker inputs
when a target loads it.

### Reuse a hosted release PR image

For a single root Dockerfile with built-in tests, use the `docker-ci` and
`docker` groups on GitHub-hosted runners. Set `release-pr-bot-id` in
`.github/images.yaml` to the numeric GitHub user ID of the release bot.
Approve [storage.docker-images](docs/storage.md) on the default branch and
select one native platform in `DOCKER_IMAGE_PLATFORMS`. Keep enough room
for all release attempts during retention. No cache permission is needed.

Use this mode only when the image depends on tracked files, pinned inputs
and its platform. The build uses a Git archive without Git history, external
build arguments or secrets. Put smoke checks in the final Dockerfile stage.
The image revision label records the tested PR head. The release tag and
image pin record the squash commit.

Only a same-repository bot release PR can upload the tested layout. The
publisher matches a successful CI run, its attempt, the protected parent
and the entire Git tree. Only changes to the root release manifest and
changelog qualify. A mismatch falls back to the trusted release build.
A missing or invalid selected artifact stops publication. Check the
discovery log for the selected run and compare the final registry digest
with the digest printed by PR verification.

### Build Rust once for CI and release

Start with [the runnable example](examples/rust-image). Use a released
shared ref containing these files. Declare `rust`, `rust-release-image`,
`docker-ci` and `docker` in the shared config. Keep existing release and
hygiene groups. Run the following in the consuming repository after adding
the catalog and committing the Bazel lockfile.

```bash
bash scripts/sync-shared
bash scripts/sync-shared --check
python3 .shared/check-docker-images.py
```

Use one `rust` mapping at the root of `.github/images.yaml`. List test suites
or patterns in `unit-targets`. List the Docker stages that execute tests in
`integration-targets` so the verifier bypasses their result cache. Each image
names its runtime stage in `ci-build-target` and smoke stage in `ci-smoke-target`.
The runtime must depend on the integration result, for example by mounting
the success marker from that stage. Run smoke checks in a separate stage
based on `gat-image`. Build every runtime in the catalog from `gat-rust-bundle`.
Buildx supplies those named contexts. Direct docker build lacks them.

Keep a single `ci-rust-inputs` stage in the root Dockerfile with Python 3,
Bazel, Bash, compiler prerequisites, the checked-out sources and the shared
build helper at /src. Include .shared/run-rust-tests.py in your build context.
Use the optional .bazel-ci-artifacts manifest for integration executables
mounted from /out/ci. Copy only the required runtime files from /out.
Pass SOURCE_REVISION to packaging, keeping it outside compiler inputs.

One Bake invocation selects the unit and smoke targets. Its compile target
builds optimized binaries, Clippy checks and the configured Rust test targets.
The unit stage executes the test binaries from their Bazel runfiles trees.
The runner supports conventional main-workspace rust_test targets with
default arguments and standard size timeouts. Check parity for new consumers.
Put custom command lines, services and ignored tests in the integration stage.

The runner profile determines how Rust images reach the publisher. Use the
same runner type for verification and publication. Set `DOCKER_IMAGE_PLATFORMS`
to the single native platform, such as `linux/amd64`.

GitHub-hosted runners use a per-job builder and GHCR. Verification works
without storage. To promote tested OCI layouts and proofs on hosted runners,
approve storage.docker-images with enough space for the full snapshot.
Actions cache transfers require separate storage.cache approval. The publisher selects
a successful push for the release SHA and downloads its exact run attempt.
It checks each image identity, transfers the verified digest to GHCR and
passes it to the existing release publisher. If the artifact has expired,
rerun all jobs on that original push before retrying publication.

Self-hosted runners use Zot for Rust images.
Set `ci-managed-buildkit: true` in `.github/images.yaml` to require the shared
builder for same-repository PRs, branch dispatches and default-branch pushes.
Missing runner configuration or a failed connection stops verification. Check
the job summary for the builder selection. Fork PRs and tag dispatches stay
isolated. To benchmark a PR, dispatch its branch and check for managed BuildKit.
PRs and feature-branch dispatches have read-only remote Bazel access. Configure
the protected default-branch cache writer and the organization Zot registry.
Native publishing
requires the selected platform to match the runner. A successful default-branch
push records an OCI digest per image. Release dispatch matches repository,
commit, run attempt and platform and copies those digests. Missing proof stops
publication. Never rebuild images in the release workflow.

Docker CI on X64 runners opts into the shared Rust builder by adding
`FROM ${GAT_RUST_BUILDER} AS ci-rust-inputs-prebuilt` to the root Dockerfile.
Declare the build argument before the first `FROM` and copy the same sources
as `ci-rust-inputs`. Keep `ci-rust-inputs` for local builds outside CI.

GAT release CI publishes `ghcr.io/jr200-labs/gat-rust-builder` on GitHub's
hosted runner. It builds and verifies the toolchain with networking disabled
for the final probe. Unchanged builder inputs reuse the previous image digest.
Each immutable release carries `rust-builder.json` with that digest. A
mutable registry tag cannot change the image selected by a published release.

The first package push may create a private package. Set the package
visibility to **Public** once, then rerun the release workflow. The workflow
checks anonymous access before publishing the release.

Consumers pull the digest from GHCR by default. Set the Actions variable
`GAT_RUST_BUILDER_REGISTRY` to an OCI pull-through registry to use a mirror.
An existing `DOCKER_STAGING_OIDC_REGISTRY` is also used as a default mirror
when configured. The mirror must allow reading
`jr200-labs/gat-rust-builder` and preserve upstream digests.

See [verification instructions](docs/rust-build-ci.md).

### Upgrading GAT with Zot staging

On same-repository Rust PRs that update the shared pin or Docker workflows,
CI compares the annotated Git tag and commit with the immutable release
identity returned by the running Zot verifier over TLS. The preflight
needs no credentials. An unverified tag or mismatched SHA blocks CI.
The staging endpoint also checks the job's GitHub OIDC identity and
repository permissions during release writes and reads.

Repository administrators enable immutable releases, protect shared tags, and
set `GAT_RELEASE_APP_ID` to the approved release App's ID. The release App
needs repository Administration read access to verify the policy. Only the
release App may create shared tags. A separate ruleset blocks tag updates
and deletions.

For the initial cutover, publish a fresh immutable release and coordinate the
Zot rollout with consumer pin updates. Earlier mutable pins cannot stage
images after the Zot policy changes.

Each future legitimate release passes the same live verification. GAT publishes
the builder digest before making the release available to consumers.


## Docker CI

Opt into `docker-ci` for production-image validation on pull requests. Sync the
released group to install `ci-docker.yaml` and `.shared/check-docker-images.py`.
The canonical caller uses the shared `ci_docker.yaml` reusable with contents-read
permission and the configured default runner. It builds and smoke-tests images
without registry login, publication or artifact uploads. The ten-minute PR job limit includes smoke
tests. Manual runs on the default branch have a 30-minute limit for cold cache
setup. Docker, Buildx, Python 3 and yq must be installed on the runner.

The verifier uses `.github/images.yaml`, the same catalog as publication. Without
a catalog, it builds `Dockerfile` or `docker/Dockerfile` with the repository root
as context. Catalog entries support `dockerfile`, `context`, `build_contexts`
(newline-delimited named contexts), and an optional `smoke-test` argv array:

```yaml
images:
  - name: example-service
    dockerfile: Dockerfile
    context: .
    smoke-test: [./scripts/smoke-image]
```

GAT builds each image with a unique local tag, appends that tag as the final
argument to the smoke command, and removes the image on success or failure.
Smoke commands execute directly without shell interpolation; consumer scripts
own application-specific assertions and must remove containers they start.
Build or smoke failures fail the check. The catalog is validated before any build.

## Renovate rebase policy

The shared preset uses `rebaseWhen: auto`. On repositories that permit merging
an otherwise passing PR behind the base branch, Renovate rebases for conflicts
instead of rebuilding every remaining branch after each merge. This lets a
maintenance batch collect ready dependency updates before its combined release.
Repositories requiring up-to-date branches retain Renovate's automatic freshness
handling. Existing repository overrides remain authoritative; this does not
change branch protection, required checks, merge approval or automerge policy.

Scheduled, manual and publication-triggered discovery inherit this setting.
The targeted workflow preserves repository policy rather than forcing a rebase
mode. Explicit rebase requests remain available when a particular PR needs one.
See [Renovate's rebaseWhen documentation](https://docs.renovatebot.com/configuration-options/#rebasewhen).

Consumers extending the unpinned shared preset receive the change on their next
Renovate configuration refresh after merge. Consumers pinning the preset to a
Git ref must update that ref. No consumer workflow synchronization is needed for
this preset-only change.

## Renovate Cargo and Bazel lockfiles

The shared workflow groups Cargo minor and patch updates into a Rust PR and
refreshes `MODULE.bazel.lock` after Renovate writes `Cargo.lock`. The refresh
uses the repository's checked-in `.bazelversion` and `.bazel-checksums`. Cargo
projects without a root Bazel lockfile skip this step.

## Renovate blocked update notifications

The reusable Renovate workflow annotates existing PRs when its structured report
says updates are blocked, or the standard PR table still proposes a different
version from the latest eligible target. The managed section shows each package,
the version proposed in the PR, the latest policy-eligible target, and an action.
Titles stay unchanged. A `renovate-blocked` label makes affected PRs searchable.
A bot comment notifies subscribers when the reason or target changes; identical
observations do not create repeat comments. A successful run clears the managed
section and label and marks the previous notification resolved.

Reporting runs for scheduled, manual and publication-targeted updates, before
branch repair helpers run. It only touches open PRs owned by the same bot and
included in the current repository report. Missing or invalid report evidence
fails the step; an unobserved branch is never assumed recovered. Custom PR
bodies that cannot be read show an unknown proposed version. The notifier does
not count skipped releases or infer cross-PR dependencies absent from the report.

Keep trusted automation authors in each consumer's own `renovate.json`, using
`gitIgnoredAuthors` with exact reviewed email addresses. Confidential identities
belong in private consumer configuration, never the public shared preset,
workflow, fixtures, or documentation. This permits Renovate to overwrite those
automation commits on a later update; human authors should remain protected.
The notifier reports a generic external-edit reason and never copies author
identities or raw run logs into PRs or comments.

### Portable macOS preflight and capacity waits

App packaging config accepts an optional `portable` argv, for example
`["uv", "run", "--locked", "python", "scripts/check-portable.py"]`. The shared
workflow runs it on the default Linux runner before requesting a Mac for PR
or manual validation. Only the verified commit ID crosses runners. A Mac
checks that ID against HEAD before reusing the result. Sync skips the Linux
job for apps without portable checks. Trusted publication verifies the actual
tag in one Mac workspace and uploads only final release assets.

Provisioned full Apple verifiers own their execution deadlines after admission.
Their Actions job/step lifetime allows up to six hours for queueing and execution;
this watchdog does not enlarge the verifier execution budget. Direct Swift
verification retains its original bound. Canonical PR callers cancel superseded
runs for the same PR/ref; macOS release publications retain their runs.

## Renovate transitive dependency coverage

The App installation token explicitly requests `vulnerability-alerts: read`
(GitHub's **Dependabot alerts: Read-only** repository permission). This is distinct
from `security-events` and is unavailable on `GITHUB_TOKEN`. The App registration
must grant that permission, and each installation must accept any pending
permission change. If token creation fails after adding this request, check the
App's repository permissions and the organization's installed-App approval;
requesting a permission in YAML does not grant it to the App. Keep Dependabot
alerts enabled. Retain Dependabot security PRs until an actual Renovate run proves
it can read alerts and propose a security fix.

The `pep621` manager checks declared Python dependencies. Security alerts let it
also target vulnerable transitive dependencies in `uv.lock`. A denied alert read
is a workflow failure, rather than a successful run with reduced coverage.
Report diagnostics retain the permission warning without logging tokens or alert
payloads.

Python lockfile maintenance runs on Mondays, updating indirect versions within
manifest constraints even when no manifest dependency changes. The full-day
window includes the canonical daily schedule; Renovate's default Monday-before-4am
window does not. Other managers retain their existing disabled maintenance policy.
Repositories extending `default.json` by branch receive this preset change on the
next run after merge; pinned consumers need a reviewed preset/ref update. The
reusable Renovate workflow tracks master, so its token request and failure policy
apply to callers after merge without modifying copied caller workflows. No
security fix has been verified merely because this configuration passes tests.

The reusable `lockfile-maintenance` input defaults to `auto`,
which follows the repository's maintenance policy on broad runs and skips
standalone maintenance when an exact dependency list is supplied. Use
`disabled` to skip it on any run, or `inherit` to follow the repository policy
on a targeted run. Lockfile updates for individual dependency upgrades and
security alerts still run.

## Scotty iOS verification actions

App-owned jobs can compose the actions under `actions/` and pin each `uses`
reference to the same released shared tag or commit. Keep runner selection,
required check names, test commands, test budgets and acceptance triggers in the
app workflow.

- `scotty-metal-toolchain` checks the active Xcode and uses Scotty's typed
  installer when available. It also works in build-only jobs.
- `scotty-ios-simulator` leases a simulator and compiler workspace for a single
  executable in the checkout. The executable receives `IOS_SCHEME` and Scotty's
  destination, compiler and results paths. Use `disposable: 'true'` when the test
  requires a fresh simulator.
- `xcode-test-timings` reads `.build/ci-build.log` and `.build/ci-test.log` in the
  Actions checkout. The command should append `CI command elapsed: <seconds>s`
  on phase completion and preserve XCTest's case output. Run it even on test
  failure to report incomplete phases. Optional budget inputs make missing or
  over-budget evidence fail the check.
- Keep iOS diagnostics on disk by default. `retain-ios-evidence` requests an
  optional upload only for selected files. It requires the `diagnostics` grant.
  The local size check defaults to 10 MiB. `ACTIONS_EVIDENCE_MAX_MIB` changes
  that check only. The [storage policy](docs/storage.md) still enforces the
  repository allowance, per-upload size and retention limits.

### Switching runner fleets

`RUNNER_PROFILES` maps profile names to registered labels for `default`,
`heavy` and `macos` jobs. Set `RUNNER_PROFILE` to one of the declared names
and start a fresh run. For example, an organization with `hosted` and
`self-hosted` can switch between them without editing workflow files.
A repository override shadows the organization variable. Restrict local
runners to trusted code. Both fleets depend on GitHub Actions scheduling.

When enforcing `.github/runner-policy.json`, use a `profiles` map matching
the approved fleets. A single pinned profile prevents switching. Confirm the
target fleet has the required services and secrets. Complete a release on
the fleet that verified it, or repeat verification at the exact SHA.
Switching never grants storage access.

### Same-runner checks

Node runs lint and unit tests together before building. Python shares one
synced environment between mypy and pytest. Go overlaps lint and tests on
managed caches and keeps the lint action for runners using its remote cache.
Set the Actions variable GAT_CHECK_WORKERS to 1 for projects whose commands
modify the same files. The default is 2, with a maximum of 4 and a further
limit from CPU affinity. Each batch reports individual outcomes, durations
and elapsed time. Compare those summaries alongside job queue times when
tuning a pool.

Use actions/run-checks for independent commands with trusted argument arrays.
Keep builds, publishing, shared environment changes and actions that need
other steps' outputs in ordinary ordered steps.

### Parallel image checks on one runner

Set `ci-workspace-check: [./scripts/check-workspace]` in `.github/images.yaml` to run a repository command once alongside image verification on the same runner. The job requires both the workspace check and all image checks to pass.

Set `ci-image-parallelism: 2` in `.github/images.yaml` to build and smoke
up to two catalog entries concurrently inside the Docker CI job. Without an
override, independent image checks use two workers on Linux with at least
four available CPUs and 8 GiB available memory, accounting for cgroup v2
limits. Unknown capacity or a concurrent workspace check defaults to one. Each entry retains its own image tag, layer-cache directory and smoke
command. Any failed build or assertion fails the job.

In `.github/.shared-config.yaml`, set `docker-ci-ghcr-read: true` for private
GHCR base images and `docker-ci-timeout-minutes` to the measured cold-build
budget. Sync the callers after changing either setting.

Set `docker-ci-paths-ignore` in the shared config to a list of GitHub Actions
path patterns for files that neither the image nor the workspace checks consume.
PR image checks and combined default-branch push jobs skip events whose
changed files all match. Mixed edits and manual dispatch still run. Use event-level filters
when branch protection permits the image check to be absent.

### Standalone Node integration CI

Add `node-integration` to `workflows` in `.github/.shared-config.yaml` and
run `scripts/sync-shared`. Pin Node in `.node-version` and pnpm in
`package.json`'s `packageManager`. The workflow installs the frozen lockfile
once on the default runner profile and runs on pull requests, pushes to
`main` or `master`, and manual dispatch. Set `node-integration-push-paths` to
a nonempty list of GitHub Actions path patterns to narrow push coverage.
If the repository also opts into `node` or `node-size-limit`, shared sync
turns off the integration job in that caller.

Define these package scripts:

| Script | When it runs |
| --- | --- |
| `test:integration` | Required. Runs after setup, even when the smoke step failed. |
| `test:integration:prepare` | Optional. Prepares fixtures and builds any shared test inputs once. |
| `test:integration:smoke` | Optional. Runs first on pull requests. |
| `test:integration:fixture-key` | Optional with `prepare`. Prints one lowercase SHA-256 covering all inputs that affect the cached bundle. |

Build or validate the immutable cache bundle at `GAT_INTEGRATION_FIXTURES`.
The prepare script sees `GAT_INTEGRATION_FIXTURES_HIT=true` on an exact hit
and still runs. Keep databases, logs and credentials out of the bundle.
The main script sees `GAT_INTEGRATION_SMOKE_PASSED=true` when the smoke
script succeeds and can omit those same cases. `GAT_INTEGRATION_EVENT` identifies the
trigger, and `GAT_INTEGRATION_SELECTION` carries the optional manual
selection as data. Write failure evidence to `GAT_INTEGRATION_ARTIFACTS`;
the job uploads it on failure only with a `test-reports` grant. Approved
retention is one day by default and at most five days. The job has a 25-minute timeout.

### Published image pins

For a versioned image with an explicit `success-tag-prefix`, the Docker
publisher records the top-level manifest digest in a second Git tag on the
same source commit. For example, a prefix of `runtime-image` produces
`runtime-image-v1.2.3` and `runtime-image-pin-v1.2.3+sha256.<64 lowercase hex digits>`.
The second tag carries the digest as SemVer build metadata. Read the
digest from the tag name. The target commit identifies the source code.

Consumers can use Renovate's GitHub tags datasource with repository read
access. Match the entire pin tag, require a full digest and keep existing
pins when the tag is absent. A retry must agree with the published digest
and source. Publish a new version to change either.

### Helm OCI releases

For a single-component release, enable the `helm-oci` group and put the
relative path of one chart (for example `charts/example`) in
`.github/helm-oci.txt`. Match its directory and chart name. The shared
release dispatch packages that tag as X.Y.Z and publishes to
`oci://ghcr.io/<owner>/charts/<name>` using the workflow token. The manual
trigger accepts the same stable release tag. For public consumers, enable
public visibility on the package and verify an anonymous pull.

## Apple runners

Start each native Mac job with `actions/check-apple-runner`. The job requires native arm64, macOS 27+ and selected Xcode 27+. The hosted profile uses `xcode-27`. Scotty stays on `whengas-macos` and needs local OS and Xcode updates. Set `require-ios-runtime` for simulator tests where the caller delegates destination selection. The scheme resolver still checks compatibility. Keep portable work on Linux.
