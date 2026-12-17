# github-action-templates

Reusable GitHub Actions workflows _and_ canonical caller workflows shared across consumer orgs, including native Swift/Xcode macOS app CI.

## Two halves

- **`.github/workflows/`** — *reusable* workflows (`workflow_call`). Each implements one piece of CI/release machinery. Consumer repos call these via `uses:`.
- **`consumers/`** — *caller* workflows. Each consuming repo declares groups in `.github/.shared-config.yaml`; `scripts/sync-shared` installs the matching caller files into `.github/workflows/`. Files are copied verbatim except for the repository-derived Renovate cron described below. A `drift-check` job in the `hygiene` group fails CI on any divergence. **Don't hand-author caller workflows.** See [AGENTS.md](AGENTS.md) for the full pattern.

Consumer repos should pin `.github/.shared-config.yaml` to a `shared-vX.Y.Z`
tag via `ref:`. Renovate tracks that pin and opens dedicated update PRs, so
shared workflow drift does not ride along with unrelated feature changes.
GAT releases the next `shared-vX.Y.Z` tag automatically when canonical
consumer workflows or shared files change on `master`, including a GitHub
Release with generated notes.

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

The single `macos-app` workflow validates ordinary code PRs and publishes releases.
Release Please version-bump PRs run full verification and retain an immutable
app archive. The release dispatch promotes that archive only when its complete
Git tree matches the tag, signs the update feed on macOS when configured, and
publishes from the default fleet. It runs no build or test commands. Manual runs
publish when `publish-release` is true; validation-only manual runs prepare proof.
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

See [release preparation and artifact promotion](docs/macos-release-reuse.md).
Publication and its retries reuse five-day artifacts; missing proof fails clearly
instead of implicitly rebuilding or repeating verification.

## Merge Policy

Consumer organizations can enforce default-branch protection centrally: rulesets require PRs, repo settings disable auto-merge by default + enable branch auto-delete, and the `lint-no-auto-merge` workflow in `hygiene` fails CI if any caller workflow invokes `gh pr merge`, `--auto-merge`, or `gh pr review --approve`. Shared-ref auto-merge guardrails live in config for a future opt-in, but the feature is currently disabled.

## Important

**Read [GOTCHAS.md](GOTCHAS.md) before wiring up a new consumer.** It
covers cross-org secrets, GitHub Free plan limitations, App token quirks,
and other issues that are poorly documented upstream.

## References

- [AGENTS.md](AGENTS.md) — Consumer pattern, group catalogue, how to add new groups
- [GOTCHAS.md](GOTCHAS.md) — Cross-org reusable workflow & GitHub App gotchas
- [GitHub: Reusing Workflows](https://docs.github.com/en/actions/sharing-automations/reusing-workflows)
- [GitHub: Accessing Workflows](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository#allowing-access-to-components-in-a-private-repository)

### Consolidated PR hygiene

After syncing to a shared ref that supports consolidation, set
`consolidate-hygiene: true` in `.github/.shared-config.yaml` and run
`scripts/sync-shared`. The `hygiene` group runs commit validation, PR metadata,
Docker pin downgrades, auto-merge policy, runner and artifact policy, and
shared workflow drift in the same job and reports each result.

The job keeps the `commitlint / commitlint` check name. Before enabling
consolidation, confirm branch protection only requires that check for hygiene,
or move the other hygiene requirements to it. Repositories using the separate
check names can continue using the existing callers during rollout.

The consolidated job runs applicable checks by default. To skip the Docker
pin downgrade check, set the following in the shared configuration on the base
branch.

```yaml
consolidate-hygiene: true
hygiene-checks:
  version-downgrades: false
```

Conventional commits, PR metadata, workflow policies, and shared drift are
always checked on pull requests. Scheduled hygiene workflows and
language-specific lint in language CI continue to use their existing triggers.

Artifact retention is capped at five days. The universal runner-policy check also scans every consumer workflow and local composite action, including bespoke workflows, and rejects implicit or longer artifact retention and uncapped Buildx records. The `hygiene` group installs scheduled cleanup of artifacts older than five days from completed runs; manual runs default to a dry run. GitHub organization/repository retention settings must also be reconciled: workflow changes do not alter existing artifacts or erase already accrued storage billing. Release assets belong in releases rather than PR workflow artifacts.

The `release` group installs daily release-asset cleanup. Superseded assets expire after 14 days; the current release, the newest stable and prerelease for each versioned component, drafts, immutable releases, and explicitly protected tags are preserved. Release records and Git tags remain. Add versions still needed by deployments or other projects to `.github/release-asset-retention.json`, for example `{"protected_tags": ["v1.2.3"]}`. Unknown non-versioned tag families are preserved conservatively. Manual runs default to dry run. This release-asset cleanup is separate from Actions storage billing and its five-day artifact ceiling.

Both cleanup scripts stream timestamped progress to stderr immediately: inventory pages, candidate names/IDs/bytes, preservation decisions, deletions and verification. Pending API requests report a heartbeat every ten seconds and use a 30-second socket timeout. The final JSON receipt remains on stdout, so `> receipt.json` captures the result while progress stays visible. Tokens and request headers are never logged.

Actions artifact cleanup tolerates delayed deletion visibility: after one DELETE,
it checks absence immediately and retries GET after waits of 1, 2 and 4 seconds.
It counts reclaimed bytes only after absence is confirmed. Persistent visibility
or an API error still stops cleanup before the next deletion.

Manual `--apply` prints the exact deletion plan (IDs, names, release tags where applicable, sizes and total bytes) and requires typing `yes` before any deletion. Declining or EOF cancels with a JSON receipt and zero deletions. Noninteractive apply fails unless `--yes` is explicitly supplied. Automated workflows use `--apply --yes`; dry runs never prompt. The confirmed candidate inventory remains fixed and is revalidated before deletion.

Authentication uses `GH_TOKEN`, then `GITHUB_TOKEN`. Interactive manual runs without either token can reuse the existing local GitHub CLI login for `github.com`; credentials stay in memory and CLI output is captured without logging it. CI/noninteractive runs require an explicit environment token and never consult the local login. SSH Git keys alone cannot authorize REST API deletion. Cleanup does not log in, upload SSH keys, read private key files, or change accounts automatically.

To rank live Actions storage by repository, run `python3 scripts/report-actions-storage.py --owner whengas` from this templates checkout. It uses the same interactive authentication, paginates organization repositories and their artifacts directly, and prints live counts, MiB and bytes older than five days. It only makes GET requests. Add `--json` for a machine-readable report. Unreadable repositories are reported and produce a nonzero exit status; they are excluded from verified totals. These are current artifact bytes, not accrued billing, release assets, caches or package storage.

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

Set `rust-bazel: false` to retain the Cargo build, lint, and test steps.
Shared Cargo CI sets `debug = "line-tables-only"` and `incremental = true`
for the dev profile. On Linux and macOS it also sets
`split-debuginfo = "unpacked"`. Cargo's test profile inherits these settings
unless it supplies its own. Incremental files can be reused within the CI job.
Existing generated workflows continue using Cargo until synced. Configure any
shared remote Bazel cache on the runners or in the repository's Bazel settings.
The shared Rust workflow restores Bazel downloads and build outputs by default
and saves them from the default branch.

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
For a seeded build, use a fresh output directory such as `/seeded-out` so
the final image cannot inherit exports from the base revision. If the
Docker build supplies `SOURCE_REVISION`, the helper forwards it as a Bazel
define. The repository owns the target that consumes it and any revision
smoke check.

To skip optimizer work on a measured slow Rust test executable, load
`unoptimized_rust_test_flags` from `//.shared/bazel:rust_test_flags.bzl` and
pass `rustc_flags = unoptimized_rust_test_flags()` to that `rust_test` target.
The helper applies in Bazel's optimized mode and preserves that mode's debug
assertion setting. Keep the synced `.shared/bazel/` package in Docker inputs
when a target loads it.

### Build and test once in Docker CI

To run Bazel tests in the same build that supplies the production binary, declare
these arguments in the Dockerfile stage that invokes the shared build helper:

```dockerfile
ARG GAT_BAZEL_TEST_TARGETS
ARG GAT_BAZEL_CLIPPY
RUN bash .shared/build-bazel-release.sh /out
```

Add the test patterns to the corresponding entry in `.github/images.yaml`:

```yaml
images:
  - dockerfile: Dockerfile
    ci-bazel-test-targets: ["//:service_test"]
    ci-bazel-clippy: true
```

Docker CI runs a single optimized Bazel invocation for the release and test
targets and copies the resulting executable into the runtime image. The
patterns must select tests. Enable `ci-bazel-clippy` for a Rust image that
also owns Clippy. When that image is configured in a repo using the `rust`
group, syncing moves `cargo fmt --all --check` into Docker CI, removes the
generated standalone Rust workflow, and enables Docker CI on default branch
pushes as well as pull requests. Repositories without that image coverage keep
standalone Rust CI. Include all required Rust test targets
in the image's list and remove Docker CI path exclusions so every PR is tested.
For other Bazel images, omit `ci-bazel-clippy`. Keep image-level
`smoke-test` configured for checks that need the packaged image. For a seeded
image, declare the same arguments in the stage that runs the helper for the
PR source. Publication runs the release build without the CI test arguments.

### Test an image with executables from the workspace build

Use a Bazel test suite to select the ordinary tests for all packages in a
workspace. For checks that need the runtime image, put the fixture setup and
test command in a Dockerfile stage based on that image.

```yaml
images:
  - dockerfile: Dockerfile
    ci-bazel-test-targets: ["//:workspace_tests"]
    ci-bazel-clippy: true
    ci-bazel-artifacts: true
    ci-build-target: ci-runtime-tests
```

Declare `ARG GAT_BAZEL_CI_ARTIFACTS` in the Bazel builder and include
`.bazel-ci-artifacts` in its sources. This manifest uses the same format as
`.bazel-release`. List executable targets or filegroups containing test
executables. A filegroup lets Bazel compile a test executable without running
it in the builder. The helper builds the extra targets in the same invocation
as the workspace and exports their executables under `/out/ci/` for an
output directory of `/out`.

Copy release binaries into the production stage and copy or mount the test
executables only in the CI stage. The CI stage should inherit the production
image so it exercises the packaged runtime. For immutable seeds, also select
a `ci-seeded-smoke-target` that runs the same checks with artifacts from the
seeded builder. Declare the same CI arguments in that builder. The release
workflow leaves the CI arguments unset.

### Reuse Bazel outputs between image checks

Docker CI and publication supply the runner's remote Bazel cache by default
for local builds when the runner provides its configuration. Set
`ci-bazel-cache: false` in `.github/images.yaml` to opt out. No immutable
build seed is required. To use the cache, declare these mounts in the
Dockerfile's Bazel build stage:

```dockerfile
ARG GAT_BAZEL_DISK_CACHE
RUN --mount=type=cache,id=gat-bazel-disk-v1,target=/var/cache/gat-bazel \
    --mount=type=secret,id=gat_bazel_cache_rc \
    --mount=type=secret,id=gat_bazel_cache_ca,target=/etc/bazel-cache/ca.crt \
    bash .shared/build-bazel-release.sh /out
```

For a runner with `/etc/bazel-cache/remote.bazelrc` and `ca.crt`, GAT
passes that Bazel configuration and its CA into the image build. The
builder must be able to reach the configured cache. Use a read-only
configuration on runners that build pull requests. Cache writers can
populate the same cache from trusted builds with the same Bazel and
toolchain settings.

Default-branch Docker CI uploads results during seed preparation and
verification when the protected `bazel-cache-writer` GitHub environment
provides the `BAZEL_CACHE_AUTHORIZATION` secret. Restrict the environment to
the default branch. Set the repository variable `BAZEL_CACHE_WRITE=false` to
keep builds read-only. Pull requests and builds without a writer credential
use the runner's read-only configuration.

Uploads happen when Bazel executes a cacheable action. A seed already stored
by BuildKit does not publish its previous results after uploads are enabled.
Verify cache population with a protected build that executes the seed's
Bazel step, then check for remote cache hits on a read-only build.

Docker CI logs the selected Bazel cache policy and times the BuildKit seed
preparation or probe. For action-level comparison, set the GitHub Actions
variable `BAZEL_CACHE_DIAGNOSTICS=true` for the writer and reader runs. On
compatible Rust release helpers with Perl JSON and SHA support, the job log
contains bounded records of action and input fingerprints, available cache
digests, and execution outcomes. Raw commands, environment values, file paths
and Bazel execution logs are excluded from the report. The report cannot
recover actions skipped by Bazel's local action cache or a BuildKit layer hit.

Seed stages that invoke Bazel directly can use
`bash .shared/build-bazel-release.sh --bazel` followed by their existing Bazel
arguments to produce the same evidence for the seed compilation. The wrapper
runs the usual command without extra tracing when diagnostics are disabled.

For a per-job CI builder without the runner configuration, a Dockerfile with
`ARG GAT_BAZEL_DISK_CACHE` uses the GitHub Actions disk cache. Default-branch
CI saves that cache after a successful run and pull requests can restore it.
The cache key follows
dependency and toolchain inputs, so app-only edits can use the same archive.
Only cache outputs whose contents can be read by the repository's pull-request
jobs. Check Bazel's process summary for cache hits after changing an app source
file. The cache mount and the remote configuration stay in the builder stage.

For images that already implement the immutable seed stages, set
`ci-seed-preset: rust-bazel` on the image entry. GAT checks the standard Bazel
and Cargo dependency inputs, the release manifest, and both synced helpers
before reusing the seed in PR checks or publication. Use `ci-seed-inputs` for
additional repository-specific inputs such as a native dependency patch.

## Docker CI

Opt into `docker-ci` for production-image validation on pull requests. Sync the
released group to install `ci-docker.yaml` and `.shared/check-docker-images.py`.
The canonical caller uses the shared `ci_docker.yaml` reusable with contents-read
permission and the configured default runner. It builds and smoke-tests images
without registry login, publication or artifact uploads. The ten-minute PR job limit includes smoke
tests. Manual runs on the default branch have a 30-minute limit for cold cache
seeding. The combined seed and image verification job has a 45-minute
default limit on the default branch. Docker, Python 3 and yq must be installed on the runner.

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
Set `ci-seed-dockerfile` to a repository-relative path when the
`ci-base-seed` stage lives in a separate Dockerfile. GAT uses that file for
seed preparation and compatibility checks. The normal `dockerfile` still
builds and verifies the image under test. List any additional seed dependencies
in `ci-seed-inputs`, including the main Dockerfile if the seed depends on it.

Workspace commands that build a separate immutable seed can import `gat_seed`
from the synced `.shared` directory. Use `seed_inputs_match` for the base
compatibility check and `bake_target` to run a named Bake target.
`probe_seed(bake, write)` checks the target named `seed`. After a hit,
`build_with_seed(bake, name, write)` runs the requested target. A false
return selects the ordinary build. Writer failures and verification failures
with an available seed propagate to CI.

Run `python3 .shared/check-docker-images.py` locally for the same check. Private
build-time registry authentication and cross-platform execution remain in the
release publisher. This PR lane validates the runner's native platform.

Set `ci-cache: true` at the top level of `.github/images.yaml` to opt in to
restoring BuildKit image layers. Sync the updated `docker-ci` group first.
Dispatch `ci-docker` on the default branch to seed or refresh the cache after
dependency or toolchain changes. Pull requests restore that cache. Default-branch
dispatches export intermediate layers and save them after smoke tests pass.
The cache is scoped to the repository and native runner architecture. Enable it
only for image builds whose intermediate layers are safe for PRs to read.
Buildx setup failures fall back to the local Docker build. Cache misses build
normally.

Set `ci-managed-buildkit: true` alongside `ci-cache: true` to prefer the
runner-provided BuildKit service for same-repository pull requests and
default-branch pushes. The image
is loaded into local Docker for the same smoke test. If the managed builder
cannot be configured or connected, the job uses the per-job builder and
restores the archive. Manual default-branch dispatches seed the archive.

Add generic build capabilities here and release them before adopting them in a
consumer. A missing shared Docker check is a reason to extend GAT; application
assertions belong in repository scripts called by the shared workflow.

### Build Rust once for CI and release

Use the `rust-release-image`, `docker-ci`, `docker-ci-seed` and `docker` groups
for managed BuildKit and verified release staging. The seed group supplies
the staging workflow. For an image with `ci-rust-bundle: true`, the verifier
skips seed preparation and probing. A first build can start on an empty builder.
Use the same root context, input stage and Bazel arguments across images that
share a workspace so BuildKit can reuse the compilation layer.

```yaml
ci-managed-buildkit: true
ci-cache: true
images:
  - name: service
    ci-rust-bundle: true
    ci-revision-arg: SOURCE_REVISION
    ci-bazel-test-targets: ["//:workspace_tests"]
    ci-bazel-clippy: true
    ci-bazel-artifacts: true
    ci-build-target: ci-runtime-tests
    ci-seeded-smoke-target: ci-image-smoke
    smoke-test: [./scripts/check-image]
```

1. Define `ci-rust-inputs` in the consumer Dockerfile with the Linux toolchain,
   pinned Bazel, and the build inputs under `/src`. Include the synced build
   helper, release manifest and CI manifest. Keep runtime-only assets out of
   this stage. Include every file read by packaging tests.
2. GAT supplies `.shared/Dockerfile.rust`. A single optimized Bazel test
   invocation builds the release and CI targets, performs lint and runs unit
   tests. BuildKit caches dependency downloads. Bazel uses the runner's remote
   action cache when configured and the restored disk cache otherwise. Only
   the compilation target receives cache credentials.
3. Copy named executables from `gat-rust-bundle` into the runtime stage. Mount
   the bundle for integration tests in a disposable stage. Make the candidate
   depend on successful integration and run smoke checks on `gat-image`.
   The existing smoke target key applies to both verification paths.

```dockerfile
FROM test-tools AS integration
RUN --mount=type=bind,from=gat-rust-bundle,source=/out,target=/built \
    /built/ci/check /built/service && touch /passed

FROM runtime AS ci-runtime-tests
COPY --from=gat-rust-bundle /out/service /usr/local/bin/service
RUN --mount=type=bind,from=integration,source=/passed,target=/passed test -f /passed

FROM gat-image AS ci-image-smoke
RUN /usr/local/bin/service --version
```

Keep the standalone production stage last for local Docker builds. For a
release, configure required Zot staging and a single native platform. CI
exports the candidate and checks its smoke target in one Bake invocation.
Publication requires a successful run and matching receipt for the release
commit, then copies the verified digest. Compare cold and warm runs on the
same builder using the Bazel elapsed time, action counts, integration timing
and overall image time. Include concurrent pushes when evaluating cache reuse.

### Immutable first-party build seeds

For a Rust service, enable the `rust`, `docker-ci`, and `docker-ci-seed` groups
in `.github/.shared-config.yaml` at a shared release containing the seed group
(first released in `shared-v0.1.105`). Run `./scripts/sync-shared` and
`./scripts/sync-shared --check`. The pin selects the distributed callers and
verifier. The generated Rust and Docker callers invoke GAT reusable workflows
at `@master`. Make shared changes in GAT and sync the consumer copies. The
`docker-ci-seed` group adds seed preparation to `ci-docker`. Sync removes the
older generated `ci-docker-seed.yaml` caller.

Set `ci-cache: true` and `ci-managed-buildkit: true` at the top level of
`.github/images.yaml`. The selected runner must have the managed BuildKit
endpoint, server name and client TLS files. A PR can fall back to an ordinary
build if the managed builder is unavailable. An opted-in seed writer requires
that builder. If the managed builder is unavailable, the combined job skips
seed preparation and verifies the ordinary build. Declare the image's smoke
command and compatibility inputs under
`images[]`. Spindle lists `Cargo.lock`, `Cargo.toml`, `:(glob)**/Cargo.toml`,
`rust-toolchain.toml`, and `.cargo` in `ci-seed-inputs`. Changes to the
Dockerfile or image catalog also select the ordinary build.

For large images, an entry can set `ci-seeded-smoke-target` to a Dockerfile
stage built `FROM gat-image`. On a seed hit, BuildKit binds that name to the
complete PR image. Put the runtime assertions in a RUN in the named stage so
they execute on every check. The runner receives the result without downloading
the image. On a miss, the verifier loads the production image and runs the
required `smoke-test` command. Both paths should exercise the same behavior.
Use the Docker-based check for assertions that require container-engine APIs.

On ordinary default-branch runs with a writable remote Bazel cache, Docker CI
verifies the checked-out revision using its first parent's seed if available.
After verification succeeds, the job builds the current `ci-base-seed`
target on managed BuildKit using outputs from the shared Bazel cache. Release
handoffs and jobs without a writable remote cache prepare the current seed
before image verification.

The instruction that compiles first-party sources must use
`RUN --mount=type=secret,id=gat_seed_writer,required=true`. Only seed
preparation supplies this marker. PR verification probes the PR base without
the marker. If that seed is unavailable, it tries the base's first parent
with the same compatibility checks. This lets a PR use the previous seed
while preparation for the new base is still running. If neither is usable,
the verifier uses the regular production build. On a hit, Bake supplies the
seed as the named context `gat-seed` to `ci-seeded-image`. This target should inherit a
private writable layer from the seed, synchronize changed and deleted inputs,
and build the PR executable. Both paths use the image's ordinary smoke test.
Seed artifacts stay on the managed builder and may be garbage-collected.

An image can opt into release-time reuse with `publish-seed: true` on its
catalog entry. The shared publisher probes the release commit's first parent
on managed BuildKit for the selected native platform. It checks the existing
seed compatibility inputs, then builds `ci-seeded-image` with the exact
release revision. A missing or incompatible seed uses the ordinary publisher.
The publish job never writes a seed. The seeded target must produce the same
runtime image as the ordinary target, accept the release revision, and pass
the same revision check. Custom build arguments or secrets use the ordinary
path.

Named images using `publish-seed` and `ci-seeded-smoke-target` publish the
image that CI verified by default. Set `publish-verified: false` on an image
entry to use the original publisher. Sync the `docker`, `docker-ci`, and
`docker-ci-seed` groups from a shared ref containing this feature. The image target must produce a release-ready runtime image with
the CI build arguments. Use a local build context without additional named
contexts. The image keeps the source and revision labels set during verification.

For a default-branch commit that changes `.release-please-manifest.json`,
the CI job exports the native image and runs its smoke target in the same
BuildKit invocation. The release workflow selects the artifact from successful
Docker CI on the exact tagged commit, copies its OCI digest to GHCR, and uses
that digest in the release manifest. PRs and manual builds use their usual
paths. Unmatched platforms or missing, expired, or unusable artifacts use the
ordinary publisher. The CI handoff is retained for five days.

To keep the image handoff inside the runner network, set
`DOCKER_STAGING_REGISTRY` to a TLS registry host and optional port. Trust its
CA on the managed builder and runner. Grant the writer create, update, and
read access only under `ci-staging/<owner>/<repository>/**`, and grant the
reader read access to the same path. Configure the two usernames with
`DOCKER_STAGING_WRITE_USER` and `DOCKER_STAGING_READ_USER`. Set
`DOCKER_STAGING_WRITE_PASSWORD` only in the protected `bazel-cache-writer`
environment and `DOCKER_STAGING_READ_PASSWORD` as a repository Actions
secret. Sync the generated workflows before enabling staging.

BuildKit pushes the native image to the staging registry in the same solve
that smoke-tests it. After both targets succeed, CI saves a receipt in that
registry under the exact CI run and attempt. The release workflow retrieves
it only after Docker CI succeeds for the release commit, then copies that
digest directly to the final GHCR version tag. Retain staged images and
receipts for at least five days. This path requires a single, verified native
release platform. A missing receipt stops the release before publication.
When staging is unconfigured, CI still exports the OCI archive.

For mixed catalogs, mark an image `ci-external: true` only when a separate
job builds and exercises it. Its release inventory entry stays active.
An image can set `ci-revision-arg` to the Docker build argument that receives
the checked-out commit SHA on ordinary and seeded PR image builds.
Repositories with measured cold builds beyond the default timeout can set
the Actions variable `DOCKER_CI_TIMEOUT_MINUTES` to their cold-build budget.

Use the service's real binary, workspace paths, build inputs and runtime image
when implementing the two Dockerfile targets. Spindle's [Dockerfile](https://github.com/whengas/spindle/blob/6c80153/Dockerfile)
and [image catalog](https://github.com/whengas/spindle/blob/6c80153/.github/images.yaml) show a working pair.
After the first default-branch seed succeeds, compare a real Rust edit on a
seed hit and a forced miss at the same PR revision. Check the edit is present,
both smoke tests pass and binary hashes agree for a reproducible build. Record
build/load time for each path and seed preparation time separately. [Spindle acceptance results](docs/rust-build-ci.md#spindle-immutable-seed-acceptance)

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
workflow runs it on the configured default fleet before allocating a macOS job.
The optional `setup_uv` setting applies to both jobs. Failure prevents native
allocation; successful preflight passes the checkout SHA as
`MACOS_PORTABLE_COMMIT`. A consumer may omit repeated portable checks only after
validating that SHA against its own checkout. Verification receipts and immutable release archives cross jobs as checked
workflow artifacts; mutable build work stays on the native runner. Consumers without `portable` keep their normal
build command and receive an empty verification SHA.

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
- `retain-ios-evidence` is an explicit five-day diagnostic or review upload.
  Call it only for evidence that needs to be downloaded. Supply specific file
  checkout-relative paths, including files under the hidden `.build` directory.
  The action totals the files before transfer and skips the upload with a warning
  above 10 MiB. Set the repository Actions variable `ACTIONS_EVIDENCE_MAX_MIB`
  to a positive whole number to override the limit. The limit uses uncompressed
  bytes and applies to each upload through this action.

### Parallel image checks on one runner

Set `ci-workspace-check: [./scripts/check-workspace]` in `.github/images.yaml` to run a repository command once alongside image verification on the same runner. The job requires both the workspace check and all image checks to pass. For default-branch seed preparation, set the optional `ci-workspace-seed-check` command in the same catalog. It runs once alongside image seed preparation on the same runner. A failed command fails the job.

Set `ci-image-parallelism: 2` in `.github/images.yaml` to build and smoke
up to two catalog entries concurrently inside the Docker CI job. The default
is one. Each entry retains its own image tag, layer-cache directory and smoke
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
CI retains that directory for five days on failure. The job has a 25-minute
timeout.
