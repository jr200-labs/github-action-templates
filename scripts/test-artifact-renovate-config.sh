#!/usr/bin/env bash
set -euo pipefail

root=$(git rev-parse --show-toplevel)
tmpdir=$(mktemp -d)
trap 'rm -rf "$tmpdir"' EXIT

cat > "$tmpdir/artifacts.yaml" <<'YAML'
version: 1
artifacts:
  - component: api
    publisher: docker
    type: docker
    name: ghcr.io/example-org/api
    renovate:
      repository: example-org/infrastructure
      dependencies:
        - example-org/api
  - component: api
    publisher: docker
    type: docker
    name: ghcr.io/example-org/api-worker
    renovate:
      repository: example-org/infrastructure
      dependencies:
        - example-org/api-worker
        - example-org/api
  - component: api
    publisher: docker
    type: docker
    name: ghcr.io/example-org/api-docs
    renovate:
      repository: example-org/documentation
      dependencies:
        - example-org/api-docs
  - component: api
    publisher: npm
    type: npm
    name: "@example-org/api"
    renovate:
      repository: example-org/infrastructure
      dependencies:
        - "@example-org/api"
  - component: java-client
    publisher: maven-central
    type: maven
    name: org.example:api-client
    renovate:
      repository: example-org/infrastructure
      dependencies:
        - org.example:api-client
YAML

docker=$($root/scripts/resolve-artifact-renovate.sh "$tmpdir/artifacts.yaml" docker api)
jq -e '.include | length == 2' <<<"$docker" >/dev/null
jq -e '.include[] | select(.target_repository == "example-org/infrastructure") | .artifact_name == "ghcr.io/example-org/api, ghcr.io/example-org/api-worker"' <<<"$docker" >/dev/null
jq -e '.include[] | select(.target_repository == "example-org/infrastructure") | .artifact_type == "docker"' <<<"$docker" >/dev/null
jq -e '.include[] | select(.target_repository == "example-org/infrastructure") | .dependencies == ["example-org/api", "example-org/api-worker"]' <<<"$docker" >/dev/null
jq -e '.include[] | select(.target_repository == "example-org/documentation") | .dependencies == ["example-org/api-docs"]' <<<"$docker" >/dev/null

npm=$($root/scripts/resolve-artifact-renovate.sh "$tmpdir/artifacts.yaml" npm api)
jq -e '.include[0].artifact_type == "npm"' <<<"$npm" >/dev/null

custom=$($root/scripts/resolve-artifact-renovate.sh "$tmpdir/artifacts.yaml" maven-central java-client)
jq -e '.include[0].artifact_type == "maven"' <<<"$custom" >/dev/null
jq -e '.include[0].dependencies == ["org.example:api-client"]' <<<"$custom" >/dev/null

missing=$($root/scripts/resolve-artifact-renovate.sh "$tmpdir/missing.yaml" docker api)
jq -e '.include == [{"configured":false}]' <<<"$missing" >/dev/null

unmatched=$($root/scripts/resolve-artifact-renovate.sh "$tmpdir/artifacts.yaml" pypi api)
jq -e '.include == [{"configured":false}]' <<<"$unmatched" >/dev/null

echo 'version: 1' > "$tmpdir/invalid.yaml"
if $root/scripts/resolve-artifact-renovate.sh "$tmpdir/invalid.yaml" docker api >/dev/null 2>&1; then
  echo "invalid catalog was accepted" >&2
  exit 1
fi

# Exercise the actual notification step for no targets, a single target and fan-out.
mkdir -p "$tmpdir/.github"
cp "$tmpdir/artifacts.yaml" "$tmpdir/.github/artifacts.yaml"
ln -s "$root" "$tmpdir/_gha_templates"
yq -r '.jobs.resolve.steps[] | select(.id == "resolve").run' \
  "$root/.github/workflows/notify_artifact_published.yaml" > "$tmpdir/resolve.sh"
(
  cd "$tmpdir"
  export COMPONENT=api GITHUB_OUTPUT="$tmpdir/output"
  PUBLISHER=release bash resolve.sh
  test ! -s output
  PUBLISHER="release npm" bash resolve.sh
  jq -e 'length == 1 and .[0].publisher == "npm"' <<<"$(sed -n 's/^target=//p' output)" >/dev/null
  : > output
  PUBLISHER="release npm docker" bash resolve.sh
  jq -e '[.[].publisher] == ["docker","docker,npm"] and (.[1].dependencies | length == 3)' <<<"$(sed -n 's/^target=//p' output)" >/dev/null
)

node --test "$root/scripts/test-notify-artifact.cjs"

echo "test-artifact-renovate-config: ok"
