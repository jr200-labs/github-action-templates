#!/usr/bin/env bash
set -euo pipefail

ROOT=$(git rev-parse --show-toplevel)
reusable="$ROOT/.github/workflows/release_please.yaml"
release_caller="$ROOT/consumers/workflows/release-please.yaml"
docker_caller="$ROOT/consumers/workflows/build-docker-image.yaml"
artifact_callers=(
  "$docker_caller"
  "$ROOT/consumers/workflows/build-helm-chart.yaml"
  "$ROOT/consumers/workflows/publish-crate.yaml"
  "$ROOT/consumers/workflows/publish-npm-package.yaml"
  "$ROOT/consumers/workflows/publish-oci-artifact.yaml"
  "$ROOT/consumers/workflows/publish-wheel.yaml"
)

grep -Fq 'releases: ${{ steps.release.outputs.releases_created' "$reusable" || \
    grep -Fq 'releases: ${{ steps.inline.outputs.releases || steps.normalize-releases.outputs.releases' "$reusable"
grep -Fq 'id: release-retry' "$reusable"
grep -Fq "if: steps.release.outcome == 'failure'" "$reusable"
grep -Fq 'Snapshot releases before release-please' "$reusable"
grep -Fq "RECOVER_HEAD_DRAFTS: \${{ github.event_name == 'workflow_dispatch' && github.ref_protected && github.ref == format('refs/heads/{0}', github.event.repository.default_branch) }}" "$reusable"
grep -Fq 'BEFORE_RELEASES="$before_releases" AFTER_RELEASES="$after_releases"' "$reusable"
grep -Fq 'release: ${{ fromJSON(needs.release.outputs.releases) }}' "$release_caller"
grep -Fq 'uses: ./.github/workflows/release-artifacts.yaml' "$release_caller"
grep -Fq 'release: ${{ toJSON(matrix.release) }}' "$release_caller"
grep -Fq "fromJSON(inputs.release || '{}').component" "$docker_caller"
grep -Fq 'if [ -n "$RELEASE_COMPONENT" ] && [ "$RELEASE_COMPONENT" != "." ]; then' "$docker_caller"
grep -Fq 'select(.component == strenv(RELEASE_COMPONENT))' "$docker_caller"
grep -Fq 'success-tag-prefix: ${{ matrix.success-tag-prefix' "$docker_caller"
for caller in "${artifact_callers[@]}"; do
  grep -Fq "run-name: \${{ github.event.client_payload['release-tag']" "$caller"
done
test "$(grep -c 'include-component-in-tag' "$reusable")" -ge 2
# Exercise release setup with external downloads disabled.
(
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  cd "$work"
  export GITHUB_ACTION_PATH="$ROOT/actions/setup-release-tools" GITHUB_ENV="$work/env"
  export CURL_HOME="$work"
  echo 'proto = "=file"' > .curlrc
  echo '{"release-type":"go"}' > .release-please.local.json
  yq -er '.runs.steps[0].run' "$GITHUB_ACTION_PATH/action.yml" | bash -eo pipefail
  jq -e '."release-type" == "go" and ."always-update"' release-please-config.json >/dev/null
  bash .shared/lint-release-please-config.sh release-please-config.json
  tools=$(sed -n 's/^GAT_RELEASE_ROOT=//p' "$GITHUB_ENV")
  test -f "$tools/shared/.githooks/lint-message-text.sh"
  test -f "$tools/scripts/reconcile-release-please.sh"
)


config='{"packages":{".":{"component":"application"},"cmd/worker":{"component":"worker"}}}'
paths='[".","cmd/worker"]'
outputs='{"tag_name":"application-v1.2.3","version":"1.2.3","sha":"aaa","cmd/worker--tag_name":"worker-v0.4.0","cmd/worker--version":"0.4.0","cmd/worker--sha":"bbb"}'

releases=$(jq -cn \
    --argjson paths "$paths" \
    --argjson outputs "$outputs" \
    --argjson config "$config" '
      [
        $paths[] as $path
        | (if $path == "." then "" else ($path + "--") end) as $prefix
        | {
            path: $path,
            component: ($config.packages[$path].component // $path),
            tag_name: $outputs[$prefix + "tag_name"],
            version: $outputs[$prefix + "version"],
            sha: $outputs[$prefix + "sha"]
          }
      ]
    ')

jq -e '
  length == 2
  and .[0] == {path: ".", component: "application", tag_name: "application-v1.2.3", version: "1.2.3", sha: "aaa"}
  and .[1] == {path: "cmd/worker", component: "worker", tag_name: "worker-v0.4.0", version: "0.4.0", sha: "bbb"}
' <<<"$releases" >/dev/null

reconciler="$ROOT/scripts/reconcile-release-please.sh"
manifest=$(mktemp)
config_file=$(mktemp)
trap 'rm -f "${images:-}" "$manifest" "$config_file"' EXIT
printf '%s\n' '{".":"1.2.3","cmd/worker":"0.4.0"}' >"$manifest"
printf '%s\n' \
  '{"include-component-in-tag":false,"include-v-in-tag":true,"packages":{".":{"component":"application"},"cmd/worker":{"component":"worker","include-component-in-tag":true}}}' \
  >"$config_file"

recovered=$(
  CONFIG_FILE="$config_file" \
  MANIFEST_FILE="$manifest" \
  BEFORE_RELEASES='[{"id":1,"tag_name":"v1.2.2","draft":false},{"id":2,"tag_name":"worker-v0.3.0","draft":false}]' \
  AFTER_RELEASES='[{"id":1,"tag_name":"v1.2.2","draft":false},{"id":2,"tag_name":"worker-v0.3.0","draft":false},{"id":3,"tag_name":"v1.2.3","draft":true},{"id":4,"tag_name":"worker-v0.4.0","draft":false}]' \
  RELEASE_SHA=abc123 \
  "$reconciler"
)
jq -e '
  length == 2
  and .[0] == {path: ".", component: "application", tag_name: "v1.2.3", version: "1.2.3", sha: "abc123", release_id: 3}
  and .[1] == {path: "cmd/worker", component: "worker", tag_name: "worker-v0.4.0", version: "0.4.0", sha: "abc123", release_id: 4}
' <<<"$recovered" >/dev/null

combined=$(
  CONFIG_FILE="$config_file" \
  MANIFEST_FILE="$manifest" \
  FIRST_PATHS='["."]' \
  FIRST_OUTPUTS='{"tag_name":"v1.2.3","version":"1.2.3","sha":"abc123"}' \
  RETRY_PATHS='["cmd/worker"]' \
  RETRY_OUTPUTS='{"cmd/worker--tag_name":"worker-v0.4.0","cmd/worker--version":"0.4.0","cmd/worker--sha":"abc123"}' \
  BEFORE_RELEASES='[{"id":3,"tag_name":"v1.2.3","draft":true},{"id":2,"tag_name":"worker-v0.3.0","draft":false}]' \
  AFTER_RELEASES='[{"id":3,"tag_name":"v1.2.3","draft":true},{"id":2,"tag_name":"worker-v0.3.0","draft":false},{"id":4,"tag_name":"worker-v0.4.0","draft":false}]' \
  RELEASE_SHA=abc123 \
  "$reconciler"
)
jq -e 'map({tag_name, release_id}) == [{tag_name:"v1.2.3",release_id:3},{tag_name:"worker-v0.4.0",release_id:4}]' <<<"$combined" >/dev/null

# A queued component release can observe a newer target branch and create a
# second component release whose version is newer than the run's checked-out
# manifest. Release Please reports both releases explicitly; reconciliation
# must retain those outputs instead of orphaning their publication events.
concurrent=$(
  CONFIG_FILE="$config_file" \
  MANIFEST_FILE="$manifest" \
  FIRST_PATHS='["cmd/worker","."]' \
  FIRST_OUTPUTS='{"releases_created":"true","cmd/worker--tag_name":"worker-v0.4.0","cmd/worker--version":"0.4.0","cmd/worker--sha":"worker-sha","tag_name":"v1.2.4","version":"1.2.4","sha":"application-sha"}' \
  BEFORE_RELEASES='[{"id":3,"tag_name":"v1.2.3","draft":false},{"id":2,"tag_name":"worker-v0.3.0","draft":false}]' \
  AFTER_RELEASES='[{"id":3,"tag_name":"v1.2.3","draft":false},{"id":2,"tag_name":"worker-v0.3.0","draft":false},{"id":5,"tag_name":"v1.2.4","draft":false},{"id":4,"tag_name":"worker-v0.4.0","draft":false}]' \
  RELEASE_SHA=queued-run-sha \
  "$reconciler"
)
jq -e '
  length == 2
  and .[0] == {path: ".", component: "application", tag_name: "v1.2.4", version: "1.2.4", sha: "application-sha", release_id: 5}
  and .[1] == {path: "cmd/worker", component: "worker", tag_name: "worker-v0.4.0", version: "0.4.0", sha: "worker-sha", release_id: 4}
' <<<"$concurrent" >/dev/null

replayed=$(
  CONFIG_FILE="$config_file" \
  MANIFEST_FILE="$manifest" \
  BEFORE_RELEASES='[{"id":3,"tag_name":"v1.2.3","draft":true},{"id":4,"tag_name":"worker-v0.4.0","draft":false}]' \
  AFTER_RELEASES='[{"id":3,"tag_name":"v1.2.3","draft":true},{"id":4,"tag_name":"worker-v0.4.0","draft":false}]' \
  RELEASE_SHA=abc123 \
  REPLAY_TAG=v1.2.3 \
  "$reconciler"
)
jq -e '. == [{path: ".", component: "application", tag_name: "v1.2.3", version: "1.2.3", sha: "abc123", release_id: 3}]' \
  <<<"$replayed" >/dev/null

# Protected branch recovery resumes a draft on the exact checkout only.
(
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  cd "$work"
  git init -q
  git config user.name "Release Fixture"
  git config user.email "fixture@example.test"
  git commit -qm 'chore: seed release history' --allow-empty
  git tag worker-v0.4.0
  git commit -qm 'chore: release 1.2.3' --allow-empty
  git tag -am 'application release' v1.2.3
  git tag unrelated-v9.9.9

  export CONFIG_FILE="$config_file" MANIFEST_FILE="$manifest"
  export RELEASE_SHA="$(git rev-parse HEAD)"
  export BEFORE_RELEASES='[{"id":3,"tag_name":"v1.2.3","draft":true},{"id":4,"tag_name":"worker-v0.4.0","draft":true},{"id":9,"tag_name":"unrelated-v9.9.9","draft":true}]'
  export AFTER_RELEASES="$BEFORE_RELEASES"
  jq -e 'length == 0' <<<"$("$reconciler")" >/dev/null
  export RECOVER_HEAD_DRAFTS=true
  jq -e --arg sha "$RELEASE_SHA" 'map({release_id, sha}) == [{release_id:3, sha:$sha}]' \
    <<<"$("$reconciler")" >/dev/null
  AFTER_RELEASES="$(jq -c 'map(if .id == 3 then .draft = false else . end)' <<<"$AFTER_RELEASES")" \
    "$reconciler" | jq -e 'length == 0' >/dev/null

  # Explicit releases supersede a draft for the same component.
  FIRST_PATHS='["."]' FIRST_OUTPUTS='{"tag_name":"v1.2.4","version":"1.2.4","sha":"later"}' \
    AFTER_RELEASES="$(jq -c '. + [{id:5,tag_name:"v1.2.4",draft:true}]' <<<"$AFTER_RELEASES")" \
    "$reconciler" | jq -e 'map(.release_id) == [5]' >/dev/null
)

if CONFIG_FILE="$config_file" \
  MANIFEST_FILE="$manifest" \
  BEFORE_RELEASES='[]' \
  AFTER_RELEASES='[{"id":9,"tag_name":"unrelated-v9.9.9","draft":false}]' \
  RELEASE_SHA=abc123 \
  "$reconciler" >/dev/null 2>&1; then
  echo "reconciler accepted an unconfigured release tag" >&2
  exit 1
fi

images=$(mktemp)
printf '%s\n' \
  'images:' \
  '  - name: runtime' \
  '    component: runtime' \
  '  - name: application' >"$images"

all_images=$(yq -o=json -I=0 '{"include": .images}' "$images")
runtime_images=$(RELEASE_COMPONENT=runtime yq -o=json -I=0 \
  '{"include": [.images[] | select(.component == strenv(RELEASE_COMPONENT))]}' \
  "$images")

jq -e '.include | map(.name) == ["runtime", "application"]' \
  <<<"$all_images" >/dev/null
jq -e '.include | map(.name) == ["runtime"]' <<<"$runtime_images" >/dev/null

python3 "$ROOT/scripts/test-release-gate.py"
echo "test-component-releases: OK"
