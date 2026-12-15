#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
command=$(jq -er '
  .packageRules[]
  | select(.matchManagers == ["cargo"] and .postUpgradeTasks.executionMode == "branch")
  | .postUpgradeTasks
  | select(.fileFilters == ["MODULE.bazel.lock"])
  | .commands[]
' "$root/default.json")
test "$command" = /gat/scripts/refresh-renovate-bazel-lock.sh
workflow="$root/.github/workflows/renovate.yaml"
test "$(grep -Fc '/_gha_templates:/gat:ro' "$workflow")" -eq 2
mapfile -t allowlists < <(sed -n "s/.*RENOVATE_ALLOWED_COMMANDS: '\(.*\)'/\1/p" "$workflow")
test "${#allowlists[@]}" -eq 2
for allowlist in "${allowlists[@]}"; do
  grep -Pq -- "$allowlist" <<<"$command"
  ! grep -Pq -- "$allowlist" <<<"$command --extra"
done

scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT

templates="$scratch/gat"
mkdir -p "$templates/scripts" "$templates/consumers/files/.shared" "$scratch/consumer"
cp "$root/scripts/refresh-renovate-bazel-lock.sh" "$templates/scripts/"
cat > "$templates/consumers/files/.shared/install-ci-bazel.sh" <<'INSTALLER'
#!/usr/bin/env bash
set -euo pipefail
cat > "$1" <<'BAZEL'
#!/usr/bin/env bash
set -euo pipefail
[[ "$#" == 4 && "$*" == '--batch mod deps --lockfile_mode=update' ]]
cp Cargo.lock MODULE.bazel.lock
BAZEL
chmod +x "$1"
INSTALLER

cd "$scratch/consumer"
printf 'updated dependency\n' > Cargo.lock
"$templates/scripts/refresh-renovate-bazel-lock.sh"
test ! -e MODULE.bazel.lock

touch MODULE.bazel MODULE.bazel.lock .bazelversion .bazel-checksums
"$templates/scripts/refresh-renovate-bazel-lock.sh"
cmp Cargo.lock MODULE.bazel.lock

printf 'exit 7\n' > "$templates/consumers/files/.shared/install-ci-bazel.sh"
result=0
"$templates/scripts/refresh-renovate-bazel-lock.sh" || result=$?
test "$result" -eq 7
cmp Cargo.lock MODULE.bazel.lock
