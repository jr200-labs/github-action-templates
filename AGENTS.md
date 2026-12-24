# github-action-templates

Reusable GitHub Actions workflows + canonical caller workflows for jr200-labs / consumer orgs.

## Where to make changes

- Edit reusable jobs in `.github/workflows/`, actions in `actions/` and generated caller templates in `consumers/workflows/`.
- In a consumer, edit `.github/.shared-config.yaml` and use a published `shared-vX.Y.Z` tag. Run `./scripts/sync-shared` and `./scripts/sync-shared --check`. Commit the config and generated files together. Never patch generated callers by hand.
- For a migration, follow [the single-pass checklist](README.md#migrate-existing-consumers). Remove replaced jobs and stale requirements with the sync. Preserve bespoke coverage and unrelated required checks.

Normal syncs also refresh the two `scripts/sync-shared*` entrypoints from the
pinned ref and re-execute the refreshed implementation before applying changes.
Check mode verifies those entrypoints, so a ref bump cannot pass with migration
logic from the previous shared version.

Native Xcode workflows must ensure required compiler toolchains through Scotty's
typed catalog when it is installed on the runner. Keep a command-line fallback
for other macOS runners. The check must be idempotent and run inside the existing
job so dependency preparation does not allocate another GitHub runner.

```yaml
# .github/.shared-config.yaml
ref: shared-v0.1.0
workflows:
  - hygiene        # one PR lint job plus scheduled maintenance
  - go             # ci-go
  - docker         # build-docker-image
  - release        # release-please
```

`ref` pins the canonical consumer files to a `github-action-templates` tag. Tags for this surface use `shared-vX.Y.Z`; consumers should move between them through Renovate PRs, not by tracking `master`. `SYNC_REF=<branch-or-tag> ./scripts/sync-shared` is only for one-off diagnostics or bootstrapping.

Use the same renderer for writing and checking callers. It pins shared references,
selects installed publishers, delegates PR lint and derives the Renovate slot
from the repository identity. See [the configuration guide](README.md#configure-a-repository).

## Groups

`consumers/groups/<name>.yaml` defines a group:

```yaml
includes:
  - lint
  - sync-shared-drift
  - renovate
  - actions-storage
```

Each entry names a workflow file in `consumers/workflows/`. Resolution unions all declared groups' `includes` lists and dedupes — so multi-language repos can list `python` and `node` together with overlapping members.

Current groups:

| Group | Pulls in | Use when |
|---|---|---|
| `hygiene` | lint, sync-shared-drift, renovate, actions-storage | every repo that wants any CI |
| `python` | ci-python | repo has `pyproject.toml` |
| `node` | ci-node | repo has `package.json` |
| `node-size-limit` | ci-node-size-limit | repo has `package.json`, a `size` script, and wants size-limit PR comments |
| `node-bench` | node-bench | repo has a Node/pnpm benchmark workflow and wants the shared manual benchmark caller |
| `npm-package` | publish-npm-package | repo publishes a Node package to npmjs.com on release (needs `secrets.NPMJS_API_TOKEN`) |
| `go` | ci-go | repo has `go.mod` |
| `rust` | ci-rust | repo has `Cargo.toml`; format, lint, test and build |
| `rust-release-image` | shared Rust bundle, unit runner and release helper | repo builds a Linux Rust image. See [Rust release images](README.md#rust-release-images) |
| `swift-package` | ci-swift-package | repo has `Package.swift`; retains provisioned verification helpers |
| `ios-app` | ci-ios-app | XcodeGen iOS app using the provisioned runner verifier |
| `swift` | ci-swift | repo is a native Swift/Xcode app, including macOS app development |
| `macos-app` | macos-app + shared packaging script | repo builds a signed app bundle and publishes ZIP/checksum release assets |
| `sparkle-development` | shared `.sparkle-public-key` | internal macOS app uses the common development-only Sparkle identity |
| `docker` | build-docker-image | repo publishes a docker image to ghcr.io |
| `docker-ci` | ci-docker + shared image verifier | repo validates production Docker builds on PRs; see [Docker CI](README.md#docker-ci) |
| `quarto-docs` | publish-quarto-docs | repo publishes a Quarto site from `docs` to `gh-pages` |
| `helm-chart` | build-helm-chart | repo publishes a Helm chart (needs `vars.HELM_CHART_REPO` + `secrets.CHARTS_WRITE_TOKEN`) |
| `wheel` | publish-wheel | repo publishes a wheel to PyPI (needs `secrets.PYPI_API_TOKEN`) |
| `rust-crate` | publish-crate | repo publishes a Rust crate to crates.io (needs `secrets.CRATES_IO_TOKEN`) |
| `release` | release-please, release-artifacts, release-assets-retention | repo cuts versioned releases |
| `oci-artifact` | publish-oci-artifact | repo publishes a generic OCI artifact bundle to GHCR on release |
| `artifact-renovate` | renovate-artifact-published | repo runs targeted Renovate when a configured package or artifact is published |
| `package-access` | package-access-drift | repo consumes private GitHub packages with granular Actions access |
| `drift-check-rulesets` | drift-check-rulesets | one consumer per org watches its own ruleset state |

## macOS app release bundles

Before changing macOS verification, packaging, artifact promotion or publication,
read [the release contract](docs/macos-release-reuse.md). Keep PR validation
read-only. Verify, package and publish only trusted release commits in place.

Consumer `.github/macos-app.json` supplies `app`, `artifact`, and `build` argv.
Use `verify` argv for apps with separate test and build commands and declare
native inputs in `.github/macos-verification-inputs.json`. Consumer commands own
signing policy. The provider validates version and codesigning and shares a
1200-second execution budget, excluding cooperative queue time.

Canonical `macos-app` callers use configured runner profiles and create draft,
force-tagged releases. Only the trusted release caller can write
release assets. Limit the Sparkle key to feed signing and check archive digests
before and after generating the feed. A mismatch leaves the draft inspectable.

## Package access drift

Repositories that consume private Container, npm, or NuGet packages can opt
into the `package-access` group and declare the required relationships in
`.github/package-access.yaml`:

```yaml
version: 1
packages:
  - owner: example
    owner_kind: organization
    package_type: container
    name: runtime
    repository: example/application
    required_access: read
    visibility: private
```

The shared workflow queries package metadata with the consuming repository's
own `GITHUB_TOKEN`. This proves that the repository has effective read access
and that package visibility matches the declaration. The group-managed
`scripts/github-package-access-wizard` dispatches that check and waits for its
result. It exits without opening package settings when access is already in
sync, and presents the manual repair steps only when the repository token
detects drift. (`gh auth login` is required to dispatch and observe the check.)
`sync-shared` copies the wizard into opted-in repositories and checks it for
drift alongside the canonical workflow. Maven/Gradle and RubyGems packages
inherit source-repository permissions and use a different access model.

## Publication-triggered Renovate

Publishing repositories may opt into targeted downstream Renovate runs with a
repo-owned `.github/artifacts.yaml`. The file is configuration, not a generated
workflow, and is therefore outside shared workflow drift checks.

```yaml
version: 1
artifacts:
  - component: api
    publisher: docker
    type: docker
    name: ghcr.io/example/api
    renovate:
      repository: example/infrastructure
      dependencies: [example/api]
```

`component` matches the Release Please component. `publisher` is a stable name
for the workflow that proves publication completed. The canonical lanes use
`docker`, `npm`, `pypi`, `cargo`, `helm`, `oci`, and `release`; bespoke package
publishers may use another stable value without changing the resolver. `type`
describes the artifact in the event payload and is likewise extensible. Use
`release` for Go modules because their Git tag is the published artifact. A
registry-backed publisher must notify only after its upload succeeds.

The target repository opts into the `artifact-renovate` group. Its generated
workflow listens for the `artifact-published` `repository_dispatch`, validates
the package names, and passes only those exact names to the reusable Renovate
workflow. This receiver is independent of artifact type, so the same path
handles container images, language packages, charts, modules, and bespoke
registries. Same-org dispatches can use the normal integration App. Cross-org
targets require
`RENOVATE_DISPATCH_CLIENT_ID` and `RENOVATE_DISPATCH_APP_PRIVATE_KEY` for an App
installed on the target repository.

A bespoke publisher calls `notify_artifact_published.yaml` after its publish
job succeeds and supplies the same `publisher` value used in its catalog. New
package ecosystems therefore need a publishing workflow and catalog entry,
but no changes to the event contract, resolver, or Renovate receiver.

For the `swift` group, keep the consumer caller generic. The reusable workflow
auto-detects a single `.xcodeproj` and then chooses the matching project-named
scheme, or the only shared scheme. Repos with multiple Xcode projects or
schemes should pass explicit `project` / `scheme` inputs from a bespoke caller
workflow rather than hard-coding one app's name into the canonical shared
workflow.

## Shared lint

The `hygiene` group generates `lint.yaml` by default. Keep `commitlint / commitlint`
as its single required status. Register checks in `consumers/lint-policy.jq`.
Use the existing checkout and job. Group independent scripts in `actions/run-checks`
with two workers by default. Keep setup and language-specific checks in the job
that owns their dependencies. Avoid running delegated checks a second time.

Optional switches live under `lint`. A PR cannot disable a check enabled on
its base. Keep `scripts/ci-check` last and unprivileged when `lint.project` is enabled.

After editing sync or lint, run these checks from the template root.

```bash
./scripts/test-shared-sync.sh
./scripts/lint-workflow-runners.sh .github/workflows
./scripts/lint-workflow-runners.sh consumers/workflows
uv run --with PyYAML==6.0.3 python scripts/test-workflow-runners.py
GITHUB_REPOSITORY=jr200-labs/github-action-templates uv run --script scripts/lint-artifact-retention.py
```

## Storage and runner time

Use job summaries and local files by default. Follow [the storage contract](docs/storage.md).
Only the consumer default branch can authorize transfers. Use the shared wrappers
and request the specific category. Cache permission cannot authorize artifacts.
Keep build records and implicit caches disabled unless the corresponding policy permits them.

Run portable PR checks on the default runner. Reserve a Mac for native work.
Pass only the checked SHA between jobs. Keep intermediate files local.
A trusted Mac release rebuilds the tag on retry.

## Release publication

Release Please creates a draft and tag per component. Register publishers in
`consumers/workflows/release-artifacts.yaml`. Sync derives dependencies from
the installed publishers. Keep inline completion for eligible releases.
Publish only after all required publishers and asset checks pass. Send
notifications after publication on the same runner. A failed notification
does not unpublish the release.

## Adding a new group

1. Add `consumers/workflows/<workflow-name>.yaml` — the caller file. Must include a top-level `permissions:` block; see GOTCHAS.md #12.
2. Add `consumers/groups/<group-name>.yaml` listing it under `includes:`. Optional supporting files live under `consumers/files/` and use repository-relative paths under the group's `files:` key.
3. Update this doc.
4. Open PR. Merge.
5. The `release-shared-ref` workflow automatically tags a child of the merged commit that pins generated callers, nested actions and shared tools with the next `shared-vX.Y.Z` ref and publishes a GitHub Release with generated notes.
6. Repos opt in by adding `<group-name>` to their `.github/.shared-config.yaml`, bumping `ref:` to the new shared tag, and running `sync-shared`.

## Updating an existing canonical workflow

Edit the caller in `consumers/workflows/` or its reusable job in `.github/workflows/`.
Check [the release trigger](.github/workflows/release-shared-ref.yaml) for the
paths that publish a new shared tag. Consumers adopt that tag by updating
`ref` and regenerating their callers.

## Bespoke workflows

Shared CI is the default for every project. Select the canonical language or
platform groups. Add missing reusable capabilities here and consume their released
group before onboarding another project. Bespoke CI is an explicit exception:
document the unsupported requirement and why shared configuration cannot cover it.

Consumer repos may keep additional non-canonical workflows alongside the
injected set, but they must be named `bespoke_*.yaml`. Drift-check ignores that
prefix when reporting workflows outside the resolved shared set. Any other
extra workflow filename is still surfaced as `stale-or-bespoke` so accidental
drift stays visible. Sync removes generated shared workflow files outside the
resolved set after complete group resolution and successful caller downloads;
bespoke files remain. This also removes retired publisher triggers on upgrade.

## Load-bearing properties

The canonical caller workflows encode invariants that are easy to break by hand and have bitten us before:

- **`permissions:`** — declare workflow permissions and explicit job permissions for lanes that differ. A called reusable workflow can maintain or reduce the permissions granted by its caller. Validation lanes use contents read; publication lanes use contents write.
- **Secret name match** — the reusable declares a secret name; the caller must pass it under exactly that name. `app_private_key` vs `INTEGRATION_APP_PRIVATE_KEY` is a one-character bug that fails the run at startup.
- **Runner selection** — select `${{ fromJSON(vars.RUNNER_PROFILES)[vars.RUNNER_PROFILE].<role> }}` in direct jobs and reusable callers. Linux CI generally uses `default`; native Swift/Xcode CI uses `macos`. Reusable primitives may forward an empty-default `workflow_call` runner input supplied by a checked caller. Manual runner overrides, fixed profile keys, literal labels, and arbitrary runner expressions are forbidden. Run `./scripts/lint-workflow-runners.sh` against both `.github/workflows` and `consumers/workflows` when changing workflows. The hygiene group runs `lint-workflow-runners` on every PR, including bespoke workflows. Consumer-owned `.github/runner-policy.json` can declare the required profile and role labels; CI compares it to effective GitHub variables to detect repository overrides.

## Unit and integration tests

Keep fast tests with the existing language job. Node runs integration scripts
inline by default. Select `node-integration` only when a separate invocation
is needed. Sync disables duplicate integration runs in the Node caller.

For tests that need custom services or secrets, use a `bespoke_*.yaml`
workflow and exclude those cases from the unit command. Preserve shared
hygiene and keep signing credentials out of PR verification.

### Bespoke integration-tests checklist

When you write a repo's `bespoke_integration-tests.yaml`, follow these structural rules so it shares the load-bearing properties of the canonical callers even though the content is bespoke:

- **Top-level `permissions:`** — minimum `contents: read`. Add `pull-requests: read` if any reusable inside needs it. Job-level perms on the caller don't cascade into reusables.
- **`runs-on:`** — always `${{ fromJSON(vars.RUNNER_PROFILES)[vars.RUNNER_PROFILE].default }}` (or `.macos` for Apple jobs).
- **Private git deps** — mint an installation token via `actions/create-github-app-token@v3.1.1` with `client-id: ${{ vars.INTEGRATION_CLIENT_ID }}` and `private-key: ${{ secrets.INTEGRATION_APP_PRIVATE_KEY }}`, then write `~/.netrc` for `uv sync` / `go mod download` to use.
- **Test selection** — invoke the marked subset only (`pytest -m integration`, `go test -tags integration`, `vitest --include 'tests/integration/**'`). Don't re-run unit tests; canonical CI already does.
- **Service containers** — declared at job level via `services:` with healthchecks. Connect via `localhost:<host-port>` from the runner.
- **Tooling install** — apt packages for client libs, binaries downloaded from GitHub releases, etc. Pin versions where it matters.

Start with a repository-owned workflow containing the required service containers and binaries. Copy and adapt that pattern; do not abstract it until at least three consumers have similar requirements.

Use neutral fictitious identifiers in reusable workflows, tests, comments, and
documentation. Consumer organization, repository, package, and application
names belong in consumer-owned configuration or explicit workflow/script
parameters.

## Runner policy

Select a declared fleet through `RUNNER_PROFILE`. Use `RUNNER_PROFILES`
for the role labels. Forward `with.runner` to remote reusable workflows.
Test both caller and reusable directories using the commands above.

For a switchable consumer, declare the approved fleet maps under `profiles`
in `.github/runner-policy.json`. Use `profile` and `roles` only for a
deliberately fixed fleet. See [runner selection](README.md#switching-runner-fleets).

The CI guard compares this policy to effective `vars.RUNNER_PROFILE` and
`vars.RUNNER_PROFILES`, including any repository overrides. Remove repository
runner overrides so organization variables remain authoritative.

Require `commitlint / commitlint` for hygiene. Runner policy runs in that job.
A PR check protects merges but cannot prevent another PR job from being scheduled first.
An organization that forbids hosted
execution also needs platform-level controls. A zero-dollar Actions budget with
usage stopped at the limit blocks paid usage beyond the included quota; it does
not block consumption of the included minutes. Agent instructions alone do not
enforce runner selection.

## Lint configs

Separate from the workflow injection: `shared/sync.sh` syncs canonical lint configs (ruff.toml, eslint.config.mjs, .golangci.yml, etc.) into `.shared/` in consumer repos. That mechanism predates `consumers/` and is unrelated; see `shared/MANIFEST.json`.

### Release-please config flow

`release-please-config.json` is a committed merged file in consumer repos.

- `.release-please.local.json` — committed per-repo override source for settings such as `release-type`
- `shared/release-please-config.base.json` — template-owned base config in this repo
- `release-please-config.json` — committed merge output at the consumer repo root, refreshed by `./.shared/sync.sh`

The shared base opens a separate Release Please PR per component. This keeps
every title in `chore(<branch>): release <component> <version>` form; Release
Please's grouped title loses the component and version for non-root-only
releases.

Rules:

- Do not hand-edit `release-please-config.json` in a consumer repo; update `.release-please.local.json` and re-run `./.shared/sync.sh`
- Commit both `.release-please.local.json` and the refreshed `release-please-config.json`
- Release-related CI should run `sync.sh` before linting so the checked-in merged config stays aligned with the committed overlay
- `sync-shared --check` also enforces group-owned release invariants, including
  draft and forced-tag creation for `release` and `macos-app` consumers
- The release workflow refuses to invoke Release Please if runtime synchronization
  changes the committed release config; generated drift must be repaired in a PR


When changing Apple verification, audit the direct workflow, provisioned-verifier
contract, simulator selection and interruption recovery together. Add regression
coverage through the real workflow resolver using fictitious projects. Keep the
contract consistent for generators consuming released workflows; never add a
consumer inventory or project-specific executor implementation here.

## Shared workflow channels

Keep channel names generic in this public repository. Private infrastructure
configuration owns organization assignments and release pins. The promotion
workflow takes only the channel-to-release map. Apply branch rules through
approved tooling before the first promotion. Keep the immutable caller snapshot
separate from the channel ref and use an exact release for repo overrides.

## Apple runners

Start each native Mac job with `actions/check-apple-runner`. The job requires native arm64, macOS 27+ and selected Xcode 27+. The hosted profile uses `xcode-27`. Scotty stays on `whengas-macos` and needs local OS and Xcode updates. Set `require-ios-runtime` for simulator tests where the caller delegates destination selection. The scheme resolver still checks compatibility. Keep portable work on Linux.
