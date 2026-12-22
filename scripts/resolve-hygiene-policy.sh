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

release_config=false
if [[ -f release-please-config.json || -f .release-please.local.json ]]; then
    release_config=true
fi

jq -nr --argjson release_config "$release_config" --argjson base "$base" --argjson proposed "$proposed" '
  def flag($key; $default):
    if has($key) then
      if (.[$key] | type) != "boolean" then error($key + " must be boolean")
      else .[$key] end
    else $default end;

  def checks:
    (.workflows // []) as $groups |
    (.["hygiene-checks"] // {}) as $legacy |
    if ($legacy | type) != "object" then error("hygiene-checks must be a mapping") end |
    ($legacy | flag("version-downgrades"; true)) as $versions |
    if has("lint") and (.lint | type) != "object" then error("lint must be a mapping") end |
    (.lint // {}) |
    ["commits","pr-metadata","auto-merge","workflow-runners","artifact-retention","shared-drift"] as $required |
    (keys - $required - ["version-downgrades","release-please","dockerfile","ruff"]) as $unknown |
    if ($unknown | length) > 0 then error("Unknown lint checks: " + ($unknown | join(", "))) end |
    if any(to_entries[]; .key as $name | ($required | index($name)) != null and .value != true)
    then error("Required hygiene checks cannot be disabled") end |
    {
      "version-downgrades": flag("version-downgrades"; $versions),
      "release-please": flag("release-please"; ($release_config or ($groups | index("release") != null))),
      dockerfile: flag("dockerfile"; ($groups | any(. == "docker" or . == "docker-ci" or . == "rust-release-image"))),
      ruff: flag("ruff"; ($groups | index("python") != null))
    };

  ($base | checks) as $existing |
  ($proposed | checks) as $next |
  "version-downgrades=\($existing["version-downgrades"])",
  (["release-please", "dockerfile", "ruff"][] as $key |
    "\($key)=\($existing[$key] or $next[$key])")
' >> "$GITHUB_OUTPUT"
