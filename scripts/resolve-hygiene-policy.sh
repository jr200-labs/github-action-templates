#!/usr/bin/env bash
set -euo pipefail

# Existing checks stay active on a PR that removes them. Also cover newly
# added groups as soon as their language jobs delegate checks to shared lint.
config=.github/.shared-config.yaml
git cat-file -e "$BASE_SHA^{commit}"
base='{}'
if git cat-file -e "$BASE_SHA:$config" 2>/dev/null; then
    base=$(git show "$BASE_SHA:$config" | yq -o=json '.')
fi
proposed='{}'
if [[ "${UNIFIED_LINT:-false}" == true ]]; then
    proposed=$(yq -o=json '.' "$config")
fi

catalogue="$(dirname "$0")/../consumers/lint-policy.jq"
resolve() {
    jq -c -f "$catalogue" <<<"$1"
}
if [[ -f release-please-config.json || -f .release-please.local.json ]]; then
    proposed=$(jq -c '.workflows += ["release"]' <<<"$proposed")
fi
existing=$(resolve "$base")
next=$(resolve "$proposed")
jq -nr --argjson base "$existing" --argjson head "$next" --arg unified "${UNIFIED_LINT:-false}" '
  ($base | with_entries(
    .key as $name |
    if $name != "version-downgrades" then
      .value.enabled = (.value.enabled or $head[$name].enabled)
    end |
    if $unified != "true" and $name == "release-please"
    then .value.enabled = false end
  )) as $checks |
  ($checks | to_entries[] | "\(.key)=\(.value.enabled)"),
  "parallel=" + ($checks | with_entries(select(.value.enabled and .value.command) | .value = .value.command) | tojson)
' >> "$GITHUB_OUTPUT"
