#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

cat >"$tmp/package-access.yaml" <<'EOF'
version: 1
packages:
  - owner: example
    owner_kind: organization
    package_type: container
    name: runtime
    repository: example/consumer
    required_access: read
    visibility: private
EOF

cat >"$tmp/curl" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
output=
while [[ $# -gt 0 ]]; do
  case "$1" in
    --output) output="$2"; shift 2 ;;
    --write-out) shift 2 ;;
    *) shift ;;
  esac
done
if [[ -n "${MOCK_BODY:-}" ]]; then
  printf '%s\n' "$MOCK_BODY" >"$output"
else
  printf '%s\n' '{"visibility":"private"}' >"$output"
fi
printf '%s' "${MOCK_STATUS:-200}"
EOF
chmod +x "$tmp/curl"

cat >"$tmp/gh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
if [[ -f "$MOCK_GH_STATE.attempt" ]] && [[ "$(cat "$MOCK_GH_STATE.attempt")" == 3 ]]; then
  MOCK_WIZARD_CONCLUSION=success
fi
default_log="DRIFT: example/consumer's token cannot read example/runtime (HTTP 404)"
case "$1 $2" in
  "api repos/example/consumer") echo main ;;
  "api repos/example/consumer/commits/main") git rev-parse HEAD ;;
  "api repos/example/consumer/actions/runs?"*)
    cat "$MOCK_GH_STATE.runs" ;;
  "api repos/example/consumer/actions/runs/456")
    if [[ "$*" == *--jq* ]]; then cat "$MOCK_GH_STATE.attempt"
    else jq --argjson n "$(cat "$MOCK_GH_STATE.attempt")" '.workflow_runs[0] | .run_attempt=$n' "$MOCK_GH_STATE.runs"; fi ;;
  "run rerun")
    [[ "$3" == 456 ]]
    echo "$(( $(cat "$MOCK_GH_STATE.attempt") + 1 ))" >"$MOCK_GH_STATE.attempt" ;;
  "auth status") exit 0 ;;
  "workflow run")
    [[ "$*" != *runner=* ]]
    for argument in "$@"; do
      case "$argument" in request_id=*) printf '%s\n' "${argument#request_id=}" >"$MOCK_GH_STATE" ;; esac
    done
    ;;
  "run list")
    request_id="$(cat "$MOCK_GH_STATE")"
    printf '%s\n' '[{"databaseId":123,"displayTitle":"package-access-drift ('"${request_id}"')","url":"https://github.example/run/123"}]'
    ;;
  "run watch")
    [[ "${MOCK_WIZARD_CONCLUSION:-success}" == success ]]
    ;;
  "run view")
    if [[ " $* " == *" --log-failed "* ]]; then
      echo "${MOCK_WIZARD_LOG:-$default_log}"
    else
      printf '%s\n' "${MOCK_WIZARD_CONCLUSION:-success}"
    fi
    ;;
  *) echo "unexpected gh invocation: $*" >&2; exit 2 ;;
esac
EOF
chmod +x "$tmp/gh"

run_check() {
  PATH="$tmp:$PATH" GH_TOKEN=test-token \
    "$root/scripts/check-package-access.sh" "$tmp/package-access.yaml" example/consumer
}

run_check | grep -q 'OK: example/consumer can read example/runtime'

if MOCK_STATUS=404 run_check >"$tmp/missing.out" 2>&1; then
  echo "missing package access unexpectedly passed" >&2
  exit 1
fi
grep -q "DRIFT: example/consumer's token cannot read example/runtime" "$tmp/missing.out"

if MOCK_BODY='{"visibility":"public"}' run_check >"$tmp/visibility.out" 2>&1; then
  echo "visibility drift unexpectedly passed" >&2
  exit 1
fi
grep -q 'DRIFT: example/runtime visibility is public; expected private' "$tmp/visibility.out"

cd "$tmp"
git init -q -b main
mkdir -p .github/workflows
touch .github/workflows/package-access-drift.yaml
sed '1,2d;s/name: runtime/name: runtime-extra/' package-access.yaml >extra
cat extra >>package-access.yaml
git add package-access.yaml .github
git -c user.name=Test -c user.email=test@example.org commit -qm fixture
wizard_output="$(
  export MOCK_GH_STATE="$tmp/gh-state"
  export MOCK_WIZARD_CONCLUSION=success
  export PATH="$tmp:$PATH"
  "$root/consumers/files/scripts/github-package-access-wizard" "$tmp/package-access.yaml"
)"
grep -Fq 'Package access is in sync. No changes are needed.' <<<"$wizard_output"
if grep -Fq 'Required Actions access:' <<<"$wizard_output"; then
  echo "wizard printed repair instructions for synchronized access" >&2
  exit 1
fi

if wizard_output="$(
  export MOCK_GH_STATE="$tmp/gh-state"
  export MOCK_WIZARD_CONCLUSION=failure
  export PATH="$tmp:$PATH"
  "$root/consumers/files/scripts/github-package-access-wizard" "$tmp/package-access.yaml"
)"; then
  echo "wizard unexpectedly passed when the repository token lacked access" >&2
  exit 1
fi
grep -Fq 'Package access drift detected' <<<"$wizard_output"
grep -Fq 'https://github.com/orgs/example/packages/container/runtime/settings' <<<"$wizard_output"
if grep -Fq 'runtime-extra' <<<"$wizard_output"; then exit 1; fi
if grep -Fq '/container/package/runtime/settings' <<<"$wizard_output"; then
  echo "wizard generated the package landing route instead of the settings route" >&2
  exit 1
fi

set +e
wizard_output="$(
  export MOCK_GH_STATE="$tmp/gh-state"
  export MOCK_WIZARD_CONCLUSION=failure
  export MOCK_WIZARD_LOG='runner provisioning failed'
  export PATH="$tmp:$PATH"
  "$root/consumers/files/scripts/github-package-access-wizard" "$tmp/package-access.yaml" 2>&1
)"
wizard_status=$?
set -e
if [[ "$wizard_status" -ne 2 ]]; then
  echo "wizard treated an infrastructure failure as package access drift" >&2
  exit 1
fi
grep -Fq 'workflow failed before reporting drift' <<<"$wizard_output"
if grep -Fq 'Required Actions access:' <<<"$wizard_output"; then
  echo "wizard printed repair instructions for an infrastructure failure" >&2
  exit 1
fi

git switch -qc bootstrap
export MOCK_GH_STATE="$tmp/gh-state" PATH="$tmp:$PATH" MOCK_WIZARD_CONCLUSION=failure
wizard="$root/consumers/files/scripts/github-package-access-wizard"
echo 1 >"$MOCK_GH_STATE.attempt"
echo '{"workflow_runs":[]}' >"$MOCK_GH_STATE.runs"
if "$wizard" package-access.yaml >missing.log 2>&1; then exit 1; fi
grep -q 'No package access PR check' missing.log
jq -n --arg sha "$(git rev-parse HEAD)" '{workflow_runs:[{id:456,run_attempt:1,status:"completed",
  path:".github/workflows/package-access-drift.yaml",head_repository:{full_name:"example/consumer"},
  event:"pull_request",head_branch:"bootstrap",head_sha:$sha,html_url:"https://github.example/run/456"}]}' >"$MOCK_GH_STATE.runs"
# Exercise the interactive confirmation without opening a browser.
printf '#!/bin/sh\necho "$1" >>"$MOCK_GH_STATE.open"\n' >open
chmod +x open
printf '\n' | env -u CI script -qec "bash '$wizard' package-access.yaml" /dev/null >interactive.log
grep -q 'Package access is in sync' interactive.log
[[ "$(cat "$MOCK_GH_STATE.attempt")" == 3 ]]
[[ "$(cat "$MOCK_GH_STATE.open")" == https://github.com/orgs/example/packages/container/runtime/settings ]]
echo 'package access checks passed'
