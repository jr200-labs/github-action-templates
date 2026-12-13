#!/usr/bin/env bash
set -euo pipefail

# Check the immutable base revision. A PR cannot disable its own check.
git cat-file -e "$BASE_SHA^{commit}"
if git cat-file -e "$BASE_SHA:.github/.shared-config.yaml" 2>/dev/null; then
    enabled=$(git show "$BASE_SHA:.github/.shared-config.yaml" | yq -o=json '.' | jq -er '
      .["hygiene-checks"] as $checks |
      if $checks == null then true
      elif ($checks | type) != "object" then error("hygiene-checks must be a mapping")
      elif ($checks | has("version-downgrades") | not) then true
      elif ($checks["version-downgrades"] | type) != "boolean" then
        error("hygiene-checks.version-downgrades must be a boolean")
      else $checks["version-downgrades"] | tostring end
    ')
else
    enabled=true
fi
printf 'version-downgrades=%s\n' "$enabled" >> "$GITHUB_OUTPUT"
