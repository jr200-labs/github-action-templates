#!/usr/bin/env bash
set -euo pipefail

ROOT=$(git rev-parse --show-toplevel)
export GITHUB_REPOSITORY=example/consumer
TMPDIR=$(mktemp -d)
trap 'rm -rf "$TMPDIR"' EXIT

# Simulate tagging without touching the developer checkout.
(
    cd "$TMPDIR"
    mkdir pins
    cd pins
    git init -q
    cp -R "$ROOT"/{.github,actions,consumers} .
    git add -f .github/workflows .github/actions actions consumers/workflows
    bash "$ROOT/scripts/pin-image-actions.sh" shared-v9.1.2
    if git grep --cached -E '^[[:space:]-]*uses: jr200-labs/github-action-templates/.*@master|raw.githubusercontent.com/jr200-labs/github-action-templates/master/' -- .github actions consumers/workflows; then
        exit 1
    fi
    grep -Fq 'ref: shared-v9.1.2' .github/workflows/check_package_access.yaml
    pinned=$(git write-tree)
    bash "$ROOT/scripts/pin-image-actions.sh" shared-v9.1.2
    test "$pinned" = "$(git write-tree)"
    if bash "$ROOT/scripts/pin-image-actions.sh" shared-v9.1.3 2>/dev/null; then
        exit 1
    fi
)

# Script-only fixes to tagged actions must publish a shared release.
yq -o=json '.on.push.paths' "$ROOT/.github/workflows/release-shared-ref.yaml" | jq -e '
  index("scripts/**") as $scripts
  | index("!scripts/test-*") as $tests
  | $scripts != null and $tests != null and $scripts < $tests
' >/dev/null

# Every caller must share the same lock, including manual and scheduled runs.
yq -o=json '.' "$ROOT/.github/workflows/renovate.yaml" | jq -e '
  .concurrency == {
    "group": "renovate-repository-${{ github.repository }}",
    "queue": "max",
    "cancel-in-progress": false
  }
' >/dev/null

if grep -Fq 'github-action-templates/master/shared/lint-release-please-config.sh' \
    "$ROOT/.github/workflows/release_please.yaml"; then
    echo "release workflow bypasses the consumer's pinned shared ref for config validation" >&2
    exit 1
fi

grep -Fq 'Verify generated release config is committed' "$ROOT/.github/workflows/release_please.yaml"
grep -Fq 'git status --porcelain' "$ROOT/.github/workflows/release_please.yaml"

invalid_release_config="$TMPDIR/invalid-release-please-config.json"
jq '
  .["release-type"] = "go"
  | .["group-pull-request-title-pattern"] = "chore(${branch}): release ${component} ${version}"
' "$ROOT/shared/release-please-config.base.json" > "$invalid_release_config"
if "$ROOT/shared/lint-release-please-config.sh" "$invalid_release_config" >"$TMPDIR/invalid-release-config.log" 2>&1; then
    echo "release config lint accepted a title pattern without ${scope}" >&2
    exit 1
fi
grep -Fq 'must include ${scope}, ${component}, and ${version}' "$TMPDIR/invalid-release-config.log"

grouped_release_config="$TMPDIR/grouped-release-please-config.json"
jq '.["release-type"] = "go" | .["separate-pull-requests"] = false' \
  "$ROOT/shared/release-please-config.base.json" > "$grouped_release_config"
if "$ROOT/shared/lint-release-please-config.sh" "$grouped_release_config" >"$TMPDIR/grouped-release-config.log" 2>&1; then
    echo "release config lint accepted grouped release PRs" >&2
    exit 1
fi
grep -Fq 'separate-pull-requests must be true' "$TMPDIR/grouped-release-config.log"

# Native Xcode-only and other repositories without a Python, Go, Node, or
# Docker marker still need the common release validator and commit tooling.
common_only_repo="$TMPDIR/common-only-consumer"
mkdir -p "$common_only_repo/.github"
cp "$ROOT/shared/sync.sh" "$common_only_repo/sync.sh"
cat > "$common_only_repo/.github/.shared-config.yaml" <<'YAML'
ref: shared-v0.1.0
workflows:
  - hygiene
  - release
YAML
(
    cd "$common_only_repo"
    git init -q
    SYNC_BASE_URL="file://$ROOT/shared" ./sync.sh
    test -x .shared/lint-release-please-config.sh
    test -x .githooks/commit-msg
    test -x .githooks/lint-message-text.sh
    test -f cog.toml
    test -f release-please-config.json
    test "$(jq -r '.["always-update"]' release-please-config.json)" = 'true'
    test "$(git config --get core.hooksPath)" = ".githooks"
)

make_consumer_repo() {
    local repo_dir="$1"
    mkdir -p "$repo_dir/.github" "$repo_dir/scripts" "$repo_dir/.husky" "$repo_dir/.shared"
    cp "$ROOT/consumers/scripts/sync-shared" "$repo_dir/scripts/sync-shared"
    cat > "$repo_dir/.github/.shared-config.yaml" <<'YAML'
ref: shared-v0.1.0
workflows:
  - hygiene
YAML
    mkdir -p "$repo_dir/.github/workflows"
    cat > "$repo_dir/.github/workflows/ci.yaml" <<'YAML'
name: ci

on:
  pull_request:

jobs:
  ci:
    uses: jr200-labs/github-action-templates/.github/workflows/ci_npmjs.yaml@master
  commitlint:
    uses: jr200-labs/github-action-templates/.github/workflows/lint_commits.yaml@master
  lint-pr-metadata:
    uses: jr200-labs/github-action-templates/.github/workflows/lint_pr_metadata.yaml@master
YAML
    cat > "$repo_dir/package.json" <<'JSON'
{
  "scripts": {
    "prepare": "husky",
    "test": "node --test"
  },
  "devDependencies": {
    "@commitlint/cli": "19.8.1",
    "@commitlint/config-conventional": "19.8.1",
    "husky": "9.1.7",
    "vitest": "3.2.4"
  }
}
JSON
    cat > "$repo_dir/commitlint.config.mjs" <<'JS'
export { default } from './.shared/commitlint.config.mjs';
JS
    cat > "$repo_dir/.shared/commitlint.config.mjs" <<'JS'
export default {};
JS
    cat > "$repo_dir/.husky/commit-msg" <<'SH'
npx --no -- commitlint --edit "$1"
SH
}

consumer_repo="$TMPDIR/consumer"
make_consumer_repo "$consumer_repo"
(
    cd "$consumer_repo"
    git init -q
    SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared
    test -f .github/workflows/lint.yaml
    test -f .github/workflows/sync-shared-drift.yaml
    ! yq -e '.on.workflow_run' .github/workflows/sync-shared-drift.yaml >/dev/null 2>&1
    ! yq -e '.jobs."sync-shared-drift".if' .github/workflows/sync-shared-drift.yaml >/dev/null 2>&1
    grep -q "\.allow_auto_merge" .github/workflows/sync-shared-drift.yaml
    grep -q "repository auto-merge is disabled" .github/workflows/sync-shared-drift.yaml
    test -f .github/workflows/ci.yaml
    ! yq -e '.jobs.commitlint' .github/workflows/ci.yaml >/dev/null 2>&1
    ! yq -e '.jobs."lint-pr-metadata"' .github/workflows/ci.yaml >/dev/null 2>&1
    ! grep -q 'lint_pr_metadata.yaml@master' .github/workflows/ci.yaml
    test -x .githooks/commit-msg
    test -x .githooks/lint-message-text.sh
    test -f cog.toml
    test ! -f .shared/commitlint.config.mjs
    test ! -f commitlint.config.mjs
    test ! -f .husky/commit-msg
    test "$(git config --get core.hooksPath)" = ".githooks"
    ! grep -q '"prepare": "husky"' package.json
    ! grep -q '"@commitlint/cli"' package.json
    ! grep -q '"@commitlint/config-conventional"' package.json
    ! grep -q '"husky"' package.json
    grep -q '"vitest": "3.2.4"' package.json
    mv .github/workflows/ci.yaml .github/workflows/bespoke_ci.yaml
    touch .github/workflows/unexpected.yaml
    if STRICT=1 SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared --check; then
        echo "expected sync-shared --check to reject an unexpected workflow" >&2
        exit 1
    fi
    rm .github/workflows/unexpected.yaml
    STRICT=1 SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared --check
)

# Exercise the actual sync/check boundary: repository identity must change the
# daily slot, and check mode must reject a slot copied from another repository.
(
    cd "$consumer_repo"
    first_cron=$(yq -r '.on.schedule[0].cron' .github/workflows/renovate.yaml)
    test "$first_cron" = '7 16 * * *'
    export GITHUB_REPOSITORY=example/other-consumer
    if STRICT=1 SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared --check >schedule-drift.log 2>&1; then
        echo "expected check to reject another repository's Renovate slot" >&2
        exit 1
    fi
    grep -q 'renovate.yaml differs from canonical' schedule-drift.log
    STRICT=1 SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared
    second_cron=$(yq -r '.on.schedule[0].cron' .github/workflows/renovate.yaml)
    test "$second_cron" = '47 16 * * *'
    test "$second_cron" != "$first_cron"
    read -r minute hour day month weekday <<<"$second_cron"
    test "$minute" -ge 1 && test "$minute" -le 59
    test "$hour" -eq 16
    test "$day $month $weekday" = '* * *'
    STRICT=1 SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared --check
    unset GITHUB_REPOSITORY
    for remote in https://github.com/example/other-consumer.git git@github.com:example/other-consumer.git ssh://git@github.com/example/other-consumer.git; do
        git config remote.origin.url "$remote"
        STRICT=1 SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared --check
    done
    git config --unset remote.origin.url
    if STRICT=1 SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared --check >missing-identity.log 2>&1; then
        echo "expected sync to reject missing repository identity" >&2
        exit 1
    fi
    test "$(yq -r '.on.schedule[0].cron' .github/workflows/renovate.yaml)" = "$second_cron"
)

artifact_repo="$TMPDIR/artifact-consumer"
make_consumer_repo "$artifact_repo"
cat > "$artifact_repo/.github/.shared-config.yaml" <<'YAML'
ref: shared-v0.1.0
workflows:
  - hygiene
  - artifact-renovate
YAML
(
    cd "$artifact_repo"
    git init -q
    SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared
    workflow=.github/workflows/renovate-artifact-published.yaml
    test -f "$workflow"
    yq -o=json '.' "$workflow" | jq -e '.on.repository_dispatch.types == ["artifact-published"]' >/dev/null
    for caller in "$workflow" .github/workflows/renovate.yaml; do
        yq -o=json '.' "$caller" | jq -e '
          .concurrency == null and
          .jobs.renovate.uses == "jr200-labs/github-action-templates/.github/workflows/renovate.yaml@shared-v0.1.0"
        ' >/dev/null
    done
    yq -o=json '.' "$workflow" | jq -e '.jobs.validate == null' >/dev/null
    yq -o=json '.' "$workflow" | jq -e '.jobs.renovate.with."lockfile-maintenance" == "disabled"' >/dev/null
    yq -o=json '.' "$workflow" | jq -e '.jobs.renovate.with."dependency-names" == "${{ github.event_name == '\''repository_dispatch'\'' && toJSON(github.event.client_payload.dependencies) || inputs.dependencies }}"' >/dev/null
    mv .github/workflows/ci.yaml .github/workflows/bespoke_ci.yaml
    STRICT=1 SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared --check
)

package_access_repo="$TMPDIR/package-access-consumer"
make_consumer_repo "$package_access_repo"
cat > "$package_access_repo/.github/.shared-config.yaml" <<'YAML'
ref: shared-v0.1.0
workflows:
  - hygiene
  - package-access
YAML
(
    cd "$package_access_repo"
    git init -q
    SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared
    workflow=.github/workflows/package-access-drift.yaml
    test -f "$workflow"
    test -x scripts/github-package-access-wizard
    cmp "$ROOT/consumers/files/scripts/github-package-access-wizard" scripts/github-package-access-wizard
    expected_supporting_files=$(printf '%s\n' '.shared/cleanup-actions-artifacts.py' 'scripts/github-package-access-wizard')
    actual_supporting_files=$(SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared --list-supporting-files)
    if [ "$actual_supporting_files" != "$expected_supporting_files" ]; then
        printf 'unexpected supporting files:\n%s\n' "$actual_supporting_files" >&2
        exit 1
    fi
    cmp "$ROOT/consumers/files/.shared/cleanup-actions-artifacts.py" .shared/cleanup-actions-artifacts.py
    test -f .github/workflows/actions-storage.yaml
    yq -e '.permissions.packages == "read"' "$workflow" >/dev/null
    yq -e '.jobs."package-access-drift".uses == "jr200-labs/github-action-templates/.github/workflows/check_package_access.yaml@shared-v0.1.0"' "$workflow" >/dev/null
    mv .github/workflows/ci.yaml .github/workflows/bespoke_ci.yaml
    printf '\n# drift\n' >> scripts/github-package-access-wizard
    if STRICT=1 SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared --check >wizard-drift.log 2>&1; then
        echo "expected sync-shared --check to reject package wizard drift" >&2
        exit 1
    fi
    grep -q 'drift: scripts/github-package-access-wizard differs from canonical' wizard-drift.log
    SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared
    STRICT=1 SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared --check
    printf '\n# drift\n' >> .shared/cleanup-actions-artifacts.py
    if STRICT=1 SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared --check >cleanup-drift.log 2>&1; then
        echo "expected sync-shared --check to reject artifact cleanup drift" >&2
        exit 1
    fi
    grep -q 'drift: .shared/cleanup-actions-artifacts.py differs from canonical' cleanup-drift.log
    SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared
    STRICT=1 SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared --check
)

size_limit_repo="$TMPDIR/size-limit-consumer"
make_consumer_repo "$size_limit_repo"
cat > "$size_limit_repo/.github/.shared-config.yaml" <<'YAML'
ref: shared-v0.1.0
workflows:
  - node-size-limit
YAML
(
    cd "$size_limit_repo"
    git init -q
    SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared
    test -f .github/workflows/ci-node-size-limit.yaml
    yq -e '.jobs.ci.with."run-size-limit" == true' .github/workflows/ci-node-size-limit.yaml >/dev/null
    ! yq -e '.jobs.commitlint' .github/workflows/ci-node-size-limit.yaml >/dev/null 2>&1
    mv .github/workflows/ci.yaml .github/workflows/bespoke_ci.yaml
    STRICT=1 SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared --check
)

node_integration_repo="$TMPDIR/node-integration-consumer"
make_consumer_repo "$node_integration_repo"
cat > "$node_integration_repo/.github/.shared-config.yaml" <<'YAML'
ref: shared-v0.1.0
workflows:
  - node
  - node-size-limit
  - node-integration
node-integration-push-paths:
  - '**/*.spec.ts'
  - pnpm-lock.yaml
YAML
(
    cd "$node_integration_repo"
    git init -q
    mv .github/workflows/ci.yaml .github/workflows/bespoke_ci.yaml
    export STRICT=1 SYNC_BASE_URL="file://$ROOT/consumers"
    ./scripts/sync-shared
    yq -o=json '.on.push.paths' .github/workflows/ci-node-integration.yaml | jq -e '. == ["**/*.spec.ts", "pnpm-lock.yaml"]' >/dev/null
    yq -e '.jobs.ci.with."run-integration" == false' .github/workflows/ci-node.yaml >/dev/null
    yq -e '.jobs.ci.with."run-size-limit" == true' .github/workflows/ci-node.yaml >/dev/null
    test ! -f .github/workflows/ci-node-size-limit.yaml
    ./scripts/sync-shared --check
    yq -i '."node-integration-push-paths" = "src/**"' .github/.shared-config.yaml
    if ./scripts/sync-shared --check >invalid-paths.log 2>&1; then
        echo "expected sync-shared to reject malformed integration push paths" >&2
        exit 1
    fi
    grep -q 'node-integration-push-paths must be a nonempty list' invalid-paths.log
)

metadata_repo="$TMPDIR/metadata-consumer"
make_consumer_repo "$metadata_repo"
# Bad consumer input: a repository-specific ci.yaml must not keep a duplicate
# lint-pr-metadata job when the shared hygiene workflow owns it.
cat > "$metadata_repo/.github/workflows/ci.yaml" <<'YAML'
name: ci

on:
  pull_request:

jobs:
  ci:
    uses: jr200-labs/github-action-templates/.github/workflows/ci_npmjs.yaml@master
  lint-pr-metadata:
    uses: jr200-labs/github-action-templates/.github/workflows/lint_pr_metadata.yaml@master
YAML
(
    cd "$metadata_repo"
    git init -q
    SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared
    test -f .github/workflows/lint.yaml
    test -f .github/workflows/ci.yaml
    ! grep -q 'lint_pr_metadata.yaml@master' .github/workflows/ci.yaml
    mv .github/workflows/ci.yaml .github/workflows/bespoke_ci.yaml
    STRICT=1 SYNC_BASE_URL="file://$ROOT/consumers" ./scripts/sync-shared --check
)

lint_repo="$TMPDIR/lint-consumer"
mkdir -p "$lint_repo/.github"
cp "$ROOT/shared/sync.sh" "$lint_repo/sync.sh"
cat > "$lint_repo/.release-please.local.json" <<'JSON'
{"release-type":"node","always-update":false}
JSON
cat > "$lint_repo/.github/.shared-config.yaml" <<'YAML'
ref: shared-v0.1.0
workflows:
  - hygiene
YAML
touch "$lint_repo/package.json"
cat > "$lint_repo/package.json" <<'JSON'
{
  "scripts": {
    "prepare": "husky",
    "test": "node --test"
  },
  "devDependencies": {
    "@commitlint/cli": "19.8.1",
    "@commitlint/config-conventional": "19.8.1",
    "husky": "9.1.7",
    "vitest": "3.2.4"
  }
}
JSON
mkdir -p "$lint_repo/.husky" "$lint_repo/.shared"
cat > "$lint_repo/commitlint.config.mjs" <<'JS'
export { default } from './.shared/commitlint.config.mjs';
JS
cat > "$lint_repo/.shared/commitlint.config.mjs" <<'JS'
export default {};
JS
cat > "$lint_repo/.husky/commit-msg" <<'SH'
npx --no -- commitlint --edit "$1"
SH
cat > "$lint_repo/pnpm-workspace.yaml" <<'YAML'
packages:
  - "."
YAML
(
    cd "$lint_repo"
    git init -q
    SYNC_BASE_URL="file://$ROOT/shared" ./sync.sh node
    test -f .shared/eslint.config.mjs
    test -f .shared/commitlint.config.mjs
    test -f commitlint.config.mjs
    test -f .husky/commit-msg
    test -x .githooks/commit-msg
    test -x .githooks/lint-message-text.sh
    test -f cog.toml
    test -f release-please-config.json
    test "$(jq -r '.["separate-pull-requests"]' release-please-config.json)" = 'true'
    test "$(jq -r '.["always-update"]' release-please-config.json)" = 'true'
    test "$(jq -r 'has("draft")' release-please-config.json)" = 'false'
    test "$(jq -r 'has("force-tag-creation")' release-please-config.json)" = 'false'
    test "$(jq -r '.["group-pull-request-title-pattern"]' release-please-config.json)" = 'chore${scope}: release${component} ${version}'
    test "$(jq -r '.["pull-request-title-pattern"]' release-please-config.json)" = 'chore${scope}: release${component} ${version}'
    test -f .syncpackrc.yaml
    test "$(git config --get core.hooksPath)" = ".githooks"
    grep -q '"prepare": "husky"' package.json
    grep -q '"@commitlint/cli"' package.json
    grep -q '"@commitlint/config-conventional"' package.json
    grep -q '"husky": "9.1.7"' package.json
    grep -q '"vitest": "3.2.4"' package.json
    grep -qx "packages:" pnpm-workspace.yaml
    grep -qx "minimumReleaseAge: 0" pnpm-workspace.yaml
)

rust_repo="$TMPDIR/rust-consumer"
mkdir -p "$rust_repo/.github" "$rust_repo/scripts"
cp "$ROOT/consumers/scripts/sync-shared" "$rust_repo/scripts/sync-shared"
cat > "$rust_repo/.github/.shared-config.yaml" <<'YAML'
ref: shared-v0.1.0
workflows:
  - rust
YAML
(
    cd "$rust_repo"
    export GITHUB_REPOSITORY=example/rust-consumer
    export STRICT=1 SYNC_BASE_URL="file://$ROOT/consumers"
    git init -q
    ./scripts/sync-shared
    caller=.github/workflows/ci-rust.yaml
    yq -e '.jobs.ci.with.bazel == true' "$caller" >/dev/null
    ./scripts/sync-shared --check

    yq -i '.["rust-bazel"] = false | .["rust-bazel-targets"] = ["//:tool", "//:tool_test"]' .github/.shared-config.yaml
    ./scripts/sync-shared
    yq -e '.jobs.ci.with.bazel == false' "$caller" >/dev/null
    test "$(yq -r '.jobs.ci.with.["bazel-targets"]' "$caller")" = '["//:tool","//:tool_test"]'
    ./scripts/sync-shared --check

    yq -i '.["rust-bazel-targets"] = ["--remote_cache="]' .github/.shared-config.yaml
    if ./scripts/sync-shared --check >rust-drift.log 2>&1; then
        echo "expected sync to reject a flag in the Rust target list" >&2
        exit 1
    fi
    grep -Fq 'rust-bazel-targets must be' rust-drift.log
)

(
    cd "$rust_repo"
    export GITHUB_REPOSITORY=example/rust-consumer
    export STRICT=1 SYNC_BASE_URL="file://$ROOT/consumers"
    cat > .github/.shared-config.yaml <<'YAML'
ref: shared-v0.1.0
workflows: [rust, macos-app]
rust-macos-portable: true
YAML
    cat > .github/macos-app.json <<'JSON'
{"app":"Example.app","artifact":"example","build":["example-build"],"portable":["example-test"]}
JSON
    printf '%s\n' '{"draft":true,"force-tag-creation":true}' > release-please-config.json
    ./scripts/sync-shared
    yq -e '.jobs.ci.with."macos-portable" == true and .jobs.app.needs == "ci" and
        .jobs.app.with."portable-preflight" == false' .github/workflows/ci-rust.yaml >/dev/null
    grep -Fq 'needs.ci.outputs.portable-commit' .github/workflows/ci-rust.yaml
    yq -e '(.on | has("pull_request") | not) and (.on | has("workflow_dispatch")) and
        (.on | has("repository_dispatch"))' .github/workflows/macos-app.yaml >/dev/null
    ./scripts/sync-shared --check
    yq -i '.["rust-bazel"] = false' .github/.shared-config.yaml
    if ./scripts/sync-shared --check > rust-macos-drift.log 2>&1; then
        echo "expected combined portable validation to require Bazel" >&2
        exit 1
    fi
    grep -Fq 'rust-macos-portable requires Bazel Rust CI' rust-macos-drift.log
)

# A private checkout has no persisted credentials. Compare with its local PR base.
(
    mkdir "$TMPDIR/pins-test"
    cd "$TMPDIR/pins-test"
    git init -q
    git config user.name Fixture
    git config user.email fixture@example.invalid
    commit_pins() {
        cat > Dockerfile <<EOF
# renovate: datasource=docker depName=example/app
ARG APP_VERSION=$1
# renovate: datasource=github-releases depName=github/codeql-action
ARG CODEQL_VERSION=codeql-bundle-v$2
EOF
        git add Dockerfile
        git -c core.hooksPath=/dev/null commit -qm "test: pin $1 and $2"
    }
    unset GITHUB_EVENT_PATH
    commit_pins 2.0.0 2.27.6
    commit_pins 2.0.0 2.27.7
    bash "$ROOT/scripts/lint-version-downgrades.sh" "$(git rev-parse HEAD^)"
    commit_pins 1.0.0 2.27.6
    bash "$ROOT/scripts/lint-version-downgrades.sh" "$(git rev-parse HEAD)"
    if bash "$ROOT/scripts/lint-version-downgrades.sh" "$(git rev-parse HEAD^)" 2> downgrade.log; then
        exit 1
    fi
    grep -q 'downgraded 2.0.0 -> 1.0.0' downgrade.log
    grep -q 'downgraded codeql-bundle-v2.27.7 -> codeql-bundle-v2.27.6' downgrade.log
)

unified_repo="$TMPDIR/lint"
mkdir -p "$unified_repo/.github"
(
    cd "$unified_repo"
    export STRICT=1 SYNC_BASE_URL="file://$ROOT/consumers" GITHUB_REPOSITORY=example/lint
    git init -q
    git config user.name Fixture
    git config user.email fixture@example.invalid
    config=.github/.shared-config.yaml
    printf 'ref: shared-v0.1.0\nworkflows: [hygiene, python, docker, node, go]\n' > "$config"
    bash "$ROOT/consumers/scripts/sync-shared" --bootstrap
    ./scripts/sync-shared --check
    test -f .github/workflows/lint.yaml
    for old in commitlint drift-check lint-pr-metadata lint-no-auto-merge lint-version-downgrades lint-workflow-runners; do
        head -n 1 .github/workflows/lint.yaml > ".github/workflows/$old.yaml"
    done
    cp .github/workflows/lint.yaml .github/workflows/bespoke_custom.yaml
    if ./scripts/sync-shared --check >/dev/null 2>&1; then
        echo "retired callers did not trigger drift" >&2
        exit 1
    fi
    ./scripts/sync-shared
    ./scripts/sync-shared --check
    (
        mkdir -p "$TMPDIR/snapshot/ref" "$TMPDIR/mock-bin"
        cp -R "$ROOT/consumers" "$ROOT/shared" "$TMPDIR/snapshot/ref/"
        tar -czf "$TMPDIR/snapshot.tar.gz" -C "$TMPDIR/snapshot" ref
        cat > "$TMPDIR/mock-bin/curl" <<'MOCK'
#!/bin/bash
set -eu
echo "$*" >> "$FIXTURE/calls"
while [[ "$1" != -o ]]; do shift; done
cp "$FIXTURE/snapshot.tar.gz" "$2"
MOCK
        chmod +x "$TMPDIR/mock-bin/curl"
        unset SYNC_BASE_URL SYNC_SHARED_BASE_URL
        FIXTURE="$TMPDIR" PATH="$TMPDIR/mock-bin:$PATH" ./scripts/sync-shared --check
        test "$(wc -l < "$TMPDIR/calls")" -eq 1
    )
    test -f .github/workflows/bespoke_custom.yaml
    yq -e '.jobs.commitlint.uses == "jr200-labs/github-action-templates/.github/workflows/lint_commits.yaml@shared-v0.1.0"' .github/workflows/lint.yaml >/dev/null
    yq -e '(.jobs.commitlint | has("name")) == false' "$ROOT/.github/workflows/lint_commits.yaml" >/dev/null
    for old in commitlint drift-check lint-pr-metadata lint-no-auto-merge lint-version-downgrades lint-workflow-runners; do
        test ! -f ".github/workflows/$old.yaml"
    done
    for lang in python go node; do
        yq -e '.jobs.ci.with."shared-pr-lint" == true' ".github/workflows/ci-$lang.yaml" >/dev/null
    done
    git add "$config"
    git -c core.hooksPath=/dev/null commit -qm 'test: record consolidated defaults'
    export BASE_SHA="$(git rev-parse HEAD)" GITHUB_OUTPUT="$TMPDIR/checks"
    yq -i '.lint = {"dockerfile":false,"ruff":false,"release-please":true,"version-downgrades":false}' "$config"
    ./scripts/sync-shared --check
    bash "$ROOT/scripts/resolve-hygiene-policy.sh"
    sed -n 's/^parallel=//p' "$GITHUB_OUTPUT" | jq -e '
      keys == ["artifact-retention","auto-merge","release-please","workflow-runners"]
    ' >/dev/null
    for check in dockerfile ruff release-please version-downgrades; do
        grep -qx "$check=true" "$GITHUB_OUTPUT"
    done
    git add "$config"
    git -c core.hooksPath=/dev/null commit -qm 'test: accept the optional settings'
    BASE_SHA=$(git rev-parse HEAD)
    : > "$GITHUB_OUTPUT"
    bash "$ROOT/scripts/resolve-hygiene-policy.sh"
    for check in dockerfile ruff version-downgrades; do
        grep -qx "$check=false" "$GITHUB_OUTPUT"
    done
    grep -qx 'release-please=true' "$GITHUB_OUTPUT"
    yq -i '.lint.project = true' "$config"
    : > "$GITHUB_OUTPUT"
    bash "$ROOT/scripts/resolve-hygiene-policy.sh"
    grep -qx 'project=true' "$GITHUB_OUTPUT"
    git add "$config"
    git -c core.hooksPath=/dev/null commit -qm 'test: require project checks'
    BASE_SHA=$(git rev-parse HEAD)
    yq -i '.lint.project = false' "$config"
    : > "$GITHUB_OUTPUT"
    bash "$ROOT/scripts/resolve-hygiene-policy.sh"
    grep -qx 'project=true' "$GITHUB_OUTPUT"
    for bad in '{"project":"echo bypass"}' '{"workflow-runners":false}' '{"ruff":"true"}' '{"typo":true}' 'false'; do
        BAD="$bad" yq -i '.lint = env(BAD)' "$config"
        if ./scripts/sync-shared --check > /dev/null 2>&1 ||
           bash "$ROOT/scripts/resolve-hygiene-policy.sh" 2>/dev/null; then
            echo "accepted invalid lint policy $bad" >&2
            exit 1
        fi
    done
)

# Composite checks must remain independently visible after an earlier failure.
yq -o=json '.' "$ROOT/.github/workflows/lint_commits.yaml" | jq -e '
  (.jobs | length == 1) and
  (.jobs.commitlint.steps | map(select((.uses // "") | test("/actions/(lint-|run-checks)"))) |
    (map(.id) | sort) == (["title","commits","metadata","versions","policies","dockerfile","ruff","drift"] | sort)
    and all(.[]; (.if | contains("!cancelled()")) and (has("continue-on-error") | not)))
' >/dev/null

# Render a moving workflow ref from a fixed caller snapshot. Older release
# archives already pin their templates to the snapshot tag.
(
    cd "$TMPDIR"
    mkdir -p org-ref/.github org-template
    cp -R "$ROOT/consumers" org-template/consumers
    cd org-ref
    export STRICT=1 GITHUB_REPOSITORY=whengas/fixture
    export SYNC_BASE_URL="file://$TMPDIR/org-template/consumers"
    export SYNC_SHARED_BASE_URL="file://$ROOT/shared"
    sed -i 's|@master|@shared-v0.1.162|g' "$TMPDIR/org-template/consumers/workflows/lint.yaml"
    printf 'ref: org-channel-1\ncaller-ref: shared-v0.1.162\nworkflows: [hygiene, docker-ci, docker]\n' > .github/.shared-config.yaml
    bash "$ROOT/consumers/scripts/sync-shared" --bootstrap
    ./scripts/sync-shared --check
    yq -e '.jobs.commitlint.uses | test("@org-channel-1$")' .github/workflows/lint.yaml >/dev/null
    yq -e '.jobs.ci.uses | test("@shared-v0[.]1[.]162$")' .github/workflows/ci-docker.yaml >/dev/null
    yq -e '.jobs.main.uses | test("@shared-v0[.]1[.]162$")' .github/workflows/build-docker-image.yaml >/dev/null
    # Exercise published templates as well as the GHCR override generated at sync time.
    sed -i 's|@master|@shared-v0.1.162|g' "$TMPDIR/org-template/consumers/workflows/"{ci-docker,build-docker-image}.yaml
    yq -i '."docker-use-channel" = true' .github/.shared-config.yaml
    ./scripts/sync-shared
    ./scripts/sync-shared --check
    yq -e '.jobs.ci.uses | test("ci_docker.yaml@org-channel-1$")' .github/workflows/ci-docker.yaml >/dev/null
    yq -e '.jobs.main.uses | test("@org-channel-1$")' .github/workflows/build-docker-image.yaml >/dev/null
    yq -e '.jobs.discover-images.steps[] | select(.id == "promote") | .uses | test("@org-channel-1$")' .github/workflows/build-docker-image.yaml >/dev/null
    yq -i '."docker-ci-ghcr-read" = true' .github/.shared-config.yaml
    ./scripts/sync-shared
    yq -e '.jobs.ci.uses | test("ci_docker_ghcr.yaml@org-channel-1$")' .github/workflows/ci-docker.yaml >/dev/null
    yq -i '."docker-use-channel" = "true"' .github/.shared-config.yaml
    if ./scripts/sync-shared >/dev/null 2>&1; then
        echo "accepted a string as a Docker channel switch" >&2
        exit 1
    fi
    yq -i 'del(."docker-use-channel")' .github/.shared-config.yaml
    yq -i 'del(."caller-ref")' .github/.shared-config.yaml
    if ./scripts/sync-shared --check >/dev/null 2>&1; then
        echo "accepted an organization ref without an immutable caller snapshot" >&2
        exit 1
    fi
)
